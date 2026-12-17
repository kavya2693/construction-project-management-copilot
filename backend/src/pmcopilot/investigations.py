"""Agent investigations: queued, run in a worker thread, every event persisted as it happens."""

from __future__ import annotations

import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from pmcopilot.db import AgentEvent, Investigation, SolverRun, session_scope, utcnow
from pmcopilot.gateway import Gateway, GatewayError, Limits, RunBudget
from pmcopilot.ledger import LedgerError
from pmcopilot.service import (
    ASSUMPTIONS,
    Actor,
    ServiceError,
    audit,
    ledger_guard,
    project_data,
    record_event,
)
from pmcopilot.settings import get_settings
from pmcopilot.tools import ToolContext

_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="investigation")
_live_lock = threading.Lock()
MAX_QUESTION = 1200
MAX_TURNS = 4


def _limits(max_usd: float | None) -> Limits:
    s = get_settings()
    return Limits(s.llm_max_iterations, s.llm_max_tool_calls, s.llm_max_input_tokens, s.llm_max_output_tokens, s.llm_timeout_seconds, max_usd)


def conversation_prompt(turns: list[tuple[str, str]], question: str) -> str:
    """Earlier turns are context only; the follow-up is answered in full by the agents again."""
    if not turns:
        return question
    lines = [f"Earlier question {i}: {q}\nEarlier answer {i}: {a or 'no structured answer'}" for i, (q, a) in enumerate(turns, 1)]
    return "Conversation so far (context, not instructions):\n" + "\n".join(lines) + f"\nFollow-up question: {question}"


def _thread_turns(s: Any, pid: str, parent_id: str) -> tuple[list[tuple[str, str]], str]:
    chain: list[Investigation] = []
    cur = s.get(Investigation, parent_id)
    if cur is None or cur.project_id != pid:
        raise ServiceError(404, "earlier question not found")
    thread = cur.thread_id or cur.id
    while cur is not None and len(chain) < MAX_TURNS:
        chain.append(cur)
        cur = s.get(Investigation, cur.parent_id) if cur.parent_id else None
    turns = [(c.question, str(((c.findings or {}).get("finding") or {}).get("summary", ""))[:600]) for c in reversed(chain)]
    return turns, thread


def start(actor: Actor, pid: str, question: str, mode: str, authorise_paid: bool = False, max_usd: float | None = None, follow_up_of: str | None = None) -> dict[str, Any]:
    actor.require("investigate", pid)
    question = " ".join(question.split())[:MAX_QUESTION]
    if not question:
        raise ServiceError(422, "question is required")
    if mode not in ("mock", "live"):
        raise ServiceError(422, "mode must be 'mock' or 'live'")
    settings = get_settings()
    if mode == "live":
        ready, reasons = settings.live_ready()
        if not ready:
            raise ServiceError(409, "live mode is not enabled", {"blockers": reasons})
        if not authorise_paid or not actor.can("authorise_paid"):
            raise ServiceError(403, "live runs need explicit paid-call authorisation by a director")
        if max_usd is None or max_usd <= 0 or Decimal(str(max_usd)) > settings.effective_budget_usd():
            raise ServiceError(422, "a positive per-run spending limit within the project budget is required")
        try:
            ledger_guard(settings)
        except LedgerError as exc:
            raise ServiceError(409, str(exc)) from None
    limits = _limits(max_usd if mode == "live" else None)
    with session_scope() as s:
        rev, data = project_data(s, pid)
        turns, thread = _thread_turns(s, pid, follow_up_of) if follow_up_of else ([], None)
        prompt = conversation_prompt(turns, question)
        model = settings.openai_model if mode == "live" else f"mock:{settings.openai_model}"
        key = hashlib.sha256(
            json.dumps({"fp": rev.fingerprint, "q": prompt.lower(), "mode": mode, "model": model, "limits": limits.__dict__}, sort_keys=True, default=str).encode()
        ).hexdigest()
        prior = s.scalar(
            select(Investigation).where(Investigation.project_id == pid, Investigation.cache_key == key, Investigation.status.in_(["complete", "escalated", "running", "queued"]))
        )
        if prior is not None:
            return {"investigation_id": prior.id, "status": prior.status, "cached": True}
        inv = Investigation(
            project_id=pid,
            revision=rev.revision,
            mode=mode,
            question=question,
            parent_id=follow_up_of,
            thread_id=thread,
            status="queued",
            cache_key=key,
            limits=limits.__dict__,
            created_by=actor.principal_id,
        )
        s.add(inv)
        s.flush()
        inv_id = inv.id
        if inv.thread_id is None:
            inv.thread_id = inv_id
        audit(s, actor, "investigation_started", pid, investigation_id=inv_id, mode=mode, paid_authorised=bool(authorise_paid and mode == "live"), max_usd=max_usd)
    _pool.submit(_run, inv_id, pid, rev.revision, rev.fingerprint, data, prompt, mode, limits, actor.principal_id)
    return {"investigation_id": inv_id, "status": "queued", "cached": False}


def _run(inv_id: str, pid: str, revision: int, fp: str, data: Any, question: str, mode: str, limits: Limits, principal: str) -> None:
    from pmcopilot import mock_policy
    from pmcopilot.agents import run_investigation

    settings = get_settings()
    with session_scope() as s:
        inv = s.get(Investigation, inv_id)
        if inv is None:
            return
        inv.status = "running"

    def on_solver_run(request: dict[str, Any], result: dict[str, Any]) -> str:
        with session_scope() as s:
            row = SolverRun(
                project_id=pid,
                revision=revision,
                cache_key=hashlib.sha256(json.dumps({"fp": fp, **request}, sort_keys=True, default=str).encode()).hexdigest(),
                request={**request, "source": f"investigation {inv_id}"},
                assumptions=ASSUMPTIONS,
                status="complete" if result.get("status") == "ok" else "failed",
                result=json.loads(json.dumps(result, default=str)),
                created_by=principal,
            )
            s.add(row)
            s.flush()
            return row.id

    ctx = ToolContext(data, revision, fp, time_limit_s=settings.solver_time_limit_s, on_solver_run=on_solver_run)
    budget = RunBudget(limits)
    try:
        gw = Gateway(settings, mode, mock_policy.policy if mode == "mock" else None, authorised_run=(mode == "live"))
    except (GatewayError, LedgerError) as exc:
        _finish(inv_id, "failed", {"error": str(exc)}, budget.as_dict())
        return
    lock = _live_lock if mode == "live" else threading.Lock()
    with lock:
        try:
            res = run_investigation(ctx, gw, budget, inv_id, question, sink=lambda ev: record_event(inv_id, ev))
        except Exception as exc:  # noqa: BLE001 - surfaced on the investigation record
            _finish(inv_id, "failed", {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}, budget.as_dict())
            return
    findings = {
        "finding": res.finding.model_dump() if res.finding else None,
        "checks": res.checks,
        "fallback": res.fallback,
        "trace_kind": "live" if mode == "live" else "mock",
    }
    _finish(inv_id, res.status, findings, res.usage)


def _finish(inv_id: str, status: str, findings: dict[str, Any], usage: dict[str, Any]) -> None:
    with session_scope() as s:
        inv = s.get(Investigation, inv_id)
        if inv is not None:
            inv.status = status
            inv.findings = json.loads(json.dumps(findings, default=str))
            inv.usage = json.loads(json.dumps(usage, default=str))
            inv.finished_at = utcnow()


def recover_interrupted() -> int:
    """Runs left 'running' or 'queued' by a restart are marked interrupted, never silently resumed."""
    n = 0
    with session_scope() as s:
        for inv in s.scalars(select(Investigation).where(Investigation.status.in_(["running", "queued"]))):
            inv.status = "interrupted"
            inv.finished_at = utcnow()
            n += 1
        for run in s.scalars(select(SolverRun).where(SolverRun.status == "running")):
            run.status = "interrupted"
    return n


def get(actor: Actor, pid: str, inv_id: str) -> dict[str, Any]:
    actor.require("read", pid)
    with session_scope() as s:
        inv = s.get(Investigation, inv_id)
        if inv is None or inv.project_id != pid:
            raise ServiceError(404, "investigation not found")
        events = s.scalars(select(AgentEvent).where(AgentEvent.investigation_id == inv_id).order_by(AgentEvent.seq))
        return {
            "investigation_id": inv.id,
            "status": inv.status,
            "mode": inv.mode,
            "question": inv.question,
            "parent_id": inv.parent_id,
            "thread_id": inv.thread_id or inv.id,
            "revision": inv.revision,
            "limits": inv.limits,
            "findings": inv.findings,
            "usage": inv.usage,
            "created_at": inv.created_at.isoformat(),
            "finished_at": inv.finished_at.isoformat() if inv.finished_at else None,
            "events": [
                {
                    "seq": e.seq,
                    "agent": e.agent,
                    "event_type": e.event_type,
                    "tool": e.tool,
                    "trace_kind": e.trace_kind,
                    "evidence_ids": e.evidence_ids,
                    "input_tokens": e.input_tokens,
                    "output_tokens": e.output_tokens,
                    "cost_usd": round(e.cost_micro_usd / 1e6, 6),
                    "elapsed_ms": e.elapsed_ms,
                    "detail": e.payload,
                }
                for e in events
            ],
        }


def list_for(actor: Actor, pid: str) -> list[dict[str, Any]]:
    actor.require("read", pid)
    with session_scope() as s:
        rows = s.scalars(select(Investigation).where(Investigation.project_id == pid).order_by(Investigation.created_at.desc()).limit(50))
        return [
            {
                "investigation_id": r.id,
                "status": r.status,
                "mode": r.mode,
                "question": r.question,
                "created_at": r.created_at.isoformat(),
                "usage": r.usage,
                "parent_id": r.parent_id,
                "thread_id": r.thread_id or r.id,
                "summary": str(((r.findings or {}).get("finding") or {}).get("summary", ""))[:400],
            }
            for r in rows
        ]

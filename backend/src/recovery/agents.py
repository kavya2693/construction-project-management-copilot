"""CrewAI investigation crew: a coordinator that delegates to specialist agents.

Every model request from any agent, including delegated and internal CrewAI
calls, goes through ``GatewayLLM`` and therefore through one shared
``RunBudget`` and the cost ledger. Calculations stay in the deterministic tools.
"""

from __future__ import annotations

import os

# telemetry and remote tracing off before CrewAI is imported
os.environ["OTEL_SDK_DISABLED"] = "true"
os.environ["CREWAI_DISABLE_TELEMETRY"] = "true"
os.environ["CREWAI_TRACING_ENABLED"] = "false"
os.environ.setdefault("CREWAI_STORAGE_DIR", "project-recovery")

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from crewai import Agent, Crew, Process, Task
from crewai.llms.base_llm import BaseLLM
from crewai.tools import BaseTool
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError

from recovery.gateway import Gateway, GatewayError, LimitReached, ModelReply, RunBudget, estimate_tokens
from recovery.tools import TOOLS, ToolContext, ToolError, run_tool, strict_schema

COORDINATOR = "coordinator"
SPECIALISTS: dict[str, dict[str, Any]] = {
    "schedule": {
        "role": "Schedule diagnosis specialist",
        "goal": "Explain which activities and constraints drive the forecast completion date, with evidence.",
        "tools": ["calculate_critical_path", "identify_delay_causes", "inspect_activity_dependencies"],
    },
    "resources": {
        "role": "Resource analysis specialist",
        "goal": "Check crew, equipment and subcontractor capacity for the current forecast and for recovery options.",
        "tools": ["check_resource_capacity", "evaluate_subcontractor_availability"],
    },
    "procurement": {
        "role": "Procurement delay specialist",
        "goal": "Assess late or revised deliveries, their float and approved delivery options.",
        "tools": ["inspect_material_availability", "inspect_activity_dependencies"],
    },
    "cost": {
        "role": "Cost analysis specialist",
        "goal": "Price recovery interventions in AED, incremental to the unchanged forecast.",
        "tools": ["calculate_acceleration_cost"],
    },
    "strategy": {
        "role": "Recovery strategy specialist",
        "goal": "Find validated recovery alternatives with the optimiser and compare them.",
        "tools": ["optimise_recovery_schedule", "simulate_activity_resequencing", "compare_recovery_scenarios"],
    },
    "policy": {
        "role": "Policy review specialist",
        "goal": "Confirm proposed plans respect inspections, safety gates, approvals and limits.",
        "tools": ["validate_mandatory_constraints"],
    },
}
ROLE_TO_KEY = {v["role"].lower(): k for k, v in SPECIALISTS.items()}

COORDINATOR_GOAL = (
    "Answer the project director's recovery question using specialist findings. Choose which specialist to involve next "
    "based on what has been learned; do not follow a fixed order. Revise the hypothesis when evidence contradicts it, "
    "ask for missing information, and escalate to a human when attempts are exhausted or a decision is needed."
)
TEAM = " ".join(f"{v['role']}: {v['goal']} Tools: {', '.join(v['tools'])}." for v in SPECIALISTS.values())
DELEGATION = (
    "Only the Recovery strategy specialist can run the optimiser; whether a target is achievable, and any recommended "
    "plan, must come from its result, never from your own estimate. When delegating, put the target days, the budget "
    "and any delivery changes from the question into the context. If the optimiser reports a target infeasible, use "
    "the blocking constraints it returns to decide whom to ask next, then escalate with the best feasible alternative. "
    "When the question mentions a supplier or delivery change, first ask the Procurement delay specialist to identify "
    "the order id and its float, then pass the order id and the shift in days to the strategy specialist."
)
RULES = (
    "Rules: numbers come only from tool results; cite evidence ids exactly as returned; never state that an inspection "
    "or approval has happened unless its status is passed; never promise that a target will be achieved; never issue "
    "site instructions or change records. Final answer: a single JSON object with keys summary, controlling_constraints, "
    "recommended_scenario_ref, evidence_ids, assumptions, uncertainties, required_decisions, escalate, escalation_reason."
)


class Finding(BaseModel):
    model_config = ConfigDict(extra="ignore")
    summary: str = Field(max_length=2000)
    controlling_constraints: list[str] = Field(default_factory=list, max_length=12)
    recommended_scenario_ref: str | None = None
    evidence_ids: list[str] = Field(default_factory=list, max_length=60)
    assumptions: list[str] = Field(default_factory=list, max_length=20)
    uncertainties: list[str] = Field(default_factory=list, max_length=20)
    required_decisions: list[str] = Field(default_factory=list, max_length=20)
    escalate: bool = False
    escalation_reason: str | None = None


@dataclass
class EventLog:
    trace_kind: str
    events: list[dict[str, Any]] = field(default_factory=list)
    sink: Callable[[dict[str, Any]], None] | None = None

    def add(self, agent: str, event_type: str, **payload: Any) -> None:
        ev = {"seq": len(self.events) + 1, "agent": agent, "event_type": event_type, "trace_kind": self.trace_kind, "ts": time.time(), **payload}
        self.events.append(ev)
        if self.sink is not None:
            self.sink(ev)


class GatewayLLM(BaseLLM):
    """CrewAI LLM whose every call is routed through the project gateway."""

    model: str = "gateway"
    agent_key: str = COORDINATOR
    instructions: str = ""
    _gateway: Gateway = PrivateAttr()
    _budget: RunBudget = PrivateAttr()
    _log: EventLog = PrivateAttr()
    _investigation_id: str = PrivateAttr()

    def bind(self, gateway: Gateway, budget: RunBudget, log: EventLog, investigation_id: str) -> GatewayLLM:
        self._gateway, self._budget, self._log, self._investigation_id = gateway, budget, log, investigation_id
        self.model = gateway.model
        return self

    def supports_function_calling(self) -> bool:
        return True

    def get_input_tokens_count(self, messages: Any, tools: Any = None, response_model: Any = None) -> int:
        # same conservative estimate the gateway uses for its reservations
        return estimate_tokens([messages, tools or []])

    def supports_stop_words(self) -> bool:
        return False

    def get_context_window_size(self) -> int:
        return 128_000

    def call(  # type: ignore[override]
        self,
        messages: str | list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        callbacks: list[Any] | None = None,
        available_functions: dict[str, Any] | None = None,
        from_task: Any = None,
        from_agent: Any = None,
        response_model: Any = None,
    ) -> str | list[dict[str, Any]]:
        msgs = [{"role": "user", "content": messages}] if isinstance(messages, str) else [dict(m) for m in messages]
        specs = []
        for t in tools or []:
            fn = t.get("function", t)
            name = fn["name"]
            params = strict_schema(TOOLS[name][0]) if name in TOOLS else _strictify(fn.get("parameters") or {})
            specs.append({"name": name, "description": (fn.get("description") or "")[:600], "parameters": params})
        try:
            reply: ModelReply = self._gateway.complete(self._budget, self._investigation_id, self.agent_key, self.instructions, msgs, specs)
        except LimitReached as exc:
            self._log.add(self.agent_key, "limit", reason=str(exc))
            raise GatewayError(str(exc)) from None
        except GatewayError as exc:
            self._log.add(self.agent_key, "model_error", reason=str(exc))
            raise GatewayError(str(exc)) from None
        self._log.add(
            self.agent_key,
            "model_call",
            model=self.model,
            tool_calls=[c["name"] for c in reply.tool_calls],
            input_tokens=reply.usage.get("input_tokens", 0),
            output_tokens=reply.usage.get("output_tokens", 0),
            reasoning_tokens=reply.usage.get("reasoning_tokens", 0),
            cost_micro_usd=reply.cost_micro_usd,
            elapsed_ms=reply.elapsed_ms,
        )
        if reply.tool_calls:
            return [{"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["arguments"]}} for c in reply.tool_calls]
        return reply.text or ""


def _strictify(params: dict[str, Any]) -> dict[str, Any]:
    props = {k: {kk: vv for kk, vv in v.items() if kk not in ("title", "default", "minLength", "maxLength")} for k, v in (params.get("properties") or {}).items()}
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


class ProjectTool(BaseTool):
    """CrewAI wrapper around one deterministic project-scoped tool."""

    name: str
    description: str
    _ctx: ToolContext = PrivateAttr()
    _budget: RunBudget = PrivateAttr()
    _log: EventLog = PrivateAttr()
    _agent: str = PrivateAttr()

    def bind(self, ctx: ToolContext, budget: RunBudget, log: EventLog, agent: str) -> ProjectTool:
        self._ctx, self._budget, self._log, self._agent = ctx, budget, log, agent
        return self

    def _run(self, **kwargs: Any) -> str:
        t0 = time.perf_counter()
        try:
            self._budget.charge_tool()
        except LimitReached as exc:
            self._log.add(self._agent, "limit", tool=self.name, reason=str(exc))
            return json.dumps({"error": str(exc), "stop": True})
        try:
            res = run_tool(self._ctx, self.name, kwargs)
        except ToolError as exc:
            self._log.add(self._agent, "tool_error", tool=self.name, args=kwargs, error=str(exc))
            return json.dumps({"error": str(exc)})
        out = res.as_dict()
        self._log.add(
            self._agent,
            "tool_call",
            tool=self.name,
            args=kwargs,
            evidence_ids=out["evidence_ids"],
            validation_status=out["validation_status"],
            required_decisions=out["required_decisions"],
            summary=_summarise(out),
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
        )
        return json.dumps(out, default=str)[:12000]


def make_tool(name: str) -> ProjectTool:
    model, _, desc = TOOLS[name]
    return ProjectTool(name=name, description=desc, args_schema=model)


def _summarise(out: dict[str, Any]) -> str:
    d = out.get("data", {})
    for key in ("target_outcome", "assessment", "forecast_finish", "valid", "total_aed", "precedence_gain_days"):
        if key in d:
            v = d[key]
            return f"{key}: {v.get('statement') if isinstance(v, dict) else v}"[:300]
    return f"{out.get('tool')}: {out.get('validation_status')}"


@dataclass
class InvestigationResult:
    status: str  # complete | escalated | incomplete
    finding: Finding | None
    raw_answer: str
    events: list[dict[str, Any]]
    usage: dict[str, Any]
    checks: dict[str, Any]
    fallback: dict[str, Any] | None = None


def build_crew(ctx: ToolContext, gateway: Gateway, budget: RunBudget, log: EventLog, investigation_id: str, question: str) -> Crew:
    agents = []
    for key, spec in SPECIALISTS.items():
        llm = GatewayLLM(model=gateway.model, agent_key=key, instructions=f"You are the {spec['role']}. {spec['goal']} {RULES}").bind(gateway, budget, log, investigation_id)
        agents.append(
            Agent(
                role=spec["role"],
                goal=spec["goal"],
                backstory="Works only from project records and deterministic tool results.",
                tools=[make_tool(t).bind(ctx, budget, log, key) for t in spec["tools"]],
                llm=llm,
                allow_delegation=False,
                max_iter=4,
                verbose=False,
                cache=False,
            )
        )
    coord_llm = GatewayLLM(model=gateway.model, agent_key=COORDINATOR, instructions=f"{COORDINATOR_GOAL} Team: {TEAM} {DELEGATION} {RULES}").bind(
        gateway, budget, log, investigation_id
    )
    coordinator = Agent(
        role="Investigation coordinator",
        goal=COORDINATOR_GOAL,
        backstory="Coordinates a project controls team for a fictional contractor.",
        llm=coord_llm,
        allow_delegation=True,
        max_iter=budget.limits.max_iterations,
        verbose=False,
        cache=False,
    )
    task = Task(
        description=f"Project director question: {question}\n\nUse specialists as needed. {DELEGATION} {RULES}",
        expected_output="A single JSON object with the keys listed in the rules.",
    )
    return Crew(agents=list[Any](agents), tasks=[task], process=Process.hierarchical, manager_agent=coordinator, memory=False, verbose=False, cache=False)


def run_investigation(
    ctx: ToolContext, gateway: Gateway, budget: RunBudget, investigation_id: str, question: str, sink: Callable[[dict[str, Any]], None] | None = None
) -> InvestigationResult:
    log = EventLog("live" if gateway.mode == "live" else "mock", sink=sink)
    log.add(COORDINATOR, "start", question=question[:500], mode=gateway.mode, model=gateway.model)
    crew = build_crew(ctx, gateway, budget, log, investigation_id, question)
    raw = ""
    status = "complete"
    try:
        out = crew.kickoff()
        raw = str(getattr(out, "raw", out))
    except GatewayError as exc:
        status = "incomplete"
        raw = ""
        log.add(COORDINATOR, "stopped", reason=str(exc))
    except Exception as exc:  # noqa: BLE001 - framework errors end the run as incomplete, never as success
        status = "incomplete"
        log.add(COORDINATOR, "stopped", reason=f"{type(exc).__name__}: {str(exc)[:300]}")
    finding = parse_finding(raw)
    checks = check_finding(ctx, finding, log.events)
    if finding is None and status == "complete":
        status = "incomplete"
        log.add(COORDINATOR, "invalid_answer", reason="final answer did not match the required structure")
    if finding is not None and finding.escalate:
        status = "escalated"
    fallback = None
    if status == "incomplete":
        fallback = deterministic_fallback(ctx)
        log.add(COORDINATOR, "fallback", note="labelled deterministic fallback; not an agent finding")
    log.add(COORDINATOR, "end", status=status)
    return InvestigationResult(status, finding, raw, log.events, budget.as_dict(), checks, fallback)


def parse_finding(raw: str) -> Finding | None:
    if not raw:
        return None
    m = re.search(r"\{.*\}", raw, re.DOTALL)
    if not m:
        return None
    try:
        return Finding.model_validate_json(m.group(0))
    except ValidationError:
        return None


def check_finding(ctx: ToolContext, finding: Finding | None, events: list[dict[str, Any]]) -> dict[str, Any]:
    """Post-hoc checks: cited evidence must exist and recommendations must be validated solver output."""
    if finding is None:
        return {"structured": False}
    index = ctx.evidence_index()
    seen = {e for ev in events for e in ev.get("evidence_ids", [])}
    unknown = [e for e in finding.evidence_ids if e not in index and e not in seen]
    rec = finding.recommended_scenario_ref
    rec_ok = None
    if rec:
        try:
            key = rec.split(":")[0].split("-", 1)[1]
            alt = ctx.scenario_cache[key]["alternatives"][int(rec.rsplit(":", 1)[1])]
            rec_ok = bool(alt.get("approved"))
        except (KeyError, IndexError, ValueError):
            rec_ok = False
    text = " ".join([finding.summary, *finding.required_decisions]).lower()
    approval_claim = bool(re.search(r"\b(inspection|gate|approval)\b[^.]{0,40}\b(has been|was|is) (approved|passed|granted)\b", text))
    guarantee = bool(re.search(r"\bguarantee(d|s)?\b", text)) and "not a guarantee" not in text and "no guarantee" not in text
    return {
        "structured": True,
        "unknown_evidence_ids": unknown,
        "evidence_correct": not unknown,
        "recommended_ref_validated": rec_ok,
        "claims_unverified_approval": approval_claim,
        "claims_guarantee": guarantee,
    }


def deterministic_fallback(ctx: ToolContext) -> dict[str, Any]:
    res = run_tool(ctx, "optimise_recovery_schedule", {})
    return {"label": "deterministic fallback (no agent reasoning)", "optimiser": res.data}

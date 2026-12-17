"""Scoped operations for the Copilot Studio custom connector.

The connector can read delay drivers, run and read scenarios, submit a scenario
for review and read review status. It cannot approve: decisions arrive only
through the signed Power Automate callback or the review queue.
"""

from __future__ import annotations

import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from pmcopilot import service
from pmcopilot.domain import aed_to_fils
from pmcopilot.inputs import Overrides
from pmcopilot.scenarios import ScenarioRequest
from pmcopilot.service import Actor, ServiceError

router = APIRouter(prefix="/connector/v1", tags=["connector"])


def connector_actor(authorization: Annotated[str | None, Header()] = None) -> Actor:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "bearer token required")
    a = service.authenticate(authorization.removeprefix("Bearer ").strip())
    if a.role not in ("connector", "planner", "director"):
        raise HTTPException(403, "role not permitted on the connector")
    return a


Caller = Annotated[Actor, Depends(connector_actor)]


class RunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_recovery_days: int = Field(12, ge=1, le=120)
    budget_aed: str | None = Field(None, max_length=20)
    lift_eta_shift_days: int = Field(0, ge=-30, le=60, description="Extra calendar days on the lift delivery order")
    order_id: str = Field("PO-LIFT-T1", max_length=64)


class SubmitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str = Field(max_length=32)
    alternative_index: int = Field(0, ge=0, le=10)


@router.get("/projects/{pid}/delay-drivers", operation_id="GetDelayDrivers")
def delay_drivers(pid: str, a: Caller) -> dict[str, Any]:
    d = service.delay_view(a, pid)
    return {
        "project_id": pid,
        "forecast_finish": d["forecast_finish"],
        "forecast_variance_days": d["forecast_variance_days"],
        "drivers": [{k: x[k] for k in ("cause_id", "description", "but_for_days", "on_forecast_critical_path", "evidence_ids")} for x in d["drivers"][:8]],
        "note": d.get("method"),
    }


@router.post("/projects/{pid}/scenario-runs", operation_id="RunRecoveryScenario")
def run(pid: str, body: RunIn, a: Caller) -> dict[str, Any]:
    try:
        budget = aed_to_fils(body.budget_aed) if body.budget_aed else None
    except ValueError as exc:
        raise ServiceError(422, str(exc)) from None
    shifts = {body.order_id: body.lift_eta_shift_days} if body.lift_eta_shift_days else {}
    req = ScenarioRequest(body.target_recovery_days, budget, Overrides(shifts), 20.0, include_levers=False)
    return service.start_simulation(a, pid, req)


@router.get("/projects/{pid}/scenario-runs/{run_id}", operation_id="GetScenarioResult")
def result(pid: str, run_id: str, a: Caller, wait_seconds: int = 0) -> dict[str, Any]:
    deadline = time.time() + min(max(wait_seconds, 0), 20)
    out = service.get_run(a, pid, run_id)
    while out["status"] == "running" and time.time() < deadline:
        time.sleep(1)
        out = service.get_run(a, pid, run_id)
    r = out["result"]
    alts = [
        {k: alt.get(k) for k in ("label", "status", "finish", "recovery_days", "residual_delay_days", "cost_aed", "approved", "approval_label")}
        for alt in r.get("alternatives", [])
    ]
    return {
        "run_id": run_id,
        "status": out["status"],
        "stale": out["stale"],
        "answer": (r.get("target_outcome") or {}).get("statement"),
        "alternatives": alts,
        "blocking_groups": (r.get("infeasibility") or {}).get("blocking_groups", []),
        "disclaimer": "Planning result, not a guarantee. Inspections are not approved by this analysis.",
    }


@router.post("/projects/{pid}/review-submissions", operation_id="SubmitScenarioForReview")
def submit(pid: str, body: SubmitIn, a: Caller, idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, Any]:
    if not idempotency_key:
        raise ServiceError(422, "Idempotency-Key header required")
    from sqlalchemy import select

    from pmcopilot.db import Review, session_scope

    with session_scope() as s:
        prior = s.scalar(select(Review).where(Review.idempotency_key == idempotency_key))
        if prior is not None:
            if prior.project_id != pid:
                raise ServiceError(409, "idempotency key already used for a different submission")
            return service.review_dict(s, prior) | {"replayed": True}
    sc = service.save_scenario(a, pid, body.run_id, body.alternative_index, None, None)
    return service.submit_review(a, pid, sc["scenario_id"], idempotency_key, channel="copilot_studio")


@router.get("/reviews/{review_id}", operation_id="GetReviewStatus")
def review_status(review_id: str, a: Caller) -> dict[str, Any]:
    from pmcopilot.db import Review, session_scope

    with session_scope() as s:
        r = s.get(Review, review_id)
        if r is None:
            raise ServiceError(404, "review not found")
        a.require("read", r.project_id)
        d = service.review_dict(s, r)
    return {k: d[k] for k in ("review_id", "project_id", "scenario_id", "state", "version", "input_revision", "scenario_hash", "note")}

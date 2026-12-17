"""Recovery scenario analysis: unchanged forecast, optimised alternatives, replay validation and explanations."""

from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from pmcopilot.cpm import ScheduleError, run_cpm
from pmcopilot.domain import ProjectData, fils_to_aed
from pmcopilot.inputs import NORMAL, Overrides, ScheduleInputs, build_inputs
from pmcopilot.optimizer import (
    Objective,
    Plan,
    SolveRequest,
    SolveResult,
    SolveStatus,
    solve,
)
from pmcopilot.validator import validate_plan

SENSITIVITY_GROUPS = {
    "budget": "approved recovery budget",
    "gate_slots": "earliest inspection review slots",
    "resources": "crew and equipment capacity",
    "windows": "subcontractor availability windows",
    "materials": "material delivery dates",
}
LEVERS = {
    "modes": "approved acceleration modes",
    "resources": "temporary resource additions",
    "delivery": "expedited delivery options",
    "resequence": "approved resequencing",
}


@dataclass(frozen=True)
class ScenarioRequest:
    target_recovery_days: int = 12
    budget_fils: int | None = None  # None -> latest approved budget revision
    overrides: Overrides = field(default_factory=Overrides)
    time_limit_s: float = 20.0
    include_levers: bool = True
    include_sensitivity: bool = True

    def fingerprint_part(self) -> dict[str, Any]:
        return {
            "target": self.target_recovery_days,
            "budget": self.budget_fils,
            "overrides": self.overrides.key(),
            "time_limit": self.time_limit_s,
        }


def lever_ids(data: ProjectData) -> dict[str, set[str]]:
    return {
        "modes": {m.mode_id for m in data.modes},
        "resources": {o.option_id for o in data.resource_options},
        "delivery": {o.option_id for o in data.delivery_options if not o.is_default},
        "resequence": {o.option_id for o in data.resequence_options},
    }


def describe_plan(data: ProjectData, plan: Plan) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for aid, mode_id in sorted(plan.modes.items()):
        if mode_id == NORMAL:
            continue
        m = next(x for x in data.modes if x.mode_id == mode_id)
        a = data.activities[aid]
        items.append({"kind": "mode", "id": mode_id, "activity_id": aid, "label": f"{a.name}: {m.name}", "duration": m.duration, "normal_duration": a.duration})
    for oid in plan.resource_options:
        ro = next(x for x in data.resource_options if x.option_id == oid)
        items.append({"kind": "resource", "id": oid, "label": ro.description, "resource_id": ro.resource_id, "window": [ro.window_start.isoformat(), ro.window_end.isoformat()]})
    for order_id, opt_id in sorted(plan.delivery.items()):
        do = next(x for x in data.delivery_options if x.option_id == opt_id)
        if not do.is_default:
            items.append({"kind": "delivery", "id": opt_id, "order_id": order_id, "label": f"{data.orders[order_id].item}: {do.name}"})
    for oid in plan.resequence:
        so = next(x for x in data.resequence_options if x.option_id == oid)
        items.append({"kind": "resequence", "id": oid, "label": so.name, "description": so.description})
    return items


def cost_lines(data: ProjectData, plan: Plan) -> list[dict[str, Any]]:
    inputs_delta = {c.activity_id: c.duration_delta for c in data.changes if c.approved_on <= data.project.status_date}
    lines: list[dict[str, Any]] = []
    for aid, mode_id in sorted(plan.modes.items()):
        if mode_id == NORMAL:
            continue
        m = next(x for x in data.modes if x.mode_id == mode_id)
        days = max(0, m.duration + inputs_delta.get(aid, 0))
        lines.append({"source": mode_id, "kind": "premium", "basis": f"{days} wd x AED {fils_to_aed(m.premium_per_day_fils)}", "fils": m.premium_per_day_fils * days})
        if m.fixed_fils:
            lines.append({"source": mode_id, "kind": "fixed", "basis": "one-off", "fils": m.fixed_fils})
    for oid in plan.resource_options:
        ro = next(x for x in data.resource_options if x.option_id == oid)
        days = (ro.window_end - ro.window_start).days + 1
        lines.append({"source": oid, "kind": "mobilisation", "basis": "one-off", "fils": ro.mobilisation_fils})
        lines.append({"source": oid, "kind": "rental", "basis": f"{days} cd x AED {fils_to_aed(ro.daily_rate_fils)}", "fils": ro.daily_rate_fils * days})
    for opt_id in sorted(set(plan.delivery.values())):
        do = next(x for x in data.delivery_options if x.option_id == opt_id)
        if do.charge_fils:
            lines.append({"source": opt_id, "kind": "delivery_charge", "basis": "one-off", "fils": do.charge_fils})
    for oid in plan.resequence:
        so = next(x for x in data.resequence_options if x.option_id == oid)
        if so.fixed_fils:
            lines.append({"source": oid, "kind": "fixed", "basis": "one-off", "fils": so.fixed_fils})
    return lines


def controlling_constraints(inputs: ScheduleInputs, plan: Plan, time_limit_s: float = 5.0) -> dict[str, Any]:
    """What sets the scenario finish: precedence chain, a release date, or a resource group."""
    modes = {a: m for a, m in plan.modes.items() if inputs.acts[a].state == "not_started"}
    cpm = run_cpm(inputs, modes, plan.delivery, set(plan.resequence))
    out: dict[str, Any] = {"precedence_finish_index": cpm.finish_index, "plan_finish_index": plan.finish_index}
    path = cpm.critical_paths[0] if cpm.critical_paths else []
    head = path[0] if path else None
    origin_label = None
    if head is not None:
        t = cpm.times[head]
        origin_label = t.driven_by[0] if t.driven_by else None
        gate = inputs.acts[head].gate_id
    else:
        gate = None
    out["critical_path"] = path
    out["path_head"] = head
    out["path_head_driver"] = origin_label
    gates_on_path = [inputs.acts[a].gate_id for a in path if inputs.acts[a].gate_id and inputs.acts[a].gate_status != "passed"]
    binding_slots = [
        inputs.acts[a].gate_id for a in path if inputs.acts[a].gate_id and inputs.acts[a].gate_status != "passed" and cpm.times[a].early_start == inputs.acts[a].min_start
    ]
    out["pending_gates_on_path"] = gates_on_path
    out["binding_gate_slots"] = binding_slots
    releases = [a for a in path if "material delivery" in cpm.times[a].driven_by]
    out["binding_deliveries"] = releases
    if cpm.finish_index >= plan.finish_index:
        kind = "gate_slot" if binding_slots else "material_delivery" if releases else "precedence"
        if head and inputs.acts[head].state == "in_progress":
            kind = kind if kind != "precedence" else "in_progress_work"
        out["kind"] = kind
        out["summary"] = _summary(inputs, kind, path, binding_slots, releases, gate)
        return out
    out["kind"] = "resource"
    out["summary"] = "Finish is later than the precedence bound: crew, equipment or subcontractor limits are binding."
    return out


def _summary(inputs: ScheduleInputs, kind: str, path: list[str], slots: list[str | None], releases: list[str], gate: str | None) -> str:
    names = [inputs.acts[a].activity.name for a in path[:3]]
    if kind == "gate_slot":
        return f"Earliest review slot of {', '.join(s for s in slots if s)} controls the finish (pending gate, not approved)."
    if kind == "material_delivery":
        return f"Delivery date for {inputs.acts[releases[0]].activity.name} controls the finish."
    if kind == "in_progress_work":
        return f"Remaining in-progress work controls the finish, starting with {names[0] if names else 'n/a'}."
    return f"Precedence chain controls the finish, starting with {', '.join(names)}."


def _alt(
    label: str,
    data: ProjectData,
    inputs: ScheduleInputs,
    result: SolveResult,
    unchanged_finish: int,
    budget: int,
    overrides: Overrides,
    approved_required: bool,
    note: str = "",
) -> dict[str, Any]:
    alt: dict[str, Any] = {
        "label": label,
        "status": result.status.value,
        "solver": result.metadata(),
        "note": note,
        "message": result.message,
    }
    if result.plan is None:
        alt.update({"feasible": False, "approved": False})
        return alt
    plan = result.plan
    recovery = unchanged_finish - plan.finish_index
    if not result.secondary_proven and result.objective != Objective.UNCHANGED:
        alt["tie_break_note"] = (
            "finish is the earliest found at this cost within the time limit; not proven earliest"
            if result.objective == Objective.MIN_COST_FOR_TARGET
            else "cost is the lowest found for this recovery within the time limit; not proven minimal"
        )
    report = validate_plan(data, plan, overrides, inputs.to_date(unchanged_finish), budget if approved_required else None, recovery)
    within = plan.cost_fils <= budget
    alt.update(
        {
            "feasible": True,
            "validated": report.valid,
            "validation": report.as_dict(),
            "approved": report.valid and within,
            "approval_label": "within approved budget" if within else "over budget: unapproved",
            "finish": inputs.to_date(plan.finish_index).isoformat(),
            "finish_index": plan.finish_index,
            "recovery_days": recovery,
            "residual_delay_days": plan.finish_index - inputs.contract_index,
            "cost_fils": plan.cost_fils,
            "cost_aed": str(fils_to_aed(plan.cost_fils)),
            "remaining_budget_aed": str(fils_to_aed(budget - plan.cost_fils)),
            "interventions": describe_plan(data, plan),
            "cost_lines": cost_lines(data, plan),
            "controlling": controlling_constraints(inputs, plan),
            "plan": {
                "starts": plan.starts,
                "finishes": plan.finishes,
                "modes": {a: m for a, m in plan.modes.items() if m != NORMAL},
                "resource_options": plan.resource_options,
                "delivery": plan.delivery,
                "resequence": plan.resequence,
            },
        }
    )
    if not report.valid:
        alt["approved"] = False
        alt["approval_label"] = "rejected by independent validator"
    return alt


def scenario_hash(fingerprint: str, req: ScenarioRequest, alternative: dict[str, Any]) -> str:
    body = {
        "input": fingerprint,
        "request": req.fingerprint_part(),
        "plan": alternative.get("plan"),
        "cost": alternative.get("cost_fils"),
        "finish": alternative.get("finish"),
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def analyse(data: ProjectData, req: ScenarioRequest) -> dict[str, Any]:
    budget = req.budget_fils if req.budget_fils is not None else data.recovery_budget_fils()
    try:
        inputs = build_inputs(data, req.overrides)
        cpm = run_cpm(inputs)
    except ScheduleError as exc:
        return {"status": SolveStatus.INVALID_INPUT.value, "error": str(exc)}

    tl = req.time_limit_s
    unchanged = solve(inputs, SolveRequest(Objective.UNCHANGED, time_limit_s=tl))
    if unchanged.plan is None:
        return {
            "status": unchanged.status.value,
            "error": "unchanged forecast could not be scheduled" + (" within the time limit" if unchanged.status == SolveStatus.UNKNOWN else ""),
            "solver": unchanged.metadata(),
        }
    U = unchanged.plan.finish_index
    target_finish = U - req.target_recovery_days
    out: dict[str, Any] = {
        "status": "ok",
        "project_id": data.project.project_id,
        "status_date": data.project.status_date.isoformat(),
        "contract_completion": data.project.contract_completion.isoformat(),
        "precedence_forecast_finish": inputs.to_date(cpm.finish_index).isoformat(),
        "resource_forecast_finish": inputs.to_date(U).isoformat(),
        "forecast_variance_days": U - inputs.contract_index,
        "precedence_variance_days": cpm.finish_index - inputs.contract_index,
        "target_recovery_days": req.target_recovery_days,
        "target_finish": inputs.to_date(target_finish).isoformat(),
        "budget_aed": str(fils_to_aed(budget)),
        "budget_fils": budget,
        "overrides": {"delivery_shift_days": req.overrides.delivery_shift_days, "excluded_options": sorted(req.overrides.excluded_options)},
        "unchanged": _alt("Unchanged forecast", data, inputs, unchanged, U, budget, req.overrides, True),
    }

    alts: list[dict[str, Any]] = []
    base = unchanged.plan
    a1 = solve(inputs, SolveRequest(Objective.MIN_COST_FOR_TARGET, target_finish=target_finish, budget_fils=budget, time_limit_s=tl, finish_bound=U))
    alts.append(_alt(f"Least cost to recover {req.target_recovery_days} days within budget", data, inputs, a1, U, budget, req.overrides, True))
    a2 = solve(inputs, SolveRequest(Objective.MAX_RECOVERY, budget_fils=budget, time_limit_s=tl, finish_bound=U), hint_plan=a1.plan or base)
    alts.append(_alt("Maximum recovery within budget", data, inputs, a2, U, budget, req.overrides, True))
    a3 = solve(inputs, SolveRequest(Objective.MIN_COST_FOR_TARGET, target_finish=target_finish, budget_fils=None, time_limit_s=tl, finish_bound=U), hint_plan=a1.plan)
    note = "" if a3.plan is None or a3.plan.cost_fils <= budget else "exceeds the approved budget; shown for information only"
    alts.append(_alt(f"Least cost to recover {req.target_recovery_days} days without budget cap", data, inputs, a3, U, budget, req.overrides, False, note))
    a4 = solve(inputs, SolveRequest(Objective.MAX_RECOVERY, budget_fils=None, time_limit_s=tl, finish_bound=U), hint_plan=a2.plan or a3.plan or base)
    alts.append(_alt("Maximum recovery with every approved alternative (no budget cap)", data, inputs, a4, U, budget, req.overrides, False))
    out["alternatives"] = alts

    target_status = a1.status
    out["target_outcome"] = {
        "status": target_status.value,
        "achievable_within_budget": target_status in (SolveStatus.OPTIMAL, SolveStatus.FEASIBLE) and bool(alts[0].get("approved")),
        "statement": _target_statement(target_status, req.target_recovery_days, alts),
    }

    if req.include_sensitivity and target_status == SolveStatus.INFEASIBLE:
        out["infeasibility"] = explain_infeasibility(inputs, target_finish, budget, tl)
    elif target_status == SolveStatus.UNKNOWN:
        out["infeasibility"] = {"note": "Solver reached its time limit without a proof; feasibility is unknown, not infeasible."}

    if req.include_levers:
        out["lever_analysis"] = lever_analysis(data, req, budget, U, tl)
    return out


def _target_statement(status: SolveStatus, target: int, alts: list[dict[str, Any]]) -> str:
    if status in (SolveStatus.OPTIMAL, SolveStatus.FEASIBLE):
        a = alts[0]
        return (
            f"A validated plan recovers {a['recovery_days']} days for AED {a['cost_aed']}; "
            f"residual contractual delay {a['residual_delay_days']} days. This is a planning result, not a guarantee."
        )
    if status == SolveStatus.INFEASIBLE:
        return f"No plan within the approved alternatives and budget recovers {target} days (proven infeasible by the solver)."
    if status == SolveStatus.UNKNOWN:
        return "The solver timed out before proving feasibility either way; the target is unresolved."
    return "The inputs could not be modelled."


def explain_infeasibility(inputs: ScheduleInputs, target_finish: int, budget: int, tl: float) -> dict[str, Any]:
    """Relax one constraint group at a time. Relaxed runs are diagnostics, never permissible plans."""
    runs = []
    for group, label in SENSITIVITY_GROUPS.items():
        res = solve(
            inputs,
            SolveRequest(Objective.MIN_COST_FOR_TARGET, target_finish=target_finish, budget_fils=budget, time_limit_s=tl, relax=frozenset({group})),
        )
        runs.append(
            {
                "relaxed": group,
                "label": label,
                "status": res.status.value,
                "feasible_when_relaxed": res.status in (SolveStatus.OPTIMAL, SolveStatus.FEASIBLE),
                "cost_aed": str(fils_to_aed(res.plan.cost_fils)) if res.plan else None,
            }
        )
    # precedence lower bound: fastest approved modes and options, no resources or budget
    fastest = {a: min(x.durations, key=lambda m: (x.durations[m], m != NORMAL)) for a, x in inputs.acts.items() if x.state == "not_started"}
    best_delivery: dict[str, str] = {}
    for order_id, by_opt in inputs.releases.items():
        best_delivery[order_id] = min(by_opt, key=lambda o: max((r or 10**6) for r in by_opt[o].values()) if by_opt[o] else 0)
    bound = run_cpm(inputs, fastest, best_delivery, set(inputs.alt_links))
    blockers = [r["relaxed"] for r in runs if r["feasible_when_relaxed"]]
    # A relaxed run that hit the time limit says nothing about that group; report it, never drop it.
    inconclusive = [r["relaxed"] for r in runs if r["status"] == SolveStatus.UNKNOWN.value]
    return {
        "method": "isolated sensitivity runs: each run removes exactly one constraint group",
        "runs": runs,
        "blocking_groups": blockers,
        "inconclusive_groups": inconclusive,
        "precedence_bound_finish": inputs.to_date(bound.finish_index).isoformat(),
        "precedence_bound_path": bound.critical_paths[0] if bound.critical_paths else [],
        "precedence_bound_blocks_target": bound.finish_index > target_finish,
        "note": "Relaxed runs only locate the blocking constraints; mandatory gates and limits are never waived in a proposed plan.",
    }


def lever_analysis(data: ProjectData, req: ScenarioRequest, budget: int, unchanged_finish: int, tl: float) -> list[dict[str, Any]]:
    """Maximum recovery within budget using one lever group at a time (independent solves run in parallel)."""
    groups = lever_ids(data)

    def one(name: str, label: str) -> dict[str, Any] | None:
        others = set().union(*(ids for g, ids in groups.items() if g != name))
        ov = Overrides(req.overrides.delivery_shift_days, frozenset(req.overrides.excluded_options | others))
        try:
            inputs = build_inputs(data, ov)
        except ScheduleError:
            return None
        res = solve(inputs, SolveRequest(Objective.MAX_RECOVERY, budget_fils=budget, time_limit_s=tl, workers=2, finish_bound=unchanged_finish))
        entry: dict[str, Any] = {"lever": name, "label": label, "status": res.status.value, "options_available": len(groups[name] - req.overrides.excluded_options)}
        if res.plan is not None:
            entry.update(
                {"recovery_days": unchanged_finish - res.plan.finish_index, "cost_aed": str(fils_to_aed(res.plan.cost_fils)), "interventions": describe_plan(data, res.plan)}
            )
            if not res.secondary_proven:
                entry["cost_note"] = "lowest cost found within the time limit; not proven minimal"
            if entry["recovery_days"] <= 0:
                entry["why_rejected"] = "no recovery on its own: the affected work is not on the controlling path"
            elif entry["recovery_days"] < req.target_recovery_days:
                entry["why_rejected"] = f"recovers {entry['recovery_days']} of {req.target_recovery_days} days on its own"
        return entry

    with ThreadPoolExecutor(max_workers=len(LEVERS)) as pool:
        results = list(pool.map(lambda kv: one(*kv), LEVERS.items()))
    return [r for r in results if r is not None]


def date_of(data: ProjectData, index: int) -> str:
    return (data.project.baseline_start + timedelta(days=index)).isoformat()

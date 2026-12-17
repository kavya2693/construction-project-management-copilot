"""Typed, project-scoped investigation tools.

Tools only read the bound project revision or run isolated simulations. They
take no project identifier (the context binds it), run no SQL or shell, and
return structured results with evidence references.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pmcopilot.cpm import ScheduleError, run_cpm
from pmcopilot.delay import analyse_delays
from pmcopilot.domain import ProjectData, aed_to_fils, fils_to_aed
from pmcopilot.inputs import NORMAL, Overrides, build_inputs, release_for
from pmcopilot.optimizer import Plan
from pmcopilot.scenarios import ScenarioRequest, analyse, cost_lines, lever_ids
from pmcopilot.validator import validate_plan


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid", str_max_length=64)


class NoArgs(Args):
    pass


class DeliveryShift(Args):
    order_id: str = Field(..., description="Order id as listed by inspect_material_availability")
    days: int = Field(..., ge=-60, le=120, description="Calendar days added to every delivery line of the order")


def shifts(items: list[DeliveryShift]) -> dict[str, int]:
    out: dict[str, int] = {}
    for it in items:
        out[it.order_id] = out.get(it.order_id, 0) + it.days
    return out


class CriticalPathArgs(Args):
    delivery_shifts: list[DeliveryShift] = Field(default_factory=list, max_length=10)
    near_critical_days: int = Field(5, ge=0, le=30)


class DependencyArgs(Args):
    activity_id: str
    depth: int = Field(1, ge=1, le=3)


class MaterialArgs(Args):
    order_id: str | None = Field(None, description="Order id; null lists every order with its item, supplier and ETA change")


class ResourceArgs(Args):
    resource_id: str


class ResequenceArgs(Args):
    option_id: str


class CostArgs(Args):
    intervention_ids: list[str] = Field(..., min_length=1, max_length=30)


class OptimiseArgs(Args):
    target_recovery_days: int = Field(12, ge=1, le=120)
    budget_aed: str | None = Field(None, description="Recovery budget in AED, e.g. '150000'; null for the approved budget")
    delivery_shifts: list[DeliveryShift] = Field(default_factory=list, max_length=10)
    excluded_options: list[str] = Field(default_factory=list, max_length=60)


class ScenarioRefArgs(Args):
    scenario_ref: str = Field(..., description="Reference returned by optimise_recovery_schedule, e.g. OPT-1a2b:1")


class CompareArgs(Args):
    scenario_refs: list[str] = Field(..., min_length=1, max_length=8)


@dataclass
class ToolResult:
    tool: str
    data: dict[str, Any]
    evidence_ids: list[str] = field(default_factory=list)
    affected_activities: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    alternatives: list[str] = field(default_factory=list)
    uncertainties: list[str] = field(default_factory=list)
    validation_status: str = "not_applicable"
    required_decisions: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "data": self.data,
            "evidence_ids": self.evidence_ids,
            "affected_activities": self.affected_activities,
            "assumptions": self.assumptions,
            "alternatives": self.alternatives,
            "uncertainties": self.uncertainties,
            "validation_status": self.validation_status,
            "required_decisions": self.required_decisions,
        }


class ToolError(ValueError):
    """Bad arguments or a reference outside the bound project."""


@dataclass
class ToolContext:
    data: ProjectData
    revision: int
    fingerprint: str
    time_limit_s: float = 15.0
    scenario_cache: dict[str, dict[str, Any]] = field(default_factory=dict)
    on_solver_run: Callable[[dict[str, Any], dict[str, Any]], str] | None = None
    solver_run_ids: dict[str, str] = field(default_factory=dict)

    def evidence_index(self) -> dict[str, str]:
        d = self.data
        idx: dict[str, str] = {}
        for r in d.progress:
            idx[r.evidence_id] = f"progress {r.record_id} for {r.activity_id} dated {r.record_date}"
            idx[r.record_id] = f"progress record {r.record_id}"
        for o in d.orders.values():
            idx[o.evidence_id] = f"order {o.order_id} ETA record (revised {o.revision_date or 'n/a'})"
        for g in d.gates:
            idx[g.evidence_id] = f"gate {g.gate_id} status {g.status}"
        for c in d.changes:
            idx[c.evidence_id] = f"approved change {c.change_id} on {c.approved_on}"
        for sid in self.solver_run_ids.values():
            idx[sid] = "solver run"
        return idx


def _inputs(ctx: ToolContext, shifts: dict[str, int] | None = None, excluded: list[str] | None = None):  # type: ignore[no-untyped-def]
    for oid in shifts or {}:
        if oid not in ctx.data.orders:
            raise ToolError(f"unknown order '{oid}' in this project")
    return build_inputs(ctx.data, Overrides(dict(shifts or {}), frozenset(excluded or [])))


def _act(ctx: ToolContext, aid: str) -> None:
    if aid not in ctx.data.activities:
        raise ToolError(f"unknown activity '{aid}' in this project")


def calculate_critical_path(ctx: ToolContext, a: CriticalPathArgs) -> ToolResult:
    inputs = _inputs(ctx, shifts(a.delivery_shifts))
    cpm = run_cpm(inputs, near_critical_days=a.near_critical_days)
    variance = cpm.finish_index - inputs.contract_index
    paths = cpm.critical_paths
    acts = sorted({x for p in paths for x in p})
    ev = sorted({r.evidence_id for r in ctx.data.progress if r.activity_id in acts})
    return ToolResult(
        "calculate_critical_path",
        {
            "forecast_finish": inputs.to_date(cpm.finish_index).isoformat(),
            "contract_completion": ctx.data.project.contract_completion.isoformat(),
            "variance_calendar_days": variance,
            "critical_paths": paths[:5],
            "critical_path_count": len(paths),
            "paths_truncated": cpm.paths_truncated,
            "near_critical": [{"activity_id": x, "float_wd": cpm.times[x].total_float} for x in cpm.near_critical[:15]],
            "basis": "precedence-only forecast at the status date",
        },
        evidence_ids=ev[:20],
        affected_activities=acts,
        assumptions=["Resource limits not applied in this pass; see optimise_recovery_schedule for the resource-constrained forecast"],
        validation_status="computed",
    )


def identify_delay_causes(ctx: ToolContext, a: NoArgs) -> ToolResult:
    res = analyse_delays(ctx.data)
    drivers = res["drivers"]
    assert isinstance(drivers, list)
    top = drivers[:8]
    ev = sorted({e for d in top for e in d["evidence_ids"]})
    unc = [f"{d['cause_id']}: {d['uncertainty']}" for d in top if d["uncertainty"]]
    return ToolResult(
        "identify_delay_causes",
        {
            "method": res["method"],
            "forecast_variance_days": res["forecast_variance_days"],
            "rebuild_variance_days": res["rebuild_variance_days"],
            "unexplained_days": res["unexplained_days"],
            "drivers": [
                {k: d[k] for k in ("cause_id", "kind", "description", "but_for_days", "isolated_days", "on_forecast_critical_path", "forecast_float_days", "evidence_ids")}
                for d in top
            ],
            "non_driving": [
                {"cause_id": d["cause_id"], "description": d["description"], "forecast_float_days": d["forecast_float_days"]} for d in res["non_driving_deviations"][:6]
            ],
            "supplier_eta_revisions": [
                {k: d[k] for k in ("cause_id", "description", "magnitude_days", "but_for_days", "forecast_float_days", "uncertainty")}
                for d in [*drivers, *res["non_driving_deviations"]]  # type: ignore[misc]
                if d["kind"] == "supplier_eta"
            ],
        },
        evidence_ids=ev,
        affected_activities=sorted({x for d in top for x in d["activity_ids"]}),
        assumptions=["Impacts are individual and overlap; they are not added together"],
        uncertainties=unc,
        validation_status="computed",
    )


def inspect_activity_dependencies(ctx: ToolContext, a: DependencyArgs) -> ToolResult:
    _act(ctx, a.activity_id)
    inputs = _inputs(ctx)
    cpm = run_cpm(inputs)
    t = cpm.times

    def info(x: str) -> dict[str, Any]:
        act = ctx.data.activities[x]
        return {
            "activity_id": x,
            "name": act.name,
            "state": t[x].state,
            "early_start": inputs.to_date(t[x].early_start).isoformat(),
            "early_finish": inputs.to_date(t[x].early_finish).isoformat(),
            "float_wd": t[x].total_float,
            "critical": t[x].critical,
        }

    preds, succs = [], []
    frontier = {a.activity_id}
    for _ in range(a.depth):
        nxt = set()
        for lk in cpm.active_links:
            if lk.successor_id in frontier:
                preds.append({**info(lk.predecessor_id), "lag_days": lk.lag_days, "driving": lk.predecessor_id in t[lk.successor_id].driven_by, "link": lk.dependency_id})
                nxt.add(lk.predecessor_id)
        frontier = nxt
    for lk in cpm.active_links:
        if lk.predecessor_id == a.activity_id:
            succs.append({**info(lk.successor_id), "lag_days": lk.lag_days, "link": lk.dependency_id})
    gate = ctx.data.gate_for_activity(a.activity_id)
    rel = release_for(inputs, a.activity_id)
    ev = [r.evidence_id for r in ctx.data.progress if r.activity_id == a.activity_id] + ([gate.evidence_id] if gate else [])
    return ToolResult(
        "inspect_activity_dependencies",
        {
            "activity": info(a.activity_id),
            "driven_by": t[a.activity_id].driven_by,
            "material_release": inputs.to_date(rel).isoformat() if rel else None,
            "gate": {"gate_id": gate.gate_id, "status": gate.status, "earliest_review_slot": str(gate.earliest_review_slot)} if gate else None,
            "predecessors": preds[:20],
            "successors": succs[:20],
        },
        evidence_ids=ev,
        affected_activities=[a.activity_id],
        validation_status="computed",
    )


def inspect_material_availability(ctx: ToolContext, a: MaterialArgs) -> ToolResult:
    if a.order_id is None:
        register = [
            {
                "order_id": o.order_id,
                "item": o.item,
                "supplier": o.supplier,
                "baseline_eta": o.baseline_eta.isoformat(),
                "revised_eta": o.revised_eta.isoformat(),
                "slip_days": (o.revised_eta - o.baseline_eta).days,
                "eta_confidence": o.eta_confidence,
            }
            for o in sorted(ctx.data.orders.values(), key=lambda o: o.order_id)
        ]
        return ToolResult(
            "inspect_material_availability",
            {"orders": register, "note": "call again with an order_id for float, deliveries and approved delivery options"},
            evidence_ids=[o.evidence_id for o in ctx.data.orders.values()],
            validation_status="computed",
        )
    order = ctx.data.orders.get(a.order_id)
    if order is None:
        raise ToolError(f"unknown order '{a.order_id}' in this project")
    inputs = _inputs(ctx)
    cpm = run_cpm(inputs)
    links = [ml for ml in ctx.data.material_links if ml.order_id == a.order_id]
    linked: list[dict[str, Any]] = []
    for ml in sorted(links, key=lambda m: m.sequence):
        tt = cpm.times[ml.activity_id]
        rel = release_for(inputs, ml.activity_id)
        linked.append(
            {
                "activity_id": ml.activity_id,
                "quantity_required": ml.quantity_required,
                "material_ready": inputs.to_date(rel).isoformat() if rel else None,
                "early_start": inputs.to_date(tt.early_start).isoformat(),
                "float_wd": tt.total_float,
                "critical": tt.critical,
                "delivery_is_driving": "material delivery" in tt.driven_by,
            }
        )
    options: list[dict[str, Any]] = [
        {
            "option_id": o.option_id,
            "name": o.name,
            "charge_aed": str(fils_to_aed(o.charge_fils)),
            "default": o.is_default,
            "approved": o.approved,
            "deliveries": [{"date": d.planned_date.isoformat(), "quantity": d.quantity} for d in ctx.data.deliveries if d.option_id == o.option_id],
        }
        for o in ctx.data.delivery_options
        if o.order_id == a.order_id
    ]
    slack = min((x["float_wd"] for x in linked), default=None)
    unc = [f"ETA is a {order.eta_confidence.replace('_', ' ')}"] if order.eta_confidence != "confirmed" else []
    return ToolResult(
        "inspect_material_availability",
        {
            "order": {
                "order_id": order.order_id,
                "item": order.item,
                "supplier": order.supplier,
                "baseline_eta": order.baseline_eta.isoformat(),
                "revised_eta": order.revised_eta.isoformat(),
                "slip_days": (order.revised_eta - order.baseline_eta).days,
                "quantity": order.quantity,
                "unit": order.unit,
            },
            "linked_activities": linked,
            "minimum_float_wd": slack,
            "delivery_options": options,
            "assessment": "delivery has slack; it is not controlling" if slack is not None and slack > 0 else "delivery is on or beyond the critical path",
        },
        evidence_ids=[order.evidence_id],
        affected_activities=[x["activity_id"] for x in linked],
        alternatives=[o["option_id"] for o in options if not o["default"] and o["approved"]],
        uncertainties=unc,
        validation_status="computed",
    )


def _unchanged_plan(ctx: ToolContext) -> tuple[Any, Plan]:
    res = _scenario(ctx, OptimiseArgs())
    inputs = _inputs(ctx)
    u = res["unchanged"]["plan"]
    plan = Plan(u["starts"], u["finishes"], {a: NORMAL for a in u["starts"]}, [], u["delivery"], [], res["unchanged"]["finish_index"], 0)
    return inputs, plan


def check_resource_capacity(ctx: ToolContext, a: ResourceArgs) -> ToolResult:
    res = ctx.data.resources.get(a.resource_id)
    if res is None:
        raise ToolError(f"unknown resource '{a.resource_id}' in this project")
    inputs, plan = _unchanged_plan(ctx)
    status = inputs.status_index
    usage: dict[int, int] = {}
    users: dict[int, list[str]] = {}
    for al in ctx.data.allocations:
        if al.resource_id != a.resource_id or al.mode_id != NORMAL:
            continue
        s, f = max(plan.starts[al.activity_id], status), plan.finishes[al.activity_id]
        for d in range(s, f):
            usage[d] = usage.get(d, 0) + al.units
            users.setdefault(d, []).append(al.activity_id)
    peak = max(usage.values(), default=0)
    busy = sorted(d for d, u in usage.items() if u >= res.capacity)
    weeks: dict[str, int] = {}
    for d, u in usage.items():
        wk = (inputs.to_date(d) - timedelta(days=inputs.to_date(d).weekday())).isoformat()
        weeks[wk] = max(weeks.get(wk, 0), u)
    options = [o for o in ctx.data.resource_options if o.resource_id == a.resource_id]
    return ToolResult(
        "check_resource_capacity",
        {
            "resource": {"resource_id": res.resource_id, "name": res.name, "kind": res.kind, "capacity": res.capacity},
            "peak_units": peak,
            "days_at_capacity": len(busy),
            "first_full_day": inputs.to_date(busy[0]).isoformat() if busy else None,
            "weekly_peak_units": dict(sorted(weeks.items())[:30]),
            "competing_activities_on_full_days": sorted({x for d in busy[:10] for x in users.get(d, [])})[:15],
            "approved_additions": [
                {
                    "option_id": o.option_id,
                    "extra_units": o.extra_units,
                    "window": [o.window_start.isoformat(), o.window_end.isoformat()],
                    "cost_aed": str(fils_to_aed(o.cost_fils())),
                }
                for o in options
            ],
        },
        evidence_ids=[ctx.solver_run_ids.get("unchanged", "")] if ctx.solver_run_ids.get("unchanged") else [],
        alternatives=[o.option_id for o in options if o.approved],
        assumptions=["Usage counted over calendar days between start and exclusive finish (same convention as the optimiser)"],
        validation_status="computed",
    )


def evaluate_subcontractor_availability(ctx: ToolContext, a: ResourceArgs) -> ToolResult:
    res = ctx.data.resources.get(a.resource_id)
    if res is None:
        raise ToolError(f"unknown resource '{a.resource_id}' in this project")
    inputs, plan = _unchanged_plan(ctx)
    acts = sorted({al.activity_id for al in ctx.data.allocations if al.resource_id == a.resource_id})
    need = [
        {"activity_id": x, "planned_start": inputs.to_date(plan.starts[x]).isoformat(), "planned_finish": inputs.to_date(plan.finishes[x] - 1).isoformat()}
        for x in acts
        if inputs.acts[x].state != "completed"
    ]
    earliest_need = min((plan.starts[x] for x in acts if inputs.acts[x].state == "not_started"), default=None)
    margin = None
    if res.available_from and earliest_need is not None:
        margin = earliest_need - inputs.index(res.available_from)
    return ToolResult(
        "evaluate_subcontractor_availability",
        {
            "resource_id": res.resource_id,
            "subcontractor": res.subcontractor or "in-house",
            "window": [str(res.available_from) if res.available_from else None, str(res.available_to) if res.available_to else None],
            "unchanged_need": need[:20],
            "days_between_window_start_and_first_need": margin,
            "assessment": "window limits how early this work can be pulled forward" if margin is not None and margin < 10 else "window is not tight against current need",
        },
        affected_activities=[x["activity_id"] for x in need],
        uncertainties=["Window dates are the subcontractor's stated availability"] if res.subcontractor else [],
        validation_status="computed",
    )


def simulate_activity_resequencing(ctx: ToolContext, a: ResequenceArgs) -> ToolResult:
    opt = next((o for o in ctx.data.resequence_options if o.option_id == a.option_id), None)
    if opt is None:
        raise ToolError(f"unknown resequencing option '{a.option_id}' in this project")
    if not opt.approved:
        return ToolResult(
            "simulate_activity_resequencing",
            {"option_id": opt.option_id, "approved": False},
            validation_status="rejected",
            required_decisions=[f"{opt.option_id} is not approved for use"],
        )
    inputs = _inputs(ctx)
    base = run_cpm(inputs)
    try:
        alt = run_cpm(inputs, resequence={opt.option_id})
    except ScheduleError as exc:
        return ToolResult("simulate_activity_resequencing", {"option_id": opt.option_id, "error": str(exc)}, validation_status="invalid")
    links = [lk for lk in inputs.alt_links.get(opt.option_id, [])]
    return ToolResult(
        "simulate_activity_resequencing",
        {
            "option_id": opt.option_id,
            "name": opt.name,
            "description": opt.description,
            "fixed_cost_aed": str(fils_to_aed(opt.fixed_fils)),
            "precedence_finish_before": inputs.to_date(base.finish_index).isoformat(),
            "precedence_finish_after": inputs.to_date(alt.finish_index).isoformat(),
            "precedence_gain_days": base.finish_index - alt.finish_index,
            "replaced_links": sorted(inputs.replaced.get(opt.option_id, set())),
            "replacement_links": [{"from": lk.predecessor_id, "to": lk.successor_id, "lag": lk.lag_days} for lk in links],
            "new_critical_path": alt.critical_paths[0] if alt.critical_paths else [],
        },
        affected_activities=sorted({lk.successor_id for lk in links}),
        assumptions=["Precedence-only isolated simulation; resource effects are checked by the optimiser"],
        validation_status="computed",
    )


def calculate_acceleration_cost(ctx: ToolContext, a: CostArgs) -> ToolResult:
    d = ctx.data
    modes = {m.mode_id: m for m in d.modes}
    res_opts = {o.option_id: o for o in d.resource_options}
    del_opts = {o.option_id: o for o in d.delivery_options}
    seq_opts = {o.option_id: o for o in d.resequence_options}
    plan_modes: dict[str, str] = {}
    plan = Plan({}, {}, plan_modes, [], {}, [], 0, 0)
    unknown, unapproved = [], []
    for i in dict.fromkeys(a.intervention_ids):
        if i in modes:
            if modes[i].activity_id in plan_modes:
                unapproved.append(f"{i}: second mode for the same activity")
                continue
            plan_modes[modes[i].activity_id] = i
            if not modes[i].approved:
                unapproved.append(i)
        elif i in res_opts:
            plan.resource_options.append(i)
        elif i in del_opts:
            plan.delivery[del_opts[i].order_id] = i
        elif i in seq_opts:
            plan.resequence.append(i)
        else:
            unknown.append(i)
    if unknown:
        raise ToolError(f"unknown intervention ids in this project: {', '.join(unknown[:5])}")
    lines = cost_lines(d, plan)
    total = sum(x["fils"] for x in lines)
    budget = d.recovery_budget_fils()
    return ToolResult(
        "calculate_acceleration_cost",
        {
            "lines": [{**x, "aed": str(fils_to_aed(x["fils"]))} for x in lines],
            "total_aed": str(fils_to_aed(total)),
            "approved_budget_aed": str(fils_to_aed(budget)),
            "within_budget": total <= budget,
        },
        assumptions=["Incremental to the unchanged forecast; fixed charges counted once", "Time-related site overhead savings are not credited"],
        validation_status="computed" if not unapproved else "contains_unapproved",
        required_decisions=[f"{u} requires approval" for u in unapproved],
    )


def _scenario(ctx: ToolContext, a: OptimiseArgs) -> dict[str, Any]:
    try:
        budget = aed_to_fils(a.budget_aed) if a.budget_aed else None
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    delivery = shifts(a.delivery_shifts)
    for oid in delivery:
        if oid not in ctx.data.orders:
            raise ToolError(f"unknown order '{oid}' in this project")
    for opt in a.excluded_options:
        if not any(opt in ids for ids in lever_ids(ctx.data).values()):
            raise ToolError(f"unknown option '{opt}' in this project")
    req = ScenarioRequest(a.target_recovery_days, budget, Overrides(delivery, frozenset(a.excluded_options)), ctx.time_limit_s, include_levers=False)
    key = hashlib.sha256(json.dumps({"fp": ctx.fingerprint, **req.fingerprint_part()}, sort_keys=True).encode()).hexdigest()[:12]
    if key not in ctx.scenario_cache:
        res = analyse(ctx.data, req)
        res["ref"] = f"OPT-{key}"
        res["request"] = {"target_recovery_days": a.target_recovery_days, "budget_fils": budget, "delivery_shift_days": delivery, "excluded_options": sorted(a.excluded_options)}
        ctx.scenario_cache[key] = res
        if ctx.on_solver_run is not None:
            run_id = ctx.on_solver_run(req.fingerprint_part(), res)
            ctx.solver_run_ids[key] = run_id
            if not delivery and not a.excluded_options and a.target_recovery_days == 12 and budget is None:
                ctx.solver_run_ids["unchanged"] = run_id
    return ctx.scenario_cache[key]


def optimise_recovery_schedule(ctx: ToolContext, a: OptimiseArgs) -> ToolResult:
    res = _scenario(ctx, a)
    if res.get("status") != "ok":
        return ToolResult("optimise_recovery_schedule", {"status": res.get("status"), "error": res.get("error")}, validation_status="invalid")
    ref = res["ref"]
    alts = []
    for i, alt in enumerate(res["alternatives"]):
        alts.append(
            {
                "scenario_ref": f"{ref}:{i}",
                "label": alt["label"],
                "status": alt["status"],
                "feasible": alt.get("feasible"),
                "approved": alt.get("approved"),
                "approval_label": alt.get("approval_label"),
                "recovery_days": alt.get("recovery_days"),
                "residual_delay_days": alt.get("residual_delay_days"),
                "cost_aed": alt.get("cost_aed"),
                "validated": alt.get("validated"),
                "controlling": (alt.get("controlling") or {}).get("summary"),
                "interventions": [x["id"] for x in alt.get("interventions", [])],
            }
        )
    first = res["alternatives"][0]
    decisions = []
    if first.get("approved"):
        decisions.append(f"Director decision: submit {ref}:0 for review (planning decision only)")
    pending = sorted({g for alt in res["alternatives"] for g in (alt.get("validation") or {}).get("conditional_gates", [])})
    if pending:
        decisions.append("Qualified sign-off still required for pending gates: " + ", ".join(pending[:6]))
    sid = ctx.solver_run_ids.get(ref.split("-", 1)[1])
    return ToolResult(
        "optimise_recovery_schedule",
        {
            "scenario_ref": ref,
            "resource_forecast_finish": res["resource_forecast_finish"],
            "precedence_forecast_finish": res["precedence_forecast_finish"],
            "forecast_variance_days": res["forecast_variance_days"],
            "target_finish": res["target_finish"],
            "budget_aed": res["budget_aed"],
            "target_outcome": res["target_outcome"],
            "alternatives": alts,
            "infeasibility": res.get("infeasibility"),
        },
        evidence_ids=[sid] if sid else [],
        affected_activities=sorted({x.get("activity_id", "") for alt in res["alternatives"] for x in alt.get("interventions", []) if x.get("activity_id")}),
        alternatives=[x["scenario_ref"] for x in alts if x["feasible"]],
        assumptions=["Only approved modes, resource additions, delivery options and resequencing are considered", "Recovery = unchanged forecast finish minus scenario finish"],
        uncertainties=["Pending inspections are shown at their earliest slot; approval is not assumed"] if pending else [],
        validation_status="validated" if all(alt.get("validated", True) for alt in res["alternatives"] if alt.get("feasible")) else "validator_rejected_some",
        required_decisions=decisions,
    )


def _resolve(ctx: ToolContext, ref: str) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        head, idx = ref.rsplit(":", 1)
        key = head.split("-", 1)[1]
        res = ctx.scenario_cache[key]
        return res, res["alternatives"][int(idx)]
    except (ValueError, KeyError, IndexError) as exc:
        raise ToolError(f"unknown scenario reference '{ref}'; run optimise_recovery_schedule first") from exc


def validate_mandatory_constraints(ctx: ToolContext, a: ScenarioRefArgs) -> ToolResult:
    res, alt = _resolve(ctx, a.scenario_ref)
    if not alt.get("feasible"):
        return ToolResult("validate_mandatory_constraints", {"scenario_ref": a.scenario_ref, "status": alt["status"], "note": "no plan to validate"}, validation_status="no_plan")
    p = alt["plan"]
    starts = {k: int(v) for k, v in p["starts"].items()}
    modes = {aid: p["modes"].get(aid, NORMAL) for aid in starts}
    plan = Plan(
        starts, {k: int(v) for k, v in p["finishes"].items()}, modes, list(p["resource_options"]), dict(p["delivery"]), list(p["resequence"]), alt["finish_index"], alt["cost_fils"]
    )
    ov = Overrides({k: int(v) for k, v in res["overrides"]["delivery_shift_days"].items()}, frozenset(res["overrides"]["excluded_options"]))
    unchanged = date.fromisoformat(res["resource_forecast_finish"])
    budget = res["budget_fils"] if alt.get("approval_label") != "over budget: unapproved" else None
    report = validate_plan(ctx.data, plan, ov, unchanged, budget, alt["recovery_days"])
    gates = {g.gate_id: g for g in ctx.data.gates}
    return ToolResult(
        "validate_mandatory_constraints",
        {
            "scenario_ref": a.scenario_ref,
            **report.as_dict(),
            "gate_conditions": [
                {
                    "gate_id": g,
                    "status": gates[g].status,
                    "earliest_review_slot": str(gates[g].earliest_review_slot),
                    "blocked_until_verified": report.blocked_activities.get(g, []),
                }
                for g in report.conditional_gates[:12]
            ],
        },
        evidence_ids=[gates[g].evidence_id for g in report.conditional_gates[:12]],
        validation_status="valid" if report.valid else "invalid",
        required_decisions=["Work downstream of pending gates stays blocked until a qualified reviewer records approval"] if report.conditional_gates else [],
    )


def compare_recovery_scenarios(ctx: ToolContext, a: CompareArgs) -> ToolResult:
    rows = []
    for ref in a.scenario_refs:
        res, alt = _resolve(ctx, ref)
        rows.append(
            {
                "scenario_ref": ref,
                "label": alt["label"],
                "status": alt["status"],
                "approved": alt.get("approved"),
                "recovery_days": alt.get("recovery_days"),
                "residual_delay_days": alt.get("residual_delay_days"),
                "cost_aed": alt.get("cost_aed"),
                "controlling": (alt.get("controlling") or {}).get("kind"),
                "delivery_shift_days": res["overrides"]["delivery_shift_days"],
                "budget_aed": res["budget_aed"],
            }
        )
    return ToolResult("compare_recovery_scenarios", {"rows": rows}, alternatives=[r["scenario_ref"] for r in rows if r["approved"]], validation_status="computed")


TOOLS: dict[str, tuple[type[Args], Callable[[ToolContext, Any], ToolResult], str]] = {
    "calculate_critical_path": (
        CriticalPathArgs,
        calculate_critical_path,
        "Precedence-only forecast, all tied critical paths and near-critical work. Optional delivery date shifts.",
    ),
    "identify_delay_causes": (NoArgs, identify_delay_causes, "Recorded deviations ranked by but-for impact on the finish, with evidence and uncertainty."),
    "inspect_activity_dependencies": (DependencyArgs, inspect_activity_dependencies, "Predecessors, successors, float, driving links, gate and material release of one activity."),
    "inspect_material_availability": (
        MaterialArgs,
        inspect_material_availability,
        "Order register (no order_id) or one order's ETA history, deliveries, linked installation float and approved delivery options.",
    ),
    "check_resource_capacity": (ResourceArgs, check_resource_capacity, "Crew or equipment usage against capacity in the unchanged forecast and approved additions."),
    "evaluate_subcontractor_availability": (ResourceArgs, evaluate_subcontractor_availability, "Subcontractor availability window against need dates."),
    "simulate_activity_resequencing": (ResequenceArgs, simulate_activity_resequencing, "Isolated precedence simulation of one approved resequencing option."),
    "calculate_acceleration_cost": (CostArgs, calculate_acceleration_cost, "Incremental AED cost of a set of intervention ids, fixed charges once."),
    "optimise_recovery_schedule": (
        OptimiseArgs,
        optimise_recovery_schedule,
        "CP-SAT recovery alternatives: least cost for target within budget, maximum within budget, uncapped references.",
    ),
    "validate_mandatory_constraints": (
        ScenarioRefArgs,
        validate_mandatory_constraints,
        "Independent replay of a proposed plan: dates, lags, actuals, resources, gates, cost and recovery.",
    ),
    "compare_recovery_scenarios": (CompareArgs, compare_recovery_scenarios, "Side-by-side comparison of scenario references."),
}


def run_tool(ctx: ToolContext, name: str, raw_args: dict[str, Any] | str) -> ToolResult:
    if name not in TOOLS:
        raise ToolError(f"unknown tool '{name}'")
    model, fn, _ = TOOLS[name]
    try:
        parsed = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args or {})
        if not isinstance(parsed, dict):
            raise ToolError(f"arguments for {name} must be an object")
        # strict schemas send null for omitted optional fields; let defaults apply
        args = model.model_validate({k: v for k, v in parsed.items() if v is not None})
    except json.JSONDecodeError as exc:
        raise ToolError(f"arguments for {name} are not valid JSON") from exc
    except ValidationError as exc:
        raise ToolError(f"invalid arguments for {name}: {exc.errors(include_url=False)[:3]}") from exc
    return fn(ctx, args)


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Strict function-tool schema: every property required, optional ones nullable, no extra keys."""
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(defs[node["$ref"].split("/")[-1]])
            # keywords strict mode may refuse are dropped here; pydantic still enforces them when the tool runs
            out = {k: resolve(v) for k, v in node.items() if k not in ("title", "default", "minLength", "maxLength")}
            if out.get("type") == "object" or "properties" in out:
                props = out.get("properties", {})
                required = set(node.get("required", []))
                for k, v in props.items():
                    if k not in required:
                        props[k] = _nullable(v)
                out["required"] = list(props)
                out["additionalProperties"] = False
                out["type"] = "object"
            return out
        if isinstance(node, list):
            return [resolve(x) for x in node]
        return node

    return resolve(schema)


def _nullable(v: dict[str, Any]) -> dict[str, Any]:
    if "anyOf" in v:
        if not any(x.get("type") == "null" for x in v["anyOf"]):
            v["anyOf"].append({"type": "null"})
        return v
    t = v.get("type")
    if isinstance(t, str) and t != "null":
        v["type"] = [t, "null"]
    return v

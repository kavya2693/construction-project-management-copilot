"""Independent replay of a proposed plan against the source records.

Deliberately shares no code with the solver model or schedule inputs: it walks
calendars day by day from the raw dataset and recomputes durations, material
releases, resource usage and costs on its own.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from pmcopilot.calendar import CalendarSpec
from pmcopilot.domain import ProjectData
from pmcopilot.inputs import NORMAL, Overrides
from pmcopilot.optimizer import Plan


@dataclass
class Violation:
    check: str
    subject: str
    detail: str


@dataclass
class ValidationReport:
    valid: bool
    violations: list[Violation]
    checks_run: list[str]
    recomputed_cost_fils: int
    recomputed_finish: date
    recomputed_recovery_days: int | None
    residual_delay_days: int
    conditional_gates: list[str] = field(default_factory=list)
    blocked_activities: dict[str, list[str]] = field(default_factory=dict)  # gate -> downstream activities

    def as_dict(self) -> dict[str, object]:
        return {
            "valid": self.valid,
            "violations": [v.__dict__ for v in self.violations],
            "checks_run": self.checks_run,
            "recomputed_cost_fils": self.recomputed_cost_fils,
            "recomputed_finish": self.recomputed_finish.isoformat(),
            "recomputed_recovery_days": self.recomputed_recovery_days,
            "residual_delay_days": self.residual_delay_days,
            "conditional_gates": self.conditional_gates,
            "blocked_activities": self.blocked_activities,
        }


def _working(spec: CalendarSpec, d: date) -> bool:
    return spec.is_working_date(d)


def _finish_after(spec: CalendarSpec, start: date, duration: int) -> date:
    """Exclusive finish date counting working days one at a time."""
    if duration == 0:
        return start
    d, counted = start, 0
    while True:
        if _working(spec, d):
            counted += 1
            if counted == duration:
                return d + timedelta(days=1)
        d += timedelta(days=1)


def validate_plan(
    data: ProjectData,
    plan: Plan,
    overrides: Overrides | None = None,
    unchanged_finish: date | None = None,
    budget_fils: int | None = None,
    claimed_recovery_days: int | None = None,
) -> ValidationReport:
    overrides = overrides or Overrides()
    proj = data.project
    origin = proj.baseline_start
    v: list[Violation] = []
    checks: list[str] = []

    def day(i: int) -> date:
        return origin + timedelta(days=i)

    start = {a: day(i) for a, i in plan.starts.items()}
    finish = {a: day(i) for a, i in plan.finishes.items()}
    missing = set(data.activities) - set(start)
    if missing:
        v.append(Violation("coverage", ",".join(sorted(missing)[:5]), "activities missing from plan"))
        return ValidationReport(False, v, ["coverage"], 0, day(plan.finish_index), None, 0)

    # latest progress per activity at status date
    latest: dict[str, Any] = {}
    for pr in sorted(data.progress, key=lambda r: (r.record_date, r.record_id)):
        if pr.record_date <= proj.status_date:
            latest[pr.activity_id] = pr
    delta: dict[str, int] = {}
    for ch in data.changes:
        if ch.approved_on <= proj.status_date:
            delta[ch.activity_id] = delta.get(ch.activity_id, 0) + ch.duration_delta

    # 1. actuals frozen and durations honoured
    checks.append("actuals_and_durations")
    for aid, act in data.activities.items():
        spec = data.calendars[act.calendar_id]
        assert isinstance(spec, CalendarSpec)
        rec = latest.get(aid)
        mode = plan.modes.get(aid, NORMAL)
        if rec is not None and getattr(rec, "actual_start", None) is not None:
            if start[aid] != rec.actual_start:  # type: ignore[attr-defined]
                v.append(Violation("actuals", aid, f"start {start[aid]} differs from actual {rec.actual_start}"))  # type: ignore[attr-defined]
            if rec.actual_finish is not None:  # type: ignore[attr-defined]
                expected = rec.actual_finish if act.duration == 0 else rec.actual_finish + timedelta(days=1)  # type: ignore[attr-defined]
                if finish[aid] != expected:
                    v.append(Violation("actuals", aid, f"finish {finish[aid]} differs from actual"))
            else:
                rem = (rec.remaining_duration or 0) + delta.get(aid, 0)  # type: ignore[attr-defined]
                s = proj.status_date
                while rem > 0 and not _working(spec, s):
                    s += timedelta(days=1)
                expected = _finish_after(spec, s, rem) if rem > 0 else proj.status_date
                if finish[aid] != expected:
                    v.append(Violation("remaining_work", aid, f"finish {finish[aid]} expected {expected}"))
                if mode != NORMAL:
                    v.append(Violation("modes", aid, "in-progress activity cannot change mode"))
            continue
        if start[aid] < proj.status_date:
            v.append(Violation("status_date", aid, "unstarted work scheduled before the status date"))
        if mode == NORMAL:
            dur = act.duration
        else:
            mrec = next((m for m in data.modes if m.mode_id == mode and m.activity_id == aid), None)
            if mrec is None or not mrec.approved or mode in overrides.excluded_options:
                v.append(Violation("modes", aid, f"mode {mode} is not an approved alternative"))
                continue
            dur = mrec.duration
        dur = max(0, dur + delta.get(aid, 0))
        if not _working(spec, start[aid]):
            v.append(Violation("calendar", aid, f"starts on non-working day {start[aid]}"))
        if finish[aid] != _finish_after(spec, start[aid], dur):
            v.append(Violation("duration", aid, f"finish {finish[aid]} inconsistent with {dur} working days"))

    # 2. precedence with lags; replaced links need an approved, selected alternative
    checks.append("precedence")
    approved_seq = {o.option_id for o in data.resequence_options if o.approved} - overrides.excluded_options
    for opt in plan.resequence:
        if opt not in approved_seq:
            v.append(Violation("resequencing", opt, "option not approved"))
    replaced = {rl.replaces_dependency_id for rl in data.resequence_links if rl.option_id in plan.resequence}
    links = [(d.dependency_id, d.predecessor_id, d.successor_id, d.lag_days) for d in data.dependencies if d.dependency_id not in replaced]
    links += [(f"{rl.option_id}:{rl.replaces_dependency_id}", rl.predecessor_id, rl.successor_id, rl.lag_days) for rl in data.resequence_links if rl.option_id in plan.resequence]
    for dep_id, pred, succ, lag in links:
        if start[succ] < finish[pred] + timedelta(days=lag):
            pred_done = latest.get(succ) is not None and getattr(latest.get(succ), "actual_start", None) is not None
            if not pred_done:
                v.append(Violation("precedence", dep_id, f"{succ} starts {start[succ]} before {pred} finish+lag"))

    # 3. inspection and safety gates
    checks.append("gates")
    conditional: list[str] = []
    blocked: dict[str, list[str]] = {}
    for g in data.gates:
        rec = latest.get(g.activity_id)
        done = rec is not None and getattr(rec, "actual_finish", None) is not None
        if g.status == "passed" and not done:
            v.append(Violation("gates", g.gate_id, "gate marked passed without an actual finish record"))
        if g.status != "passed":
            conditional.append(g.gate_id)
            if g.earliest_review_slot and start[g.activity_id] < g.earliest_review_slot:
                v.append(Violation("gates", g.gate_id, "review scheduled before earliest slot"))
            downstream = sorted(succ for _, p, succ, _ in links if p == g.activity_id)
            blocked[g.gate_id] = downstream
            for succ in downstream:
                if start[succ] < finish[g.activity_id]:
                    v.append(Violation("gates", g.gate_id, f"{succ} released before gate"))
        if g.activity_id in plan.modes and plan.modes[g.activity_id] != NORMAL:
            v.append(Violation("gates", g.gate_id, "gate duration altered"))

    # 4. material availability under the chosen delivery options
    checks.append("materials")
    for order_id, order in data.orders.items():
        default = next((o.option_id for o in data.delivery_options if o.order_id == order_id and o.is_default), None)
        chosen = plan.delivery.get(order_id, default)
        dopt = next((o for o in data.delivery_options if o.option_id == chosen), None)
        if dopt is None or (not dopt.is_default and (not dopt.approved or chosen in overrides.excluded_options)):
            v.append(Violation("materials", order_id, f"delivery option {chosen} not permitted"))
            continue
        shift = timedelta(days=overrides.delivery_shift_days.get(order_id, 0))
        rows = sorted((d for d in data.deliveries if d.option_id == chosen), key=lambda d: (d.planned_date, d.delivery_id))
        needs = sorted((ml.sequence, ml.activity_id, ml.quantity_required) for ml in data.material_links if ml.order_id == order_id)
        cumulative = 0
        for _, aid, qty in needs:
            cumulative += qty
            got, ready = 0, None
            for d in rows:
                got += d.quantity
                if got >= cumulative:
                    ready = d.planned_date + shift + timedelta(days=1)
                    break
            started = latest.get(aid) is not None and getattr(latest.get(aid), "actual_start", None) is not None
            if started:
                continue
            if ready is None:
                v.append(Violation("materials", aid, f"order {order.order_id} never covers required quantity"))
            elif start[aid] < ready:
                v.append(Violation("materials", aid, f"starts {start[aid]} before material ready {ready}"))

    # 5. resources: calendar-day occupancy over [start, finish), capacity incl. selected additions
    checks.append("resources")
    allowed_res_opts = {o.option_id: o for o in data.resource_options if o.approved and o.option_id not in overrides.excluded_options}
    for opt in plan.resource_options:
        if opt not in allowed_res_opts:
            v.append(Violation("resources", opt, "resource option not approved"))
    for rid, res in data.resources.items():
        usage: dict[date, int] = {}
        users: dict[date, list[str]] = {}
        for al in data.allocations:
            if al.resource_id != rid:
                continue
            aid = al.activity_id
            mode = plan.modes.get(aid, NORMAL)
            if al.mode_id != mode:
                has_specific = any(x.activity_id == aid and x.resource_id == rid and x.mode_id == mode for x in data.allocations)
                if has_specific or al.mode_id != NORMAL:
                    continue
            rec = latest.get(aid)
            if rec is not None and getattr(rec, "actual_finish", None) is not None:
                continue
            s = max(start[aid], proj.status_date)
            cday = s
            while cday < finish[aid]:
                usage[cday] = usage.get(cday, 0) + al.units
                users.setdefault(cday, []).append(aid)
                cday += timedelta(days=1)
            started = rec is not None and getattr(rec, "actual_start", None) is not None
            if not started:
                if res.available_from and start[aid] < res.available_from:
                    v.append(Violation("windows", aid, f"{rid} not available before {res.available_from}"))
                if res.available_to and finish[aid] > res.available_to + timedelta(days=1):
                    v.append(Violation("windows", aid, f"{rid} not available after {res.available_to}"))
        reported = False
        for cday, used in sorted(usage.items()):
            cap = res.capacity + sum(
                o.extra_units for oid, o in allowed_res_opts.items() if oid in plan.resource_options and o.resource_id == rid and o.window_start <= cday <= o.window_end
            )
            if used > cap and not reported:
                v.append(Violation("resources", rid, f"{used} units used on {cday} exceeds {cap} ({', '.join(users[cday])})"))
                reported = True

    # 6. cost recomputed from the raw records; each fixed charge counted once
    checks.append("cost")
    cost = 0
    for aid, mode in plan.modes.items():
        if mode == NORMAL:
            continue
        m = next((x for x in data.modes if x.mode_id == mode and x.activity_id == aid), None)
        if m is not None:
            cost += m.premium_per_day_fils * max(0, m.duration + delta.get(aid, 0)) + m.fixed_fils
    for oid in set(plan.resource_options):
        o = allowed_res_opts.get(oid)
        if o is not None:
            cost += o.mobilisation_fils + o.daily_rate_fils * ((o.window_end - o.window_start).days + 1)
    for chosen in set(plan.delivery.values()):
        dopt = next((o for o in data.delivery_options if o.option_id == chosen), None)
        if dopt is not None:
            cost += dopt.charge_fils
    for oid in set(plan.resequence):
        ro = next((o for o in data.resequence_options if o.option_id == oid), None)
        if ro is not None:
            cost += ro.fixed_fils
    if cost != plan.cost_fils:
        v.append(Violation("cost", "plan", f"claimed {plan.cost_fils} fils, recomputed {cost} fils"))
    if budget_fils is not None and cost > budget_fils:
        v.append(Violation("budget", "plan", f"cost {cost} fils exceeds cap {budget_fils} fils"))

    # 7. finish, recovery and residual contractual delay
    checks.append("recovery")
    end = finish[proj.finish_activity_id]
    if plan.finish_index != (end - origin).days:
        v.append(Violation("finish", proj.finish_activity_id, "claimed finish differs from milestone date"))
    recovery = (unchanged_finish - end).days if unchanged_finish else None
    if claimed_recovery_days is not None and recovery != claimed_recovery_days:
        v.append(Violation("recovery", "plan", f"claimed {claimed_recovery_days} days, recomputed {recovery}"))
    residual = (end - proj.contract_completion).days

    return ValidationReport(not v, v, checks, cost, end, recovery, residual, conditional, blocked)

"""Turns a dataset plus scenario overrides into schedule-ready inputs at the status date."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from pmcopilot.calendar import CalendarSpec, WorkCalendar
from pmcopilot.domain import Activity, Delivery, ProjectData

NORMAL = "NORMAL"
COMPLETED = "completed"
IN_PROGRESS = "in_progress"
NOT_STARTED = "not_started"


@dataclass(frozen=True)
class Overrides:
    """Scenario edits a planner may make without changing source records."""

    delivery_shift_days: dict[str, int] = field(default_factory=dict)  # order_id -> days
    excluded_options: frozenset[str] = frozenset()  # mode/resource/delivery/resequence ids

    def key(self) -> str:
        shifts = ",".join(f"{k}:{v}" for k, v in sorted(self.delivery_shift_days.items()))
        return f"shift[{shifts}]excl[{','.join(sorted(self.excluded_options))}]"


@dataclass
class ActInput:
    activity: Activity
    calendar: WorkCalendar
    state: str
    fixed_start: int | None
    fixed_finish: int | None
    min_start: int  # status date, gate slot; delivery releases are separate
    durations: dict[str, int]  # mode_id -> working days (NORMAL always present)
    gate_status: str | None = None
    gate_id: str | None = None

    @property
    def activity_id(self) -> str:
        return self.activity.activity_id


@dataclass(frozen=True)
class Link:
    dependency_id: str
    predecessor_id: str
    successor_id: str
    lag_days: int
    option_id: str | None = None  # set for approved resequencing alternatives


@dataclass
class ScheduleInputs:
    data: ProjectData
    overrides: Overrides
    calendars: dict[str, WorkCalendar]
    status_index: int
    acts: dict[str, ActInput]
    links: list[Link]  # default logic
    alt_links: dict[str, list[Link]]  # resequence option -> replacement links
    replaced: dict[str, set[str]]  # resequence option -> replaced dependency ids
    # order_id -> option_id -> activity_id -> earliest start index (None = never available)
    releases: dict[str, dict[str, dict[str, int | None]]]
    default_delivery: dict[str, str]  # order_id -> default option id
    finish_id: str
    contract_index: int

    def index(self, d: object) -> int:
        return (d - self.data.project.baseline_start).days  # type: ignore[operator]

    def to_date(self, index: int):  # type: ignore[no-untyped-def]
        return self.data.project.baseline_start + timedelta(days=index)


def build_calendars(data: ProjectData, horizon: int = 1500) -> dict[str, WorkCalendar]:
    origin = data.project.baseline_start
    out: dict[str, WorkCalendar] = {}
    for cid, spec in data.calendars.items():
        assert isinstance(spec, CalendarSpec)
        out[cid] = WorkCalendar(spec, origin, horizon)
    return out


def _allocate_releases(deliveries: list[Delivery], needs: list[tuple[int, str, int]], shift: int, origin_index) -> dict[str, int | None]:
    """Cumulative allocation: activities in sequence order draw from deliveries in date order.

    Material is usable from the calendar day after its delivery date.
    """
    ordered = sorted(deliveries, key=lambda d: (d.planned_date, d.delivery_id))
    out: dict[str, int | None] = {}
    cumulative_need = 0
    for _, activity_id, qty in sorted(needs):
        cumulative_need += qty
        delivered = 0
        release: int | None = None
        for d in ordered:
            delivered += d.quantity
            if delivered >= cumulative_need:
                release = origin_index(d.planned_date) + shift + 1
                break
        out[activity_id] = release
    return out


def build_inputs(data: ProjectData, overrides: Overrides | None = None) -> ScheduleInputs:
    overrides = overrides or Overrides()
    calendars = build_calendars(data)
    proj = data.project
    origin = proj.baseline_start

    def idx(d) -> int:  # type: ignore[no-untyped-def]
        return (d - origin).days

    status_index = idx(proj.status_date)
    progress = data.latest_progress()
    deltas: dict[str, int] = {}
    for ch in data.changes:
        if ch.approved_on <= proj.status_date:
            deltas[ch.activity_id] = deltas.get(ch.activity_id, 0) + ch.duration_delta

    gates = {g.activity_id: g for g in data.gates}
    acts: dict[str, ActInput] = {}
    for aid, act in data.activities.items():
        cal = calendars[act.calendar_id]
        delta = deltas.get(aid, 0)
        durations = {NORMAL: max(0, act.duration + delta)}
        for m in data.modes_for(aid):
            if m.approved and m.mode_id not in overrides.excluded_options:
                durations[m.mode_id] = max(0, m.duration + delta)
        rec = progress.get(aid)
        gate = gates.get(aid)
        min_start = cal.roll_forward(status_index)
        if gate is not None and gate.status != "passed" and gate.earliest_review_slot is not None:
            min_start = max(min_start, cal.roll_forward(idx(gate.earliest_review_slot)))
        state, fs, ff = NOT_STARTED, None, None
        if rec is not None and rec.actual_finish is not None and rec.actual_start is not None:
            state, fs, ff = COMPLETED, idx(rec.actual_start), idx(rec.actual_finish) + 1
            if act.kind in ("milestone",) or act.duration == 0:
                ff = idx(rec.actual_finish)
        elif rec is not None and rec.actual_start is not None:
            remaining = rec.remaining_duration if rec.remaining_duration is not None else 0
            state, fs = IN_PROGRESS, idx(rec.actual_start)
            ff = cal.finish_for(status_index, remaining + delta) if remaining + delta > 0 else status_index
            durations = {NORMAL: remaining + delta}
        acts[aid] = ActInput(
            activity=act,
            calendar=cal,
            state=state,
            fixed_start=fs,
            fixed_finish=ff,
            min_start=min_start,
            durations=durations,
            gate_status=gate.status if gate else None,
            gate_id=gate.gate_id if gate else None,
        )

    links = [Link(d.dependency_id, d.predecessor_id, d.successor_id, d.lag_days) for d in data.dependencies]
    alt_links: dict[str, list[Link]] = {}
    replaced: dict[str, set[str]] = {}
    approved_reseq = {o.option_id for o in data.resequence_options if o.approved and o.option_id not in overrides.excluded_options}
    for rl in data.resequence_links:
        if rl.option_id not in approved_reseq:
            continue
        alt_links.setdefault(rl.option_id, []).append(
            Link(
                f"{rl.option_id}:{rl.replaces_dependency_id}",
                rl.predecessor_id,
                rl.successor_id,
                rl.lag_days,
                rl.option_id,
            )
        )
        replaced.setdefault(rl.option_id, set()).add(rl.replaces_dependency_id)

    releases: dict[str, dict[str, dict[str, int | None]]] = {}
    default_delivery: dict[str, str] = {}
    for order_id in data.orders:
        needs = [(ml.sequence, ml.activity_id, ml.quantity_required) for ml in data.material_links if ml.order_id == order_id]
        shift = overrides.delivery_shift_days.get(order_id, 0)
        releases[order_id] = {}
        for opt in data.delivery_options:
            if opt.order_id != order_id:
                continue
            if opt.is_default:
                default_delivery[order_id] = opt.option_id
            elif not opt.approved or opt.option_id in overrides.excluded_options:
                continue
            rows = [d for d in data.deliveries if d.option_id == opt.option_id]
            releases[order_id][opt.option_id] = _allocate_releases(rows, needs, shift, idx)

    finish_id = proj.finish_activity_id
    return ScheduleInputs(
        data=data,
        overrides=overrides,
        calendars=calendars,
        status_index=status_index,
        acts=acts,
        links=links,
        alt_links=alt_links,
        replaced=replaced,
        releases=releases,
        default_delivery=default_delivery,
        finish_id=finish_id,
        contract_index=idx(proj.contract_completion),
    )


def release_for(inputs: ScheduleInputs, activity_id: str, delivery_choice: dict[str, str] | None = None) -> int | None:
    """Earliest start allowed by material availability under a delivery choice; None = never."""
    best = 0
    for order_id, by_opt in inputs.releases.items():
        choice = (delivery_choice or {}).get(order_id, inputs.default_delivery.get(order_id, ""))
        table = by_opt.get(choice)
        if table is None or activity_id not in table:
            continue
        rel = table[activity_id]
        if rel is None:
            return None
        best = max(best, rel)
    return best

"""Delay drivers by but-for analysis on a reconstructed as-progressed schedule.

Actual dates freeze history, so reverting one past overrun in the status-date
forecast changes nothing. Instead the schedule is rebuilt from the baseline
start with each recorded deviation applied as a duration or date input. For
each deviation the finish is recomputed with only that deviation removed
(but-for impact) and with only that deviation applied (isolated impact).
Impacts overlap on parallel paths, so they are reported individually and never
summed into the project delay.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

import networkx as nx

from pmcopilot.calendar import WorkCalendar
from pmcopilot.cpm import run_cpm
from pmcopilot.domain import ProjectData
from pmcopilot.inputs import ScheduleInputs, build_calendars, build_inputs


@dataclass
class Deviation:
    cause_id: str
    kind: str  # duration_overrun | late_start | supplier_eta | approved_change | gate_slot
    activity_ids: list[str]
    description: str
    evidence_ids: list[str]
    magnitude_days: int
    baseline_value: str
    current_value: str
    uncertainty: str = ""


@dataclass
class Driver:
    deviation: Deviation
    but_for_days: int
    isolated_days: int
    on_forecast_critical_path: bool
    forecast_float_days: int | None
    upstream_chain: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        d = self.deviation
        return {
            "cause_id": d.cause_id,
            "kind": d.kind,
            "activity_ids": d.activity_ids,
            "description": d.description,
            "evidence_ids": d.evidence_ids,
            "magnitude_days": d.magnitude_days,
            "baseline_value": d.baseline_value,
            "current_value": d.current_value,
            "uncertainty": d.uncertainty,
            "but_for_days": self.but_for_days,
            "isolated_days": self.isolated_days,
            "on_forecast_critical_path": self.on_forecast_critical_path,
            "forecast_float_days": self.forecast_float_days,
            "upstream_chain": self.upstream_chain,
        }


@dataclass
class Reconstruction:
    durations: dict[str, int]
    start_delays: dict[str, int]  # activity -> working days of unexplained late start
    release: dict[str, date]


class _Rebuild:
    """Day-index forward pass from the baseline start with adjustable inputs."""

    def __init__(self, data: ProjectData) -> None:
        self.data = data
        self.cals: dict[str, WorkCalendar] = build_calendars(data)
        self.origin = data.project.baseline_start
        g: nx.DiGraph = nx.DiGraph()
        g.add_nodes_from(data.activities)
        for d in data.dependencies:
            g.add_edge(d.predecessor_id, d.successor_id, lag=d.lag_days)
        self.g = g
        self.order = list(nx.topological_sort(g))

    def finish(self, durations: dict[str, int], start_delays: dict[str, int], release: dict[str, date]) -> int:
        ef: dict[str, int] = {}
        for aid in self.order:
            a = self.data.activities[aid]
            cal = self.cals[a.calendar_id]
            t = 0
            for p in self.g.predecessors(aid):
                t = max(t, ef[p] + self.g.edges[p, aid]["lag"])
            if aid in release:
                t = max(t, (release[aid] - self.origin).days)
            s = cal.roll_forward(t)
            if start_delays.get(aid):
                s = cal.finish_for(s, start_delays[aid])
                s = cal.roll_forward(s)
            ef[aid] = cal.finish_for(s, durations[aid])
        return ef[self.data.project.finish_activity_id]


def _deviations(data: ProjectData, inputs: ScheduleInputs) -> tuple[list[Deviation], Reconstruction, Reconstruction]:
    proj = data.project
    latest = data.latest_progress()
    cals = inputs.calendars
    origin = proj.baseline_start
    devs: list[Deviation] = []
    current = Reconstruction({a: x.baseline_duration for a, x in data.activities.items()}, {}, {})
    base = Reconstruction(dict(current.durations), {}, {})

    # baseline material release dates and gate slots
    for g in data.gates:
        if g.baseline_slot:
            base.release[g.activity_id] = g.baseline_slot
            current.release[g.activity_id] = g.baseline_slot

    for aid, rec in latest.items():
        act = data.activities[aid]
        cal = cals[act.calendar_id]
        if rec.actual_start is None:
            continue
        s = (rec.actual_start - origin).days
        if rec.actual_finish is not None:
            f = (rec.actual_finish - origin).days + (0 if act.duration == 0 else 1)
            actual_dur = cal.working_days_between(s, f)
            label = "actual"
        else:
            rem = rec.remaining_duration or 0
            actual_dur = cal.working_days_between(s, inputs.status_index) + rem
            label = "actual to date plus remaining"
        over = actual_dur - act.baseline_duration
        if over != 0:
            current.durations[aid] = actual_dur
            unc = ""
            if rec.actual_finish is None and rec.quantity_total and rec.quantity_done is not None and actual_dur > 0:
                qty_pct = 100.0 * rec.quantity_done / rec.quantity_total
                if abs(qty_pct - rec.percent_complete) > 10:
                    unc = f"quantity progress {qty_pct:.0f}% differs from reported {rec.percent_complete:.0f}%"
                elif rem := (rec.remaining_duration or 0):
                    unc = f"remaining {rem} working days is an estimate at the status date"
            devs.append(
                Deviation(
                    f"DUR-{aid}",
                    "duration_overrun",
                    [aid],
                    f"{act.name}: {actual_dur} working days ({label}) against {act.baseline_duration} in baseline",
                    [rec.evidence_id, rec.record_id],
                    over,
                    f"{act.baseline_duration} wd",
                    f"{actual_dur} wd",
                    unc,
                )
            )
    for ch in data.changes:
        if ch.approved_on <= proj.status_date:
            current.durations[ch.activity_id] = current.durations[ch.activity_id] + ch.duration_delta
            devs.append(
                Deviation(
                    f"CHG-{ch.change_id}",
                    "approved_change",
                    [ch.activity_id],
                    ch.description or f"Approved change {ch.change_id}",
                    [ch.evidence_id],
                    ch.duration_delta,
                    "0 wd",
                    f"+{ch.duration_delta} wd",
                )
            )
    for order in data.orders.values():
        default = next((o for o in data.delivery_options if o.order_id == order.order_id and o.is_default), None)
        rows = sorted((d for d in data.deliveries if default and d.option_id == default.option_id), key=lambda d: d.planned_date)
        links = sorted((ml for ml in data.material_links if ml.order_id == order.order_id), key=lambda m: m.sequence)
        need = 0
        affected = []
        shift = (order.revised_eta - order.baseline_eta).days
        for ml in links:
            need += ml.quantity_required
            got = 0
            for d in rows:
                got += d.quantity
                if got >= need:
                    rel = d.planned_date + timedelta(days=1)
                    current.release[ml.activity_id] = max(rel, current.release.get(ml.activity_id, date.min))
                    # the baseline release treats the ETA revision as a uniform shift of the delivery lines
                    base_rel = rel - timedelta(days=shift)
                    base.release[ml.activity_id] = max(base_rel, base.release.get(ml.activity_id, date.min))
                    affected.append(ml.activity_id)
                    break
        if shift:
            devs.append(
                Deviation(
                    f"ETA-{order.order_id}",
                    "supplier_eta",
                    affected,
                    f"{order.item}: ETA moved from {order.baseline_eta} to {order.revised_eta}",
                    [order.evidence_id],
                    shift,
                    order.baseline_eta.isoformat(),
                    order.revised_eta.isoformat(),
                    "supplier estimate, not confirmed" if order.eta_confidence != "confirmed" else "",
                )
            )
    for g in data.gates:
        if g.status != "passed" and g.earliest_review_slot and g.baseline_slot and g.earliest_review_slot > g.baseline_slot:
            current.release[g.activity_id] = g.earliest_review_slot
            devs.append(
                Deviation(
                    f"GATE-{g.gate_id}",
                    "gate_slot",
                    [g.activity_id],
                    f"{g.name}: earliest review slot {g.earliest_review_slot}",
                    [g.evidence_id],
                    (g.earliest_review_slot - g.baseline_slot).days,
                    g.baseline_slot.isoformat(),
                    g.earliest_review_slot.isoformat(),
                    "slot offered, approval not yet given",
                )
            )
    return devs, base, current


def analyse_delays(data: ProjectData) -> dict[str, Any]:
    inputs = build_inputs(data)
    forecast = run_cpm(inputs)
    rb = _Rebuild(data)
    devs, base, current = _deviations(data, inputs)
    base_finish = rb.finish(base.durations, base.start_delays, base.release)
    all_finish = rb.finish(current.durations, current.start_delays, current.release)

    def without(dev: Deviation) -> int:
        dur = dict(current.durations)
        rel = dict(current.release)
        for aid in dev.activity_ids:
            if dev.kind in ("duration_overrun", "approved_change"):
                dur[aid] = dur[aid] - dev.magnitude_days
            elif aid in base.release:
                rel[aid] = base.release[aid]
            else:
                rel.pop(aid, None)
        return rb.finish(dur, current.start_delays, rel)

    def only(dev: Deviation) -> int:
        dur = dict(base.durations)
        rel = dict(base.release)
        for aid in dev.activity_ids:
            if dev.kind in ("duration_overrun", "approved_change"):
                dur[aid] = dur[aid] + dev.magnitude_days
            else:
                rel[aid] = current.release[aid]
        return rb.finish(dur, base.start_delays, rel)

    critical = forecast.critical_ids()
    drivers: list[Driver] = []
    g = rb.g
    for dev in devs:
        bf = all_finish - without(dev)
        iso = only(dev) - base_finish
        on_cp = any(a in critical for a in dev.activity_ids)
        floats = [forecast.times[a].total_float for a in dev.activity_ids if forecast.times[a].state != "completed"]
        chain: list[str] = []
        if dev.activity_ids:
            node = dev.activity_ids[0]
            t = forecast.times[node]
            while True:
                preds = [p for p in t.driven_by if p in forecast.times and g.has_edge(p, node)]
                if not preds or len(chain) > 12:
                    break
                node = preds[0]
                chain.append(node)
                t = forecast.times[node]
        drivers.append(Driver(dev, bf, iso, on_cp, min(floats) if floats else None, chain))
    drivers.sort(key=lambda d: (-d.but_for_days, -d.isolated_days, d.deviation.cause_id))

    contract_idx = (data.project.contract_completion - data.project.baseline_start).days
    return {
        "method": "but-for and isolated impacts on a schedule rebuilt from the baseline start; impacts overlap and are not additive",
        "baseline_rebuild_finish": (data.project.baseline_start + timedelta(days=base_finish)).isoformat(),
        "as_progressed_rebuild_finish": (data.project.baseline_start + timedelta(days=all_finish)).isoformat(),
        "forecast_finish": (data.project.baseline_start + timedelta(days=forecast.finish_index)).isoformat(),
        "forecast_variance_days": forecast.finish_index - contract_idx,
        "rebuild_variance_days": all_finish - contract_idx,
        "unexplained_days": forecast.finish_index - all_finish,
        "drivers": [d.as_dict() for d in drivers if d.but_for_days or d.isolated_days or d.on_forecast_critical_path],
        "non_driving_deviations": [d.as_dict() for d in drivers if not (d.but_for_days or d.isolated_days or d.on_forecast_critical_path)],
        "critical_paths": forecast.critical_paths,
    }

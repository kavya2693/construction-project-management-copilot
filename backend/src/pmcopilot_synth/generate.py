"""Seeded generator for fictional multistorey residential projects.

Every project is synthetic. Rates, durations and authority slots are scenario
inputs chosen for internal consistency; they are not market rates or
regulatory rules. The generator runs its own as-built simulation (independent
of the application's scheduling engine) to produce dated progress records.
"""

from __future__ import annotations

import argparse
import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from pmcopilot.dataset import write_csv_folder

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


@dataclass(frozen=True)
class Config:
    project_id: str
    name: str
    seed: int
    baseline_start: date
    floors: int
    zones: int
    towers: int = 1
    working_weekdays: tuple[int, ...] = (0, 1, 2, 3, 4, 5)
    authority_weekdays: tuple[int, ...] = (0, 1, 2, 3, 4)
    nonworking_days: int = 6
    target_delay_days: int | None = None
    status_fraction: float = 0.55
    structure_overrun: float = 0.22
    elevator_float_days: int = 6
    gate_slot_advance_days: int = 15
    held_out: bool = False


@dataclass
class Act:
    aid: str
    wbs: str
    name: str
    kind: str
    cal: str
    dur: int
    trade: str = ""
    zone: str = ""
    preds: list[tuple[str, int]] = field(default_factory=list)  # (pred, lag calendar days)
    alloc: dict[str, int] = field(default_factory=dict)


class Cal:
    def __init__(self, weekdays: tuple[int, ...], off: set[date]) -> None:
        self.weekdays = set(weekdays)
        self.off = off

    def working(self, d: date) -> bool:
        return d.weekday() in self.weekdays and d not in self.off

    def roll(self, d: date) -> date:
        while not self.working(d):
            d += timedelta(days=1)
        return d

    def finish(self, start: date, dur: int) -> date:
        """Exclusive finish."""
        if dur == 0:
            return start
        d, n = start, 0
        while True:
            if self.working(d):
                n += 1
                if n == dur:
                    return d + timedelta(days=1)
            d += timedelta(days=1)

    def count(self, a: date, b: date) -> int:
        n, d = 0, a
        while d < b:
            n += self.working(d)
            d += timedelta(days=1)
        return n


def aed(x: float) -> str:
    return str(Decimal(round(x / 100.0) * 100).quantize(Decimal("0.01")))


class Builder:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.rng = random.Random(cfg.seed)
        self.acts: dict[str, Act] = {}
        self.order: list[str] = []
        self.dep_counter = 0

    def add(self, act: Act) -> Act:
        assert act.aid not in self.acts, act.aid
        self.acts[act.aid] = act
        self.order.append(act.aid)
        return act

    def jitter(self, base: int, spread: float = 0.15) -> int:
        return max(1, round(base * (1 + self.rng.uniform(-spread, spread))))

    def build(self) -> None:
        c = self.cfg
        P = "CAL-SITE"
        A = "CAL-AUTH"
        self.add(Act("A0000", "1.0", "Notice to proceed", "milestone", P, 0, "management"))
        self.add(Act("A0010", "1.1", "Site mobilisation and hoarding", "task", P, self.jitter(12), "general", preds=[("A0000", 0)], alloc={"CR-GEN": 1}))
        self.add(Act("A0020", "1.2", "Piling works", "task", P, self.jitter(34), "piling", preds=[("A0010", 0)], alloc={"CR-PILE": 1}))
        self.add(Act("A0030", "1.3", "Pile caps and raft foundation", "task", P, self.jitter(26), "structure", preds=[("A0020", 3)], alloc={"CR-FORM": 1, "EQ-CRANE": 1}))
        self.add(Act("A0040", "1.4", "Basement retaining walls", "task", P, self.jitter(20), "structure", preds=[("A0030", 2)], alloc={"CR-FORM": 1, "EQ-CRANE": 1}))
        self.add(Act("A0050", "1.5", "Ground floor slab", "task", P, self.jitter(10), "structure", preds=[("A0040", 0)], alloc={"CR-FORM": 1, "EQ-CRANE": 1}))
        self.add(Act("G0060", "1.6", "Foundation structural inspection", "gate", A, 1, "inspection", preds=[("A0050", 0)]))

        towers = [f"T{t + 1}" for t in range(c.towers)]
        floors_by_zone = self._zones()
        tower_last_pour: dict[str, str] = {}
        tower_pour: dict[tuple[str, int], str] = {}
        for t in towers:
            prev = "G0060"
            lag = 0
            for f in range(1, c.floors + 1):
                fid = f"{t}L{f:02d}"
                zone = self._zone_of(f, floors_by_zone)
                ve = self.add(
                    Act(
                        f"S{fid}V",
                        f"2.{t}.{f}.1",
                        f"{t} L{f:02d} columns and core walls",
                        "task",
                        P,
                        self.jitter(4, 0.1),
                        "structure",
                        zone,
                        [(prev, lag)],
                        {"CR-FORM": 1, "EQ-CRANE": 1},
                    )
                )
                sl = self.add(
                    Act(
                        f"S{fid}F",
                        f"2.{t}.{f}.2",
                        f"{t} L{f:02d} slab formwork and rebar",
                        "task",
                        P,
                        self.jitter(5, 0.1),
                        "structure",
                        zone,
                        [(ve.aid, 0)],
                        {"CR-FORM": 1, "CR-REBAR": 1},
                    )
                )
                po = self.add(Act(f"S{fid}P", f"2.{t}.{f}.3", f"{t} L{f:02d} slab pour", "task", P, 1, "structure", zone, [(sl.aid, 0)], {"EQ-PUMP": 1, "CR-FORM": 1}))
                tower_pour[(t, f)] = po.aid
                prev, lag = po.aid, 2  # curing before loading the next lift
            roof = self.add(
                Act(f"S{t}RF", f"2.{t}.R", f"{t} roof slab and parapets", "task", P, self.jitter(8, 0.1), "structure", f"Z{c.zones}", [(prev, 2)], {"CR-FORM": 1, "EQ-CRANE": 1})
            )
            tower_last_pour[t] = roof.aid

        # structural inspection per zone, blockwork per floor
        zone_gates: dict[tuple[str, int], str] = {}
        for t in towers:
            for z, floors in floors_by_zone.items():
                gid = f"G{t}Z{z}S"
                self.add(Act(gid, f"3.{t}.{z}", f"{t} zone {z} structural frame inspection", "gate", A, 1, "inspection", f"Z{z}", [(tower_pour[(t, floors[-1])], 3)]))
                zone_gates[(t, z)] = gid
            for f in range(1, c.floors + 1):
                fid = f"{t}L{f:02d}"
                z = self._zone_of_num(f, floors_by_zone)
                support = tower_pour[(t, min(f + 2, c.floors))] if f + 2 <= c.floors else tower_last_pour[t]
                self.add(
                    Act(f"B{fid}", f"4.{t}.{f}", f"{t} L{f:02d} blockwork", "task", P, self.jitter(6), "masonry", f"Z{z}", [(support, 0), (zone_gates[(t, z)], 0)], {"CR-BLOCK": 1})
                )

        # facade procurement and installation per zone
        for t in towers:
            for z, floors in floors_by_zone.items():
                last = tower_pour[(t, floors[-1])] if z < c.zones else tower_last_pour[t]
                self.add(
                    Act(
                        f"F{t}Z{z}",
                        f"5.{t}.{z}",
                        f"{t} zone {z} facade panel installation",
                        "task",
                        P,
                        self.jitter(16),
                        "facade",
                        f"Z{z}",
                        [(last, 0)],
                        {"CR-FACADE": 1, "EQ-MAST": 1},
                    )
                )

        # MEP first fix per floor, MEP pre-closure inspection per zone, ceiling closure per zone
        for t in towers:
            for z, floors in floors_by_zone.items():
                firsts = []
                for f in floors:
                    fid = f"{t}L{f:02d}"
                    e = self.add(
                        Act(f"ME{fid}", f"6.{t}.{f}.1", f"{t} L{f:02d} electrical first fix", "task", P, self.jitter(5), "electrical", f"Z{z}", [(f"B{fid}", 0)], {"CR-ELEC": 1})
                    )
                    pl = self.add(
                        Act(f"MP{fid}", f"6.{t}.{f}.2", f"{t} L{f:02d} plumbing first fix", "task", P, self.jitter(5), "plumbing", f"Z{z}", [(f"B{fid}", 0)], {"CR-PLUMB": 1})
                    )
                    firsts += [e.aid, pl.aid]
                hv = self.add(
                    Act(
                        f"MH{t}Z{z}",
                        f"6.{t}.{z}.3",
                        f"{t} zone {z} HVAC ductwork first fix",
                        "task",
                        P,
                        self.jitter(12),
                        "hvac",
                        f"Z{z}",
                        [(f"B{t}L{floors[-1]:02d}", 0)],
                        {"CR-HVAC": 1},
                    )
                )
                firsts.append(hv.aid)
                gi = self.add(Act(f"G{t}Z{z}M", f"6.{t}.{z}.4", f"{t} zone {z} MEP pre-closure inspection", "gate", A, 1, "inspection", f"Z{z}", [(x, 0) for x in firsts]))
                self.add(Act(f"C{t}Z{z}", f"7.{t}.{z}", f"{t} zone {z} ceiling closure", "task", P, self.jitter(9), "drylining", f"Z{z}", [(gi.aid, 0)], {"CR-DRY": 1}))

        # finishes per floor
        for t in towers:
            for z, floors in floors_by_zone.items():
                for f in floors:
                    fid = f"{t}L{f:02d}"
                    w = self.add(
                        Act(
                            f"W{fid}",
                            f"8.{t}.{f}.1",
                            f"{t} L{f:02d} wet finishes",
                            "task",
                            P,
                            self.jitter(8),
                            "finishes",
                            f"Z{z}",
                            [(f"C{t}Z{z}", 0), (f"F{t}Z{z}", 0)],
                            {"CR-FIN": 1},
                        )
                    )
                    self.add(Act(f"J{fid}", f"8.{t}.{f}.2", f"{t} L{f:02d} joinery and fit-out", "task", P, self.jitter(6), "finishes", f"Z{z}", [(w.aid, 0)], {"CR-FIT": 1}))
                self.add(
                    Act(
                        f"M2{t}Z{z}",
                        f"9.{t}.{z}.1",
                        f"{t} zone {z} MEP second fix",
                        "task",
                        P,
                        self.jitter(9),
                        "mep",
                        f"Z{z}",
                        [(f"J{t}L{f:02d}", 0) for f in floors],
                        {"CR-ELEC": 1, "CR-PLUMB": 1},
                    )
                )
                self.add(Act(f"MT{t}Z{z}", f"9.{t}.{z}.2", f"{t} zone {z} MEP testing", "task", P, self.jitter(5), "mep", f"Z{z}", [(f"M2{t}Z{z}", 0)], {"CR-COMM": 1}))

        # roof plant and elevators
        tests = [f"MT{t}Z{z}" for t in towers for z in floors_by_zone]
        for t in towers:
            self.add(Act(f"R{t}WP", f"10.{t}.1", f"{t} roof waterproofing", "task", P, self.jitter(8), "roofing", "ROOF", [(tower_last_pour[t], 3)], {"CR-ROOF": 1}))
            self.add(Act(f"R{t}PL", f"10.{t}.2", f"{t} roof chiller lift and setting", "task", P, 3, "hvac", "ROOF", [(f"R{t}WP", 0)], {"CR-HVAC": 1, "EQ-CRANE": 1}))
            self.add(Act(f"R{t}PC", f"10.{t}.3", f"{t} roof plant connections", "task", P, self.jitter(10), "hvac", "ROOF", [(f"R{t}PL", 0)], {"CR-HVAC": 1}))
            self.add(Act(f"E{t}SV", f"11.{t}.0", f"{t} lift shaft survey", "task", P, 2, "elevator", "CORE", [(tower_last_pour[t], 0)], {"CR-LIFT": 1}))
            for car in (1, 2):
                self.add(
                    Act(f"E{t}I{car}", f"11.{t}.{car}.1", f"{t} lift {car} installation", "task", P, self.jitter(22, 0.05), "elevator", "CORE", [(f"E{t}SV", 0)], {"CR-LIFT": 1})
                )
                self.add(Act(f"E{t}T{car}", f"11.{t}.{car}.2", f"{t} lift {car} testing and commissioning", "task", P, 6, "elevator", "CORE", [(f"E{t}I{car}", 0)], {"CR-LIFT": 1}))
            self.add(Act(f"G{t}EL", f"11.{t}.9", f"{t} lift safety inspection", "gate", A, 1, "inspection", "CORE", [(f"E{t}T1", 0), (f"E{t}T2", 0)]))

        # commissioning, fire and life safety, handover
        self.add(Act("K0100", "12.1", "Utility power connection energisation", "task", P, self.jitter(4), "electrical", "SITE", [(f"MT{towers[0]}Z1", 0)], {"CR-ELEC": 1}))
        self.add(
            Act(
                "K0110",
                "12.2",
                "HVAC testing, adjusting and balancing",
                "task",
                P,
                self.jitter(10),
                "commissioning",
                "SITE",
                [(f"R{t}PC", 0) for t in towers] + [("K0100", 0)] + [(x, 0) for x in tests],
                {"CR-COMM": 1},
            )
        )
        self.add(Act("K0120", "12.3", "Fire alarm and life safety system testing", "task", P, self.jitter(10), "commissioning", "SITE", [("K0110", 0)], {"CR-COMM": 1}))
        self.add(Act("K0130", "12.4", "Building management system integration", "task", P, self.jitter(7), "commissioning", "SITE", [("K0110", 0)], {"CR-COMM": 1}))
        self.add(Act("G0140", "12.5", "Authority fire and life safety inspection", "gate", A, 2, "inspection", "SITE", [("K0120", 0), ("K0130", 0)]))
        self.add(Act("K0150", "12.6", "Snagging and de-snagging", "task", P, self.jitter(10), "finishes", "SITE", [("G0140", 0)], {"CR-FIN": 1}))
        self.add(Act("G0155", "12.7", "Pre-handover site safety audit", "gate", P, 1, "safety", "SITE", [("K0150", 0)]))
        self.add(Act("K0160", "12.8", "Handover documentation and keys", "task", P, 5, "management", "SITE", [("G0155", 0)] + [(f"G{t}EL", 0) for t in towers]))
        self.add(Act("A9999", "13.0", "Practical completion and handover", "milestone", P, 0, "management", "SITE", [("K0160", 0)]))
        # safety gates on temporary works
        self.add(Act("G0015", "1.15", "Tower crane erection safety inspection", "gate", A, 1, "safety", "SITE", [("A0010", 0)]))
        self.acts["A0030"].preds.append(("G0015", 0))

    def _zones(self) -> dict[int, list[int]]:
        floors = list(range(1, self.cfg.floors + 1))
        size = -(-len(floors) // self.cfg.zones)
        return {z + 1: floors[z * size : (z + 1) * size] for z in range(self.cfg.zones) if floors[z * size : (z + 1) * size]}

    @staticmethod
    def _zone_of_num(f: int, zones: dict[int, list[int]]) -> int:
        return next(z for z, fl in zones.items() if f in fl)

    def _zone_of(self, f: int, zones: dict[int, list[int]]) -> str:
        return f"Z{self._zone_of_num(f, zones)}"


def _topo(acts: dict[str, Act]) -> list[str]:
    indeg = {a: 0 for a in acts}
    succ: dict[str, list[str]] = {a: [] for a in acts}
    for a in acts.values():
        for p, _ in a.preds:
            indeg[a.aid] += 1
            succ[p].append(a.aid)
    ready = sorted(a for a, d in indeg.items() if d == 0)
    out = []
    while ready:
        n = ready.pop(0)
        out.append(n)
        for s in succ[n]:
            indeg[s] -= 1
            if indeg[s] == 0:
                ready.append(s)
        ready.sort()
    assert len(out) == len(acts), "generator produced a cycle"
    return out


@dataclass
class Sim:
    start: dict[str, date]
    finish: dict[str, date]  # exclusive


def simulate(
    acts: dict[str, Act],
    cals: dict[str, Cal],
    origin: date,
    durations: dict[str, int],
    releases: dict[str, date],
    floors: dict[str, date] | None = None,
) -> Sim:
    """Forward pass: early start from predecessors, release dates and optional floors."""
    start: dict[str, date] = {}
    finish: dict[str, date] = {}
    for aid in _topo(acts):
        a = acts[aid]
        cal = cals[a.cal]
        t = origin
        for p, lag in a.preds:
            t = max(t, finish[p] + timedelta(days=lag))
        if aid in releases:
            t = max(t, releases[aid])
        if floors and aid in floors:
            t = max(t, floors[aid])
        s = cal.roll(t)
        start[aid] = s
        finish[aid] = cal.finish(s, durations[aid])
    return Sim(start, finish)


def generate(cfg: Config, meta: dict[str, Any] | None = None) -> dict[str, list[dict[str, str]]]:
    b = Builder(cfg)
    b.build()
    acts = b.acts
    rng = b.rng
    origin = cfg.baseline_start
    end_guess = origin + timedelta(days=900)

    off: set[date] = set()
    d = origin + timedelta(days=40)
    for _ in range(cfg.nonworking_days * 3):
        d += timedelta(days=rng.randint(60, 120))
        if d > end_guess:
            break
        off.add(d)
    cals = {"CAL-SITE": Cal(cfg.working_weekdays, off), "CAL-AUTH": Cal(cfg.authority_weekdays, set(off))}
    base_dur = {a: x.dur for a, x in acts.items()}

    towers = sorted({x.aid[1:3] for x in acts.values() if x.aid.startswith("ST") and x.aid[1:3].startswith("T")})
    # baseline schedule without material constraints, then orders sized to it
    base0 = simulate(acts, cals, origin, base_dur, {})
    orders, links = _orders(cfg, acts, base0, towers, rng)
    base_rel = _releases(orders, links, "baseline")
    baseline = simulate(acts, cals, origin, base_dur, base_rel)
    contract = baseline.finish["A9999"]

    status = cals["CAL-SITE"].roll(origin + timedelta(days=int((contract - origin).days * cfg.status_fraction)))

    # as-built overruns on work that started before the status date
    structure = [a for a in acts if a.startswith("S") and a.endswith(("V", "F"))]
    over: dict[str, int] = {}
    for a in structure:
        if rng.random() < 0.8:
            over[a] = max(0, round(base_dur[a] * rng.uniform(0.5, 1.5) * cfg.structure_overrun))
    for a in acts:
        if a.startswith(("A00", "B")) and acts[a].kind == "task" and rng.random() < 0.3:
            over[a] = over.get(a, 0) + rng.randint(1, 3)

    change_delta = {"K0110": 3, "K0150": 0}

    def run(extra: dict[str, int], rev: dict[str, date], floors: dict[str, date] | None = None) -> Sim:
        durations: dict[str, int] = {}
        start: dict[str, date] = {}
        finish: dict[str, date] = {}
        for aid in _topo(acts):
            a = acts[aid]
            cal = cals[a.cal]
            t = origin
            for p, lag in a.preds:
                t = max(t, finish[p] + timedelta(days=lag))
            if aid in rev:
                t = max(t, rev[aid])
            if floors and aid in floors:
                t = max(t, floors[aid])
            if t >= status:
                t = max(t, status)
            s = cal.roll(t)
            dur = base_dur[aid] + change_delta.get(aid, 0)
            if s < status:
                dur += over.get(aid, 0) + extra.get(aid, 0)
            durations[aid] = dur
            start[aid] = s
            finish[aid] = cal.finish(s, dur)
        return Sim(start, finish)

    revised = _releases(orders, links, "revised")
    sim = run({}, revised)

    # tune the in-progress driving structural work so the forecast lands on the target
    if cfg.target_delay_days is not None:
        inprog = sorted(a for a in structure if sim.start[a] < status <= sim.finish[a] - timedelta(days=1))
        knobs = inprog or sorted(a for a in structure if sim.start[a] < status)[-2:]
        # second, finer knob: size of the approved variation on HVAC balancing (late in the programme)
        best = None
        grid = [(k2, k3) for k3 in range(4) for k2 in range(2, 8)]
        for k2, k3 in grid:
            change_delta["K0110"] = k2
            change_delta["K0150"] = k3
            for k1 in range(-6, 25):
                extra = {knobs[0]: k1}
                if base_dur[knobs[0]] + over.get(knobs[0], 0) + k1 < 1:
                    continue
                trial = run(extra, revised)
                if (trial.finish["A9999"] - contract).days == cfg.target_delay_days:
                    best = extra
                    break
            if best is not None:
                break
        if best is None:
            raise RuntimeError(f"{cfg.project_id}: could not calibrate to {cfg.target_delay_days} days")
        for a, v in best.items():
            over[a] = over.get(a, 0) + v
        sim = run({}, revised)
    changes = [("VO-01", "K0110", change_delta["K0110"], "Additional chilled water balancing scope (variation)")]
    if change_delta.get("K0150"):
        changes.append(("VO-02", "K0150", change_delta["K0150"], "Additional snagging of client-requested finishes upgrade (variation)"))

    # elevator revised ETA: keep the stated float on the lift path
    for t in towers:
        _set_elevator_float(cfg, orders, links, t, run, revised, sim)
    revised = _releases(orders, links, "revised")
    sim = run({}, revised)

    # unresolved gates: earliest review slot ahead of the forecast need date
    gate_slots: dict[str, date] = {}
    for aid, act in acts.items():
        if act.kind != "gate" or sim.start[aid] < status:
            continue
        auth = cals["CAL-AUTH"]
        if aid == "G0140":
            slot = auth.roll(sim.start[aid] - timedelta(days=cfg.gate_slot_advance_days))
        else:
            slot = auth.roll(max(status, sim.start[aid] - timedelta(days=rng.randint(25, 60))))
        gate_slots[aid] = max(slot, status)
    sim_final = run({}, revised, gate_slots)
    assert sim_final.finish["A9999"] == sim.finish["A9999"], "gate slots must not move the unchanged forecast"
    sim = sim_final

    if meta is not None:
        # ground truth from the generator's own scheduler, used only by the evaluation answer keys
        def shifted(order_id: str, n: int) -> dict[str, date]:
            out: dict[str, date] = {}
            for o in orders:
                rows = sorted((dt + timedelta(days=n if o["order_id"] == order_id else 0), q) for dt, q in _deliveries(o, "revised"))
                need = 0
                for _oid, aid, qty, _seq in sorted((x for x in links if x[0] == o["order_id"]), key=lambda x: x[3]):
                    need += qty
                    got = 0
                    for dt, q in rows:
                        got += q
                        if got >= need:
                            out[aid] = dt + timedelta(days=1)
                            break
            return out

        meta.update(
            {
                "project_id": cfg.project_id,
                "seed": cfg.seed,
                "held_out": cfg.held_out,
                "status_date": status.isoformat(),
                "contract_completion": contract.isoformat(),
                "forecast_finish": sim.finish["A9999"].isoformat(),
                "forecast_variance_days": (sim.finish["A9999"] - contract).days,
                "overrun_activities": sorted(a for a, v in over.items() if v > 0 and sim.start[a] < status),
                "approved_changes": [c[0] for c in changes],
                "lift_slack_calendar_days": cfg.elevator_float_days,
                "lift_shift_variance": {
                    f"PO-LIFT-{t}": {str(n): (run({}, shifted(f"PO-LIFT-{t}", n), gate_slots).finish["A9999"] - contract).days for n in (3, 7, 14)} for t in towers
                },
                "pending_gates": sorted(f"GT-{g}" for g in gate_slots),
            }
        )

    return _tables(cfg, b, cals, off, baseline, sim, status, contract, orders, links, base_dur, over, changes, gate_slots)


def _orders(cfg: Config, acts: dict[str, Act], base: Sim, towers: list[str], rng: random.Random):  # type: ignore[no-untyped-def]
    orders = []
    links = []
    for t in towers:
        cars = [f"E{t}I1", f"E{t}I2"]
        need = min(base.start[c] for c in cars)
        orders.append(
            {
                "order_id": f"PO-LIFT-{t}",
                "item": f"{t} passenger lift equipment (car, machine, rails)",
                "supplier": "Fictional Lift Supplier A",
                "quantity": 2,
                "unit": "set",
                "lead": 150,
                "baseline_eta": need - timedelta(days=12),
                "split": True,
            }
        )
        links += [(f"PO-LIFT-{t}", cars[0], 1, 1), (f"PO-LIFT-{t}", cars[1], 1, 2)]
        zones = sorted({a.zone for a in acts.values() if a.aid.startswith(f"F{t}Z")})
        need_f = min(base.start[f"F{t}{z}"] for z in zones)
        orders.append(
            {
                "order_id": f"PO-FAC-{t}",
                "item": f"{t} unitised facade panels",
                "supplier": "Fictional Facade Fabricator B",
                "quantity": 120 * len(zones),
                "unit": "panel",
                "lead": 120,
                "baseline_eta": need_f - timedelta(days=10),
                "split": False,
                "zones": zones,
            }
        )
        for i, z in enumerate(zones):
            links.append((f"PO-FAC-{t}", f"F{t}{z}", 120, i + 1))
        orders.append(
            {
                "order_id": f"PO-CHL-{t}",
                "item": f"{t} air-cooled chillers",
                "supplier": "Fictional HVAC Supplier C",
                "quantity": 2,
                "unit": "unit",
                "lead": 140,
                "baseline_eta": base.start[f"R{t}PL"] - timedelta(days=rng.randint(15, 30)),
                "split": False,
            }
        )
        links.append((f"PO-CHL-{t}", f"R{t}PL", 2, 1))
    for o in orders:
        o["revised_eta"] = o["baseline_eta"]
        o["order_date"] = o["baseline_eta"] - timedelta(days=int(o["lead"]))  # type: ignore[call-overload, operator]
    return orders, links


def _deliveries(o: dict, kind: str) -> list[tuple[date, int]]:  # type: ignore[type-arg]
    eta = o["baseline_eta"] if kind == "baseline" else o["revised_eta"]
    if o["order_id"].startswith("PO-LIFT"):
        return [(o["baseline_eta"] - timedelta(days=20) if kind != "expedite" else o["revised_eta"] - timedelta(days=20), 1), (eta, 1)]
    if o["order_id"].startswith("PO-FAC"):
        zones = o["zones"]
        return [(eta + timedelta(days=21 * i), 120) for i in range(len(zones))]
    return [(eta, o["quantity"])]


def _releases(orders: list[dict], links: list[tuple[str, str, int, int]], kind: str) -> dict[str, date]:  # type: ignore[type-arg]
    out: dict[str, date] = {}
    for o in orders:
        rows = sorted(_deliveries(o, kind))
        need = 0
        for _oid, aid, qty, _seq in sorted((x for x in links if x[0] == o["order_id"]), key=lambda x: x[3]):
            need += qty
            got = 0
            for dt, q in rows:
                got += q
                if got >= need:
                    out[aid] = dt + timedelta(days=1)
                    break
    return out


def _set_elevator_float(cfg: Config, orders, links, tower, run, revised, sim) -> None:  # type: ignore[no-untyped-def]
    """Move the lift ETA as late as possible while keeping ``elevator_float_days`` calendar days of slack."""
    order = next(o for o in orders if o["order_id"] == f"PO-LIFT-{tower}")
    finish0 = sim.finish["A9999"]
    lo = order["baseline_eta"]
    hi = lo + timedelta(days=200)
    while (hi - lo).days > 1:
        mid = lo + timedelta(days=(hi - lo).days // 2)
        order["revised_eta"] = mid
        if run({}, _releases(orders, links, "revised")).finish["A9999"] > finish0:
            hi = mid
        else:
            lo = mid
    order["revised_eta"] = max(order["baseline_eta"] + timedelta(days=5), lo - timedelta(days=cfg.elevator_float_days))


def _tables(cfg, b, cals, off, baseline, sim, status, contract, orders, links, base_dur, over, changes, gate_slots):  # type: ignore[no-untyped-def]
    pid = cfg.project_id
    acts: dict[str, Act] = b.acts
    t: dict[str, list[dict[str, str]]] = {
        k: []
        for k in [
            "projects",
            "calendars",
            "calendar_exceptions",
            "milestones",
            "activities",
            "dependencies",
            "activity_modes",
            "resources",
            "allocations",
            "resource_options",
            "progress",
            "approved_changes",
            "orders",
            "delivery_options",
            "deliveries",
            "material_links",
            "gates",
            "resequence_options",
            "resequence_links",
            "costs",
        ]
    }
    iso = date.isoformat

    def last(a: str, s: Any = baseline) -> str:
        return iso(s.finish[a] - timedelta(days=1)) if base_dur[a] else iso(s.finish[a])

    t["projects"].append(
        {
            "project_id": pid,
            "name": cfg.name,
            "timezone": "Asia/Dubai",
            "status_date": iso(status),
            "baseline_start": iso(cfg.baseline_start),
            "contract_completion": iso(contract),
            "calendar_id": "CAL-SITE",
            "finish_activity_id": "A9999",
            "currency": "AED",
            "duration_unit": "working_day",
            "synthetic": "true",
        }
    )
    t["calendars"].append({"project_id": pid, "calendar_id": "CAL-SITE", "name": "Site works calendar", "working_weekdays": ",".join(WEEKDAYS[d] for d in cfg.working_weekdays)})
    t["calendars"].append(
        {"project_id": pid, "calendar_id": "CAL-AUTH", "name": "Inspection and review calendar", "working_weekdays": ",".join(WEEKDAYS[d] for d in cfg.authority_weekdays)}
    )
    for d in sorted(off):
        for cid in ("CAL-SITE", "CAL-AUTH"):
            t["calendar_exceptions"].append({"project_id": pid, "calendar_id": cid, "date": iso(d), "working": "false", "reason": "Project non-working day (scenario input)"})
    t["milestones"].append(
        {
            "project_id": pid,
            "milestone_id": "MS-PC",
            "name": "Practical completion",
            "activity_id": "A9999",
            "contract_date": iso(contract),
            "baseline_date": iso(baseline.finish["A9999"]),
        }
    )

    for aid in b.order:
        a = acts[aid]
        t["activities"].append(
            {
                "project_id": pid,
                "activity_id": aid,
                "wbs": a.wbs,
                "name": a.name,
                "kind": a.kind,
                "calendar_id": a.cal,
                "baseline_duration": str(a.dur),
                "duration": str(a.dur),
                "baseline_start": iso(baseline.start[aid]),
                "baseline_finish": last(aid),
                "trade": a.trade,
                "zone": a.zone,
            }
        )
        for p, lag in a.preds:
            b.dep_counter += 1
            t["dependencies"].append({"project_id": pid, "dependency_id": f"D{b.dep_counter:04d}", "predecessor_id": p, "successor_id": aid, "type": "FS", "lag_days": str(lag)})

    # resources: capacity covers the unchanged forecast's peak so the current plan is resource-feasible
    res_defs = {
        "CR-GEN": ("General labour gang", "crew", "general", "", None),
        "CR-PILE": ("Piling crew", "crew", "piling", "Fictional Piling Sub D", None),
        "CR-FORM": ("Formwork crew", "crew", "formwork", "", None),
        "CR-REBAR": ("Rebar crew", "crew", "rebar", "", None),
        "CR-BLOCK": ("Blockwork gang", "crew", "masonry", "", None),
        "CR-FACADE": ("Facade installation crew", "crew", "facade", "Fictional Facade Fabricator B", "window"),
        "CR-ELEC": ("Electrical crew", "crew", "electrical", "", None),
        "CR-PLUMB": ("Plumbing crew", "crew", "plumbing", "", None),
        "CR-HVAC": ("HVAC crew", "crew", "hvac", "", None),
        "CR-DRY": ("Drylining crew", "crew", "drylining", "", None),
        "CR-FIN": ("Finishing crew", "crew", "finishes", "", None),
        "CR-FIT": ("Joinery and fit-out crew", "crew", "joinery", "", None),
        "CR-ROOF": ("Roofing crew", "crew", "roofing", "", None),
        "CR-LIFT": ("Lift installation team", "crew", "elevator", "Fictional Lift Supplier A", "window"),
        "CR-COMM": ("Testing and commissioning team", "crew", "commissioning", "", None),
        "EQ-CRANE": ("Tower crane", "equipment", "tower_crane", "", None),
        "EQ-PUMP": ("Concrete pump", "equipment", "pump", "", None),
        "EQ-MAST": ("Mast climbing work platform", "equipment", "mast_climber", "", None),
    }
    peak: dict[str, int] = {}
    users: dict[str, list[str]] = {}
    for aid, a in acts.items():
        for rid in a.alloc:
            users.setdefault(rid, []).append(aid)
    for rid, aids in users.items():
        usage: dict[date, int] = {}
        for aid in aids:
            s = max(sim.start[aid], status)
            d = s
            while d < sim.finish[aid]:
                usage[d] = usage.get(d, 0) + acts[aid].alloc[rid]
                d += timedelta(days=1)
        peak[rid] = max(usage.values(), default=1)
    for rid, (name, kind, skill, sub, window) in res_defs.items():
        cap = max(1, peak.get(rid, 1))
        if rid == "EQ-CRANE":
            cap = cfg.towers  # one tower crane per tower
        row = {
            "project_id": pid,
            "resource_id": rid,
            "name": name,
            "kind": kind,
            "skill": skill,
            "capacity": str(cap),
            "calendar_id": "CAL-SITE",
            "subcontractor": sub,
            "available_from": "",
            "available_to": "",
        }
        if window and users.get(rid):
            future = [a for a in users[rid] if sim.start[a] >= status]
            if future:
                first = min(sim.start[a] for a in future)
                lastd = max(sim.finish[a] for a in future)
                row["available_from"] = iso(first - timedelta(days=4 if rid == "CR-LIFT" else 10))
                row["available_to"] = iso(lastd + timedelta(days=45))
        t["resources"].append(row)
    for aid in b.order:
        for rid, u in acts[aid].alloc.items():
            t["allocations"].append({"project_id": pid, "activity_id": aid, "mode_id": "NORMAL", "resource_id": rid, "units": str(u)})

    # approved alternative modes on unstarted work (rates are scenario inputs)
    def mode(aid: str, suffix: str, name: str, dur: int, per_day: float, fixed: float, alloc: dict[str, int] | None = None, approved: bool = True) -> None:
        if aid not in acts or sim.start[aid] < status or dur >= acts[aid].dur or dur < 1:
            return
        mid = f"M-{aid}-{suffix}"
        t["activity_modes"].append(
            {
                "project_id": pid,
                "mode_id": mid,
                "activity_id": aid,
                "name": name,
                "duration": str(dur),
                "premium_per_day_aed": aed(per_day),
                "fixed_cost_aed": aed(fixed),
                "approved": "true" if approved else "false",
            }
        )
        for rid, u in (alloc or {}).items():
            t["allocations"].append({"project_id": pid, "activity_id": aid, "mode_id": mid, "resource_id": rid, "units": str(u)})

    for aid, a in acts.items():
        d0 = a.dur
        if aid.startswith("S") and aid.endswith("F"):
            mode(aid, "XF", "Second formwork set with extended shift", d0 - 1, 2600, 9000)
        elif aid.startswith("B"):
            mode(aid, "2G", "Second blockwork gang", max(1, d0 - 2), 2100, 0, {"CR-BLOCK": 2})
        elif aid.startswith(("ME", "MP")):
            mode(aid, "OT", "Overtime shifts (approved hours)", d0 - 1, 1800, 0)
        elif aid.startswith("C") and "Z" in aid:
            mode(aid, "DS", "Double shift drylining", max(1, d0 - 3), 3200, 4000, {"CR-DRY": 2})
        elif aid.startswith("W"):
            mode(aid, "2C", "Additional finishing crew", max(1, d0 - 3), 2400, 0, {"CR-FIN": 2})
        elif aid.startswith("J"):
            mode(aid, "OT", "Overtime shifts (approved hours)", d0 - 1, 1600, 0)
        elif aid.startswith("M2"):
            mode(aid, "OT", "Overtime shifts (approved hours)", max(1, d0 - 2), 3500, 0)
        elif aid.startswith("F") and "Z" in aid:
            mode(aid, "CR", "Crane-hoisted panel installation", max(1, d0 - 5), 1500, 6000, {"EQ-CRANE": 1})
            mode(aid, "MC", "Second mast climber platform", max(1, d0 - 4), 2200, 12000, {"EQ-MAST": 2})
        elif aid.startswith("E") and "I" in aid:
            mode(aid, "2T", "Second lift installation team", max(1, d0 - 6), 2600, 15000, {"CR-LIFT": 2})
        elif aid == "K0110":
            mode(aid, "PT", "Parallel balancing teams", d0 - 3, 4500, 8000, {"CR-COMM": 2})
        elif aid == "K0120":
            mode(aid, "PT", "Parallel fire alarm test teams", d0 - 3, 5200, 9000, {"CR-COMM": 2})
        elif aid == "K0130":
            mode(aid, "OT", "Overtime integration shifts", d0 - 2, 3000, 0)
        elif aid == "K0150":
            mode(aid, "XT", "Extra snagging teams", d0 - 3, 3800, 5000, {"CR-FIN": 2})
        elif aid.startswith("R") and aid.endswith("PC"):
            mode(aid, "OT", "Overtime shifts (approved hours)", d0 - 2, 2800, 0)
        elif aid.startswith("MT"):
            mode(aid, "OT", "Weekend testing (unapproved by client)", d0 - 2, 2000, 0, approved=False)

    def res_opt(oid: str, rid: str, units: int, start: date, days: int, mob: float, rate: float, desc: str) -> None:
        start = max(start, status)
        t["resource_options"].append(
            {
                "project_id": pid,
                "option_id": oid,
                "resource_id": rid,
                "extra_units": str(units),
                "window_start": iso(start),
                "window_end": iso(start + timedelta(days=days - 1)),
                "mobilisation_aed": aed(mob),
                "daily_rate_aed": aed(rate),
                "description": desc,
                "approved": "true",
            }
        )

    fin_first = min((sim.start[a] for a in acts if a.startswith("W")), default=status)
    res_opt("RO-FIN-1", "CR-FIN", 2, fin_first, 120, 18000, 900, "Hire two additional finishing crews (labour supply subcontract)")
    dry_first = min((sim.start[a] for a in acts if a.startswith("C") and "Z" in a), default=status)
    res_opt("RO-DRY-1", "CR-DRY", 1, dry_first, 90, 12000, 700, "Additional drylining crew")
    blk_first = min((sim.start[a] for a in acts if a.startswith("B") and sim.start[a] >= status), default=status)
    res_opt("RO-BLK-1", "CR-BLOCK", 1, blk_first, 90, 8000, 450, "Additional blockwork gang")
    mast_first = min((sim.start[a] for a in acts if a.startswith("F") and "Z" in a and sim.start[a] >= status), default=status)
    res_opt("RO-MAST-1", "EQ-MAST", 1, mast_first, 100, 25000, 650, "Rent a second mast climbing platform")
    comm_first = sim.start["K0110"]
    res_opt("RO-COMM-1", "CR-COMM", 1, comm_first - timedelta(days=30), 75, 15000, 1200, "Second commissioning team (specialist subcontract)")
    lift_first = min(sim.start[a] for a in acts if a.startswith("E") and "I" in a)
    res_opt("RO-LIFT-1", "CR-LIFT", 1, lift_first - timedelta(days=20), 70, 20000, 1100, "Second lift installation team from supplier")

    # progress records at the status date with quantity evidence
    n = 0
    for aid in b.order:
        a = acts[aid]
        s, f = sim.start[aid], sim.finish[aid]
        if s >= status:
            continue
        n += 1
        cal = cals[a.cal]
        done = f <= status
        qty_total = float(max(1, a.dur) * 10)
        if done:
            last_day = f - timedelta(days=1) if (base_dur[aid] + over.get(aid, 0)) else f
            rec = {"actual_start": iso(s), "actual_finish": iso(last_day), "remaining_duration": "0", "percent_complete": "100", "quantity_done": f"{qty_total:.0f}"}
        else:
            remaining = cal.count(status, f)
            total = cal.count(s, f)
            pct = round(100.0 * (total - remaining) / max(1, total), 1)
            rec = {"actual_start": iso(s), "actual_finish": "", "remaining_duration": str(remaining), "percent_complete": str(pct), "quantity_done": f"{qty_total * pct / 100:.0f}"}
        t["progress"].append(
            {
                "project_id": pid,
                "record_id": f"PR-{n:04d}",
                "activity_id": aid,
                "record_date": iso(min(status, f if done else status)),
                **rec,
                "quantity_total": f"{qty_total:.0f}",
                "quantity_unit": "work-unit",
                "evidence_id": f"EV-DPR-{n:04d}",
            }
        )

    for cid, aid, dlt, desc in changes:
        t["approved_changes"].append(
            {
                "project_id": pid,
                "change_id": cid,
                "activity_id": aid,
                "duration_delta": str(dlt),
                "approved_on": iso(status - timedelta(days=12)),
                "evidence_id": f"EV-{cid}",
                "description": desc,
            }
        )
        row = next(r for r in t["activities"] if r["activity_id"] == aid)
        row["duration"] = str(int(row["duration"]))  # change is applied by the engine, not baked in

    for o in orders:
        oid = o["order_id"]
        revised = o["revised_eta"] != o["baseline_eta"]
        t["orders"].append(
            {
                "project_id": pid,
                "order_id": oid,
                "item": o["item"],
                "supplier": o["supplier"],
                "quantity": str(o["quantity"]),
                "unit": o["unit"],
                "order_date": iso(o["order_date"]),
                "supplier_lead_days": str(o["lead"]),
                "baseline_eta": iso(o["baseline_eta"]),
                "revised_eta": iso(o["revised_eta"]),
                "revision_date": iso(status - timedelta(days=9)) if revised else "",
                "eta_confidence": "supplier_estimate" if revised else "confirmed",
                "evidence_id": f"EV-{oid}-ETA",
            }
        )
        t["delivery_options"].append(
            {"project_id": pid, "option_id": f"{oid}-STD", "order_id": oid, "name": "Committed delivery schedule", "charge_aed": "0.00", "is_default": "true", "approved": "true"}
        )
        for i, (dt, q) in enumerate(_deliveries(o, "revised"), start=1):
            t["deliveries"].append(
                {"project_id": pid, "delivery_id": f"{oid}-STD-{i}", "order_id": oid, "option_id": f"{oid}-STD", "planned_date": iso(dt), "quantity": str(q), "unit": o["unit"]}
            )
        if oid.startswith(("PO-LIFT", "PO-FAC")):
            gain = 10 if oid.startswith("PO-LIFT") else 8
            charge = 46000 if oid.startswith("PO-LIFT") else 38000
            t["delivery_options"].append(
                {
                    "project_id": pid,
                    "option_id": f"{oid}-EXP",
                    "order_id": oid,
                    "name": "Expedited freight for remaining items",
                    "charge_aed": aed(charge),
                    "is_default": "false",
                    "approved": "true",
                }
            )
            rows = _deliveries(o, "revised")
            for i, (dt, q) in enumerate(rows, start=1):
                new = dt - timedelta(days=gain) if (i > 1 or not oid.startswith("PO-LIFT")) and dt - timedelta(days=gain) > status else dt
                t["deliveries"].append(
                    {
                        "project_id": pid,
                        "delivery_id": f"{oid}-EXP-{i}",
                        "order_id": oid,
                        "option_id": f"{oid}-EXP",
                        "planned_date": iso(max(new, status + timedelta(days=1))),
                        "quantity": str(q),
                        "unit": o["unit"],
                    }
                )
    for oid, aid, qty, seq in links:
        t["material_links"].append({"project_id": pid, "order_id": oid, "activity_id": aid, "quantity_required": str(qty), "sequence": str(seq)})

    roles = {"inspection": "Third-party inspection engineer (fictional)", "safety": "Site HSE manager (fictional)"}
    g = 0
    for aid in b.order:
        a = acts[aid]
        if a.kind != "gate":
            continue
        g += 1
        passed = sim.finish[aid] <= status
        kind = "safety" if a.trade == "safety" or ("safety" in a.name.lower() and "life" not in a.name.lower()) else "inspection"
        t["gates"].append(
            {
                "project_id": pid,
                "gate_id": f"GT-{aid}",
                "activity_id": aid,
                "name": a.name,
                "kind": kind,
                "responsible_role": roles[kind],
                "status": "passed" if passed else "pending",
                "evidence_id": f"EV-GT-{g:03d}",
                "earliest_review_slot": "" if passed else iso(gate_slots.get(aid, status)),
                "baseline_slot": iso(baseline.start[aid]),
            }
        )

    # approved resequencing: snagging may follow fire alarm testing instead of the authority inspection
    dep = next(r for r in t["dependencies"] if r["predecessor_id"] == "G0140" and r["successor_id"] == "K0150")
    t["resequence_options"].append(
        {
            "project_id": pid,
            "option_id": "RS-SNAG",
            "name": "Snagging after fire alarm testing",
            "fixed_cost_aed": aed(14000),
            "description": "Start snagging once fire alarm testing completes; handover still waits for the authority inspection",
            "approved": "true",
        }
    )
    t["resequence_links"].append(
        {"project_id": pid, "option_id": "RS-SNAG", "replaces_dependency_id": dep["dependency_id"], "predecessor_id": "K0120", "successor_id": "K0150", "lag_days": "0"}
    )
    t["dependencies"].append({"project_id": pid, "dependency_id": f"D{b.dep_counter + 1:04d}", "predecessor_id": "G0140", "successor_id": "K0160", "type": "FS", "lag_days": "0"})

    contract_value = 1000 * len(acts) * 1800
    t["costs"] += [
        {
            "project_id": pid,
            "item_id": "C-BASE",
            "category": "baseline",
            "amount_aed": aed(contract_value),
            "basis": "lump sum",
            "description": "Baseline construction budget",
            "effective_date": iso(cfg.baseline_start),
        },
        {
            "project_id": pid,
            "item_id": "C-COMMIT",
            "category": "commitment",
            "amount_aed": aed(contract_value * 0.62),
            "basis": "subcontracts and purchase orders",
            "description": "Committed cost to date",
            "effective_date": iso(status),
        },
        {
            "project_id": pid,
            "item_id": "C-REC-01",
            "category": "budget_revision",
            "amount_aed": aed(250000),
            "basis": "acceleration allowance",
            "description": "Approved recovery budget",
            "effective_date": iso(status - timedelta(days=3)),
        },
    ]
    return t


PROJECTS = [
    Config(
        "PRJ-HAR-01", "Harbour Crest Residences (fictional)", 20260611, date(2026, 2, 23), floors=18, zones=3, target_delay_days=18, status_fraction=0.56, structure_overrun=0.14
    ),
    Config(
        "PRJ-OAS-02",
        "Oasis Gate Apartments (fictional)",
        20260712,
        date(2026, 3, 9),
        floors=17,
        zones=3,
        working_weekdays=(0, 1, 2, 3, 4),
        nonworking_days=8,
        status_fraction=0.5,
        structure_overrun=0.15,
    ),
    Config(
        "PRJ-DUN-03",
        "Dune View Heights (fictional)",
        20260813,
        date(2025, 12, 1),
        floors=20,
        zones=4,
        working_weekdays=(0, 1, 2, 3, 4, 5, 6),
        authority_weekdays=(0, 1, 2, 3, 4),
        nonworking_days=10,
        status_fraction=0.6,
        structure_overrun=0.3,
    ),
    Config(
        "PRJ-PAL-04", "Palm Terrace Residences (fictional)", 20260914, date(2026, 3, 2), floors=16, zones=2, status_fraction=0.45, structure_overrun=0.18, elevator_float_days=2
    ),
    Config(
        "PRJ-TWN-05",
        "Twin Sails Towers (fictional, held out)",
        20261015,
        date(2026, 3, 2),
        floors=10,
        zones=2,
        towers=2,
        working_weekdays=(0, 1, 2, 3, 5),
        authority_weekdays=(0, 1, 2, 3),
        nonworking_days=5,
        status_fraction=0.52,
        structure_overrun=0.25,
        held_out=True,
    ),
]


def main() -> None:
    ap = argparse.ArgumentParser(description="Generate fictional project datasets")
    ap.add_argument("--out", type=Path, default=Path("data/generated"))
    ap.add_argument("--only", default="")
    args = ap.parse_args()
    for cfg in PROJECTS:
        if args.only and cfg.project_id != args.only:
            continue
        tables = generate(cfg)
        folder = args.out / cfg.project_id
        write_csv_folder(tables, folder)
        print(f"{cfg.project_id}: {len(tables['activities'])} activities -> {folder}")


if __name__ == "__main__":
    main()

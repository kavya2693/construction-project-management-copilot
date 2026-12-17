"""Tiny recovery problems small enough to solve by brute force.

The enumerator below shares no code with the optimiser: it tries every mode
choice and every integer start vector and keeps the best plans.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

START = date(2027, 1, 4)


@dataclass(frozen=True)
class TinyAct:
    aid: str
    duration: int
    crew: int = 0  # units of the single shared crew


@dataclass(frozen=True)
class TinyMode:
    mode_id: str
    aid: str
    duration: int
    premium_aed: int
    fixed_aed: int = 0


@dataclass(frozen=True)
class Tiny:
    name: str
    acts: tuple[TinyAct, ...]
    links: tuple[tuple[str, str, int], ...]
    modes: tuple[TinyMode, ...]
    crew_capacity: int
    contract_offset: int
    budget_aed: int


INSTANCES = [
    Tiny(
        "tiny-serial-crew",
        (TinyAct("S", 0), TinyAct("A", 4, 1), TinyAct("B", 3, 1), TinyAct("C", 3), TinyAct("D", 2), TinyAct("F", 0)),
        (("S", "A", 0), ("S", "B", 0), ("A", "C", 0), ("B", "C", 1), ("C", "D", 0), ("D", "F", 0)),
        (TinyMode("M-A-FAST", "A", 2, 1000, 500), TinyMode("M-B-FAST", "B", 1, 2000), TinyMode("M-C-FAST", "C", 2, 1500)),
        1,
        9,
        6000,
    ),
    Tiny(
        "tiny-parallel-paths",
        (TinyAct("S", 0), TinyAct("A", 5), TinyAct("B", 4, 1), TinyAct("C", 4, 1), TinyAct("D", 3), TinyAct("F", 0)),
        (("S", "A", 0), ("S", "B", 0), ("B", "C", 0), ("A", "D", 2), ("C", "D", 0), ("D", "F", 0)),
        (TinyMode("M-A-FAST", "A", 3, 800), TinyMode("M-B-FAST", "B", 2, 1500, 1000), TinyMode("M-C-FAST", "C", 3, 900), TinyMode("M-D-FAST", "D", 2, 2500)),
        1,
        8,
        5000,
    ),
]


def tables(t: Tiny) -> dict[str, list[dict[str, str]]]:
    pid = f"PRJ-{t.name.upper()}"
    contract = START + timedelta(days=t.contract_offset)
    acts = []
    for a in t.acts:
        kind = "milestone" if a.duration == 0 else "task"
        acts.append(
            {
                "project_id": pid,
                "activity_id": a.aid,
                "wbs": "1",
                "name": f"Tiny {a.aid}",
                "kind": kind,
                "calendar_id": "CAL-7",
                "baseline_duration": str(a.duration),
                "duration": str(a.duration),
                "baseline_start": "",
                "baseline_finish": "",
                "trade": "",
                "zone": "",
            }
        )
    deps = [{"project_id": pid, "dependency_id": f"D{i}", "predecessor_id": p, "successor_id": s, "type": "FS", "lag_days": str(lag)} for i, (p, s, lag) in enumerate(t.links)]
    modes = [
        {
            "project_id": pid,
            "mode_id": m.mode_id,
            "activity_id": m.aid,
            "name": "faster method",
            "duration": str(m.duration),
            "premium_per_day_aed": f"{m.premium_aed}.00",
            "fixed_cost_aed": f"{m.fixed_aed}.00",
            "approved": "true",
        }
        for m in t.modes
    ]
    allocs = [{"project_id": pid, "activity_id": a.aid, "mode_id": "NORMAL", "resource_id": "CREW", "units": str(a.crew)} for a in t.acts if a.crew]
    allocs += [
        {"project_id": pid, "activity_id": m.aid, "mode_id": m.mode_id, "resource_id": "CREW", "units": str(next(a for a in t.acts if a.aid == m.aid).crew)}
        for m in t.modes
        if next(a for a in t.acts if a.aid == m.aid).crew
    ]
    return {
        "projects": [
            {
                "project_id": pid,
                "name": f"{t.name} (fictional)",
                "timezone": "Asia/Dubai",
                "status_date": START.isoformat(),
                "baseline_start": START.isoformat(),
                "contract_completion": contract.isoformat(),
                "calendar_id": "CAL-7",
                "finish_activity_id": "F",
                "currency": "AED",
                "duration_unit": "working_day",
                "synthetic": "true",
            }
        ],
        "calendars": [{"project_id": pid, "calendar_id": "CAL-7", "name": "Seven-day", "working_weekdays": "Mon,Tue,Wed,Thu,Fri,Sat,Sun"}],
        "activities": acts,
        "dependencies": deps,
        "activity_modes": modes,
        "resources": [
            {
                "project_id": pid,
                "resource_id": "CREW",
                "name": "Shared crew",
                "kind": "crew",
                "skill": "general",
                "capacity": str(t.crew_capacity),
                "calendar_id": "CAL-7",
                "subcontractor": "",
                "available_from": "",
                "available_to": "",
            }
        ],
        "allocations": allocs,
        "progress": [],
        "costs": [
            {
                "project_id": pid,
                "item_id": "C-REC",
                "category": "budget_revision",
                "amount_aed": f"{t.budget_aed}.00",
                "basis": "allowance",
                "description": "Recovery budget",
                "effective_date": START.isoformat(),
            }
        ],
    }


def enumerate_plans(t: Tiny, horizon: int = 24) -> list[tuple[int, int]]:
    """Every (finish, cost) pair reachable by some feasible plan, by brute force."""
    order = [a.aid for a in t.acts]
    by_id = {a.aid: a for a in t.acts}
    options: dict[str, list[tuple[int, int]]] = {a.aid: [(a.duration, 0)] for a in t.acts}
    for m in t.modes:
        options[m.aid].append((m.duration, m.premium_aed * m.duration + m.fixed_aed))
    results: set[tuple[int, int]] = set()
    choice_lists = [options[a] for a in order]
    movable = [a for a in order if a != "S"]
    for choice in itertools.product(*choice_lists):
        dur = {a: c[0] for a, c in zip(order, choice, strict=True)}
        cost = sum(c[1] for c in choice)
        best_finish = None
        # milestone S fixed at 0; F placed at its earliest feasible time, so only tasks are enumerated
        tasks = [a for a in movable if a != "F"]
        for starts in itertools.product(range(horizon), repeat=len(tasks)):
            st = {"S": 0, **dict(zip(tasks, starts, strict=True))}
            ok = True
            for p, s, lag in t.links:
                if s == "F":
                    continue
                if st[s] < st[p] + dur[p] + lag:
                    ok = False
                    break
            if not ok:
                continue
            for d in range(horizon + 10):
                use = sum(by_id[a].crew for a in tasks if by_id[a].crew and st[a] <= d < st[a] + dur[a])
                if use > t.crew_capacity:
                    ok = False
                    break
            if not ok:
                continue
            fin = max(st[p] + dur[p] + lag for p, s, lag in t.links if s == "F")
            if best_finish is None or fin < best_finish:
                best_finish = fin
        if best_finish is not None:
            # a plan with these modes can finish at best_finish or any later day
            results.add((best_finish, cost))
    return sorted(results)


def answers(t: Tiny) -> dict[str, Any]:
    plans = enumerate_plans(t)
    unchanged = min(f for f, c in plans if c == 0)
    out: dict[str, Any] = {"unchanged_finish_offset": unchanged, "budget_aed": t.budget_aed, "targets": {}}
    for target in range(1, unchanged + 1):
        feasible = [c for f, c in plans if unchanged - f >= target]
        within = [c for c in feasible if c <= t.budget_aed]
        out["targets"][str(target)] = {"min_cost_aed": min(within) if within else None, "min_cost_uncapped_aed": min(feasible) if feasible else None}
    within_budget = [unchanged - f for f, c in plans if c <= t.budget_aed]
    out["max_recovery_within_budget"] = max(within_budget)
    return out

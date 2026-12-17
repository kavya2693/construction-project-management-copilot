"""Precedence-only critical path analysis on NetworkX (forward/backward pass at the status date)."""

from __future__ import annotations

from dataclasses import dataclass, field

import networkx as nx

from pmcopilot.inputs import (
    COMPLETED,
    IN_PROGRESS,
    NORMAL,
    Link,
    ScheduleInputs,
    release_for,
)

SUPPORTED_RELATIONSHIPS = {"FS"}
MAX_PATHS = 50


class ScheduleError(ValueError):
    """Input cannot be scheduled (cycle, missing activity, unsupported relationship)."""


@dataclass
class ActivityTimes:
    activity_id: str
    early_start: int
    early_finish: int
    late_start: int
    late_finish: int
    total_float: int  # working days on the activity calendar
    state: str
    mode_id: str
    driven_by: list[str] = field(default_factory=list)  # driving predecessors or constraint labels

    @property
    def critical(self) -> bool:
        return self.total_float <= 0 and self.state != COMPLETED


@dataclass
class CpmResult:
    times: dict[str, ActivityTimes]
    finish_index: int
    critical_paths: list[list[str]]
    paths_truncated: bool
    near_critical: list[str]
    active_links: list[Link]

    def critical_ids(self) -> set[str]:
        return {a for a, t in self.times.items() if t.critical}


def active_links(inputs: ScheduleInputs, resequence: set[str] | frozenset[str] = frozenset()) -> list[Link]:
    replaced: set[str] = set()
    extra: list[Link] = []
    for opt in resequence:
        replaced |= inputs.replaced.get(opt, set())
        extra.extend(inputs.alt_links.get(opt, []))
    return [lk for lk in inputs.links if lk.dependency_id not in replaced] + extra


def build_graph(inputs: ScheduleInputs, links: list[Link]) -> nx.DiGraph:
    g: nx.DiGraph = nx.DiGraph()
    g.add_nodes_from(inputs.acts)
    for lk in links:
        if lk.predecessor_id not in inputs.acts or lk.successor_id not in inputs.acts:
            raise ScheduleError(f"link {lk.dependency_id} references a missing activity")
        # keep the binding (largest) lag for parallel links between the same pair
        if g.has_edge(lk.predecessor_id, lk.successor_id) and lk.lag_days <= g.edges[lk.predecessor_id, lk.successor_id]["lag"]:
            continue
        g.add_edge(lk.predecessor_id, lk.successor_id, lag=lk.lag_days, link=lk.dependency_id)
    if not nx.is_directed_acyclic_graph(g):
        cycle = nx.find_cycle(g)
        raise ScheduleError("dependency cycle: " + " -> ".join(u for u, _ in cycle))
    return g


def run_cpm(
    inputs: ScheduleInputs,
    modes: dict[str, str] | None = None,
    delivery: dict[str, str] | None = None,
    resequence: set[str] | frozenset[str] = frozenset(),
    near_critical_days: int = 5,
    ignore_releases: bool = False,
) -> CpmResult:
    modes = modes or {}
    links = active_links(inputs, resequence)
    g = build_graph(inputs, links)
    order = list(nx.topological_sort(g))

    es: dict[str, int] = {}
    ef: dict[str, int] = {}
    driven: dict[str, list[str]] = {}
    used_mode: dict[str, str] = {}
    for aid in order:
        a = inputs.acts[aid]
        cal = a.calendar
        if a.state == COMPLETED:
            assert a.fixed_start is not None and a.fixed_finish is not None
            es[aid], ef[aid] = a.fixed_start, a.fixed_finish
            driven[aid] = ["actual"]
            used_mode[aid] = NORMAL
            continue
        if a.state == IN_PROGRESS:
            assert a.fixed_start is not None and a.fixed_finish is not None
            es[aid], ef[aid] = a.fixed_start, a.fixed_finish
            driven[aid] = ["actual start, remaining duration"]
            used_mode[aid] = NORMAL
            continue
        mode = modes.get(aid, NORMAL)
        if mode not in a.durations:
            raise ScheduleError(f"mode {mode} not available for {aid}")
        used_mode[aid] = mode
        candidates: list[tuple[int, str]] = [(a.min_start, "status date or gate slot")]
        if not ignore_releases:
            rel = release_for(inputs, aid, delivery)
            if rel is None:
                raise ScheduleError(f"{aid} has insufficient material deliveries")
            if rel:
                candidates.append((rel, "material delivery"))
        for p in g.predecessors(aid):
            candidates.append((ef[p] + g.edges[p, aid]["lag"], p))
        earliest = cal.roll_forward(max(c for c, _ in candidates))
        es[aid] = earliest
        ef[aid] = cal.finish_for(earliest, a.durations[mode])
        driven[aid] = [label for c, label in candidates if cal.roll_forward(c) == earliest]

    finish_index = ef[inputs.finish_id]
    lf: dict[str, int] = {}
    ls: dict[str, int] = {}
    for aid in reversed(order):
        a = inputs.acts[aid]
        cal = a.calendar
        succ = list(g.successors(aid))
        bound = min((ls[s] - g.edges[aid, s]["lag"] for s in succ), default=finish_index)
        if aid == inputs.finish_id:
            bound = finish_index
        duration = a.durations.get(used_mode[aid], 0)
        if a.state == COMPLETED:
            lf[aid], ls[aid] = ef[aid], es[aid]
            continue
        if a.state == IN_PROGRESS:
            lf[aid] = bound
            ls[aid] = es[aid]
            continue
        late_start = cal.latest_start(bound, duration)
        ls[aid] = late_start
        lf[aid] = cal.finish_for(late_start, duration)

    times: dict[str, ActivityTimes] = {}
    for aid in order:
        a = inputs.acts[aid]
        cal = a.calendar
        if a.state == COMPLETED:
            tf = 0
        elif a.state == IN_PROGRESS:
            tf = cal.working_days_between(ef[aid], lf[aid]) if lf[aid] >= ef[aid] else -cal.working_days_between(lf[aid], ef[aid])
        else:
            tf = cal.working_days_between(es[aid], ls[aid]) if ls[aid] >= es[aid] else -cal.working_days_between(ls[aid], es[aid])
        times[aid] = ActivityTimes(aid, es[aid], ef[aid], ls[aid], lf[aid], tf, a.state, used_mode[aid], driven[aid])

    paths, truncated = _critical_paths(g, times, inputs.finish_id)
    near = sorted(
        (aid for aid, t in times.items() if t.state != COMPLETED and 0 < t.total_float <= near_critical_days),
        key=lambda x: (times[x].total_float, times[x].early_start),
    )
    return CpmResult(times, finish_index, paths, truncated, near, links)


def _critical_paths(g: nx.DiGraph, times: dict[str, ActivityTimes], finish_id: str) -> tuple[list[list[str]], bool]:
    """All driving chains of zero-float activities that end at the finish milestone.

    A link is driving when it set the successor's early start. Ties between
    parallel driving predecessors produce separate paths.
    """
    paths: list[list[str]] = []
    truncated = False

    def walk(node: str, suffix: list[str]) -> None:
        nonlocal truncated
        if len(paths) >= MAX_PATHS:
            truncated = True
            return
        t = times[node]
        preds = [p for p in t.driven_by if p in times and g.has_edge(p, node) and times[p].critical]
        if not preds:
            paths.append([node, *suffix])
            return
        for p in sorted(preds):
            walk(p, [node, *suffix])

    if times[finish_id].critical:
        walk(finish_id, [])
    return paths, truncated

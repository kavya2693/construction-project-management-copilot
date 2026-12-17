"""Resource-constrained recovery optimisation with OR-Tools CP-SAT.

Decision variables are limited to approved alternatives recorded in the data:
activity modes, temporary resource additions, delivery options and resequencing
alternatives. Dependencies are never dropped; a resequencing option swaps a
recorded link for its approved replacement.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import networkx as nx
from ortools.sat.python import cp_model

from pmcopilot.cpm import ScheduleError, active_links, build_graph
from pmcopilot.inputs import COMPLETED, IN_PROGRESS, NORMAL, ScheduleInputs

SOLVER_VERSION = "ortools-cpsat"


class SolveStatus(StrEnum):
    OPTIMAL = "optimal"
    FEASIBLE = "feasible"
    INFEASIBLE = "infeasible"
    INVALID_INPUT = "invalid_input"
    UNKNOWN = "unknown"  # time limit reached without proof either way


class Objective(StrEnum):
    UNCHANGED = "unchanged"
    MIN_COST_FOR_TARGET = "min_cost_for_target"
    MAX_RECOVERY = "max_recovery"


@dataclass(frozen=True)
class SolveRequest:
    objective: Objective
    target_finish: int | None = None  # latest allowed finish index
    budget_fils: int | None = None  # None = uncapped
    time_limit_s: float = 20.0
    workers: int = 8
    # constraint groups that may be switched off for isolated sensitivity runs
    relax: frozenset[str] = frozenset()
    seed: int = 7
    # latest finish any plan may have; scenario objectives pass the unchanged finish
    finish_bound: int | None = None


@dataclass
class Plan:
    starts: dict[str, int]
    finishes: dict[str, int]
    modes: dict[str, str]
    resource_options: list[str]
    delivery: dict[str, str]
    resequence: list[str]
    finish_index: int
    cost_fils: int


@dataclass
class SolveResult:
    status: SolveStatus
    objective: Objective
    plan: Plan | None
    objective_value: float | None
    best_bound: float | None
    wall_time_s: float
    time_limit_s: float
    stages: list[dict[str, object]] = field(default_factory=list)
    message: str = ""

    @property
    def secondary_proven(self) -> bool:
        """True when the tie-break objective (cost or finish) was also solved to optimality."""
        return any(st.get("stage") == "secondary" and st.get("status") == "optimal" for st in self.stages)

    def metadata(self) -> dict[str, object]:
        return {
            "solver": SOLVER_VERSION,
            "status": self.status.value,
            "objective": self.objective.value,
            "objective_value": self.objective_value,
            "best_bound": self.best_bound,
            "wall_time_s": round(self.wall_time_s, 3),
            "time_limit_s": self.time_limit_s,
            "stages": self.stages,
            "secondary_proven": self.secondary_proven,
        }


def _map_status(code: Any) -> SolveStatus:
    return {
        cp_model.OPTIMAL: SolveStatus.OPTIMAL,
        cp_model.FEASIBLE: SolveStatus.FEASIBLE,
        cp_model.INFEASIBLE: SolveStatus.INFEASIBLE,
        cp_model.MODEL_INVALID: SolveStatus.INVALID_INPUT,
    }.get(code, SolveStatus.UNKNOWN)


class RecoveryModel:
    """One CP-SAT model; objectives are applied in lexicographic stages."""

    def __init__(self, inputs: ScheduleInputs, req: SolveRequest, hint: dict[str, int] | None = None, hint_plan: Plan | None = None) -> None:
        self.inputs = inputs
        self.req = req
        self.m = cp_model.CpModel()
        self.hint = dict(hint or {})
        self.hint_plan = hint_plan
        if hint_plan is not None:
            self.hint.update(hint_plan.starts)
        bound = req.finish_bound if req.finish_bound is not None else self._horizon()
        if req.target_finish is not None:
            bound = min(bound, req.target_finish)
        self.horizon = bound
        self.lb, self.ub = start_bounds(inputs, req.relax, self.horizon)
        self.proved_infeasible = any(self.ub[a] < self.lb[a] for a in self.lb)
        self.start: dict[str, cp_model.IntVar | int] = {}
        self.end: dict[str, cp_model.IntVar | int] = {}
        self.mode_lits: dict[str, dict[str, cp_model.IntVar]] = {}
        self.res_lits: dict[str, cp_model.IntVar] = {}
        self.del_lits: dict[str, dict[str, cp_model.IntVar]] = {}
        self.seq_lits: dict[str, cp_model.IntVar] = {}
        self.cost_terms: list[tuple[cp_model.IntVar, int]] = []
        self._build()

    def _horizon(self) -> int:
        longest = sum(max(a.durations.values(), default=0) for a in self.inputs.acts.values())
        base = max([self.inputs.status_index, self.inputs.contract_index] + [a.fixed_finish or 0 for a in self.inputs.acts.values()])
        rel = [r for by_opt in self.inputs.releases.values() for table in by_opt.values() for r in table.values() if r is not None]
        span = int(longest * 1.6) + 120
        return max(base, max(rel, default=0)) + span

    def _var_activity(self, aid: str) -> None:
        a = self.inputs.acts[aid]
        cal = a.calendar
        name = aid
        if a.state in (COMPLETED, IN_PROGRESS):
            assert a.fixed_start is not None and a.fixed_finish is not None
            self.start[aid], self.end[aid] = a.fixed_start, a.fixed_finish
            return
        lo, hi = self.lb[aid], self.ub[aid]
        days = cal.working_indices(lo, hi + 1)
        if not days:
            days = [lo]  # empty window is already recorded as a proof of infeasibility
        s = self.m.new_int_var_from_domain(cp_model.Domain.from_values(days), f"s_{name}")
        mn = min(a.durations.values())
        mx = max(a.durations.values())
        e = self.m.new_int_var(cal.finish_for(days[0], mn), cal.finish_for(days[-1], mx), f"e_{name}")
        self.start[aid], self.end[aid] = s, e
        if aid in self.hint:
            self.m.add_hint(s, self.hint[aid])
        idx = None
        if len(days) > 1:
            idx = self.m.new_int_var(0, len(days) - 1, f"ix_{name}")
            self.m.add_element(idx, days, s)
        lits: dict[str, cp_model.IntVar] = {}
        for mode_id, dur in a.durations.items():
            lit = self.m.new_bool_var(f"mode_{name}_{mode_id}")
            lits[mode_id] = lit
            if dur == 0:
                self.m.add(e == s).only_enforce_if(lit)
                continue
            table = [cal.finish_for(i, dur) for i in days]
            if idx is None:
                self.m.add(e == table[0]).only_enforce_if(lit)
                continue
            em = self.m.new_int_var(min(table), max(table), f"em_{name}_{mode_id}")
            self.m.add_element(idx, table, em)
            self.m.add(e == em).only_enforce_if(lit)
        self.m.add_exactly_one(lits.values())
        self.mode_lits[aid] = lits
        for mode_id, lit in lits.items():
            if mode_id == NORMAL:
                continue
            mode = next(md for md in self.inputs.data.modes if md.mode_id == mode_id)
            cost = mode.premium_per_day_fils * a.durations[mode_id] + mode.fixed_fils
            self.cost_terms.append((lit, cost))
        if self.req.objective == Objective.UNCHANGED:
            self.m.add(lits[NORMAL] == 1)

    def _build(self) -> None:
        inp = self.inputs
        data = inp.data
        for aid in inp.acts:
            self._var_activity(aid)

        # resequencing alternatives
        for opt_id in inp.alt_links:
            lit = self.m.new_bool_var(f"seq_{opt_id}")
            self.seq_lits[opt_id] = lit
            opt = next(o for o in data.resequence_options if o.option_id == opt_id)
            self.cost_terms.append((lit, opt.fixed_fils))
            if self.req.objective == Objective.UNCHANGED:
                self.m.add(lit == 0)
        # every combination of chosen alternatives must stay acyclic
        for opt_id in inp.alt_links:
            build_graph(inp, active_links(inp, {opt_id}))
        if len(inp.alt_links) > 1:
            build_graph(inp, active_links(inp, set(inp.alt_links)))

        replaced_by: dict[str, list[str]] = {}
        for opt_id, deps in inp.replaced.items():
            for dep in deps:
                replaced_by.setdefault(dep, []).append(opt_id)
        if "precedence" not in self.req.relax:
            for lk in inp.links:
                cond = [self.seq_lits[o].Not() for o in replaced_by.get(lk.dependency_id, [])]
                ct = self.m.add(self.start[lk.successor_id] >= self.end[lk.predecessor_id] + lk.lag_days)
                if cond:
                    ct.only_enforce_if(cond)
            for opt_id, links in inp.alt_links.items():
                for lk in links:
                    self.m.add(self.start[lk.successor_id] >= self.end[lk.predecessor_id] + lk.lag_days).only_enforce_if(self.seq_lits[opt_id])

        # delivery options and material release dates
        for order_id, by_opt in inp.releases.items():
            lits: dict[str, cp_model.IntVar] = {}
            for opt_id in by_opt:
                lits[opt_id] = self.m.new_bool_var(f"del_{order_id}_{opt_id}")
                dopt = next(o for o in data.delivery_options if o.option_id == opt_id)
                if dopt.charge_fils:
                    self.cost_terms.append((lits[opt_id], dopt.charge_fils))
            if not lits:
                continue
            self.m.add_exactly_one(lits.values())
            self.del_lits[order_id] = lits
            if self.req.objective == Objective.UNCHANGED:
                self.m.add(lits[inp.default_delivery[order_id]] == 1)
            if "materials" in self.req.relax:
                continue
            for opt_id, table in by_opt.items():
                for aid, rel in table.items():
                    if inp.acts[aid].state != "not_started":
                        continue
                    if rel is None:
                        self.m.add_bool_or([lits[opt_id].Not()])
                    else:
                        self.m.add(self.start[aid] >= rel).only_enforce_if(lits[opt_id])

        self._resources()
        if self.hint_plan is not None:
            hp = self.hint_plan
            for aid, lits in self.mode_lits.items():
                chosen = hp.modes.get(aid, NORMAL)
                for mid, lit in lits.items():
                    self.m.add_hint(lit, mid == chosen)
            for oid, lit in self.res_lits.items():
                self.m.add_hint(lit, oid in hp.resource_options)
            for order, lits in self.del_lits.items():
                for oid, lit in lits.items():
                    self.m.add_hint(lit, hp.delivery.get(order, inp.default_delivery.get(order)) == oid)
            for oid, lit in self.seq_lits.items():
                self.m.add_hint(lit, oid in hp.resequence)
            for aid, v in self.end.items():
                if not isinstance(v, int) and aid in hp.finishes:
                    self.m.add_hint(v, hp.finishes[aid])

        self.finish = self.end[inp.finish_id]
        cost_vars = [lit for lit, _ in self.cost_terms]
        coeffs = [c for _, c in self.cost_terms]
        self.cost = cp_model.LinearExpr.weighted_sum(cost_vars, coeffs) if cost_vars else 0
        if self.req.budget_fils is not None and "budget" not in self.req.relax:
            self.m.add(self.cost <= self.req.budget_fils)
        if self.req.target_finish is not None:
            self.m.add(self.finish <= self.req.target_finish)

    def _resources(self) -> None:
        if "resources" in self.req.relax:
            return
        inp = self.inputs
        data = inp.data
        status = inp.status_index
        by_res: dict[str, dict[str, dict[str, int]]] = {}  # resource -> activity -> mode -> units
        for al in data.allocations:
            by_res.setdefault(al.resource_id, {}).setdefault(al.activity_id, {})[al.mode_id] = al.units
        for rid, res in data.resources.items():
            intervals: list[cp_model.IntervalVar] = []
            demands: list[int] = []
            uses = by_res.get(rid, {})
            for aid, per_mode in uses.items():
                a = inp.acts[aid]
                if a.state == COMPLETED:
                    continue
                if a.state == IN_PROGRESS:
                    units = per_mode.get(NORMAL, 0)
                    s0 = max(status, a.fixed_start or status)
                    e0 = a.fixed_finish or s0
                    if units and e0 > s0:
                        intervals.append(self.m.new_fixed_size_interval_var(s0, e0 - s0, f"ip_{rid}_{aid}"))
                        demands.append(units)
                    continue
                for mode_id, lit in self.mode_lits[aid].items():
                    units = per_mode.get(mode_id, per_mode.get(NORMAL, 0))
                    if not units or a.durations[mode_id] == 0:
                        continue
                    s, e = self.start[aid], self.end[aid]
                    size = self.m.new_int_var(0, self.horizon + 60, f"sz_{rid}_{aid}_{mode_id}")
                    iv = self.m.new_optional_interval_var(s, size, e, lit, f"iv_{rid}_{aid}_{mode_id}")
                    intervals.append(iv)
                    demands.append(units)
                # subcontractor / equipment availability window
                if "windows" not in self.req.relax:
                    if res.available_from is not None:
                        self.m.add(self.start[aid] >= inp.index(res.available_from))
                    if res.available_to is not None:
                        self.m.add(self.end[aid] <= inp.index(res.available_to) + 1)
            if not intervals:
                continue
            extra_total = 0
            for opt in data.resource_options:
                if opt.resource_id != rid or not opt.approved or opt.option_id in inp.overrides.excluded_options:
                    continue
                lit = self.m.new_bool_var(f"res_{opt.option_id}")
                self.res_lits[opt.option_id] = lit
                self.cost_terms.append((lit, opt.cost_fils()))
                if self.req.objective == Objective.UNCHANGED:
                    self.m.add(lit == 0)
                a0, b0 = inp.index(opt.window_start), inp.index(opt.window_end) + 1
                u = opt.extra_units
                extra_total += u
                end_h = self.horizon + 60
                intervals.append(self.m.new_optional_fixed_size_interval_var(0, end_h, lit.Not(), f"blk_{opt.option_id}"))
                demands.append(u)
                if a0 > 0:
                    intervals.append(self.m.new_optional_fixed_size_interval_var(0, a0, lit, f"blka_{opt.option_id}"))
                    demands.append(u)
                if b0 < end_h:
                    intervals.append(self.m.new_optional_fixed_size_interval_var(b0, end_h - b0, lit, f"blkb_{opt.option_id}"))
                    demands.append(u)
            self.m.add_cumulative(intervals, demands, res.capacity + extra_total)

    def _extract(self, solver: cp_model.CpSolver) -> Plan:
        inp = self.inputs
        starts = {a: int(solver.value(v)) if not isinstance(v, int) else v for a, v in self.start.items()}
        finishes = {a: int(solver.value(v)) if not isinstance(v, int) else v for a, v in self.end.items()}
        modes = {}
        for aid, lits in self.mode_lits.items():
            modes[aid] = next(mid for mid, lit in lits.items() if solver.boolean_value(lit))
        for aid in inp.acts:
            modes.setdefault(aid, NORMAL)
        res_opts = sorted(o for o, lit in self.res_lits.items() if solver.boolean_value(lit))
        delivery = {order: next(o for o, lit in lits.items() if solver.boolean_value(lit)) for order, lits in self.del_lits.items()}
        seq = sorted(o for o, lit in self.seq_lits.items() if solver.boolean_value(lit))
        cost = sum(c for lit, c in self.cost_terms if solver.boolean_value(lit))
        return Plan(starts, finishes, modes, res_opts, delivery, seq, finishes[inp.finish_id], cost)

    def _solver(self, limit: float) -> cp_model.CpSolver:
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = max(0.05, limit)
        solver.parameters.num_workers = self.req.workers
        solver.parameters.random_seed = self.req.seed
        return solver

    def solve(self) -> SolveResult:
        req = self.req
        t0 = time.perf_counter()
        stages: list[dict[str, object]] = []
        if self.proved_infeasible:
            stages.append({"stage": "bounds", "status": "infeasible", "detail": "precedence bound exceeds the allowed finish"})
            return SolveResult(
                SolveStatus.INFEASIBLE,
                req.objective,
                None,
                None,
                None,
                time.perf_counter() - t0,
                req.time_limit_s,
                stages,
                "proved by precedence bounds with fastest approved durations",
            )
        if req.objective == Objective.MIN_COST_FOR_TARGET:
            primary, secondary = self.cost, self.finish  # type: ignore[assignment]
        else:
            primary, secondary = self.finish, self.cost  # type: ignore[assignment]
        self.m.minimize(primary)
        # leave time for the tie-break stage so reported costs are not arbitrary
        solver = self._solver(max(1.0, req.time_limit_s * 0.65))
        code = solver.solve(self.m)
        status = _map_status(code)
        stages.append(
            {
                "stage": "primary",
                "status": status.value,
                "objective": solver.objective_value if status in (SolveStatus.OPTIMAL, SolveStatus.FEASIBLE) else None,
                "bound": solver.best_objective_bound if status in (SolveStatus.OPTIMAL, SolveStatus.FEASIBLE) else None,
                "wall_s": round(solver.wall_time, 3),
            }
        )
        if status not in (SolveStatus.OPTIMAL, SolveStatus.FEASIBLE):
            return SolveResult(status, req.objective, None, None, None, time.perf_counter() - t0, req.time_limit_s, stages)
        plan = self._extract(solver)
        obj_value, bound = solver.objective_value, solver.best_objective_bound

        remaining = req.time_limit_s - (time.perf_counter() - t0)
        if remaining > 0.5:
            self._hint(solver)
            self.m.add(primary <= round(obj_value))
            self.m.minimize(secondary)
            s2 = self._solver(remaining)
            c2 = _map_status(s2.solve(self.m))
            stages.append({"stage": "secondary", "status": c2.value, "wall_s": round(s2.wall_time, 3)})
            if c2 in (SolveStatus.OPTIMAL, SolveStatus.FEASIBLE):
                plan = self._extract(s2)
                self._hint(s2)
                self.m.add(secondary <= round(s2.objective_value))
                # tidy stage: earliest starts so charts do not show arbitrary slack
                remaining = req.time_limit_s - (time.perf_counter() - t0)
                if remaining > 0.5:
                    starts = [v for v in self.start.values() if not isinstance(v, int)]
                    self.m.minimize(sum(starts))
                    s3 = self._solver(min(remaining, 3.0))
                    c3 = _map_status(s3.solve(self.m))
                    stages.append({"stage": "early_start", "status": c3.value, "wall_s": round(s3.wall_time, 3)})
                    if c3 in (SolveStatus.OPTIMAL, SolveStatus.FEASIBLE):
                        plan = self._extract(s3)
        return SolveResult(status, req.objective, plan, obj_value, bound, time.perf_counter() - t0, req.time_limit_s, stages)

    def _hint(self, solver: cp_model.CpSolver) -> None:
        self.m.clear_hints()
        for v in list(self.start.values()) + list(self.end.values()):
            if not isinstance(v, int):
                self.m.add_hint(v, solver.value(v))
        for lits in list(self.mode_lits.values()) + list(self.del_lits.values()):
            for lit in lits.values():
                self.m.add_hint(lit, solver.boolean_value(lit))
        for lit in list(self.res_lits.values()) + list(self.seq_lits.values()):
            self.m.add_hint(lit, solver.boolean_value(lit))


def start_bounds(inputs: ScheduleInputs, relax: frozenset[str], horizon: int) -> tuple[dict[str, int], dict[str, int]]:
    """Valid start-date bounds for unstarted work from a relaxed precedence pass.

    Uses only links present under every resequencing choice, the fastest approved
    durations and the earliest release over delivery options, so no feasible plan
    finishing by ``horizon`` can start an activity outside [lb, ub].
    """
    replaced = set().union(*inputs.replaced.values()) if inputs.replaced else set()
    links = [lk for lk in inputs.links if lk.dependency_id not in replaced]
    g = build_graph(inputs, links)
    order = list(nx.topological_sort(g))
    ef: dict[str, int] = {}
    lb: dict[str, int] = {}
    for aid in order:
        a = inputs.acts[aid]
        if a.state != "not_started":
            ef[aid] = a.fixed_finish if a.fixed_finish is not None else inputs.status_index
            continue
        t = a.min_start if "gate_slots" not in relax else inputs.status_index
        if "materials" not in relax:
            for by_opt in inputs.releases.values():
                vals = [v for tbl in by_opt.values() if (v := tbl.get(aid)) is not None]
                if any(aid in tbl for tbl in by_opt.values()):
                    t = max(t, min(vals)) if vals else max(t, horizon + 1)
        if "precedence" not in relax:
            for p in g.predecessors(aid):
                t = max(t, ef[p] + g.edges[p, aid]["lag"])
        lb[aid] = a.calendar.roll_forward(t)
        ef[aid] = a.calendar.finish_for(lb[aid], min(a.durations.values()))
    ub: dict[str, int] = {}
    ls: dict[str, int] = {}
    for aid in reversed(order):
        a = inputs.acts[aid]
        if a.state != "not_started":
            ls[aid] = a.fixed_start if a.fixed_start is not None else 0
            continue
        bound = horizon
        if "precedence" not in relax:
            for s_ in g.successors(aid):
                if inputs.acts[s_].state == "not_started":
                    bound = min(bound, ls[s_] - g.edges[aid, s_]["lag"])
        try:
            ls[aid] = a.calendar.latest_start(bound, min(a.durations.values()))
        except ValueError:
            ls[aid] = -1
        ub[aid] = ls[aid]
    return lb, ub


def solve(inputs: ScheduleInputs, req: SolveRequest, hint: dict[str, int] | None = None, hint_plan: Plan | None = None) -> SolveResult:
    if req.objective == Objective.UNCHANGED and hint is None:
        try:
            from pmcopilot.cpm import run_cpm

            cpm = run_cpm(inputs, ignore_releases="materials" in req.relax)
            hint = {a: t.early_start for a, t in cpm.times.items()}
            if req.finish_bound is None:
                remaining = max(1, cpm.finish_index - inputs.status_index)
                req = SolveRequest(**{**req.__dict__, "finish_bound": cpm.finish_index + max(90, remaining // 2)})
        except ScheduleError as exc:
            return SolveResult(SolveStatus.INVALID_INPUT, req.objective, None, None, None, 0.0, req.time_limit_s, [], str(exc))
    auto_bound = req.objective == Objective.UNCHANGED
    for attempt in range(3):
        try:
            model = RecoveryModel(inputs, req, hint, hint_plan)
        except (ValueError, ScheduleError) as exc:
            return SolveResult(SolveStatus.INVALID_INPUT, req.objective, None, None, None, 0.0, req.time_limit_s, [], str(exc))
        result = model.solve()
        # an artificial horizon must never be reported as infeasibility; widen and retry
        if auto_bound and result.status == SolveStatus.INFEASIBLE and req.finish_bound is not None and attempt < 2:
            req = SolveRequest(**{**req.__dict__, "finish_bound": req.finish_bound + 365})
            continue
        return result
    return result

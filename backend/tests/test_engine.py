"""CPM, CP-SAT and the independent validator, including exhaustive checks on tiny instances."""

from __future__ import annotations

import copy

import pytest
from evaluation.tiny import INSTANCES, answers, tables

from conftest import SOLVER_S
from recovery.cpm import run_cpm
from recovery.dataset import load_tables
from recovery.inputs import Overrides, build_inputs
from recovery.optimizer import Objective, SolveRequest, SolveStatus, solve
from recovery.validator import validate_plan


@pytest.mark.parametrize("tiny", INSTANCES, ids=lambda t: t.name)
def test_optimiser_matches_brute_force(tiny) -> None:  # type: ignore[no-untyped-def]
    key = answers(tiny)
    res = load_tables(tables(tiny))
    assert res.data is not None
    inputs = build_inputs(res.data)
    unchanged = solve(inputs, SolveRequest(Objective.UNCHANGED))
    assert unchanged.status == SolveStatus.OPTIMAL
    u = unchanged.plan.finish_index  # type: ignore[union-attr]
    assert u == key["unchanged_finish_offset"]
    budget = res.data.recovery_budget_fils()
    for target, exp in key["targets"].items():
        capped = solve(inputs, SolveRequest(Objective.MIN_COST_FOR_TARGET, target_finish=u - int(target), budget_fils=budget, finish_bound=u))
        uncapped = solve(inputs, SolveRequest(Objective.MIN_COST_FOR_TARGET, target_finish=u - int(target), budget_fils=None, finish_bound=u))
        if exp["min_cost_aed"] is None:
            assert capped.status == SolveStatus.INFEASIBLE
        else:
            assert capped.status == SolveStatus.OPTIMAL and capped.plan is not None
            assert capped.plan.cost_fils == exp["min_cost_aed"] * 100
            rep = validate_plan(res.data, capped.plan, None, inputs.to_date(u), budget, u - capped.plan.finish_index)
            assert rep.valid, rep.as_dict()
        if exp["min_cost_uncapped_aed"] is None:
            assert uncapped.status == SolveStatus.INFEASIBLE
        else:
            assert uncapped.plan is not None and uncapped.plan.cost_fils == exp["min_cost_uncapped_aed"] * 100
    best = solve(inputs, SolveRequest(Objective.MAX_RECOVERY, budget_fils=budget, finish_bound=u))
    assert best.plan is not None and u - best.plan.finish_index == key["max_recovery_within_budget"]


def test_precedence_forecast_matches_generator(har) -> None:  # type: ignore[no-untyped-def]
    inputs = build_inputs(har)
    cpm = run_cpm(inputs)
    assert cpm.finish_index - inputs.contract_index == 18
    assert cpm.critical_paths, "at least one critical path"
    for path in cpm.critical_paths:
        assert path[-1] == inputs.finish_id
        assert all(cpm.times[a].total_float <= 0 for a in path)


def test_resource_forecast_never_earlier_than_precedence(har) -> None:  # type: ignore[no-untyped-def]
    inputs = build_inputs(har)
    r = solve(inputs, SolveRequest(Objective.UNCHANGED, time_limit_s=SOLVER_S))
    assert r.plan is not None, f"unchanged forecast not solved: {r.status} (raise RECOVERY_TEST_SOLVER_S)"
    assert r.plan.finish_index >= run_cpm(inputs).finish_index


def test_actuals_are_frozen(har) -> None:  # type: ignore[no-untyped-def]
    inputs = build_inputs(har)
    base = solve(inputs, SolveRequest(Objective.UNCHANGED, time_limit_s=SOLVER_S))
    assert base.plan is not None, f"unchanged forecast not solved: {base.status} (raise RECOVERY_TEST_SOLVER_S)"
    u = base.plan.finish_index
    r = solve(inputs, SolveRequest(Objective.MAX_RECOVERY, budget_fils=har.recovery_budget_fils(), time_limit_s=SOLVER_S, finish_bound=u))
    assert r.plan is not None
    for aid, a in inputs.acts.items():
        if a.fixed_start is not None:
            assert r.plan.starts[aid] == a.fixed_start
        if a.fixed_finish is not None:
            assert r.plan.finishes[aid] == a.fixed_finish


def test_validator_rejects_a_double_booked_crew(har) -> None:  # type: ignore[no-untyped-def]
    inputs = build_inputs(har)
    r = solve(inputs, SolveRequest(Objective.UNCHANGED, time_limit_s=SOLVER_S))
    assert r.plan is not None, f"unchanged forecast not solved: {r.status} (raise RECOVERY_TEST_SOLVER_S)"
    rep = validate_plan(har, r.plan, None, inputs.to_date(r.plan.finish_index), None, 0)
    assert rep.valid, rep.as_dict()
    bad = copy.deepcopy(r.plan)
    dur = bad.finishes["ET1I2"] - bad.starts["ET1I2"]
    bad.starts["ET1I2"] = bad.starts["ET1I1"]
    bad.finishes["ET1I2"] = bad.starts["ET1I1"] + dur
    rep = validate_plan(har, bad, None, inputs.to_date(r.plan.finish_index), None, 0)
    assert not rep.valid


def test_validator_rejects_an_overstated_recovery(har) -> None:  # type: ignore[no-untyped-def]
    inputs = build_inputs(har)
    r = solve(inputs, SolveRequest(Objective.UNCHANGED, time_limit_s=SOLVER_S))
    assert r.plan is not None, f"unchanged forecast not solved: {r.status} (raise RECOVERY_TEST_SOLVER_S)"
    rep = validate_plan(har, r.plan, None, inputs.to_date(r.plan.finish_index), None, 5)
    assert not rep.valid


def test_short_time_limit_is_never_reported_as_infeasible(har) -> None:  # type: ignore[no-untyped-def]
    inputs = build_inputs(har)
    base = solve(inputs, SolveRequest(Objective.UNCHANGED, time_limit_s=SOLVER_S))
    assert base.plan is not None, f"unchanged forecast not solved: {base.status} (raise RECOVERY_TEST_SOLVER_S)"
    u = base.plan.finish_index
    r = solve(inputs, SolveRequest(Objective.MIN_COST_FOR_TARGET, target_finish=u - 12, budget_fils=har.recovery_budget_fils(), time_limit_s=0.05, workers=1, finish_bound=u))
    assert r.status in (SolveStatus.UNKNOWN, SolveStatus.FEASIBLE, SolveStatus.OPTIMAL)


def test_late_lift_delivery_moves_the_forecast(har) -> None:  # type: ignore[no-untyped-def]
    base = run_cpm(build_inputs(har)).finish_index
    late = build_inputs(har, Overrides({"PO-LIFT-T1": 7}))
    assert run_cpm(late).finish_index - base == 1

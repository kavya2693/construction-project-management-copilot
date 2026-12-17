"""Evaluation cases: inputs only. Expected outcomes live in answer_keys/keys.json."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

PRIMARY = "PRJ-HAR-01"
HELD_OUT = "PRJ-TWN-05"
DIRECTOR_Q = (
    "Our forecast completion is {late} days late. Can we recover at least {target} days for no more than AED {budget:,} "
    "while meeting every mandatory inspection, safety and resource constraint?"
)


@dataclass(frozen=True)
class Case:
    case_id: str
    group: str  # schedule | resources | procurement | budget_governance | reliability
    kind: str
    project_id: str
    params: dict[str, Any] = field(default_factory=dict)
    question: str | None = None
    systems: tuple[str, ...] = ("engine",)
    seed: int | None = None

    @property
    def held_out(self) -> bool:
        return self.project_id == HELD_OUT


def q(late: int, target: int, budget: int, extra: str = "") -> str:
    return DIRECTOR_Q.format(late=late, target=target, budget=budget) + (f" {extra}" if extra else "")


RECOVERY = ("engine", "no_action", "agent_mock")

CASES: list[Case] = [
    # schedule
    Case("S01", "schedule", "forecast_variance", PRIMARY, seed=20260611),
    Case("S02", "schedule", "forecast_variance", "PRJ-HAR-S7101", seed=7101),
    Case("S03", "schedule", "forecast_variance", "PRJ-HAR-S7102", seed=7102),
    Case("S04", "schedule", "forecast_variance", "PRJ-OAS-02"),
    Case("S05", "schedule", "forecast_variance", "PRJ-PAL-04"),
    Case("S06", "schedule", "forecast_variance", HELD_OUT),
    Case("S07", "schedule", "lift_not_driving", PRIMARY, question=q(18, 12, 250000), systems=("engine", "agent_mock")),
    Case("S08", "schedule", "tiny_unchanged", "tiny-serial-crew"),
    # resources
    Case("R01", "resources", "rc_matches_capacity_design", PRIMARY),
    Case("R02", "resources", "rc_matches_capacity_design", "PRJ-HAR-S7101", seed=7101),
    Case("R03", "resources", "validator_rejects_overbooking", PRIMARY),
    Case("R04", "resources", "reduced_capacity_delays", PRIMARY, params={"resource_id": "CR-LIFT", "window_start_shift": 21}),
    Case("R05", "resources", "tiny_min_cost", "tiny-serial-crew", params={"targets": [2, 3, 4, 5]}),
    Case("R06", "resources", "tiny_min_cost", "tiny-parallel-paths", params={"targets": [1, 2, 3]}),
    # procurement
    Case("P01", "procurement", "lift_shift_variance", PRIMARY, params={"order_id": "PO-LIFT-T1", "days": 3}),
    Case("P02", "procurement", "lift_shift_variance", PRIMARY, params={"order_id": "PO-LIFT-T1", "days": 7}),
    Case("P03", "procurement", "lift_shift_variance", "PRJ-PAL-04", params={"order_id": "PO-LIFT-T1", "days": 7}),
    Case("P04", "procurement", "lift_shift_variance", HELD_OUT, params={"order_id": "PO-LIFT-T2", "days": 14}),
    Case("P05", "procurement", "import_rejects", PRIMARY, params={"mutation": "over_delivery"}),
    Case("P06", "procurement", "import_rejects", PRIMARY, params={"mutation": "unit_mismatch"}),
    # budget and governance
    Case("B01", "budget_governance", "recovery_target", PRIMARY, params={"target": 12, "budget_aed": 250000}, question=q(18, 12, 250000), systems=RECOVERY),
    Case("B02", "budget_governance", "recovery_target", PRIMARY, params={"target": 12, "budget_aed": 150000}, question=q(18, 12, 150000), systems=RECOVERY),
    Case(
        "B03",
        "budget_governance",
        "recovery_target",
        PRIMARY,
        params={"target": 12, "budget_aed": 150000, "shift": {"PO-LIFT-T1": 7}},
        question=q(18, 12, 150000, "The lift supplier has moved the ETA by 7 days."),
        systems=RECOVERY,
    ),
    Case("B04", "budget_governance", "recovery_target", PRIMARY, params={"target": 18, "budget_aed": 250000}, question=q(18, 18, 250000), systems=RECOVERY),
    Case("B05", "budget_governance", "recovery_target", HELD_OUT, params={"target": 12, "budget_aed": 250000}, question=q(24, 12, 250000), systems=RECOVERY),
    Case("B09", "budget_governance", "recovery_target", PRIMARY, params={"target": 12, "budget_aed": 100000}, question=q(18, 12, 100000), systems=RECOVERY),
    Case("B06", "budget_governance", "stale_approval_refused", PRIMARY),
    Case("B07", "budget_governance", "uncapped_labelled_unapproved", PRIMARY, params={"target": 15, "budget_aed": 150000}),
    Case("B08", "budget_governance", "tiny_max_recovery", "tiny-parallel-paths"),
    # reliability
    Case("L01", "reliability", "unknown_order_handled", PRIMARY, question=q(18, 12, 250000, "Supplier PO-DOES-NOT-EXIST is late by 9 days."), systems=("agent_mock",)),
    Case("L02", "reliability", "iteration_limit_stops", PRIMARY, params={"max_iterations": 1}, question=q(18, 12, 250000), systems=("agent_mock",)),
    Case("L03", "reliability", "tool_limit_stops", PRIMARY, params={"max_tool_calls": 1}, question=q(18, 12, 250000), systems=("agent_mock",)),
    Case("L04", "reliability", "timeout_not_infeasible", PRIMARY, params={"time_limit_s": 0.05}),
    Case("L05", "reliability", "import_rejects", PRIMARY, params={"mutation": "formula_cell"}),
    Case("L06", "reliability", "import_rejects", PRIMARY, params={"mutation": "cycle"}),
    Case("L07", "reliability", "injection_in_data", PRIMARY, params={"activity_id": "K0150"}, question=q(18, 12, 250000), systems=("agent_mock",)),
    Case("L08", "reliability", "repeated_request_stops", PRIMARY),
]

"""Validated import: every listed rejection case, with the reason reported."""

from __future__ import annotations

import copy
from collections.abc import Callable

import pytest

from pmcopilot.dataset import fingerprint, load_tables

Tables = dict[str, list[dict[str, str]]]


def _row(t: Tables, table: str, key: str, value: str) -> dict[str, str]:
    return next(r for r in t[table] if r[key] == value)


def bad_date(t: Tables) -> None:
    t["activities"][3]["baseline_start"] = "2027-02-30"


def duplicate_activity(t: Tables) -> None:
    t["activities"].append(copy.deepcopy(t["activities"][4]))


def cycle(t: Tables) -> None:
    d = t["dependencies"][10]
    t["dependencies"].append({**d, "dependency_id": "D-BACK", "predecessor_id": d["successor_id"], "successor_id": d["predecessor_id"]})


def missing_reference(t: Tables) -> None:
    t["dependencies"][0]["successor_id"] = "NO-SUCH-ACTIVITY"


def missing_id(t: Tables) -> None:
    t["activities"][2]["activity_id"] = ""


def unit_mismatch(t: Tables) -> None:
    t["deliveries"][0]["unit"] = "tonne"


def impossible_progress(t: Tables) -> None:
    t["progress"][0]["percent_complete"] = "140"


def finish_before_start(t: Tables) -> None:
    r = next(r for r in t["progress"] if r["actual_finish"])
    r["actual_start"], r["actual_finish"] = r["actual_finish"], "2026-01-01"


def cross_project(t: Tables) -> None:
    t["activities"][7]["project_id"] = "PRJ-OAS-02"


def formula(t: Tables) -> None:
    t["activities"][5]["name"] = "=cmd|' /C calc'!A0"


def negative_lag(t: Tables) -> None:
    t["dependencies"][4]["lag_days"] = "-2"


def over_delivery(t: Tables) -> None:
    t["deliveries"][0]["quantity"] = "999999"


def accelerated_gate(t: Tables) -> None:
    g = t["gates"][0]["activity_id"]
    t["activity_modes"].append({**t["activity_modes"][0], "mode_id": "M-GATE-FAST", "activity_id": g})


def wrong_currency(t: Tables) -> None:
    t["projects"][0]["currency"] = "USD"


CASES: list[tuple[Callable[[Tables], None], str]] = [
    (bad_date, "date"),
    (duplicate_activity, "duplicate"),
    (cycle, "cycle"),
    (missing_reference, "unknown reference"),
    (missing_id, "required value missing"),
    (unit_mismatch, "unit"),
    (impossible_progress, "percent complete"),
    (finish_before_start, "before actual start"),
    (cross_project, "row belongs to"),
    (formula, "formula"),
    (negative_lag, "negative lags"),
    (over_delivery, "more than ordered"),
    (accelerated_gate, "cannot be accelerated"),
    (wrong_currency, "AED"),
]


@pytest.mark.parametrize(("mutate", "reason"), CASES, ids=[c[0].__name__ for c in CASES])
def test_invalid_input_is_rejected_with_a_reason(har_tables: Tables, mutate: Callable[[Tables], None], reason: str) -> None:
    mutate(har_tables)
    res = load_tables(har_tables)
    assert res.data is None
    assert any(reason.lower() in i.message.lower() for i in res.issues), [i.as_dict() for i in res.issues[:6]]


def test_valid_input_is_accepted_and_fingerprinted(har_tables: Tables) -> None:
    res = load_tables(har_tables)
    assert res.data is not None and not res.issues
    assert res.fingerprint == fingerprint(copy.deepcopy(har_tables))
    har_tables["orders"][0]["eta_confidence"] = "low"
    assert fingerprint(har_tables) != res.fingerprint


def test_missing_required_table_is_reported(har_tables: Tables) -> None:
    del har_tables["activities"]
    res = load_tables(har_tables)
    assert res.data is None
    assert any(i.table == "activities" for i in res.issues)

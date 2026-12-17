"""CSV/XLSX dataset schema, loading and import validation.

A project batch is one folder (or one workbook) holding the tables below. Every
row carries ``project_id`` so rows from another project are rejected instead of
silently merged.
"""

from __future__ import annotations

import csv
import hashlib
import io
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import networkx as nx

from pmcopilot.calendar import CalendarSpec, parse_weekdays
from pmcopilot.domain import (
    Activity,
    Allocation,
    ApprovedChange,
    CostItem,
    Delivery,
    DeliveryOption,
    Dependency,
    Gate,
    MaterialLink,
    Milestone,
    Mode,
    Order,
    ProgressRecord,
    Project,
    ProjectData,
    ResequenceLink,
    ResequenceOption,
    Resource,
    ResourceOption,
    aed_to_fils,
)

# table -> ordered (column, type, required, description)
Column = tuple[str, str, bool, str]
SCHEMA: dict[str, list[Column]] = {
    "projects": [
        ("project_id", "id", True, "Project identifier"),
        ("name", "text", True, "Project name"),
        ("timezone", "text", True, "IANA timezone of site records"),
        ("status_date", "date", True, "Data date; progress after it is ignored"),
        ("baseline_start", "date", True, "Baseline start; day 0 of the time index"),
        ("contract_completion", "date", True, "Contractual completion date"),
        ("calendar_id", "id", True, "Default project work calendar"),
        ("finish_activity_id", "id", True, "Milestone activity that marks completion"),
        ("currency", "text", True, "Reporting currency; must be AED"),
        ("duration_unit", "text", True, "Duration unit; must be working_day"),
        ("synthetic", "bool", True, "true for generated records"),
    ],
    "calendars": [
        ("project_id", "id", True, "Owning project"),
        ("calendar_id", "id", True, "Calendar identifier"),
        ("name", "text", True, "Calendar name"),
        ("working_weekdays", "text", True, "Comma list of Mon..Sun"),
    ],
    "calendar_exceptions": [
        ("project_id", "id", True, "Owning project"),
        ("calendar_id", "id", True, "Calendar"),
        ("date", "date", True, "Exception date"),
        ("working", "bool", True, "true = working day override, false = non-working"),
        ("reason", "text", False, "Reason"),
    ],
    "milestones": [
        ("project_id", "id", True, "Owning project"),
        ("milestone_id", "id", True, "Milestone identifier"),
        ("name", "text", True, "Milestone name"),
        ("activity_id", "id", True, "Milestone activity"),
        ("contract_date", "date", True, "Contractual date"),
        ("baseline_date", "date", True, "Baseline date"),
    ],
    "activities": [
        ("project_id", "id", True, "Owning project"),
        ("activity_id", "id", True, "Task identifier"),
        ("wbs", "text", True, "WBS code"),
        ("name", "text", True, "Activity name"),
        ("kind", "enum:task|milestone|gate", True, "Activity type"),
        ("calendar_id", "id", True, "Work calendar"),
        ("baseline_duration", "int", True, "Baseline duration, working days"),
        ("duration", "int", True, "Current planned duration, working days"),
        ("baseline_start", "date", False, "Baseline start"),
        ("baseline_finish", "date", False, "Baseline finish (last working day)"),
        ("trade", "text", False, "Trade"),
        ("zone", "text", False, "Zone or floor group"),
    ],
    "dependencies": [
        ("project_id", "id", True, "Owning project"),
        ("dependency_id", "id", True, "Link identifier"),
        ("predecessor_id", "id", True, "Predecessor activity"),
        ("successor_id", "id", True, "Successor activity"),
        ("type", "enum:FS", True, "Relationship type; only FS is supported"),
        ("lag_days", "int", True, "Lag in calendar days after predecessor finish"),
    ],
    "activity_modes": [
        ("project_id", "id", True, "Owning project"),
        ("mode_id", "id", True, "Approved alternative execution mode"),
        ("activity_id", "id", True, "Activity"),
        ("name", "text", True, "Mode description"),
        ("duration", "int", True, "Duration in this mode, working days"),
        ("premium_per_day_aed", "money", True, "Incremental AED per working day"),
        ("fixed_cost_aed", "money", True, "One-off incremental AED"),
        ("approved", "bool", True, "Approved for use in recovery planning"),
    ],
    "resources": [
        ("project_id", "id", True, "Owning project"),
        ("resource_id", "id", True, "Resource identifier"),
        ("name", "text", True, "Name"),
        ("kind", "enum:crew|equipment", True, "Crew or equipment"),
        ("skill", "text", True, "Skill or equipment class"),
        ("capacity", "int", True, "Units available per day"),
        ("calendar_id", "id", True, "Resource calendar"),
        ("subcontractor", "text", False, "Subcontractor name"),
        ("available_from", "date", False, "Window start"),
        ("available_to", "date", False, "Window end (inclusive)"),
    ],
    "allocations": [
        ("project_id", "id", True, "Owning project"),
        ("activity_id", "id", True, "Activity"),
        ("mode_id", "id", True, "NORMAL or an activity mode"),
        ("resource_id", "id", True, "Resource"),
        ("units", "int", True, "Units used per day"),
    ],
    "resource_options": [
        ("project_id", "id", True, "Owning project"),
        ("option_id", "id", True, "Option identifier"),
        ("resource_id", "id", True, "Resource receiving extra capacity"),
        ("extra_units", "int", True, "Extra units"),
        ("window_start", "date", True, "First day"),
        ("window_end", "date", True, "Last day (inclusive)"),
        ("mobilisation_aed", "money", True, "One-off mobilisation charge"),
        ("daily_rate_aed", "money", True, "Charge per calendar day of the window"),
        ("description", "text", True, "Description"),
        ("approved", "bool", True, "Approved for use in recovery planning"),
    ],
    "progress": [
        ("project_id", "id", True, "Owning project"),
        ("record_id", "id", True, "Progress record"),
        ("activity_id", "id", True, "Activity"),
        ("record_date", "date", True, "Date of record"),
        ("actual_start", "date", False, "Actual start"),
        ("actual_finish", "date", False, "Actual finish"),
        ("remaining_duration", "int", False, "Remaining working days"),
        ("percent_complete", "float", True, "0-100"),
        ("quantity_done", "float", False, "Installed quantity"),
        ("quantity_total", "float", False, "Total quantity"),
        ("quantity_unit", "text", False, "Unit"),
        ("evidence_id", "id", True, "Supporting evidence reference"),
    ],
    "approved_changes": [
        ("project_id", "id", True, "Owning project"),
        ("change_id", "id", True, "Change identifier"),
        ("activity_id", "id", True, "Activity"),
        ("duration_delta", "int", True, "Added working days"),
        ("approved_on", "date", True, "Approval date"),
        ("evidence_id", "id", True, "Evidence"),
        ("description", "text", False, "Description"),
    ],
    "orders": [
        ("project_id", "id", True, "Owning project"),
        ("order_id", "id", True, "Purchase order"),
        ("item", "text", True, "Item"),
        ("supplier", "text", True, "Supplier"),
        ("quantity", "int", True, "Ordered quantity"),
        ("unit", "text", True, "Unit"),
        ("order_date", "date", True, "Order date"),
        ("supplier_lead_days", "int", True, "Quoted lead time, calendar days"),
        ("baseline_eta", "date", True, "ETA in the baseline"),
        ("revised_eta", "date", True, "Latest supplier ETA"),
        ("revision_date", "date", False, "When the ETA was revised"),
        ("eta_confidence", "text", True, "confirmed | supplier_estimate"),
        ("evidence_id", "id", True, "Evidence"),
    ],
    "delivery_options": [
        ("project_id", "id", True, "Owning project"),
        ("option_id", "id", True, "Delivery option"),
        ("order_id", "id", True, "Order"),
        ("name", "text", True, "Name"),
        ("charge_aed", "money", True, "Incremental delivery charge"),
        ("is_default", "bool", True, "Current committed option"),
        ("approved", "bool", True, "Permitted alternative"),
    ],
    "deliveries": [
        ("project_id", "id", True, "Owning project"),
        ("delivery_id", "id", True, "Delivery line"),
        ("order_id", "id", True, "Order"),
        ("option_id", "id", True, "Delivery option"),
        ("planned_date", "date", True, "Delivery date"),
        ("quantity", "int", True, "Quantity"),
        ("unit", "text", True, "Unit; must match order"),
    ],
    "material_links": [
        ("project_id", "id", True, "Owning project"),
        ("order_id", "id", True, "Order"),
        ("activity_id", "id", True, "Installation activity"),
        ("quantity_required", "int", True, "Quantity needed before start"),
        ("sequence", "int", True, "Allocation order"),
    ],
    "gates": [
        ("project_id", "id", True, "Owning project"),
        ("gate_id", "id", True, "Gate"),
        ("activity_id", "id", True, "Gate activity"),
        ("name", "text", True, "Name"),
        ("kind", "enum:inspection|safety", True, "Inspection or safety gate"),
        ("responsible_role", "text", True, "Role that signs off"),
        ("status", "enum:passed|pending|failed", True, "Status"),
        ("evidence_id", "id", True, "Evidence"),
        ("earliest_review_slot", "date", False, "Earliest review slot for unresolved gates"),
        ("baseline_slot", "date", False, "Slot assumed in the baseline"),
    ],
    "resequence_options": [
        ("project_id", "id", True, "Owning project"),
        ("option_id", "id", True, "Option"),
        ("name", "text", True, "Name"),
        ("fixed_cost_aed", "money", True, "One-off cost"),
        ("description", "text", True, "Description"),
        ("approved", "bool", True, "Approved alternative logic"),
    ],
    "resequence_links": [
        ("project_id", "id", True, "Owning project"),
        ("option_id", "id", True, "Option"),
        ("replaces_dependency_id", "id", True, "Recorded link this replaces"),
        ("predecessor_id", "id", True, "Replacement predecessor"),
        ("successor_id", "id", True, "Successor"),
        ("lag_days", "int", True, "Lag, calendar days"),
    ],
    "costs": [
        ("project_id", "id", True, "Owning project"),
        ("item_id", "id", True, "Cost line"),
        ("category", "enum:baseline|commitment|budget_revision", True, "Category"),
        ("amount_aed", "money", True, "Amount"),
        ("basis", "text", True, "Payment basis"),
        ("description", "text", True, "Description"),
        ("effective_date", "date", True, "Effective date"),
    ],
}
OPTIONAL_TABLES = {
    "calendar_exceptions",
    "activity_modes",
    "resource_options",
    "approved_changes",
    "resequence_options",
    "resequence_links",
    "material_links",
    "deliveries",
    "delivery_options",
    "orders",
    "gates",
    "milestones",
    "allocations",
    "costs",
}
MAX_ROWS_PER_TABLE = 20_000
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


@dataclass
class Issue:
    table: str
    row: int | None
    column: str | None
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {"table": self.table, "row": self.row, "column": self.column, "message": self.message}


@dataclass
class ImportResult:
    data: ProjectData | None
    issues: list[Issue] = field(default_factory=list)
    fingerprint: str = ""
    row_counts: dict[str, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.data is not None and not self.issues


Rows = dict[str, list[dict[str, str]]]


def fingerprint(tables: Rows) -> str:
    h = hashlib.sha256()
    for name in sorted(tables):
        h.update(name.encode())
        for row in tables[name]:
            h.update(repr(sorted(row.items())).encode())
    return h.hexdigest()


def read_csv_folder(folder: Path) -> Rows:
    tables: Rows = {}
    for name in SCHEMA:
        path = folder / f"{name}.csv"
        if path.exists():
            tables[name] = read_csv_text(path.read_text(encoding="utf-8-sig"))
    return tables


def read_csv_text(text: str) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(text))
    return [{(k or "").strip(): (v or "").strip() for k, v in row.items()} for row in reader]


def read_workbook(content: bytes) -> Rows:
    """Read sheets named like the tables. Cell values only; formulas are never evaluated."""
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(content), read_only=True, data_only=False)
    tables: Rows = {}
    for ws in wb.worksheets:
        if ws.title not in SCHEMA:
            continue
        rows = ws.iter_rows(values_only=True)
        header = next(rows, None)
        if header is None:
            continue
        cols = [str(h).strip() if h is not None else "" for h in header]
        out = []
        for values in rows:
            if values is None or all(v is None for v in values):
                continue
            row = {}
            for c, v in zip(cols, values, strict=False):
                if isinstance(v, date):
                    row[c] = v.isoformat()[:10]
                else:
                    row[c] = "" if v is None else str(v).strip()
            out.append(row)
        tables[ws.title] = out
    wb.close()
    return tables


class _Parser:
    def __init__(self, project_id: str | None) -> None:
        self.issues: list[Issue] = []
        self.project_id = project_id

    def add(self, table: str, row: int | None, column: str | None, msg: str) -> None:
        self.issues.append(Issue(table, row, column, msg))

    def parse(self, table: str, rows: list[dict[str, str]]) -> list[dict[str, Any]]:
        spec = SCHEMA[table]
        out: list[dict[str, Any]] = []
        if len(rows) > MAX_ROWS_PER_TABLE:
            self.add(table, None, None, f"too many rows ({len(rows)} > {MAX_ROWS_PER_TABLE})")
            return out
        if rows:
            missing_cols = [c for c, _, req, _ in spec if req and c not in rows[0]]
            if missing_cols:
                self.add(table, None, None, f"missing columns: {', '.join(missing_cols)}")
                return out
        for i, row in enumerate(rows, start=2):  # header is line 1
            parsed: dict[str, Any] = {}
            bad = False
            for col, typ, req, _ in spec:
                raw = row.get(col, "")
                if raw.startswith(FORMULA_PREFIXES) and typ in ("text", "id"):
                    self.add(table, i, col, "cell looks like a spreadsheet formula; rejected")
                    bad = True
                    continue
                if raw == "":
                    if req:
                        self.add(table, i, col, "required value missing")
                        bad = True
                    parsed[col] = None
                    continue
                try:
                    parsed[col] = _convert(typ, raw)
                except ValueError as exc:
                    self.add(table, i, col, str(exc))
                    bad = True
            if "project_id" in parsed and self.project_id and parsed["project_id"] != self.project_id:
                self.add(table, i, "project_id", f"row belongs to {parsed['project_id']}, not {self.project_id}")
                bad = True
            if not bad:
                parsed["_row"] = i
                out.append(parsed)
        return out


def _convert(typ: str, raw: str) -> Any:
    if typ == "id":
        if len(raw) > 64 or not all(ch.isalnum() or ch in "-_.:" for ch in raw):
            raise ValueError(f"invalid identifier '{raw[:40]}'")
        return raw
    if typ == "text":
        if len(raw) > 500:
            raise ValueError("text longer than 500 characters")
        return raw
    if typ == "int":
        raw = raw.removesuffix(".0")
        return int(raw)
    if typ == "float":
        return float(raw)
    if typ == "bool":
        low = raw.lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no"):
            return False
        raise ValueError(f"invalid boolean '{raw}'")
    if typ == "date":
        try:
            return date.fromisoformat(raw[:10]) if len(raw) >= 10 else date.fromisoformat(raw)
        except ValueError as exc:
            raise ValueError(f"invalid date '{raw}'") from exc
    if typ == "money":
        fils = aed_to_fils(raw)
        if fils < 0:
            raise ValueError("negative amount")
        return fils
    if typ.startswith("enum:"):
        allowed = typ[5:].split("|")
        if raw not in allowed:
            raise ValueError(f"'{raw}' not one of {', '.join(allowed)}")
        return raw
    raise ValueError(f"unknown type {typ}")


def _dupes(p: _Parser, table: str, rows: list[dict[str, Any]], key: Callable[[dict[str, Any]], Any]) -> None:
    seen: dict[Any, int] = {}
    for r in rows:
        k = key(r)
        if k in seen:
            p.add(table, r["_row"], None, f"duplicate key {k} (first at row {seen[k]})")
        else:
            seen[k] = r["_row"]


def load_tables(tables: Rows) -> ImportResult:
    """Validate raw tables and build a ProjectData. Any issue rejects the whole batch."""
    counts = {k: len(v) for k, v in tables.items()}
    fp = fingerprint(tables)
    unknown = set(tables) - set(SCHEMA)
    head = tables.get("projects", [])
    if len(head) != 1:
        return ImportResult(None, [Issue("projects", None, None, "exactly one project row required")], fp, counts)
    pid = head[0].get("project_id", "")
    p = _Parser(pid)
    for t in sorted(unknown):
        p.add(t, None, None, "unknown table")
    for name in SCHEMA:
        if name not in tables and name not in OPTIONAL_TABLES:
            p.add(name, None, None, "required table missing")
    rows = {name: p.parse(name, tables.get(name, [])) for name in SCHEMA}
    if p.issues:
        return ImportResult(None, p.issues, fp, counts)

    pr = rows["projects"][0]
    if pr["currency"] != "AED":
        p.add("projects", 2, "currency", "reporting currency must be AED")
    if pr["duration_unit"] != "working_day":
        p.add("projects", 2, "duration_unit", "duration unit must be working_day")
    if pr["status_date"] < pr["baseline_start"]:
        p.add("projects", 2, "status_date", "status date before baseline start")

    keys: dict[str, Callable[[dict[str, Any]], Any]] = {
        "calendars": lambda r: r["calendar_id"],
        "calendar_exceptions": lambda r: (r["calendar_id"], r["date"]),
        "milestones": lambda r: r["milestone_id"],
        "activities": lambda r: r["activity_id"],
        "dependencies": lambda r: r["dependency_id"],
        "activity_modes": lambda r: r["mode_id"],
        "resources": lambda r: r["resource_id"],
        "allocations": lambda r: (r["activity_id"], r["mode_id"], r["resource_id"]),
        "resource_options": lambda r: r["option_id"],
        "progress": lambda r: r["record_id"],
        "approved_changes": lambda r: r["change_id"],
        "orders": lambda r: r["order_id"],
        "delivery_options": lambda r: r["option_id"],
        "deliveries": lambda r: r["delivery_id"],
        "material_links": lambda r: (r["order_id"], r["activity_id"]),
        "gates": lambda r: r["gate_id"],
        "resequence_options": lambda r: r["option_id"],
        "resequence_links": lambda r: (r["option_id"], r["replaces_dependency_id"]),
        "costs": lambda r: r["item_id"],
    }
    for t, k in keys.items():
        _dupes(p, t, rows[t], k)
    pair_seen: set[tuple[str, str]] = set()
    for d in rows["dependencies"]:
        pair = (d["predecessor_id"], d["successor_id"])
        if pair in pair_seen:
            p.add("dependencies", d["_row"], None, f"duplicate link {pair[0]} -> {pair[1]}")
        pair_seen.add(pair)
        if d["predecessor_id"] == d["successor_id"]:
            p.add("dependencies", d["_row"], None, "self-dependency")
        if d["lag_days"] < 0:
            p.add("dependencies", d["_row"], "lag_days", "negative lags (leads) are not supported")

    cal_ids = {r["calendar_id"] for r in rows["calendars"]}
    act_ids = {r["activity_id"] for r in rows["activities"]}
    res_ids = {r["resource_id"] for r in rows["resources"]}
    order_ids = {r["order_id"] for r in rows["orders"]}
    mode_ids = {r["mode_id"]: r["activity_id"] for r in rows["activity_modes"]}
    dopt_ids = {r["option_id"]: r["order_id"] for r in rows["delivery_options"]}
    dep_ids = {r["dependency_id"] for r in rows["dependencies"]}
    reseq_ids = {r["option_id"] for r in rows["resequence_options"]}

    def ref(table: str, r: dict[str, Any], col: str, valid: Iterable[str]) -> None:
        if r.get(col) is not None and r[col] not in valid:
            p.add(table, r["_row"], col, f"unknown reference '{r[col]}'")

    ref("projects", pr, "calendar_id", cal_ids)
    ref("projects", pr, "finish_activity_id", act_ids)
    for r in rows["calendar_exceptions"]:
        ref("calendar_exceptions", r, "calendar_id", cal_ids)
    for r in rows["milestones"]:
        ref("milestones", r, "activity_id", act_ids)
    for r in rows["activities"]:
        ref("activities", r, "calendar_id", cal_ids)
        if r["duration"] < 0 or r["baseline_duration"] < 0:
            p.add("activities", r["_row"], "duration", "negative duration")
        if r["kind"] == "milestone" and r["duration"] != 0:
            p.add("activities", r["_row"], "duration", "milestones must have zero duration")
        if r["baseline_start"] and r["baseline_finish"] and r["baseline_finish"] < r["baseline_start"]:
            p.add("activities", r["_row"], "baseline_finish", "baseline finish before start")
    for r in rows["dependencies"]:
        ref("dependencies", r, "predecessor_id", act_ids)
        ref("dependencies", r, "successor_id", act_ids)
    for r in rows["activity_modes"]:
        ref("activity_modes", r, "activity_id", act_ids)
        if r["duration"] < 0:
            p.add("activity_modes", r["_row"], "duration", "negative duration")
    for r in rows["resources"]:
        ref("resources", r, "calendar_id", cal_ids)
        if r["capacity"] < 0:
            p.add("resources", r["_row"], "capacity", "negative capacity")
        if r["available_from"] and r["available_to"] and r["available_to"] < r["available_from"]:
            p.add("resources", r["_row"], "available_to", "window ends before it starts")
    for r in rows["allocations"]:
        ref("allocations", r, "activity_id", act_ids)
        ref("allocations", r, "resource_id", res_ids)
        if r["mode_id"] != "NORMAL":
            if r["mode_id"] not in mode_ids:
                p.add("allocations", r["_row"], "mode_id", f"unknown mode '{r['mode_id']}'")
            elif mode_ids[r["mode_id"]] != r["activity_id"]:
                p.add("allocations", r["_row"], "mode_id", "mode belongs to another activity")
        if r["units"] <= 0:
            p.add("allocations", r["_row"], "units", "units must be positive")
    for r in rows["resource_options"]:
        ref("resource_options", r, "resource_id", res_ids)
        if r["window_end"] < r["window_start"]:
            p.add("resource_options", r["_row"], "window_end", "window ends before it starts")
    for r in rows["approved_changes"]:
        ref("approved_changes", r, "activity_id", act_ids)
    for r in rows["orders"]:
        if r["revision_date"] and r["revision_date"] > pr["status_date"]:
            p.add("orders", r["_row"], "revision_date", "revision recorded after the status date")
    order_units = {r["order_id"]: r["unit"] for r in rows["orders"]}
    order_qty = {r["order_id"]: r["quantity"] for r in rows["orders"]}
    for r in rows["delivery_options"]:
        ref("delivery_options", r, "order_id", order_ids)
    defaults: dict[str, int] = {}
    for r in rows["delivery_options"]:
        if r["is_default"]:
            defaults[r["order_id"]] = defaults.get(r["order_id"], 0) + 1
    for oid in order_ids:
        if defaults.get(oid, 0) != 1:
            p.add("delivery_options", None, None, f"order {oid} needs exactly one default delivery option")
    delivered: dict[str, int] = {}
    for r in rows["deliveries"]:
        ref("deliveries", r, "order_id", order_ids)
        if r["option_id"] not in dopt_ids:
            p.add("deliveries", r["_row"], "option_id", f"unknown reference '{r['option_id']}'")
        elif dopt_ids[r["option_id"]] != r["order_id"]:
            p.add("deliveries", r["_row"], "option_id", "option belongs to another order")
        if r["order_id"] in order_units and r["unit"] != order_units[r["order_id"]]:
            p.add("deliveries", r["_row"], "unit", f"unit '{r['unit']}' inconsistent with order unit")
        if r["quantity"] <= 0:
            p.add("deliveries", r["_row"], "quantity", "quantity must be positive")
        delivered[r["option_id"]] = delivered.get(r["option_id"], 0) + r["quantity"]
    for opt, total in delivered.items():
        oid = dopt_ids.get(opt)
        if oid in order_qty and total > order_qty[oid]:
            p.add("deliveries", None, None, f"option {opt} delivers {total}, more than ordered {order_qty[oid]}")
    for r in rows["material_links"]:
        ref("material_links", r, "order_id", order_ids)
        ref("material_links", r, "activity_id", act_ids)
    gate_acts: set[str] = set()
    for r in rows["gates"]:
        ref("gates", r, "activity_id", act_ids)
        gate_acts.add(r["activity_id"])
        if r["status"] != "passed" and r["earliest_review_slot"] is None:
            p.add("gates", r["_row"], "earliest_review_slot", "unresolved gate needs an earliest review slot")
    for r in rows["activity_modes"]:
        if r["activity_id"] in gate_acts:
            p.add("activity_modes", r["_row"], "activity_id", "inspection and safety gates cannot be accelerated")
    for r in rows["resequence_links"]:
        ref("resequence_links", r, "option_id", reseq_ids)
        ref("resequence_links", r, "replaces_dependency_id", dep_ids)
        ref("resequence_links", r, "predecessor_id", act_ids)
        ref("resequence_links", r, "successor_id", act_ids)

    # progress plausibility
    status = pr["status_date"]
    act_kind = {r["activity_id"]: r for r in rows["activities"]}
    for r in rows["progress"]:
        ref("progress", r, "activity_id", act_ids)
        row = r["_row"]
        if r["record_date"] > status:
            continue  # future-dated records are kept but ignored at this status date
        a_s, a_f = r["actual_start"], r["actual_finish"]
        if a_f and not a_s:
            p.add("progress", row, "actual_start", "finish recorded without a start")
        if a_s and a_s > r["record_date"]:
            p.add("progress", row, "actual_start", "actual start after the record date")
        if a_f and a_f > r["record_date"]:
            p.add("progress", row, "actual_finish", "actual finish after the record date")
        if a_s and a_f and a_f < a_s:
            p.add("progress", row, "actual_finish", "actual finish before actual start")
        if not 0 <= r["percent_complete"] <= 100:
            p.add("progress", row, "percent_complete", "percent complete outside 0-100")
        if a_f and r["remaining_duration"] not in (None, 0):
            p.add("progress", row, "remaining_duration", "completed activity has remaining duration")
        if a_s and not a_f and r["remaining_duration"] is None:
            p.add("progress", row, "remaining_duration", "in-progress activity needs remaining duration")
        if r["remaining_duration"] is not None and r["remaining_duration"] < 0:
            p.add("progress", row, "remaining_duration", "negative remaining duration")
        if not a_s and r["percent_complete"] > 0:
            p.add("progress", row, "percent_complete", "progress reported before an actual start")
        if r["quantity_done"] is not None and r["quantity_total"] is not None and not 0 <= r["quantity_done"] <= r["quantity_total"]:
            p.add("progress", row, "quantity_done", "installed quantity outside 0..total")
        a = act_kind.get(r["activity_id"])
        if a and a["kind"] == "milestone" and a_s and a_f and a_s != a_f:
            p.add("progress", row, "actual_finish", "milestone with different start and finish")

    if p.issues:
        return ImportResult(None, p.issues, fp, counts)

    # graph checks on the recorded logic
    g: nx.DiGraph = nx.DiGraph()
    g.add_nodes_from(act_ids)
    g.add_edges_from((d["predecessor_id"], d["successor_id"]) for d in rows["dependencies"])
    if not nx.is_directed_acyclic_graph(g):
        cycle = nx.find_cycle(g)
        p.add("dependencies", None, None, "dependency cycle: " + " -> ".join(u for u, _ in cycle))
    else:
        finish = pr["finish_activity_id"]
        ancestors = nx.ancestors(g, finish) | {finish}
        dangling = sorted(act_ids - ancestors)
        if dangling:
            p.add("dependencies", None, None, f"activities not linked to the finish milestone: {', '.join(dangling[:8])}")
        for opt in reseq_ids:
            alt = g.copy()
            for rl in rows["resequence_links"]:
                if rl["option_id"] != opt:
                    continue
                for d in rows["dependencies"]:
                    if d["dependency_id"] == rl["replaces_dependency_id"] and alt.has_edge(d["predecessor_id"], d["successor_id"]):
                        alt.remove_edge(d["predecessor_id"], d["successor_id"])
                alt.add_edge(rl["predecessor_id"], rl["successor_id"])
            if not nx.is_directed_acyclic_graph(alt):
                p.add("resequence_links", None, None, f"option {opt} creates a dependency cycle")
    # resource calendars must cover the activities that use them
    cal_days = {r["calendar_id"]: parse_weekdays(r["working_weekdays"]) for r in rows["calendars"]}
    res_cal = {r["resource_id"]: r["calendar_id"] for r in rows["resources"]}
    act_cal = {r["activity_id"]: r["calendar_id"] for r in rows["activities"]}
    for r in rows["allocations"]:
        rc, ac = res_cal.get(r["resource_id"]), act_cal.get(r["activity_id"])
        if rc and ac and not cal_days[ac] <= cal_days[rc]:
            p.add("allocations", r["_row"], "resource_id", "activity works on days outside the resource calendar")
    if p.issues:
        return ImportResult(None, p.issues, fp, counts)

    return ImportResult(_build(rows), [], fp, counts)


def _build(rows: dict[str, list[dict[str, Any]]]) -> ProjectData:
    pr = rows["projects"][0]
    exceptions: dict[str, dict[date, bool]] = {}
    for r in rows["calendar_exceptions"]:
        exceptions.setdefault(r["calendar_id"], {})[r["date"]] = r["working"]
    calendars: dict[str, object] = {
        r["calendar_id"]: CalendarSpec(r["calendar_id"], parse_weekdays(r["working_weekdays"]), exceptions.get(r["calendar_id"], {})) for r in rows["calendars"]
    }
    project = Project(
        project_id=pr["project_id"],
        name=pr["name"],
        timezone=pr["timezone"],
        status_date=pr["status_date"],
        baseline_start=pr["baseline_start"],
        contract_completion=pr["contract_completion"],
        calendar_id=pr["calendar_id"],
        finish_activity_id=pr["finish_activity_id"],
        currency=pr["currency"],
        duration_unit=pr["duration_unit"],
        synthetic=pr["synthetic"],
    )
    return ProjectData(
        project=project,
        calendars=calendars,
        milestones=[Milestone(r["milestone_id"], r["name"], r["activity_id"], r["contract_date"], r["baseline_date"]) for r in rows["milestones"]],
        activities={
            r["activity_id"]: Activity(
                r["activity_id"],
                r["wbs"],
                r["name"],
                r["kind"],
                r["calendar_id"],
                r["baseline_duration"],
                r["duration"],
                r["trade"] or "",
                r["zone"] or "",
                r["baseline_start"],
                r["baseline_finish"],
            )
            for r in rows["activities"]
        },
        dependencies=[Dependency(r["dependency_id"], r["predecessor_id"], r["successor_id"], r["lag_days"], r["type"]) for r in rows["dependencies"]],
        modes=[Mode(r["mode_id"], r["activity_id"], r["name"], r["duration"], r["premium_per_day_aed"], r["fixed_cost_aed"], r["approved"]) for r in rows["activity_modes"]],
        resources={
            r["resource_id"]: Resource(
                r["resource_id"],
                r["name"],
                r["kind"],
                r["skill"],
                r["capacity"],
                r["calendar_id"],
                r["subcontractor"] or "",
                r["available_from"],
                r["available_to"],
            )
            for r in rows["resources"]
        },
        allocations=[Allocation(r["activity_id"], r["mode_id"], r["resource_id"], r["units"]) for r in rows["allocations"]],
        resource_options=[
            ResourceOption(
                r["option_id"],
                r["resource_id"],
                r["extra_units"],
                r["window_start"],
                r["window_end"],
                r["mobilisation_aed"],
                r["daily_rate_aed"],
                r["description"],
                r["approved"],
            )
            for r in rows["resource_options"]
        ],
        progress=[
            ProgressRecord(
                r["record_id"],
                r["activity_id"],
                r["record_date"],
                r["actual_start"],
                r["actual_finish"],
                r["remaining_duration"],
                r["percent_complete"],
                r["quantity_done"],
                r["quantity_total"],
                r["quantity_unit"] or "",
                r["evidence_id"],
            )
            for r in rows["progress"]
        ],
        changes=[
            ApprovedChange(r["change_id"], r["activity_id"], r["duration_delta"], r["approved_on"], r["evidence_id"], r["description"] or "") for r in rows["approved_changes"]
        ],
        orders={
            r["order_id"]: Order(
                r["order_id"],
                r["item"],
                r["supplier"],
                r["quantity"],
                r["unit"],
                r["order_date"],
                r["supplier_lead_days"],
                r["baseline_eta"],
                r["revised_eta"],
                r["revision_date"],
                r["evidence_id"],
                r["eta_confidence"],
            )
            for r in rows["orders"]
        },
        delivery_options=[DeliveryOption(r["option_id"], r["order_id"], r["name"], r["charge_aed"], r["is_default"], r["approved"]) for r in rows["delivery_options"]],
        deliveries=[Delivery(r["delivery_id"], r["order_id"], r["option_id"], r["planned_date"], r["quantity"]) for r in rows["deliveries"]],
        material_links=[MaterialLink(r["order_id"], r["activity_id"], r["quantity_required"], r["sequence"]) for r in rows["material_links"]],
        gates=[
            Gate(r["gate_id"], r["activity_id"], r["name"], r["kind"], r["responsible_role"], r["status"], r["evidence_id"], r["earliest_review_slot"], r["baseline_slot"])
            for r in rows["gates"]
        ],
        resequence_options=[ResequenceOption(r["option_id"], r["name"], r["fixed_cost_aed"], r["description"], r["approved"]) for r in rows["resequence_options"]],
        resequence_links=[ResequenceLink(r["option_id"], r["replaces_dependency_id"], r["predecessor_id"], r["successor_id"], r["lag_days"]) for r in rows["resequence_links"]],
        cost_items=[CostItem(r["item_id"], r["category"], r["amount_aed"], r["basis"], r["description"], r["effective_date"]) for r in rows["costs"]],
    )


def load_folder(folder: Path) -> ImportResult:
    return load_tables(read_csv_folder(folder))


def write_csv_folder(tables: Rows, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, spec in SCHEMA.items():
        cols = [c for c, _, _, _ in spec]
        with (folder / f"{name}.csv").open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, lineterminator="\n")
            w.writeheader()
            for row in tables.get(name, []):
                w.writerow({c: row.get(c, "") for c in cols})

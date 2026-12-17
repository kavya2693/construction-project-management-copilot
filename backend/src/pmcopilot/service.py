"""Application operations over the database: imports, analyses, scenarios, reviews and investigations."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pmcopilot.cpm import ScheduleError, run_cpm
from pmcopilot.dataset import ImportResult, Rows, load_tables
from pmcopilot.db import (
    AgentEvent,
    AuditLog,
    DatasetRevision,
    EvidenceRow,
    ImportAttempt,
    LedgerMirror,
    Principal,
    ProjectRow,
    Review,
    ReviewEvent,
    ScenarioRow,
    Snapshot,
    SolverRun,
    new_id,
    session_scope,
    utcnow,
)
from pmcopilot.delay import analyse_delays
from pmcopilot.domain import ProjectData, fils_to_aed
from pmcopilot.inputs import Overrides, build_inputs
from pmcopilot.scenarios import ScenarioRequest, analyse, scenario_hash
from pmcopilot.settings import Settings, get_settings

POLICY_VERSION = "policy-2026-12"
ROLE_PERMS = {
    "viewer": {"read"},
    "planner": {"read", "import", "simulate", "investigate", "submit"},
    "director": {"read", "import", "simulate", "investigate", "submit", "decide", "authorise_paid"},
    "connector": {"read", "simulate", "submit"},
}
DECISIONS = {"approve", "reject", "pause", "resume"}
TRANSITIONS = {
    ("submitted", "approve"): "approved",
    ("submitted", "reject"): "rejected",
    ("submitted", "pause"): "paused",
    ("paused", "resume"): "submitted",
    ("paused", "reject"): "rejected",
}
CALLBACK_MAX_AGE_S = 300


class ServiceError(Exception):
    def __init__(self, status: int, message: str, detail: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.detail = detail


@dataclass(frozen=True)
class Actor:
    principal_id: str
    display_name: str
    role: str
    projects: tuple[str, ...]
    is_demo: bool

    def can(self, perm: str) -> bool:
        return perm in ROLE_PERMS.get(self.role, set())

    def require(self, perm: str, project_id: str | None = None) -> None:
        if not self.can(perm):
            raise ServiceError(403, f"role '{self.role}' may not {perm}")
        if project_id is not None and "*" not in self.projects and project_id not in self.projects:
            # same answer as a missing project so scope is not disclosed
            raise ServiceError(404, "project not found")


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def authenticate(token: str) -> Actor:
    with session_scope() as s:
        p = s.scalar(select(Principal).where(Principal.token_sha256 == token_hash(token)))
        if p is None:
            raise ServiceError(401, "invalid credentials")
        return Actor(p.principal_id, p.display_name, p.role, tuple(p.projects), p.is_demo)


def audit(s: Session, actor: Actor | None, event: str, project_id: str | None, **details: Any) -> None:
    s.add(AuditLog(actor=actor.principal_id if actor else "system", role=actor.role if actor else "system", action=event, project_id=project_id, details=details))


# ---------- datasets and revisions ----------


@lru_cache(maxsize=16)
def _load_cached(fingerprint: str, raw_json: str) -> ProjectData:
    res = load_tables(json.loads(raw_json))
    if res.data is None:
        raise ServiceError(500, "stored revision no longer validates")
    return res.data


def current_revision(s: Session, project_id: str) -> DatasetRevision:
    proj = s.get(ProjectRow, project_id)
    if proj is None or proj.current_revision == 0:
        raise ServiceError(404, "project not found")
    rev = s.scalar(select(DatasetRevision).where(DatasetRevision.project_id == project_id, DatasetRevision.revision == proj.current_revision))
    if rev is None:
        raise ServiceError(404, "project not found")
    return rev


def project_data(s: Session, project_id: str) -> tuple[DatasetRevision, ProjectData]:
    rev = current_revision(s, project_id)
    return rev, _load_cached(rev.fingerprint, json.dumps(rev.raw_tables, sort_keys=True))


def import_batch(actor: Actor, tables: Rows, source_name: str, expected_project: str | None = None, note: str = "") -> dict[str, Any]:
    merged_from = None
    if expected_project and _project_exists(expected_project):
        # a partial batch replaces only the tables it contains; the rest come from the current revision
        with session_scope() as s:
            cur = current_revision(s, expected_project)
            missing = [t for t in cur.raw_tables if t not in tables]
            if missing:
                tables = {**{t: cur.raw_tables[t] for t in missing}, **tables}
                merged_from = cur.revision
    res: ImportResult = load_tables(tables)
    if merged_from is not None:
        note = (note + f" partial update on revision {merged_from}").strip()
    pid = res.data.project.project_id if res.data else (tables.get("projects") or [{}])[0].get("project_id", "unknown")
    if not isinstance(pid, str) or not pid:
        pid = "unknown"
    if expected_project and pid not in (expected_project, "unknown"):
        raise ServiceError(422, "batch belongs to a different project", {"batch_project": pid})
    if pid == "unknown" and expected_project:
        pid = expected_project
    actor.require("import", pid if _project_exists(pid) else None)
    if not actor.can("import") or ("*" not in actor.projects and pid not in actor.projects):
        raise ServiceError(403, "not permitted to import into this project")
    with session_scope() as s:
        if res.data is None:
            s.add(
                ImportAttempt(
                    project_id=pid[:64],
                    source_name=source_name[:200],
                    fingerprint=res.fingerprint,
                    accepted=False,
                    issues=[i.as_dict() for i in res.issues[:200]],
                    created_by=actor.principal_id,
                )
            )
            audit(s, actor, "import_rejected", pid[:64], issues=len(res.issues))
            return {"accepted": False, "project_id": pid, "issues": [i.as_dict() for i in res.issues[:200]], "fingerprint": res.fingerprint}
        data = res.data
        proj = s.get(ProjectRow, pid)
        if proj is None:
            proj = ProjectRow(project_id=pid, name=data.project.name, synthetic=data.project.synthetic, current_revision=0)
            s.add(proj)
            s.flush()
        latest = s.scalar(select(func.max(DatasetRevision.revision)).where(DatasetRevision.project_id == pid)) or 0
        current = s.scalar(select(DatasetRevision).where(DatasetRevision.project_id == pid, DatasetRevision.revision == proj.current_revision)) if proj.current_revision else None
        if current is not None and current.fingerprint == res.fingerprint:
            s.add(
                ImportAttempt(
                    project_id=pid, source_name=source_name[:200], fingerprint=res.fingerprint, accepted=True, revision=current.revision, issues=[], created_by=actor.principal_id
                )
            )
            return {"accepted": True, "project_id": pid, "revision": current.revision, "unchanged": True, "fingerprint": res.fingerprint}
        rev_no = latest + 1
        s.add(
            DatasetRevision(
                project_id=pid,
                revision=rev_no,
                parent_revision=proj.current_revision or None,
                fingerprint=res.fingerprint,
                source_name=source_name[:200],
                raw_tables=tables,
                row_counts=res.row_counts,
                note=note[:500],
                created_by=actor.principal_id,
            )
        )
        proj.current_revision = rev_no
        proj.name = data.project.name
        s.add(ImportAttempt(project_id=pid, source_name=source_name[:200], fingerprint=res.fingerprint, accepted=True, revision=rev_no, issues=[], created_by=actor.principal_id))
        _snapshots(s, pid, rev_no, res.fingerprint, data)
        stale = _invalidate_reviews(s, actor, pid, rev_no)
        audit(s, actor, "import_accepted", pid, revision=rev_no, fingerprint=res.fingerprint, invalidated_reviews=stale)
        return {"accepted": True, "project_id": pid, "revision": rev_no, "fingerprint": res.fingerprint, "invalidated_reviews": stale, "row_counts": res.row_counts}


def _project_exists(pid: str) -> bool:
    with session_scope() as s:
        return s.get(ProjectRow, pid) is not None


def restore_revision(actor: Actor, project_id: str, revision: int) -> dict[str, Any]:
    """Rollback by re-issuing an old revision's records as a new revision; history is never rewritten."""
    actor.require("import", project_id)
    with session_scope() as s:
        old = s.scalar(select(DatasetRevision).where(DatasetRevision.project_id == project_id, DatasetRevision.revision == revision))
        if old is None:
            raise ServiceError(404, "revision not found")
        tables = old.raw_tables
    return import_batch(actor, tables, f"restore of revision {revision}", project_id, note=f"restored from revision {revision}")


def _snapshots(s: Session, pid: str, rev: int, fp: str, data: ProjectData) -> None:
    inputs = build_inputs(data)
    seen: set[str] = set()

    def evidence(evidence_id: str, table: str, key: str, when: str | None, summary: str) -> None:
        if evidence_id and evidence_id not in seen:
            seen.add(evidence_id)
            s.add(EvidenceRow(project_id=pid, revision=rev, evidence_id=evidence_id, source_table=table, source_key=key, record_date=when, summary=summary[:2000]))

    cpm = run_cpm(inputs)
    s.add(
        Snapshot(
            project_id=pid,
            revision=rev,
            kind="baseline",
            fingerprint=fp,
            payload={
                "contract_completion": data.project.contract_completion.isoformat(),
                "activities": {
                    a: [x.baseline_start.isoformat() if x.baseline_start else None, x.baseline_finish.isoformat() if x.baseline_finish else None]
                    for a, x in data.activities.items()
                },
            },
        )
    )
    s.add(
        Snapshot(
            project_id=pid,
            revision=rev,
            kind="forecast",
            fingerprint=fp,
            payload={
                "status_date": data.project.status_date.isoformat(),
                "forecast_finish": inputs.to_date(cpm.finish_index).isoformat(),
                "variance_days": cpm.finish_index - inputs.contract_index,
                "critical_paths": cpm.critical_paths,
                "activities": {a: [t.early_start, t.early_finish, t.total_float, t.state] for a, t in cpm.times.items()},
            },
        )
    )
    for r in data.progress:
        evidence(r.evidence_id, "progress", r.record_id, r.record_date.isoformat(), f"{r.activity_id}: {r.percent_complete:.0f}% complete at {r.record_date}")
    for o in data.orders.values():
        evidence(o.evidence_id, "orders", o.order_id, (o.revision_date or o.order_date).isoformat(), f"{o.item}: supplier ETA {o.revised_eta} (baseline {o.baseline_eta})")
    for g in data.gates:
        evidence(g.evidence_id, "gates", g.gate_id, None, f"{g.name}: {g.status}")
    for c in data.changes:
        evidence(c.evidence_id, "approved_changes", c.change_id, c.approved_on.isoformat(), c.description)


def _invalidate_reviews(s: Session, actor: Actor, pid: str, new_rev: int) -> int:
    n = 0
    for r in s.scalars(select(Review).where(Review.project_id == pid, Review.state.in_(["submitted", "paused", "approved"]))):
        if r.input_revision < new_rev:
            s.add(
                ReviewEvent(
                    review_id=r.id,
                    project_id=pid,
                    action="invalidate",
                    accepted=True,
                    reason=f"inputs changed: revision {r.input_revision} superseded by {new_rev}",
                    actor=actor.principal_id,
                    role=actor.role,
                    scenario_hash=r.scenario_hash,
                    input_revision=r.input_revision,
                )
            )
            r.state = "stale"
            r.version += 1
            r.updated_at = utcnow()
            n += 1
    return n


# ---------- views ----------


def overview(actor: Actor, pid: str) -> dict[str, Any]:
    actor.require("read", pid)
    with session_scope() as s:
        rev, data = project_data(s, pid)
        fc = s.scalar(select(Snapshot).where(Snapshot.project_id == pid, Snapshot.revision == rev.revision, Snapshot.kind == "forecast"))
        latest = s.scalar(
            select(SolverRun).where(SolverRun.project_id == pid, SolverRun.revision == rev.revision, SolverRun.status == "complete").order_by(SolverRun.created_at.desc())
        )
        approved = s.scalar(select(Review).where(Review.project_id == pid, Review.state == "approved", Review.input_revision == rev.revision))
        pending_gates = [g for g in data.gates if g.status != "passed"]
        out: dict[str, Any] = {
            "project_id": pid,
            "name": data.project.name,
            "synthetic": data.project.synthetic,
            "revision": rev.revision,
            "fingerprint": rev.fingerprint,
            "status_date": data.project.status_date.isoformat(),
            "timezone": data.project.timezone,
            "contract_completion": data.project.contract_completion.isoformat(),
            "baseline_completion": next((m.baseline_date.isoformat() for m in data.milestones if m.activity_id == data.project.finish_activity_id), None),
            "precedence_forecast_finish": fc.payload["forecast_finish"] if fc else None,
            "precedence_variance_days": fc.payload["variance_days"] if fc else None,
            "recovery_budget_aed": str(fils_to_aed(data.recovery_budget_fils())),
            "activity_count": len(data.activities),
            "outstanding_gates": [
                {"gate_id": g.gate_id, "name": g.name, "kind": g.kind, "earliest_review_slot": str(g.earliest_review_slot), "responsible_role": g.responsible_role}
                for g in pending_gates
            ],
            "latest_analysis": None,
            "approved_review": {"review_id": approved.id, "scenario_id": approved.scenario_id} if approved else None,
        }
        if latest is not None:
            r = latest.result
            first = (r.get("alternatives") or [{}])[0]
            out["latest_analysis"] = {
                "run_id": latest.id,
                "request": latest.request,
                "resource_forecast_finish": r.get("resource_forecast_finish"),
                "forecast_variance_days": r.get("forecast_variance_days"),
                "target_outcome": r.get("target_outcome"),
                "recommended": {k: first.get(k) for k in ("label", "finish", "recovery_days", "residual_delay_days", "cost_aed", "remaining_budget_aed", "approved", "status")},
            }
        return out


def schedule_view(actor: Actor, pid: str, run_id: str | None = None, alt_index: int = 0) -> dict[str, Any]:
    actor.require("read", pid)
    with session_scope() as s:
        rev, data = project_data(s, pid)
        inputs = build_inputs(data)
        cpm = run_cpm(inputs)
        scen = None
        if run_id:
            run = s.get(SolverRun, run_id)
            if run is None or run.project_id != pid:
                raise ServiceError(404, "run not found")
            alts = run.result.get("alternatives", [])
            if alt_index < len(alts) and alts[alt_index].get("plan"):
                scen = alts[alt_index]["plan"]
        crit = cpm.critical_ids()
        acts = []
        for aid, a in data.activities.items():
            t = cpm.times[aid]
            row = {
                "id": aid,
                "wbs": a.wbs,
                "name": a.name,
                "kind": a.kind,
                "trade": a.trade,
                "zone": a.zone,
                "state": t.state,
                "baseline_start": a.baseline_start.isoformat() if a.baseline_start else None,
                "baseline_finish": a.baseline_finish.isoformat() if a.baseline_finish else None,
                "start": inputs.to_date(t.early_start).isoformat(),
                "finish": inputs.to_date(max(t.early_start, t.early_finish - 1)).isoformat(),
                "float_wd": t.total_float,
                "critical": aid in crit,
                "gate_status": inputs.acts[aid].gate_status,
            }
            if scen is not None:
                row["scenario_start"] = inputs.to_date(int(scen["starts"][aid])).isoformat()
                row["scenario_finish"] = inputs.to_date(max(int(scen["starts"][aid]), int(scen["finishes"][aid]) - 1)).isoformat()
                row["scenario_mode"] = scen["modes"].get(aid)
            acts.append(row)
        acts.sort(key=lambda r: (r["wbs"].split(".")[0].zfill(3), r["start"], r["id"]))
        return {
            "project_id": pid,
            "revision": rev.revision,
            "status_date": data.project.status_date.isoformat(),
            "contract_completion": data.project.contract_completion.isoformat(),
            "forecast_finish": inputs.to_date(cpm.finish_index).isoformat(),
            "activities": acts,
            "dependencies": [{"from": lk.predecessor_id, "to": lk.successor_id, "lag": lk.lag_days} for lk in cpm.active_links],
            "critical_paths": cpm.critical_paths,
            "near_critical": cpm.near_critical,
            "milestones": [{"id": m.activity_id, "name": m.name, "contract_date": m.contract_date.isoformat()} for m in data.milestones],
        }


def delay_view(actor: Actor, pid: str) -> dict[str, Any]:
    actor.require("read", pid)
    with session_scope() as s:
        rev, data = project_data(s, pid)
        out = analyse_delays(data)
        ev = {e.evidence_id: e.summary for e in s.scalars(select(EvidenceRow).where(EvidenceRow.project_id == pid, EvidenceRow.revision == rev.revision))}
        out["evidence"] = ev
        out["revision"] = rev.revision
        return out


def resources_view(actor: Actor, pid: str) -> dict[str, Any]:
    actor.require("read", pid)
    with session_scope() as s:
        rev, data = project_data(s, pid)
        inputs = build_inputs(data)
        cpm = run_cpm(inputs)
    weeks: dict[str, dict[str, int]] = {}
    status = inputs.status_index
    for al in data.allocations:
        if al.mode_id != "NORMAL":
            continue
        t = cpm.times[al.activity_id]
        for d in range(max(t.early_start, status), t.early_finish):
            day = inputs.to_date(d)
            if not inputs.acts[al.activity_id].calendar.is_working(d):
                continue
            wk = (day - timedelta(days=day.weekday())).isoformat()
            cell = weeks.setdefault(al.resource_id, {})
            cell[wk] = max(cell.get(wk, 0), 0) + al.units
    resources = []
    for rid, r in data.resources.items():
        per_week = weeks.get(rid, {})
        days_in_week = len(data.calendars[r.calendar_id].working_weekdays)  # type: ignore[attr-defined]
        resources.append(
            {
                "resource_id": rid,
                "name": r.name,
                "kind": r.kind,
                "capacity": r.capacity,
                "subcontractor": r.subcontractor,
                "window": [str(r.available_from) if r.available_from else None, str(r.available_to) if r.available_to else None],
                "weekly_utilisation": {wk: round(v / (r.capacity * days_in_week), 2) for wk, v in sorted(per_week.items())},
            }
        )
    procurement = []
    for o in data.orders.values():
        procurement.append(
            {
                "order_id": o.order_id,
                "item": o.item,
                "supplier": o.supplier,
                "baseline_eta": o.baseline_eta.isoformat(),
                "revised_eta": o.revised_eta.isoformat(),
                "confidence": o.eta_confidence,
                "evidence_id": o.evidence_id,
                "deliveries": [{"option_id": d.option_id, "date": d.planned_date.isoformat(), "quantity": d.quantity} for d in data.deliveries if d.order_id == o.order_id],
                "linked": [
                    {"activity_id": ml.activity_id, "float_wd": cpm.times[ml.activity_id].total_float, "start": inputs.to_date(cpm.times[ml.activity_id].early_start).isoformat()}
                    for ml in data.material_links
                    if ml.order_id == o.order_id
                ],
            }
        )
    gates = [
        {
            "gate_id": g.gate_id,
            "activity_id": g.activity_id,
            "name": g.name,
            "kind": g.kind,
            "status": g.status,
            "responsible_role": g.responsible_role,
            "evidence_id": g.evidence_id,
            "earliest_review_slot": str(g.earliest_review_slot) if g.earliest_review_slot else None,
            "planned": inputs.to_date(cpm.times[g.activity_id].early_start).isoformat(),
            "downstream": sorted(lk.successor_id for lk in cpm.active_links if lk.predecessor_id == g.activity_id),
        }
        for g in data.gates
    ]
    return {
        "project_id": pid,
        "revision": rev.revision,
        "resources": resources,
        "procurement": procurement,
        "gates": gates,
        "options": {
            "modes": len(data.modes),
            "resource_options": [
                {"option_id": o.option_id, "resource_id": o.resource_id, "description": o.description, "cost_aed": str(fils_to_aed(o.cost_fils()))} for o in data.resource_options
            ],
        },
    }


# ---------- simulations ----------


_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="solver")
_jobs: dict[str, str] = {}
_jobs_lock = threading.Lock()


def _cache_key(fp: str, req: ScenarioRequest) -> str:
    return hashlib.sha256(json.dumps({"fp": fp, "policy": POLICY_VERSION, **req.fingerprint_part()}, sort_keys=True).encode()).hexdigest()


def start_simulation(actor: Actor, pid: str, req: ScenarioRequest) -> dict[str, Any]:
    actor.require("simulate", pid)
    with session_scope() as s:
        rev, data = project_data(s, pid)
        for oid in req.overrides.delivery_shift_days:
            if oid not in data.orders:
                raise ServiceError(422, f"unknown order '{oid}'")
        key = _cache_key(rev.fingerprint, req)
        existing = s.scalar(
            select(SolverRun).where(SolverRun.project_id == pid, SolverRun.cache_key == key, SolverRun.status.in_(["complete", "running"])).order_by(SolverRun.created_at.desc())
        )
        if existing is not None:
            return {"run_id": existing.id, "status": existing.status, "cached": True}
        run = SolverRun(
            project_id=pid,
            revision=rev.revision,
            cache_key=key,
            request={
                **req.fingerprint_part(),
                "delivery_shift_days": req.overrides.delivery_shift_days,
                "excluded_options": sorted(req.overrides.excluded_options),
                "include_levers": req.include_levers,
            },
            assumptions=ASSUMPTIONS,
            status="running",
            result={},
            created_by=actor.principal_id,
        )
        s.add(run)
        s.flush()
        run_id = run.id
        audit(s, actor, "simulation_started", pid, run_id=run_id)
    _pool.submit(_run_simulation, run_id, data, req)
    return {"run_id": run_id, "status": "running", "cached": False}


ASSUMPTIONS = [
    "Calendar days for milestone variance and recovery; working days for task durations and float",
    "Incremental costs are charged against the unchanged forecast; fixed charges counted once",
    "Only approved modes, resource additions, delivery options and resequencing alternatives are used",
    "Pending inspections are modelled at their earliest review slot and remain unapproved",
    "Material is usable from the day after its delivery date",
    "Time-related site overhead savings are not credited",
]


def _run_simulation(run_id: str, data: ProjectData, req: ScenarioRequest) -> None:
    t0 = time.perf_counter()
    try:
        result = analyse(data, req)
        status = "complete" if result.get("status") == "ok" else "failed"
    except ScheduleError as exc:
        result, status = {"status": "invalid_input", "error": str(exc)}, "failed"
    except Exception as exc:  # noqa: BLE001 - recorded on the run and shown to the caller
        result, status = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}, "failed"
    with session_scope() as s:
        run = s.get(SolverRun, run_id)
        if run is not None:
            run.result = json.loads(json.dumps(result, default=str))
            run.status = status
            run.wall_time_s = round(time.perf_counter() - t0, 2)


def get_run(actor: Actor, pid: str, run_id: str) -> dict[str, Any]:
    actor.require("read", pid)
    with session_scope() as s:
        run = s.get(SolverRun, run_id)
        if run is None or run.project_id != pid:
            raise ServiceError(404, "run not found")
        rev = current_revision(s, pid)
        return {
            "run_id": run.id,
            "status": run.status,
            "revision": run.revision,
            "stale": run.revision != rev.revision,
            "request": run.request,
            "assumptions": run.assumptions,
            "wall_time_s": run.wall_time_s,
            "created_at": run.created_at.isoformat(),
            "result": run.result,
        }


def list_runs(actor: Actor, pid: str) -> list[dict[str, Any]]:
    actor.require("read", pid)
    with session_scope() as s:
        rows = s.scalars(select(SolverRun).where(SolverRun.project_id == pid).order_by(SolverRun.created_at.desc()).limit(50))
        return [
            {"run_id": r.id, "status": r.status, "revision": r.revision, "request": r.request, "created_at": r.created_at.isoformat(), "wall_time_s": r.wall_time_s} for r in rows
        ]


def save_scenario(actor: Actor, pid: str, run_id: str, alt_index: int, label: str | None, parent_id: str | None) -> dict[str, Any]:
    actor.require("simulate", pid)
    with session_scope() as s:
        run = s.get(SolverRun, run_id)
        rev = current_revision(s, pid)
        if run is None or run.project_id != pid or run.status != "complete":
            raise ServiceError(404, "completed run not found")
        if run.revision != rev.revision:
            raise ServiceError(409, "run is based on an older input revision; re-run the simulation")
        alts = run.result.get("alternatives", [])
        if not 0 <= alt_index < len(alts) or not alts[alt_index].get("feasible"):
            raise ServiceError(422, "alternative has no plan")
        alt = alts[alt_index]
        req = ScenarioRequest(
            int(run.request["target"]),
            run.request.get("budget"),
            Overrides(run.request.get("delivery_shift_days", {}), frozenset(run.request.get("excluded_options", []))),
            float(run.request.get("time_limit", 20)),
        )
        h = scenario_hash(rev.fingerprint, req, alt)
        lineage, version = None, 1
        if parent_id:
            parent = s.get(ScenarioRow, parent_id)
            if parent is None or parent.project_id != pid:
                raise ServiceError(404, "parent scenario not found")
            lineage = parent.lineage_id
            version = (s.scalar(select(func.max(ScenarioRow.version)).where(ScenarioRow.lineage_id == lineage)) or 0) + 1
        sid = new_id()
        row = ScenarioRow(
            id=sid,
            project_id=pid,
            revision=rev.revision,
            input_fingerprint=rev.fingerprint,
            solver_run_id=run.id,
            lineage_id=lineage or sid,
            version=version,
            parent_id=parent_id,
            label=(label or alt["label"])[:200],
            scenario_hash=h,
            alternative=alt,
            request=run.request,
            created_by=actor.principal_id,
        )
        s.add(row)
        s.flush()
        audit(s, actor, "scenario_saved", pid, scenario_id=row.id, version=version, scenario_hash=h)
        return scenario_dict(row, rev.revision)


def scenario_dict(row: ScenarioRow, current_rev: int) -> dict[str, Any]:
    a = row.alternative
    return {
        "scenario_id": row.id,
        "lineage_id": row.lineage_id,
        "version": row.version,
        "parent_id": row.parent_id,
        "label": row.label,
        "revision": row.revision,
        "stale": row.revision != current_rev,
        "scenario_hash": row.scenario_hash,
        "solver_run_id": row.solver_run_id,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat(),
        "finish": a.get("finish"),
        "recovery_days": a.get("recovery_days"),
        "residual_delay_days": a.get("residual_delay_days"),
        "cost_aed": a.get("cost_aed"),
        "approved": a.get("approved"),
        "approval_label": a.get("approval_label"),
        "validated": a.get("validated"),
        "status": a.get("status"),
        "request": row.request,
        "interventions": a.get("interventions", []),
        "controlling": a.get("controlling", {}).get("summary"),
    }


def list_scenarios(actor: Actor, pid: str) -> list[dict[str, Any]]:
    actor.require("read", pid)
    with session_scope() as s:
        rev = current_revision(s, pid)
        return [scenario_dict(r, rev.revision) for r in s.scalars(select(ScenarioRow).where(ScenarioRow.project_id == pid).order_by(ScenarioRow.created_at.desc()))]


def compare(actor: Actor, pid: str, scenario_ids: list[str]) -> dict[str, Any]:
    actor.require("read", pid)
    with session_scope() as s:
        rev = current_revision(s, pid)
        rows = []
        for sid in scenario_ids[:8]:
            r = s.get(ScenarioRow, sid)
            if r is None or r.project_id != pid:
                raise ServiceError(404, f"scenario {sid} not found")
            rows.append(scenario_dict(r, rev.revision))
        return {"rows": rows}


# ---------- reviews ----------


def submit_review(actor: Actor, pid: str, scenario_id: str, idempotency_key: str, channel: str = "api") -> dict[str, Any]:
    actor.require("submit", pid)
    if not idempotency_key or len(idempotency_key) > 128:
        raise ServiceError(422, "idempotency key required (max 128 characters)")
    with session_scope() as s:
        existing = s.scalar(select(Review).where(Review.idempotency_key == idempotency_key))
        if existing is not None:
            if existing.scenario_id != scenario_id or existing.project_id != pid:
                raise ServiceError(409, "idempotency key already used for a different submission")
            return review_dict(s, existing) | {"replayed": True}
        rev = current_revision(s, pid)
        sc = s.get(ScenarioRow, scenario_id)
        if sc is None or sc.project_id != pid:
            raise ServiceError(404, "scenario not found")
        if sc.revision != rev.revision:
            raise ServiceError(409, "scenario is based on an older input revision")
        if not sc.alternative.get("validated") or not sc.alternative.get("approved"):
            raise ServiceError(422, "only validated scenarios within the approved budget can be submitted")
        open_ = s.scalar(select(Review).where(Review.scenario_id == scenario_id, Review.state.in_(["submitted", "paused"])))
        if open_ is not None:
            raise ServiceError(409, "scenario already has an open review", {"review_id": open_.id})
        r = Review(
            project_id=pid,
            scenario_id=scenario_id,
            scenario_hash=sc.scenario_hash,
            input_revision=rev.revision,
            idempotency_key=idempotency_key,
            state="submitted",
            submitted_by=actor.principal_id,
            submitted_role=actor.role,
        )
        s.add(r)
        s.flush()
        s.add(
            ReviewEvent(
                review_id=r.id,
                project_id=pid,
                action="submit",
                accepted=True,
                actor=actor.principal_id,
                role=actor.role,
                channel=channel,
                scenario_hash=sc.scenario_hash,
                input_revision=rev.revision,
                idempotency_key=idempotency_key,
            )
        )
        audit(s, actor, "review_submitted", pid, review_id=r.id, scenario_id=scenario_id)
        return review_dict(s, r)


def decide(
    actor: Actor,
    review_id: str,
    action: str,
    expected_version: int,
    scenario_hash_: str,
    input_revision: int,
    comment: str = "",
    channel: str = "api",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    if action not in DECISIONS:
        raise ServiceError(422, f"unknown action '{action}'")
    with session_scope() as s:
        r = s.get(Review, review_id)
        if r is None:
            raise ServiceError(404, "review not found")
        actor.require("read", r.project_id)
        if idempotency_key:
            prior = s.scalar(select(ReviewEvent).where(ReviewEvent.review_id == review_id, ReviewEvent.idempotency_key == idempotency_key, ReviewEvent.accepted.is_(True)))
            if prior is not None:
                if prior.action != action:
                    raise ServiceError(409, "idempotency key already used for a different decision")
                return review_dict(s, r) | {"replayed": True}

        def refuse(status: int, reason: str) -> ServiceError:
            s.add(
                ReviewEvent(
                    review_id=r.id,
                    project_id=r.project_id,
                    action=action,
                    accepted=False,
                    reason=reason,
                    actor=actor.principal_id,
                    role=actor.role,
                    channel=channel,
                    scenario_hash=scenario_hash_[:64],
                    input_revision=input_revision,
                    idempotency_key=idempotency_key,
                    comment=comment[:1000],
                )
            )
            audit(s, actor, "decision_refused", r.project_id, review_id=r.id, action=action, reason=reason)
            return ServiceError(status, reason)

        if not actor.can("decide"):
            err = refuse(403, f"role '{actor.role}' cannot record review decisions")
            s.commit()
            raise err
        rev = current_revision(s, r.project_id)
        problem = None
        if r.state == "stale" or r.input_revision != rev.revision or input_revision != rev.revision:
            problem = (409, "stale: project inputs changed after submission; re-run and resubmit")
        elif scenario_hash_ != r.scenario_hash:
            problem = (409, "stale: scenario hash does not match the submitted scenario")
        elif expected_version != r.version:
            problem = (409, f"stale update: review is at version {r.version}, not {expected_version}")
        elif (r.state, action) not in TRANSITIONS:
            problem = (409, f"cannot {action} a review in state '{r.state}'")
        if problem:
            err = refuse(*problem)
            s.commit()
            raise err
        r.state = TRANSITIONS[(r.state, action)]
        r.version += 1
        r.updated_at = utcnow()
        s.add(
            ReviewEvent(
                review_id=r.id,
                project_id=r.project_id,
                action=action,
                accepted=True,
                actor=actor.principal_id,
                role=actor.role,
                channel=channel,
                scenario_hash=r.scenario_hash,
                input_revision=r.input_revision,
                idempotency_key=idempotency_key,
                comment=comment[:1000],
            )
        )
        audit(s, actor, "review_decision", r.project_id, review_id=r.id, action=action, new_state=r.state)
        return review_dict(s, r)


def review_dict(s: Session, r: Review) -> dict[str, Any]:
    events = s.scalars(select(ReviewEvent).where(ReviewEvent.review_id == r.id).order_by(ReviewEvent.created_at))
    sc = s.get(ScenarioRow, r.scenario_id)
    return {
        "review_id": r.id,
        "project_id": r.project_id,
        "scenario_id": r.scenario_id,
        "scenario_label": sc.label if sc else None,
        "scenario_version": sc.version if sc else None,
        "scenario_hash": r.scenario_hash,
        "input_revision": r.input_revision,
        "state": r.state,
        "version": r.version,
        "submitted_by": r.submitted_by,
        "created_at": r.created_at.isoformat(),
        "updated_at": r.updated_at.isoformat(),
        "note": "A local approval records a planning decision only. It does not approve inspections or instruct site work.",
        "history": [
            {
                "action": e.action,
                "accepted": e.accepted,
                "reason": e.reason,
                "actor": e.actor,
                "role": e.role,
                "channel": e.channel,
                "at": e.created_at.isoformat(),
                "comment": e.comment,
            }
            for e in events
        ],
    }


def list_reviews(actor: Actor, pid: str) -> list[dict[str, Any]]:
    actor.require("read", pid)
    with session_scope() as s:
        return [review_dict(s, r) for r in s.scalars(select(Review).where(Review.project_id == pid).order_by(Review.created_at.desc()))]


def verify_callback(settings: Settings, body: bytes, timestamp: str, signature: str, now: float | None = None) -> None:
    secret = settings.approval_callback_secret.get_secret_value()
    if not secret:
        raise ServiceError(503, "approval callbacks are not configured")
    try:
        ts = int(timestamp)
    except ValueError as exc:
        raise ServiceError(401, "invalid timestamp") from exc
    if abs((now or time.time()) - ts) > CALLBACK_MAX_AGE_S:
        raise ServiceError(401, "callback expired")
    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature.removeprefix("sha256=")):
        raise ServiceError(401, "invalid signature")


def approval_callback(body: bytes, timestamp: str, signature: str) -> dict[str, Any]:
    """Power Automate approval result. Signed, fresh, idempotent and bound to the submitted scenario."""
    settings = get_settings()
    verify_callback(settings, body, timestamp, signature)
    try:
        payload = json.loads(body)
        approver = str(payload["approver_principal_id"])
        review_id = str(payload["review_id"])
        action = str(payload["action"])
        key = str(payload["idempotency_key"])
    except (KeyError, ValueError, TypeError) as exc:
        raise ServiceError(422, "malformed callback") from exc
    if payload.get("source") == "chat":
        raise ServiceError(422, "approvals from chat messages are not accepted; use the approval flow")
    with session_scope() as s:
        p = s.get(Principal, approver)
        if p is None:
            raise ServiceError(403, "approver not recognised")
        actor = Actor(p.principal_id, p.display_name, p.role, tuple(p.projects), p.is_demo)
    return decide(
        actor,
        review_id,
        action,
        int(payload.get("expected_version", -1)),
        str(payload.get("scenario_hash", "")),
        int(payload.get("input_revision", -1)),
        str(payload.get("comment", "")),
        channel="power_automate",
        idempotency_key=key,
    )


# ---------- ledger mirror ----------


def ledger_guard(settings: Settings) -> dict[str, Any]:
    """Refuse live calls if the external ledger was replaced or rolled back."""
    from pmcopilot.ledger import CostLedger, LedgerError

    led = CostLedger(settings.ledger_path, settings.effective_budget_usd())
    lid = led.ledger_id()
    committed = led.totals()["committed_micro_usd"]
    with session_scope() as s:
        mirrors = list(s.scalars(select(LedgerMirror)))
        for m in mirrors:
            if m.ledger_id != lid and m.committed_micro_usd > 0:
                raise LedgerError("cost ledger was replaced after spending was recorded; refusing live calls")
            if m.ledger_id == lid and committed < m.committed_micro_usd:
                raise LedgerError("cost ledger shows less spend than previously recorded; refusing live calls")
        mirror = s.get(LedgerMirror, lid)
        if mirror is None:
            s.add(LedgerMirror(ledger_id=lid, committed_micro_usd=committed))
        else:
            mirror.committed_micro_usd = committed
            mirror.updated_at = datetime.now(UTC)
    return led.summary()


def record_event(investigation_id: str, ev: dict[str, Any]) -> None:
    with session_scope() as s:
        payload = {
            k: v
            for k, v in ev.items()
            if k not in ("seq", "agent", "event_type", "trace_kind", "evidence_ids", "tool", "input_tokens", "output_tokens", "cost_micro_usd", "elapsed_ms")
        }
        s.add(
            AgentEvent(
                investigation_id=investigation_id,
                seq=ev["seq"],
                agent=ev["agent"],
                event_type=ev["event_type"],
                tool=ev.get("tool"),
                payload=json.loads(json.dumps(payload, default=str)),
                evidence_ids=list(ev.get("evidence_ids", [])),
                trace_kind=ev["trace_kind"],
                input_tokens=int(ev.get("input_tokens", 0)),
                output_tokens=int(ev.get("output_tokens", 0)),
                cost_micro_usd=int(ev.get("cost_micro_usd", 0)),
                elapsed_ms=int(ev.get("elapsed_ms", 0)),
            )
        )

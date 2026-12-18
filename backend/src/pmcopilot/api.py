"""HTTP API. Every route is project-scoped and checked against the caller's role."""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import (
    Depends,
    FastAPI,
    File,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from pmcopilot import exports, investigations, service
from pmcopilot.dataset import OPTIONAL_TABLES, SCHEMA, read_csv_text, read_workbook
from pmcopilot.db import (
    DatasetRevision,
    ImportAttempt,
    ProjectRow,
    init_engine,
    session_scope,
)
from pmcopilot.domain import aed_to_fils
from pmcopilot.inputs import Overrides, build_inputs
from pmcopilot.ledger import CostLedger, LedgerError
from pmcopilot.scenarios import ScenarioRequest
from pmcopilot.service import Actor, ServiceError
from pmcopilot.settings import REPO_ROOT, get_settings

MAX_XLSX_ENTRIES = 200
MAX_XLSX_UNCOMPRESSED = 60_000_000
MAX_RATIO = 120
TABLE_NAME = re.compile(r"^[a-z_]{3,40}$")


@asynccontextmanager
async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
    init_engine(get_settings().database_url)
    investigations.recover_interrupted()
    yield


app = FastAPI(title="Project Management Copilot API", version="1.0.0", lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in get_settings().cors_origins.split(",") if o.strip()],
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
)


@app.exception_handler(ServiceError)
async def _service_error(_: Request, exc: ServiceError) -> JSONResponse:
    return JSONResponse({"error": exc.message, "detail": exc.detail}, status_code=exc.status)


def actor(authorization: Annotated[str | None, Header()] = None) -> Actor:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "bearer token required")
    return service.authenticate(authorization.removeprefix("Bearer ").strip())


ActorDep = Annotated[Actor, Depends(actor)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DeliveryShiftIn(Strict):
    order_id: str = Field(max_length=64)
    days: int = Field(ge=-60, le=120)


class SimulationIn(Strict):
    target_recovery_days: int = Field(12, ge=1, le=120)
    budget_aed: str | None = Field(None, max_length=20, description="AED with up to two decimals; omit for the approved budget")
    delivery_shifts: list[DeliveryShiftIn] = Field(default_factory=list, max_length=10)
    excluded_options: list[str] = Field(default_factory=list, max_length=60)
    include_levers: bool = True
    time_limit_s: float = Field(20, ge=2, le=60)


class ScenarioIn(Strict):
    run_id: str = Field(max_length=32)
    alternative_index: int = Field(ge=0, le=10)
    label: str | None = Field(None, max_length=200)
    parent_id: str | None = Field(None, max_length=32)


class CompareIn(Strict):
    scenario_ids: list[str] = Field(min_length=1, max_length=8)


class ReviewIn(Strict):
    scenario_id: str = Field(max_length=32)


class DecisionIn(Strict):
    action: str = Field(pattern="^(approve|reject|pause|resume)$")
    expected_version: int
    scenario_hash: str = Field(max_length=64)
    input_revision: int
    comment: str = Field("", max_length=1000)


class InvestigationIn(Strict):
    question: str = Field(min_length=5, max_length=1200)
    mode: str = Field("mock", pattern="^(mock|live)$")
    authorise_paid: bool = False
    max_usd: float | None = Field(None, gt=0, le=4)
    follow_up_of: str | None = Field(None, max_length=32, description="Earlier question in the same conversation")


def _request(body: SimulationIn) -> ScenarioRequest:
    try:
        budget = aed_to_fils(body.budget_aed) if body.budget_aed else None
    except ValueError as exc:
        raise ServiceError(422, str(exc)) from None
    if budget is not None and budget < 0:
        raise ServiceError(422, "budget cannot be negative")
    shifts: dict[str, int] = {}
    for sh in body.delivery_shifts:
        shifts[sh.order_id] = shifts.get(sh.order_id, 0) + sh.days
    return ScenarioRequest(body.target_recovery_days, budget, Overrides(shifts, frozenset(body.excluded_options)), body.time_limit_s, include_levers=body.include_levers)


# ---------- general ----------


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"status": "ok"}


@app.get("/api/me")
def me(a: ActorDep) -> dict[str, Any]:
    return {
        "principal_id": a.principal_id,
        "display_name": a.display_name,
        "role": a.role,
        "projects": list(a.projects),
        "is_demo": a.is_demo,
        "permissions": sorted(service.ROLE_PERMS[a.role]),
    }


@app.get("/api/settings")
def settings_view(a: ActorDep) -> dict[str, Any]:
    s = get_settings()
    out: dict[str, Any] = s.public_view()
    try:
        out["ledger"] = CostLedger(s.ledger_path, s.effective_budget_usd()).summary()
    except LedgerError as exc:
        out["ledger"] = {"status": "unavailable", "reason": str(exc)}
    out["note"] = "No model is called on startup, navigation, import or refresh. Mock investigations make no external calls."
    return out


@app.get("/api/projects")
def projects(a: ActorDep) -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = s.scalars(select(ProjectRow).where(ProjectRow.current_revision > 0).order_by(ProjectRow.project_id))
        return [
            {"project_id": r.project_id, "name": r.name, "synthetic": r.synthetic, "revision": r.current_revision} for r in rows if "*" in a.projects or r.project_id in a.projects
        ]


@app.get("/api/projects/{pid}/overview")
def overview(pid: str, a: ActorDep) -> dict[str, Any]:
    return service.overview(a, pid)


@app.get("/api/projects/{pid}/schedule")
def schedule(pid: str, a: ActorDep, run_id: str | None = None, alternative: int = Query(0, ge=0, le=10)) -> dict[str, Any]:
    return service.schedule_view(a, pid, run_id, alternative)


@app.get("/api/projects/{pid}/delays")
def delays(pid: str, a: ActorDep) -> dict[str, Any]:
    return service.delay_view(a, pid)


@app.get("/api/projects/{pid}/resources")
def resources(pid: str, a: ActorDep) -> dict[str, Any]:
    return service.resources_view(a, pid)


@app.get("/api/projects/{pid}/revisions")
def revisions(pid: str, a: ActorDep) -> dict[str, Any]:
    a.require("read", pid)
    with session_scope() as s:
        proj = s.get(ProjectRow, pid)
        revs = s.scalars(select(DatasetRevision).where(DatasetRevision.project_id == pid).order_by(DatasetRevision.revision.desc()))
        attempts = s.scalars(select(ImportAttempt).where(ImportAttempt.project_id == pid).order_by(ImportAttempt.created_at.desc()).limit(30))
        return {
            "current_revision": proj.current_revision if proj else None,
            "revisions": [
                {
                    "revision": r.revision,
                    "parent_revision": r.parent_revision,
                    "fingerprint": r.fingerprint,
                    "source_name": r.source_name,
                    "note": r.note,
                    "row_counts": r.row_counts,
                    "created_by": r.created_by,
                    "created_at": r.created_at.isoformat(),
                }
                for r in revs
            ],
            "import_attempts": [
                {"accepted": i.accepted, "source_name": i.source_name, "revision": i.revision, "issues": i.issues[:50], "created_at": i.created_at.isoformat()} for i in attempts
            ],
        }


@app.post("/api/projects/{pid}/revisions/{revision}/restore")
def restore(pid: str, revision: int, a: ActorDep) -> dict[str, Any]:
    return service.restore_revision(a, pid, revision)


# ---------- import ----------


def _check_xlsx(content: bytes) -> None:
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile:
        raise ServiceError(422, "not a valid .xlsx file") from None
    infos = zf.infolist()
    if len(infos) > MAX_XLSX_ENTRIES:
        raise ServiceError(422, "workbook has too many parts")
    total = 0
    for i in infos:
        name = i.filename
        if name.startswith("/") or ".." in name.split("/") or "\\" in name:
            raise ServiceError(422, "workbook contains an unsafe path")
        if name.lower().endswith((".bin", ".exe", ".dll")) or "vbaProject" in name:
            raise ServiceError(422, "workbooks with macros or embedded binaries are not accepted")
        total += i.file_size
        if i.compress_size and i.file_size / i.compress_size > MAX_RATIO:
            raise ServiceError(422, "workbook compression ratio is suspicious")
    if total > MAX_XLSX_UNCOMPRESSED:
        raise ServiceError(422, "workbook expands beyond the size limit")


@app.post("/api/imports")
async def import_files(a: ActorDep, files: Annotated[list[UploadFile], File()], project_id: str | None = None) -> dict[str, Any]:
    if not a.can("import"):
        raise ServiceError(403, "role may not import")
    settings = get_settings()
    if not files or len(files) > len(SCHEMA):
        raise ServiceError(422, f"upload one .xlsx workbook or up to {len(SCHEMA)} CSV files")
    tables: dict[str, list[dict[str, str]]] = {}
    total = 0
    names = []
    for f in files:
        content = await f.read(settings.max_upload_bytes + 1)
        total += len(content)
        if len(content) > settings.max_upload_bytes or total > settings.max_upload_bytes:
            raise ServiceError(413, "upload exceeds the size limit")
        raw_name = (f.filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        stem, _, ext = raw_name.rpartition(".")
        ext = ext.lower()
        names.append(re.sub(r"[^A-Za-z0-9._-]", "_", raw_name)[:80])
        if ext == "xlsx":
            if len(files) != 1:
                raise ServiceError(422, "upload a workbook on its own")
            _check_xlsx(content)
            try:
                tables = read_workbook(content)
            except Exception:  # noqa: BLE001 - parser internals are not reported to the caller
                raise ServiceError(422, "workbook could not be read") from None
        elif ext == "csv":
            table = stem.lower()
            if not TABLE_NAME.match(table) or table not in SCHEMA:
                raise ServiceError(422, f"unknown table file '{names[-1]}'", {"expected": sorted(SCHEMA)})
            try:
                text = content.decode("utf-8-sig")
            except UnicodeDecodeError:
                raise ServiceError(422, f"{names[-1]} is not UTF-8 text") from None
            if "\x00" in text:
                raise ServiceError(422, f"{names[-1]} contains binary data")
            try:
                tables[table] = read_csv_text(text)
            except csv.Error:
                raise ServiceError(422, f"{names[-1]} is not valid CSV") from None
        else:
            raise ServiceError(422, "only .csv and .xlsx files are accepted")
    return service.import_batch(a, tables, ", ".join(names)[:200], project_id)


@app.get("/api/data-dictionary")
def data_dictionary() -> dict[str, Any]:
    return {
        "time_convention": _convention(),
        "tables": {
            t: {"optional": t in OPTIONAL_TABLES, "columns": [{"name": c, "type": typ, "required": req, "description": d} for c, typ, req, d in cols]} for t, cols in SCHEMA.items()
        },
    }


def _convention() -> str:
    from pmcopilot import calendar

    return (calendar.__doc__ or "").strip()


@app.get("/api/templates/{name}")
def template(name: str) -> Response:
    base = REPO_ROOT / "data" / "templates"
    allowed = {"import_template.xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "import_template_csv.zip": "application/zip"}
    if name not in allowed:
        raise HTTPException(404, "template not found")
    path = (base / name).resolve()
    if path.parent != base.resolve() or not path.exists():
        raise HTTPException(404, "template not found")
    return Response(path.read_bytes(), media_type=allowed[name], headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---------- simulations and scenarios ----------


@app.post("/api/projects/{pid}/simulations")
def simulate(pid: str, body: SimulationIn, a: ActorDep) -> dict[str, Any]:
    return service.start_simulation(a, pid, _request(body))


@app.get("/api/projects/{pid}/simulations")
def simulations(pid: str, a: ActorDep) -> list[dict[str, Any]]:
    return service.list_runs(a, pid)


@app.get("/api/projects/{pid}/simulations/{run_id}")
def simulation(pid: str, run_id: str, a: ActorDep, include_plans: bool = False) -> dict[str, Any]:
    out = service.get_run(a, pid, run_id)
    if not include_plans:
        for alt in out["result"].get("alternatives", []):
            alt.pop("plan", None)
            if isinstance(alt.get("validation"), dict):
                alt["validation"] = {k: v for k, v in alt["validation"].items() if k in ("valid", "violations", "blocked", "conditional_gates", "checks")}
    return out


@app.post("/api/projects/{pid}/scenarios")
def save_scenario(pid: str, body: ScenarioIn, a: ActorDep) -> dict[str, Any]:
    return service.save_scenario(a, pid, body.run_id, body.alternative_index, body.label, body.parent_id)


@app.get("/api/projects/{pid}/scenarios")
def scenarios(pid: str, a: ActorDep) -> list[dict[str, Any]]:
    return service.list_scenarios(a, pid)


@app.post("/api/projects/{pid}/scenarios/compare")
def compare(pid: str, body: CompareIn, a: ActorDep) -> dict[str, Any]:
    return service.compare(a, pid, body.scenario_ids)


# ---------- reviews ----------


@app.post("/api/projects/{pid}/reviews")
def submit_review(pid: str, body: ReviewIn, a: ActorDep, idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, Any]:
    return service.submit_review(a, pid, body.scenario_id, idempotency_key or "")


@app.get("/api/projects/{pid}/reviews")
def reviews(pid: str, a: ActorDep) -> list[dict[str, Any]]:
    return service.list_reviews(a, pid)


@app.post("/api/reviews/{review_id}/decision")
def decision(review_id: str, body: DecisionIn, a: ActorDep, idempotency_key: Annotated[str | None, Header()] = None) -> dict[str, Any]:
    return service.decide(a, review_id, body.action, body.expected_version, body.scenario_hash, body.input_revision, body.comment, "api", idempotency_key)


@app.post("/api/callbacks/approval")
async def approval_callback(request: Request, x_signature: Annotated[str, Header()] = "", x_timestamp: Annotated[str, Header()] = "") -> dict[str, Any]:
    body = await request.body()
    if len(body) > 16_000:
        raise ServiceError(413, "callback too large")
    return service.approval_callback(body, x_timestamp, x_signature)


# ---------- investigations ----------


@app.post("/api/projects/{pid}/investigations")
def start_investigation(pid: str, body: InvestigationIn, a: ActorDep) -> dict[str, Any]:
    return investigations.start(a, pid, body.question, body.mode, body.authorise_paid, body.max_usd, body.follow_up_of)


@app.get("/api/projects/{pid}/investigations")
def list_investigations(pid: str, a: ActorDep) -> list[dict[str, Any]]:
    return investigations.list_for(a, pid)


@app.get("/api/projects/{pid}/investigations/{inv_id}")
def get_investigation(pid: str, inv_id: str, a: ActorDep) -> dict[str, Any]:
    return investigations.get(a, pid, inv_id)


# ---------- exports ----------


def _export_inputs(
    a: Actor, pid: str, scenario_ids: list[str], run_id: str | None
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any] | None]:
    ov = service.overview(a, pid)
    rows = service.compare(a, pid, scenario_ids)["rows"] if scenario_ids else service.list_scenarios(a, pid)[:6]
    plans: dict[str, dict[str, Any]] = {}
    from pmcopilot.db import ScenarioRow

    with session_scope() as s:
        _, data = service.project_data(s, pid)
        inputs = build_inputs(data)
        for r in rows:
            sc = s.get(ScenarioRow, r["scenario_id"])
            alt = dict(sc.alternative) if sc else {}
            plan = alt.get("plan") or {}
            alt["plan_dates"] = {
                aid: {
                    "mode": plan.get("modes", {}).get(aid, "NORMAL"),
                    "start": inputs.to_date(int(st)).isoformat(),
                    "finish": inputs.to_date(max(int(st), int(plan["finishes"][aid]) - 1)).isoformat(),
                }
                for aid, st in (plan.get("starts") or {}).items()
            }
            plans[r["scenario_id"]] = alt
    run = service.get_run(a, pid, run_id) if run_id else None
    if run is None and ov.get("latest_analysis"):
        run = service.get_run(a, pid, ov["latest_analysis"]["run_id"])
    return ov, rows, plans, run


@app.get("/api/projects/{pid}/exports/summary.pdf")
def export_pdf(pid: str, a: ActorDep, scenario_ids: Annotated[list[str] | None, Query()] = None, run_id: str | None = None) -> Response:
    ov, rows, _, run = _export_inputs(a, pid, scenario_ids or [], run_id)
    pdf = exports.pdf_summary(ov, rows, run, a.display_name)
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{pid}-recovery-summary.pdf"'})


@app.get("/api/projects/{pid}/exports/scenarios.xlsx")
def export_xlsx(pid: str, a: ActorDep, scenario_ids: Annotated[list[str] | None, Query()] = None, run_id: str | None = None) -> Response:
    ov, rows, plans, run = _export_inputs(a, pid, scenario_ids or [], run_id)
    data = exports.xlsx_workbook(ov, rows, plans, run)
    return Response(
        data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": f'attachment; filename="{pid}-scenarios.xlsx"'}
    )


# ---------- evaluation results ----------


@app.get("/api/evaluation")
def evaluation(a: ActorDep) -> dict[str, Any]:
    """Scored results only; answer keys are never readable by the application."""
    base = REPO_ROOT / "reports" / "evaluation"
    out: dict[str, Any] = {}
    for kind in ("offline", "mock", "live"):
        p = base / f"{kind}_latest.json"
        out[kind] = json.loads(p.read_text()) if p.exists() else None
    return out


def connector_app() -> FastAPI:
    from pmcopilot.connector import router

    app.include_router(router)
    return app


def main() -> None:
    import uvicorn

    uvicorn.run("pmcopilot.api:app", host="127.0.0.1", port=8102, workers=1)


connector_app()

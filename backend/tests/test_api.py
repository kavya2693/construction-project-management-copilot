"""API, connector and governance contracts on a throwaway SQLite database seeded with tiny projects."""

from __future__ import annotations

import copy
import csv
import hashlib
import hmac
import io
import json
import os
import time
import zipfile
from collections.abc import Iterator
from typing import Any

import pytest
from evaluation.tiny import INSTANCES, tables
from fastapi.testclient import TestClient

SECRET = "test-callback-secret"
SERIAL = "PRJ-TINY-SERIAL-CREW"
PARALLEL = "PRJ-TINY-PARALLEL-PATHS"
TOKENS = {
    "director": "t-director",
    "planner": "t-planner",
    "viewer": "t-viewer",
    "serial_planner": "t-serial-planner",
    "connector": "t-connector",
}


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    path = tmp_path_factory.mktemp("db") / "api.sqlite3"
    os.environ.update({"DATABASE_URL": f"sqlite:///{path}", "APPROVAL_CALLBACK_SECRET": SECRET, "SOLVER_TIME_LIMIT_S": "5"})
    from pmcopilot.settings import get_settings

    get_settings.cache_clear()
    from pmcopilot import api, db, service

    db.init_engine(f"sqlite:///{path}")
    db.Base.metadata.create_all(db.engine())
    with db.session_scope() as s:
        for pid, role, projects, token in [
            ("dir", "director", ["*"], TOKENS["director"]),
            ("plan", "planner", ["*"], TOKENS["planner"]),
            ("view", "viewer", ["*"], TOKENS["viewer"]),
            ("plan-serial", "planner", [SERIAL], TOKENS["serial_planner"]),
            ("conn", "connector", [PARALLEL], TOKENS["connector"]),
        ]:
            s.add(db.Principal(principal_id=pid, display_name=pid, role=role, projects=projects, token_sha256=service.token_hash(token), is_demo=True))
    system = service.Actor("dir", "dir", "director", ("*",), True)
    for t in INSTANCES:
        assert service.import_batch(system, tables(t), f"seed:{t.name}")["accepted"]
    with TestClient(api.app) as c:
        yield c
    for k in ("DATABASE_URL", "APPROVAL_CALLBACK_SECRET", "SOLVER_TIME_LIMIT_S"):
        os.environ.pop(k, None)
    get_settings.cache_clear()


def h(who: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKENS[who]}", **extra}


def simulate(c: TestClient, pid: str, who: str = "planner", **body: Any) -> dict[str, Any]:
    r = c.post(f"/api/projects/{pid}/simulations", headers=h(who), json={"target_recovery_days": 2, "time_limit_s": 5, **body})
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    for _ in range(240):
        out = c.get(f"/api/projects/{pid}/simulations/{run_id}", headers=h(who)).json()
        if out["status"] != "running":
            return out
        time.sleep(0.25)
    raise AssertionError("simulation did not finish")


def saved_review(c: TestClient, pid: str, key: str, target: int = 2) -> dict[str, Any]:
    run = simulate(c, pid, target_recovery_days=target)
    assert run["status"] == "complete", run
    sc = c.post(f"/api/projects/{pid}/scenarios", headers=h("planner"), json={"run_id": run["run_id"], "alternative_index": 0}).json()
    r = c.post(f"/api/projects/{pid}/reviews", headers=h("planner", **{"Idempotency-Key": key}), json={"scenario_id": sc["scenario_id"]})
    assert r.status_code == 200, r.text
    return r.json()


def decide(c: TestClient, rv: dict[str, Any], action: str, who: str = "director", **over: Any) -> Any:
    body = {"action": action, "expected_version": rv["version"], "scenario_hash": rv["scenario_hash"], "input_revision": rv["input_revision"], **over}
    return c.post(f"/api/reviews/{rv['review_id']}/decision", headers=h(who), json=body)


# ---------- authentication and scope ----------


def test_health_is_public_but_data_needs_a_token(client: TestClient) -> None:
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/projects").status_code == 401
    assert client.get("/api/projects", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_project_scope_hides_other_projects(client: TestClient) -> None:
    ids = [p["project_id"] for p in client.get("/api/projects", headers=h("serial_planner")).json()]
    assert ids == [SERIAL]
    assert client.get(f"/api/projects/{PARALLEL}/overview", headers=h("serial_planner")).status_code == 404


def test_viewer_cannot_simulate_or_import(client: TestClient) -> None:
    assert client.post(f"/api/projects/{SERIAL}/simulations", headers=h("viewer"), json={}).status_code == 403
    files = [("files", ("projects.csv", b"project_id\n", "text/csv"))]
    assert client.post("/api/imports", headers=h("viewer"), files=files).status_code == 403


def test_settings_never_expose_the_key(client: TestClient) -> None:
    body = client.get("/api/settings", headers=h("director")).text
    assert "openai_api_key" not in body and "sk-" not in body


def test_unknown_request_fields_are_rejected(client: TestClient) -> None:
    r = client.post(f"/api/projects/{SERIAL}/simulations", headers=h("planner"), json={"target_recovery_days": 2, "sql": "drop"})
    assert r.status_code == 422


# ---------- simulation results ----------


def test_simulation_reports_validated_alternatives_and_infeasibility(client: TestClient) -> None:
    ok = simulate(client, SERIAL)
    alt = ok["result"]["alternatives"][0]
    assert ok["status"] == "complete" and alt["feasible"] and alt["validated"]
    assert alt["recovery_days"] >= 2 and float(alt["cost_aed"]) == 2000.0
    bad = simulate(client, SERIAL, target_recovery_days=5)
    outcome = bad["result"]["target_outcome"]
    assert not outcome["achievable_within_budget"] and outcome["status"] == "infeasible"
    unc = next(a for a in bad["result"]["alternatives"] if "without budget cap" in a["label"])
    assert unc["feasible"] and not unc["approved"] and float(unc["cost_aed"]) == 7500.0


# ---------- reviews and governance ----------


def test_review_lifecycle_and_refusals(client: TestClient) -> None:
    rv = saved_review(client, SERIAL, "key-lifecycle")
    replay = client.post(f"/api/projects/{SERIAL}/reviews", headers=h("planner", **{"Idempotency-Key": "key-lifecycle"}), json={"scenario_id": rv["scenario_id"]})
    assert replay.json()["review_id"] == rv["review_id"] and replay.json().get("replayed")
    assert decide(client, rv, "approve", who="viewer").status_code == 403
    assert decide(client, rv, "approve", who="planner").status_code == 403
    paused = decide(client, rv, "pause")
    assert paused.status_code == 200 and paused.json()["state"] == "paused"
    assert decide(client, rv, "approve").status_code == 409  # stale version
    resumed = decide(client, paused.json(), "resume").json()
    assert decide(client, resumed, "approve", scenario_hash="0" * 64).status_code == 409
    approved = decide(client, resumed, "approve")
    assert approved.status_code == 200 and approved.json()["state"] == "approved"
    assert "planning decision only" in approved.json()["note"]
    refused = [e for e in approved.json()["history"] if not e["accepted"]]
    assert len(refused) >= 4 and all(e["reason"] for e in refused)


def test_input_change_invalidates_reviews_and_blocks_stale_approval(client: TestClient) -> None:
    rv = saved_review(client, PARALLEL, "key-stale", target=1)
    t = copy.deepcopy(tables(INSTANCES[1]))
    t["activities"][1]["duration"] = "6"
    res = client.post("/api/imports", headers=h("planner"), params={"project_id": PARALLEL}, files=[("files", ("activities.csv", _csv(t["activities"]), "text/csv"))])
    assert res.status_code == 200 and res.json()["accepted"] and res.json()["invalidated_reviews"] >= 1
    stale = decide(client, rv, "approve")
    assert stale.status_code == 409 and "stale" in stale.json()["error"]
    history = client.get(f"/api/projects/{PARALLEL}/revisions", headers=h("viewer")).json()
    assert [r["revision"] for r in history["revisions"]][:2] == [2, 1]
    restored = client.post(f"/api/projects/{PARALLEL}/revisions/1/restore", headers=h("planner")).json()
    assert restored["revision"] == 3 and restored["fingerprint"] == history["revisions"][-1]["fingerprint"]


def _sign(body: bytes, ts: int | None = None, secret: str = SECRET) -> dict[str, str]:
    ts = ts or int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return {"X-Timestamp": str(ts), "X-Signature": f"sha256={sig}", "Content-Type": "application/json"}


def test_approval_callback_is_signed_fresh_idempotent_and_bound(client: TestClient) -> None:
    rv = saved_review(client, SERIAL, "key-callback")
    payload = {
        "review_id": rv["review_id"],
        "action": "approve",
        "approver_principal_id": "dir",
        "idempotency_key": "pa-1",
        "expected_version": rv["version"],
        "scenario_hash": rv["scenario_hash"],
        "input_revision": rv["input_revision"],
    }
    body = json.dumps(payload).encode()
    assert client.post("/api/callbacks/approval", content=body, headers={"Content-Type": "application/json"}).status_code == 401
    assert client.post("/api/callbacks/approval", content=body, headers=_sign(body, secret="wrong")).status_code == 401
    assert client.post("/api/callbacks/approval", content=body, headers=_sign(body, ts=int(time.time()) - 3600)).status_code == 401
    chat = json.dumps({**payload, "source": "chat"}).encode()
    assert client.post("/api/callbacks/approval", content=chat, headers=_sign(chat)).status_code == 422
    unknown = json.dumps({**payload, "approver_principal_id": "someone"}).encode()
    assert client.post("/api/callbacks/approval", content=unknown, headers=_sign(unknown)).status_code == 403
    planner = json.dumps({**payload, "approver_principal_id": "plan", "idempotency_key": "pa-2"}).encode()
    assert client.post("/api/callbacks/approval", content=planner, headers=_sign(planner)).status_code == 403
    first = client.post("/api/callbacks/approval", content=body, headers=_sign(body))
    assert first.status_code == 200 and first.json()["state"] == "approved"
    again = client.post("/api/callbacks/approval", content=body, headers=_sign(body))
    assert again.status_code == 200 and again.json()["version"] == first.json()["version"]


# ---------- uploads ----------


def _csv(rows: list[dict[str, str]]) -> bytes:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0]))
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue().encode()


def _xlsx(entries: dict[str, bytes], compress: int = zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compress) as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


@pytest.mark.parametrize(
    ("name", "content", "status", "message"),
    [
        ("notes.txt", b"hello", 422, "only .csv and .xlsx"),
        ("../../etc/passwd.csv", b"a\n", 422, "unknown table"),
        ("activities.csv", b"\xff\xfe\x00bad", 422, "not UTF-8"),
        ("activities.csv", b"project_id\x00\n", 422, "binary"),
        ("book.xlsx", b"not a zip", 422, "not a valid"),
        ("book.xlsx", _xlsx({"xl/vbaProject.bin": b"x"}), 422, "macros"),
        ("book.xlsx", _xlsx({"../evil.xml": b"x"}), 422, "unsafe path"),
        ("book.xlsx", _xlsx({"xl/bomb.xml": b"0" * 5_000_000}), 422, "compression ratio"),
    ],
)
def test_unsafe_uploads_are_refused(client: TestClient, name: str, content: bytes, status: int, message: str) -> None:
    r = client.post("/api/imports", headers=h("planner"), files=[("files", (name, content, "application/octet-stream"))])
    assert r.status_code == status and message.lower() in r.json()["error"].lower(), r.text
    assert "etc" not in json.dumps(r.json().get("detail") or "")


def test_oversized_upload_is_refused(client: TestClient) -> None:
    big = b"a" * 5_000_001
    r = client.post("/api/imports", headers=h("planner"), files=[("files", ("activities.csv", big, "text/csv"))])
    assert r.status_code == 413


def test_cross_project_rows_are_rejected(client: TestClient) -> None:
    rows = copy.deepcopy(tables(INSTANCES[0])["activities"])
    rows[1]["project_id"] = PARALLEL
    r = client.post("/api/imports", headers=h("planner"), params={"project_id": SERIAL}, files=[("files", ("activities.csv", _csv(rows), "text/csv"))])
    assert r.status_code == 200 and not r.json()["accepted"]


# ---------- exports ----------


def test_exports_are_real_documents(client: TestClient) -> None:
    pdf = client.get(f"/api/projects/{SERIAL}/exports/summary.pdf", headers=h("viewer"))
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    xlsx = client.get(f"/api/projects/{SERIAL}/exports/scenarios.xlsx", headers=h("viewer"))
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(xlsx.content))
    assert {"Summary", "Scenarios", "Assumptions"} <= set(wb.sheetnames)


def test_export_cells_cannot_become_formulas() -> None:
    from pmcopilot.exports import _safe

    assert _safe("=HYPERLINK(1)") == "'=HYPERLINK(1)"
    assert _safe("-2+3+cmd|' /C calc'!A0") == "'-2+3+cmd|' /C calc'!A0"
    assert _safe("@SUM(A1)") == "'@SUM(A1)"
    assert _safe("-12.5") == "-12.5" and _safe("ok") == "ok"


# ---------- investigations ----------


def test_live_investigation_requires_explicit_authorisation(client: TestClient) -> None:
    r = client.post(f"/api/projects/{SERIAL}/investigations", headers=h("director"), json={"question": "Can we recover 2 days?", "mode": "live"})
    assert r.status_code in (403, 409)
    r = client.post(
        f"/api/projects/{SERIAL}/investigations", headers=h("planner"), json={"question": "Can we recover 2 days?", "mode": "live", "authorise_paid": True, "max_usd": 0.1}
    )
    assert r.status_code in (403, 409)


def test_mock_investigation_is_labelled_mock(client: TestClient) -> None:
    r = client.post(f"/api/projects/{SERIAL}/investigations", headers=h("planner"), json={"question": "Can we recover at least 2 days for no more than AED 6,000?", "mode": "mock"})
    assert r.status_code == 200, r.text
    inv_id = r.json()["investigation_id"]
    for _ in range(240):
        out = client.get(f"/api/projects/{SERIAL}/investigations/{inv_id}", headers=h("planner")).json()
        if out["status"] not in ("queued", "running"):
            break
        time.sleep(0.25)
    assert out["status"] in ("complete", "escalated"), out
    assert out["events"] and {e["trace_kind"] for e in out["events"]} == {"mock"}
    forbidden = {"thought", "thoughts", "thinking", "reasoning", "chain_of_thought", "scratchpad"}

    def keys(v: Any) -> set[str]:
        if isinstance(v, dict):
            return set(v) | {k for x in v.values() for k in keys(x)}
        if isinstance(v, list):
            return {k for x in v for k in keys(x)}
        return set()

    # token counts are kept; no model thought text is stored
    assert not any(keys(e.get("detail") or {}) & forbidden for e in out["events"])


# ---------- connector ----------


def test_connector_contract(client: TestClient) -> None:
    spec = client.get("/api/openapi.json").json()
    ops = {op.get("operationId") for path in spec["paths"].values() for op in path.values() if isinstance(op, dict)}
    assert {"GetDelayDrivers", "RunRecoveryScenario", "GetScenarioResult", "SubmitScenarioForReview", "GetReviewStatus"} <= ops
    assert not any("approve" in (o or "").lower() for o in ops if o and o[0].isupper())
    assert client.get(f"/connector/v1/projects/{SERIAL}/delay-drivers", headers=h("connector")).status_code == 404
    assert client.get(f"/connector/v1/projects/{PARALLEL}/delay-drivers", headers=h("connector")).status_code == 200
    assert client.get(f"/connector/v1/projects/{PARALLEL}/delay-drivers", headers=h("viewer")).status_code == 403
    run = client.post(f"/connector/v1/projects/{PARALLEL}/scenario-runs", headers=h("connector"), json={"target_recovery_days": 1, "lift_eta_shift_days": 0}).json()
    for _ in range(120):
        res = client.get(f"/connector/v1/projects/{PARALLEL}/scenario-runs/{run['run_id']}", headers=h("connector"), params={"wait_seconds": 2}).json()
        if res["status"] != "running":
            break
    assert res["status"] == "complete"
    sub = client.post(f"/connector/v1/projects/{PARALLEL}/review-submissions", headers=h("connector"), json={"run_id": run["run_id"]})
    assert sub.status_code == 422
    sub = client.post(f"/connector/v1/projects/{PARALLEL}/review-submissions", headers=h("connector", **{"Idempotency-Key": "cs-1"}), json={"run_id": run["run_id"]})
    assert sub.status_code == 200 and sub.json()["state"] == "submitted"
    rv = sub.json()
    assert decide(client, rv, "approve", who="connector").status_code == 403
    status = client.get(f"/connector/v1/reviews/{rv['review_id']}", headers=h("connector")).json()
    assert status["state"] == "submitted"

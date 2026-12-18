"""Maintenance commands. None of them calls a model."""

from __future__ import annotations

import argparse
import io
import json
import sys
import zipfile
from pathlib import Path

from sqlalchemy import select

from pmcopilot.dataset import SCHEMA, read_csv_folder
from pmcopilot.db import Principal, init_engine, session_scope
from pmcopilot.ledger import CostLedger
from pmcopilot.settings import REPO_ROOT, get_settings

HELD_OUT = {"PRJ-TWN-05"}

# (principal id, display name, role, projects, token name); tokens come from settings.principal_token
DEMO_PRINCIPALS = [
    ("dir-demo", "Demo project director", "director", ["*"], "director"),
    ("plan-demo", "Demo planner", "planner", ["*"], "planner"),
    ("view-demo", "Demo viewer", "viewer", ["*"], "viewer"),
    ("conn-demo", "Copilot Studio connector (demo)", "connector", ["PRJ-HAR-01"], "connector"),
    ("plan-oasis", "Planner, Oasis project only", "planner", ["PRJ-OAS-02"], "oasis_planner"),
]


def migrate(url: str | None = None) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(REPO_ROOT / "backend" / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "backend" / "migrations"))
    if url:
        cfg.cmd_opts = argparse.Namespace(x=[f"url={url}"])
    command.upgrade(cfg, "head")


def seed(data_dir: Path, include_held_out: bool = False) -> list[dict[str, object]]:
    from pmcopilot.service import Actor, import_batch, token_hash

    settings = get_settings()
    with session_scope() as s:
        for pid, name, role, projects, token_name in DEMO_PRINCIPALS:
            token = settings.principal_token(token_name)
            if token is None:
                print(f"skipping principal {pid}: set COPILOT_{token_name.upper()}_TOKEN or COPILOT_ALLOW_DEMO_TOKENS=true", file=sys.stderr)
                continue
            existing = s.get(Principal, pid)
            if existing is None:
                s.add(Principal(principal_id=pid, display_name=name, role=role, projects=projects, token_sha256=token_hash(token), is_demo=True))
            else:
                existing.token_sha256 = token_hash(token)
    system = Actor("dir-demo", "Seed", "director", ("*",), True)
    out = []
    for folder in sorted(p for p in data_dir.iterdir() if p.is_dir()):
        if folder.name in HELD_OUT and not include_held_out:
            continue
        res = import_batch(system, read_csv_folder(folder), f"seed:{folder.name}", note="synthetic seed data")
        out.append({k: res.get(k) for k in ("project_id", "accepted", "revision", "unchanged")})
        if not res["accepted"]:
            out[-1]["issues"] = res.get("issues", [])[:5]
    return out


def templates(out_dir: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    out_dir.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    readme = wb.active
    assert readme is not None
    readme.title = "README"
    readme.append(["Import template. One sheet per table; first row holds the column names exactly as listed. Formulas are rejected."])
    readme.append(["Dates: YYYY-MM-DD. Money: AED with up to two decimals. Lags: calendar days. Durations: working days of the activity calendar."])
    readme.column_dimensions["A"].width = 140
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for table, cols in SCHEMA.items():
            ws = wb.create_sheet(table[:31])
            ws.append([c for c, *_ in cols])
            ws.append([("required " if req else "optional ") + typ for _, typ, req, _ in cols])
            for i, _ in enumerate(cols, start=1):
                cell = ws.cell(1, i)
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="1F3B57")
                ws.column_dimensions[cell.column_letter].width = 20
            zf.writestr(f"{table}.csv", ",".join(c for c, *_ in cols) + "\n")
    wb.save(out_dir / "import_template.xlsx")
    (out_dir / "import_template_csv.zip").write_bytes(buf.getvalue())
    lines = ["# Data dictionary", "", "Generated from the import schema. Required columns must be present and non-empty.", ""]
    from pmcopilot import calendar

    lines += ["## Time convention", "", (calendar.__doc__ or "").strip(), ""]
    for table, cols in SCHEMA.items():
        lines += [f"## {table}", "", "| Column | Type | Required | Description |", "|---|---|---|---|"]
        lines += [f"| {c} | {typ} | {'yes' if req else 'no'} | {d} |" for c, typ, req, d in cols]
        lines.append("")
    (REPO_ROOT / "docs").mkdir(exist_ok=True)
    (REPO_ROOT / "docs" / "data-dictionary.md").write_text("\n".join(lines))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pmcopilot")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate")
    sp = sub.add_parser("seed")
    sp.add_argument("--data", type=Path, default=None)
    sp.add_argument("--include-held-out", action="store_true")
    sub.add_parser("templates")
    sub.add_parser("ledger-init")
    sub.add_parser("ledger-status")
    sub.add_parser("principals")
    args = ap.parse_args(argv)
    settings = get_settings()
    if args.cmd == "migrate":
        migrate(settings.database_url)
        print("migrations applied")
    elif args.cmd == "seed":
        init_engine(settings.database_url)
        print(json.dumps(seed(args.data or settings.data_dir, args.include_held_out), indent=1))
    elif args.cmd == "templates":
        templates(REPO_ROOT / "data" / "templates")
        print("templates written to data/templates and docs/data-dictionary.md")
    elif args.cmd == "ledger-init":
        led = CostLedger(settings.ledger_path, settings.effective_budget_usd())
        print(json.dumps({"ledger_id": led.init(), "path": str(settings.ledger_path.relative_to(REPO_ROOT))}))
    elif args.cmd == "ledger-status":
        print(json.dumps(CostLedger(settings.ledger_path, settings.effective_budget_usd()).summary(), indent=1, default=str))
    elif args.cmd == "principals":
        init_engine(settings.database_url)
        with session_scope() as s:
            for p in s.scalars(select(Principal)):
                print(p.principal_id, p.role, p.projects)
    return 0


if __name__ == "__main__":
    sys.exit(main())

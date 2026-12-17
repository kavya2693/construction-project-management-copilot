"""Evaluation datasets: the committed projects plus seeded variants generated in memory."""

from __future__ import annotations

import csv
import io
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from typing import Any

from pmcopilot.dataset import ImportResult, load_folder, load_tables
from pmcopilot_synth.generate import PROJECTS, generate

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "generated"

SEED_VARIANTS = {
    "PRJ-HAR-S7101": {"seed": 7101, "target_delay_days": 15},
    "PRJ-HAR-S7102": {"seed": 7102, "target_delay_days": 21},
}


def _config(pid: str):  # type: ignore[no-untyped-def]
    for cfg in PROJECTS:
        if cfg.project_id == pid:
            return cfg
    if pid in SEED_VARIANTS:
        return replace(PROJECTS[0], project_id=pid, name=f"Harbour Crest seed variant {SEED_VARIANTS[pid]['seed']} (fictional)", **SEED_VARIANTS[pid])
    raise KeyError(pid)


def _stringify(tables: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, str]]]:
    """Round-trip through CSV text so variants are parsed exactly like files on disk."""
    out: dict[str, list[dict[str, str]]] = {}
    for name, rows in tables.items():
        if not rows:
            out[name] = []
            continue
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
        out[name] = list(csv.DictReader(io.StringIO(buf.getvalue())))
    return out


@lru_cache(maxsize=16)
def load(pid: str) -> ImportResult:
    folder = DATA / pid
    if folder.exists():
        return load_folder(folder)
    return load_tables(_stringify(generate(_config(pid))))


@lru_cache(maxsize=16)
def ground_truth(pid: str) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    generate(_config(pid), meta)
    return meta


def raw_tables(pid: str) -> dict[str, list[dict[str, str]]]:
    folder = DATA / pid
    from pmcopilot.dataset import read_csv_folder

    return read_csv_folder(folder) if folder.exists() else _stringify(generate(_config(pid)))

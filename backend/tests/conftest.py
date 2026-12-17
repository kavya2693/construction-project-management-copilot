from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ["COPILOT_IGNORE_DOTENV"] = "1"
os.environ.setdefault("APP_MODE", "offline")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from pmcopilot.dataset import load_folder, read_csv_folder  # noqa: E402
from pmcopilot.domain import ProjectData  # noqa: E402

DATA = ROOT / "data" / "generated"
PRIMARY = "PRJ-HAR-01"
# Upper bound per solver stage for the full-size project. Stages stop as soon as they are proven,
# so a generous bound costs nothing on fast machines and keeps slow ones from timing out.
SOLVER_S = float(os.environ.get("COPILOT_TEST_SOLVER_S", "300"))


@pytest.fixture(scope="session")
def har() -> ProjectData:
    res = load_folder(DATA / PRIMARY)
    assert res.data is not None, [i.as_dict() for i in res.issues[:5]]
    return res.data


@pytest.fixture
def har_tables() -> dict[str, list[dict[str, str]]]:
    return read_csv_folder(DATA / PRIMARY)

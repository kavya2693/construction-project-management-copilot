"""Seeded principal tokens come from the environment; local-dev fallbacks need an explicit flag."""

from __future__ import annotations

import pytest

from pmcopilot.settings import Settings


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("ALLOW_DEMO_TOKENS", "DIRECTOR_TOKEN", "PLANNER_TOKEN", "VIEWER_TOKEN", "CONNECTOR_TOKEN", "OASIS_PLANNER_TOKEN"):
        monkeypatch.delenv(f"COPILOT_{name}", raising=False)


def test_no_token_and_no_flag_seeds_nothing() -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.copilot_allow_demo_tokens is False
    assert s.principal_token("director") is None


def test_local_dev_fallback_needs_the_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COPILOT_ALLOW_DEMO_TOKENS", "true")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.principal_token("director") == "local-dev-director-token"
    assert s.principal_token("oasis_planner") == "local-dev-oasis-planner-token"


def test_configured_token_wins_over_the_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COPILOT_ALLOW_DEMO_TOKENS", "true")
    monkeypatch.setenv("COPILOT_PLANNER_TOKEN", "configured-planner")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.principal_token("planner") == "configured-planner"
    assert "configured-planner" not in repr(s)

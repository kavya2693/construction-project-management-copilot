"""Spending controls. No test here can reach the network: the provider call is replaced before use."""

from __future__ import annotations

import threading
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pmcopilot import gateway as gw_mod
from pmcopilot.gateway import Gateway, GatewayError, LimitReached, Limits, ModelReply, RunBudget
from pmcopilot.ledger import CostLedger, LedgerError, load_pricing, micro_usd
from pmcopilot.settings import Settings

ROOT = Path(__file__).resolve().parents[2]
PRICING = ROOT / "config" / "model_pricing.json"


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    import openai

    def refuse(*a: Any, **k: Any) -> None:
        raise AssertionError("tests must never construct a provider client")

    monkeypatch.setattr(openai, "OpenAI", refuse)


def live_settings(tmp_path: Path, **kw: Any) -> Settings:
    base: dict[str, Any] = {
        "app_mode": "live",
        "live_calls_enabled": True,
        "openai_api_key": "test-placeholder-not-a-key",
        "ledger_path": tmp_path / "ledger.sqlite3",
        "pricing_path": PRICING,
        "llm_max_budget_usd": Decimal("0.05"),
    }
    base.update(kw)
    return Settings(_env_file=None, **base)  # type: ignore[call-arg]


def limits(**kw: Any) -> Limits:
    return Limits(**{"max_iterations": 5, "max_tool_calls": 8, "max_input_tokens": 12000, "max_output_tokens": 2000, "timeout_s": 30, **kw})


def fake_response(in_tok: int = 1000, out_tok: int = 200, reasoning: int = 120, cached: int = 0) -> Any:
    usage = SimpleNamespace(
        input_tokens=in_tok, output_tokens=out_tok, input_tokens_details=SimpleNamespace(cached_tokens=cached), output_tokens_details=SimpleNamespace(reasoning_tokens=reasoning)
    )
    text = SimpleNamespace(type="output_text", text="ok")
    return SimpleNamespace(usage=usage, output=[SimpleNamespace(type="message", content=[text])])


def test_key_alone_never_enables_live_calls(tmp_path: Path) -> None:
    s = Settings(_env_file=None, openai_api_key="test-placeholder-not-a-key", ledger_path=tmp_path / "l.sqlite3")  # type: ignore[call-arg]
    ready, reasons = s.live_ready()
    assert not ready and "APP_MODE is not 'live'" in reasons and "LIVE_CALLS_ENABLED is false" in reasons
    with pytest.raises(GatewayError):
        Gateway(s, "live", authorised_run=True)


def test_offline_mode_refuses_model_calls(tmp_path: Path) -> None:
    g = Gateway(Settings(_env_file=None), "offline")  # type: ignore[call-arg]
    with pytest.raises(GatewayError, match="offline"):
        g.complete(RunBudget(limits()), "i", "coordinator", "", [{"role": "user", "content": "x"}], [])


def test_live_needs_per_run_authorisation_and_an_initialised_ledger(tmp_path: Path) -> None:
    s = live_settings(tmp_path)
    with pytest.raises(GatewayError, match="authorisation"):
        Gateway(s, "live", authorised_run=False)
    with pytest.raises(LedgerError, match="not initialised"):
        Gateway(s, "live", authorised_run=True)


def test_budget_ceiling_cannot_be_raised_above_the_project_limit() -> None:
    s = Settings(_env_file=None, llm_max_budget_usd=Decimal("50"))  # type: ignore[call-arg]
    assert s.effective_budget_usd() == Decimal("4.00")


def test_ledger_reserves_atomically_and_never_overspends(tmp_path: Path) -> None:
    led = CostLedger(tmp_path / "l.sqlite3", Decimal("0.010"))
    led.init()
    ok, refused = [], []

    def worker() -> None:
        try:
            ok.append(led.reserve(1000, "inv", "m", "h", {}))
        except LedgerError:
            refused.append(1)

    threads = [threading.Thread(target=worker) for _ in range(30)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(ok) == 10 and len(refused) == 20
    assert led.totals()["held_micro_usd"] == 10_000


def test_ledger_survives_restart_and_refuses_reinitialisation(tmp_path: Path) -> None:
    path = tmp_path / "l.sqlite3"
    led = CostLedger(path, Decimal("1"))
    led.init()
    price = load_pricing(PRICING, "gpt-5.4-mini", 3650)
    e = led.reserve(5000, "inv", "gpt-5.4-mini", "h", {})
    led.settle(e, price, 1000, 0, 200, 150)
    again = CostLedger(path, Decimal("1"))
    assert again.totals()["committed_micro_usd"] == led.totals()["committed_micro_usd"] > 0
    with pytest.raises(LedgerError):
        again.init()


def test_reasoning_tokens_are_counted_once(tmp_path: Path) -> None:
    led = CostLedger(tmp_path / "l.sqlite3", Decimal("1"))
    led.init()
    price = load_pricing(PRICING, "gpt-5.4-mini", 3650)
    e = led.reserve(10_000, "inv", "gpt-5.4-mini", "h", {})
    charged = led.settle(e, price, 1_000_000, 0, 100_000, 90_000)
    # reasoning tokens are part of the 100k output tokens and are not billed a second time
    assert charged == micro_usd(1_000_000, price.input_per_mtok) + micro_usd(100_000, price.output_per_mtok)


def test_stale_pricing_fails_closed() -> None:
    from datetime import date

    with pytest.raises(LedgerError, match="days old"):
        load_pricing(PRICING, "gpt-5.4-mini", 10, today=date(2030, 1, 1))


def test_live_call_reserves_then_settles_actual_usage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = live_settings(tmp_path)
    CostLedger(s.ledger_path, s.effective_budget_usd()).init()
    g = Gateway(s, "live", authorised_run=True)
    monkeypatch.setattr(g, "_call_openai", lambda *a: fake_response())
    b = RunBudget(limits())
    reply = g.complete(b, "inv", "coordinator", "", [{"role": "user", "content": "q"}], [])
    assert reply.trace_kind == "live" and reply.cost_micro_usd > 0
    rows = g.ledger.entries()  # type: ignore[union-attr]
    assert len(rows) == 1 and rows[0]["state"] == "settled" and rows[0]["reasoning_tokens"] == 120
    assert b.observed_micro_usd == rows[0]["actual_micro_usd"]


def test_timeouts_keep_the_reservation_as_a_possible_charge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = live_settings(tmp_path)
    CostLedger(s.ledger_path, s.effective_budget_usd()).init()
    g = Gateway(s, "live", authorised_run=True)

    def boom(*a: Any) -> Any:
        raise TimeoutError("slow")

    monkeypatch.setattr(g, "_call_openai", boom)
    b = RunBudget(limits())
    with pytest.raises(GatewayError) as exc:
        g.complete(b, "inv", "coordinator", "", [{"role": "user", "content": "q"}], [])
    assert exc.value.__cause__ is None and exc.value.__suppress_context__
    assert g.ledger.entries()[0]["state"] == "uncertain"  # type: ignore[union-attr]
    # the run stops after a failure: no automatic retry
    with pytest.raises(LimitReached):
        g.complete(b, "inv", "coordinator", "", [{"role": "user", "content": "q2"}], [])


def test_cap_stops_calls_before_sending(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = live_settings(tmp_path, llm_max_budget_usd=Decimal("0.001"))
    CostLedger(s.ledger_path, s.effective_budget_usd()).init()
    g = Gateway(s, "live", authorised_run=True)
    sent: list[int] = []
    monkeypatch.setattr(g, "_call_openai", lambda *a: sent.append(1) or fake_response())
    with pytest.raises(GatewayError, match="allowance exhausted"):
        g.complete(RunBudget(limits()), "inv", "coordinator", "", [{"role": "user", "content": "q"}], [])
    assert sent == []


def test_per_run_limit_applies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = live_settings(tmp_path)
    CostLedger(s.ledger_path, s.effective_budget_usd()).init()
    g = Gateway(s, "live", authorised_run=True)
    monkeypatch.setattr(g, "_call_openai", lambda *a: fake_response())
    with pytest.raises(LimitReached, match="per-run"):
        g.complete(RunBudget(limits(max_usd_this_run=0.000001)), "inv", "coordinator", "", [{"role": "user", "content": "q"}], [])


def test_sdk_client_is_built_without_retries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import openai

    seen: dict[str, Any] = {}
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: seen.update(kw) or SimpleNamespace())
    s = live_settings(tmp_path)
    CostLedger(s.ledger_path, s.effective_budget_usd()).init()
    Gateway(s, "live", authorised_run=True)._client_instance()
    assert seen["max_retries"] == 0


def test_requests_are_not_stored_and_tools_are_strict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = live_settings(tmp_path)
    CostLedger(s.ledger_path, s.effective_budget_usd()).init()
    g = Gateway(s, "live", authorised_run=True)
    seen: dict[str, Any] = {}
    g._client = SimpleNamespace(responses=SimpleNamespace(create=lambda **kw: seen.update(kw) or fake_response()))
    tool = {"name": "calculate_critical_path", "description": "d", "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}}
    g.complete(RunBudget(limits()), "inv", "schedule", "", [{"role": "user", "content": "q"}], [tool])
    assert seen["store"] is False and seen["tools"][0]["strict"] is True and seen["parallel_tool_calls"] is False


def test_repeated_identical_request_stops_the_run() -> None:
    g = Gateway(Settings(_env_file=None), "mock", lambda m, t, a: ModelReply("{}", [], {}, "mock"))  # type: ignore[call-arg]
    b = RunBudget(limits())
    msgs = [{"role": "user", "content": "same"}]
    g.complete(b, "x", "schedule", "", msgs, [])
    with pytest.raises(LimitReached, match="repeated"):
        g.complete(b, "x", "schedule", "", msgs, [])


def test_limits_are_shared_by_coordinator_and_specialists() -> None:
    b = RunBudget(limits(max_iterations=1))
    b.charge_llm("a", coordinator=True)
    for i in range(3):
        b.charge_llm(f"s{i}")
    with pytest.raises(LimitReached):
        b.charge_llm("more")


def test_provider_errors_are_not_chained(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    s = live_settings(tmp_path)
    CostLedger(s.ledger_path, s.effective_budget_usd()).init()
    g = Gateway(s, "live", authorised_run=True)

    class Rejected(Exception):
        status_code = 400

    def reject(*a: Any) -> Any:
        raise Rejected("Incorrect API key provided: test-placeholder-not-a-key")

    monkeypatch.setattr(g, "_call_openai", reject)
    with pytest.raises(GatewayError) as exc:
        g.complete(RunBudget(limits()), "inv", "coordinator", "", [{"role": "user", "content": "q"}], [])
    assert "placeholder" not in str(exc.value) and exc.value.__cause__ is None
    assert g.ledger.entries()[0]["state"] == "released"  # type: ignore[union-attr]
    assert gw_mod is not None

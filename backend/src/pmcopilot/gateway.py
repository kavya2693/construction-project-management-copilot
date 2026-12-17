"""Single gateway for every model request.

Offline mode refuses all calls. Mock mode answers from a deterministic policy
and costs nothing. Live mode needs APP_MODE=live, LIVE_CALLS_ENABLED=true, a
configured key and a per-run authorisation; every request reserves its worst
case cost in the durable ledger before it is sent.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pmcopilot.ledger import CostLedger, LedgerError, ModelPrice, load_pricing, micro_usd
from pmcopilot.settings import Settings


class GatewayError(RuntimeError):
    """Model call refused or failed. Never carries provider exceptions in its chain."""


class LimitReached(GatewayError):
    pass


@dataclass
class Limits:
    max_iterations: int
    max_tool_calls: int
    max_input_tokens: int
    max_output_tokens: int
    timeout_s: int
    max_usd_this_run: float | None = None


@dataclass
class RunBudget:
    """Shared across every agent and delegated call of one investigation."""

    limits: Limits
    llm_calls: int = 0
    iterations: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    estimated_micro_usd: int = 0
    observed_micro_usd: int = 0
    request_hashes: list[str] = field(default_factory=list)
    stopped: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    def charge_tool(self) -> None:
        with self.lock:
            if self.tool_calls >= self.limits.max_tool_calls:
                self.stopped = "tool call limit reached"
                raise LimitReached(self.stopped)
            self.tool_calls += 1

    def charge_llm(self, request_hash: str, coordinator: bool = False) -> None:
        with self.lock:
            if self.stopped:
                raise LimitReached(self.stopped)
            # an iteration is one coordinator decision round; specialists share a derived call cap
            if coordinator:
                if self.iterations >= self.limits.max_iterations:
                    self.stopped = "iteration limit reached"
                    raise LimitReached(self.stopped)
                self.iterations += 1
            if self.llm_calls >= self.max_model_calls():
                self.stopped = "model call limit reached"
                raise LimitReached(self.stopped)
            if self.request_hashes and self.request_hashes[-1] == request_hash:
                self.stopped = "repeated identical model request"
                raise LimitReached(self.stopped)
            self.llm_calls += 1
            self.request_hashes.append(request_hash)

    def max_model_calls(self) -> int:
        return self.limits.max_iterations * 3 + 1

    def as_dict(self) -> dict[str, Any]:
        return {
            "iterations": self.iterations,
            "max_model_calls": self.max_model_calls(),
            "llm_calls": self.llm_calls,
            "tool_calls": self.tool_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "estimated_usd": round(self.estimated_micro_usd / 1e6, 6),
            "observed_usd": round(self.observed_micro_usd / 1e6, 6),
            "stopped": self.stopped,
            "limits": self.limits.__dict__,
        }


@dataclass
class ModelReply:
    text: str | None
    tool_calls: list[dict[str, Any]]  # [{"id","name","arguments"}]
    usage: dict[str, int]
    trace_kind: str  # mock | live
    cost_micro_usd: int = 0
    elapsed_ms: int = 0


def request_hash(model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> str:
    body = json.dumps({"m": model, "msg": messages, "t": [t.get("name") for t in tools]}, sort_keys=True, default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def estimate_tokens(payload: Any) -> int:
    """Conservative token estimate: about 3 characters per token for JSON-heavy text."""
    return len(json.dumps(payload, default=str)) // 3 + 50


MockPolicy = Callable[[list[dict[str, Any]], list[dict[str, Any]], str], ModelReply]


class Gateway:
    def __init__(self, settings: Settings, mode: str, mock_policy: MockPolicy | None = None, authorised_run: bool = False) -> None:
        self.settings = settings
        self.mode = mode
        self.mock_policy = mock_policy
        self.authorised_run = authorised_run
        self._client: Any = None
        self._price: ModelPrice | None = None
        self.ledger: CostLedger | None = None
        if mode == "live":
            ready, reasons = settings.live_ready()
            if not ready:
                raise GatewayError("live calls disabled: " + "; ".join(reasons))
            if not authorised_run:
                raise GatewayError("live calls need an explicit per-run authorisation")
            self._price = load_pricing(settings.pricing_path, settings.openai_model, settings.pricing_max_age_days)
            self.ledger = CostLedger(settings.ledger_path, settings.effective_budget_usd())
            self.ledger.ledger_id()  # fail closed if missing

    @property
    def model(self) -> str:
        return self.settings.openai_model if self.mode == "live" else f"mock:{self.settings.openai_model}"

    def worst_case_micro_usd(self, input_tokens: int) -> int:
        assert self._price is not None
        return micro_usd(input_tokens, self._price.input_per_mtok) + micro_usd(self.settings.llm_max_output_tokens, self._price.output_per_mtok)

    def complete(
        self,
        budget: RunBudget,
        investigation_id: str,
        agent: str,
        instructions: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ModelReply:
        if self.mode == "offline":
            raise GatewayError("offline mode: model calls are disabled")
        rh = request_hash(self.model, [{"agent": agent}, *messages], tools)
        budget.charge_llm(rh, coordinator=agent == "coordinator")
        est_in = estimate_tokens([instructions, messages, tools])
        if est_in > budget.limits.max_input_tokens:
            budget.stopped = f"input estimate {est_in} tokens exceeds limit {budget.limits.max_input_tokens}"
            raise LimitReached(budget.stopped)
        if self.mode == "mock":
            assert self.mock_policy is not None
            t0 = time.perf_counter()
            reply = self.mock_policy(messages, tools, agent)
            reply.elapsed_ms = int((time.perf_counter() - t0) * 1000)
            reply.usage = {"input_tokens": est_in, "output_tokens": estimate_tokens([reply.text, reply.tool_calls]), "reasoning_tokens": 0, "cached_tokens": 0}
            budget.input_tokens += reply.usage["input_tokens"]
            budget.output_tokens += reply.usage["output_tokens"]
            return reply
        return self._live(budget, investigation_id, agent, instructions, messages, tools, est_in, rh)

    def _live(
        self, budget: RunBudget, investigation_id: str, agent: str, instructions: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]], est_in: int, rh: str
    ) -> ModelReply:
        assert self.ledger is not None and self._price is not None
        reserve = self.worst_case_micro_usd(budget.limits.max_input_tokens)
        cap = budget.limits.max_usd_this_run
        if cap is not None and (budget.estimated_micro_usd + reserve) / 1e6 > cap:
            budget.stopped = "per-run spending limit reached"
            raise LimitReached(budget.stopped)
        try:
            entry = self.ledger.reserve(reserve, investigation_id, self.settings.openai_model, rh, {"agent": agent, "est_input_tokens": est_in})
        except LedgerError as exc:
            budget.stopped = str(exc)
            raise GatewayError(str(exc)) from None
        budget.estimated_micro_usd += reserve
        t0 = time.perf_counter()
        try:
            resp = self._call_openai(instructions, messages, tools)
        except Exception as exc:  # noqa: BLE001 - provider errors are re-raised without their chain
            status = getattr(exc, "status_code", None)
            if isinstance(status, int) and 400 <= status < 500 and status != 408 and status != 429:
                # rejected request: provider did not process it
                self.ledger.release(entry, f"provider rejected request ({status})")
            else:
                self.ledger.mark_uncertain(entry, type(exc).__name__)
            budget.stopped = f"model call failed: {type(exc).__name__}"
            raise GatewayError(budget.stopped) from None
        usage = resp.usage
        in_tok = int(getattr(usage, "input_tokens", 0) or 0)
        out_tok = int(getattr(usage, "output_tokens", 0) or 0)
        cached = int(getattr(getattr(usage, "input_tokens_details", None), "cached_tokens", 0) or 0)
        reasoning = int(getattr(getattr(usage, "output_tokens_details", None), "reasoning_tokens", 0) or 0)
        actual = self.ledger.settle(entry, self._price, in_tok, cached, out_tok, reasoning)
        budget.input_tokens += in_tok
        budget.output_tokens += out_tok
        budget.reasoning_tokens += reasoning
        budget.observed_micro_usd += actual
        text_parts: list[str] = []
        calls: list[dict[str, Any]] = []
        for item in resp.output or []:
            if getattr(item, "type", "") == "function_call":
                calls.append({"id": item.call_id, "name": item.name, "arguments": item.arguments})
            elif getattr(item, "type", "") == "message":
                for c in getattr(item, "content", []) or []:
                    if getattr(c, "type", "") == "output_text":
                        text_parts.append(c.text)
        return ModelReply(
            "\n".join(text_parts) or None,
            calls,
            {"input_tokens": in_tok, "output_tokens": out_tok, "reasoning_tokens": reasoning, "cached_tokens": cached},
            "live",
            actual,
            int((time.perf_counter() - t0) * 1000),
        )

    def _client_instance(self) -> Any:
        if self._client is None:
            from openai import OpenAI

            # explicit key and no SDK retries: every attempt must pass through the ledger
            self._client = OpenAI(
                api_key=self.settings.openai_api_key.get_secret_value(),
                max_retries=0,
                timeout=float(self.settings.llm_timeout_seconds),
            )
        return self._client

    def _call_openai(self, instructions: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Any:
        return self._client_instance().responses.create(
            model=self.settings.openai_model,
            instructions=instructions,
            input=to_responses_input(messages),
            tools=[{"type": "function", "name": t["name"], "description": t.get("description", ""), "parameters": t["parameters"], "strict": True} for t in tools],
            tool_choice="auto",
            parallel_tool_calls=False,
            max_output_tokens=self.settings.llm_max_output_tokens,
            reasoning={"effort": "low"},
            store=False,
        )


def to_responses_input(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Chat-style history (as CrewAI keeps it) to Responses API input items."""
    items: list[dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        if role == "tool":
            items.append({"type": "function_call_output", "call_id": m["tool_call_id"], "output": str(m.get("content", ""))[:6000]})
        elif role == "assistant" and m.get("tool_calls"):
            for tc in m["tool_calls"]:
                fn = tc.get("function", {})
                items.append({"type": "function_call", "call_id": tc["id"], "name": fn.get("name"), "arguments": fn.get("arguments") or "{}"})
        elif role in ("user", "assistant", "system", "developer"):
            content = m.get("content")
            if isinstance(content, list):
                content = " ".join(str(c.get("text", "")) if isinstance(c, dict) else str(c) for c in content)
            items.append({"role": "developer" if role == "system" else role, "content": str(content or "")})
    return items


def azure_provider_config(settings: Settings) -> dict[str, str]:
    """Placeholders only. No Azure client is constructed by this application."""
    return {
        "provider": "azure_openai",
        "endpoint": settings.azure_openai_endpoint or "<https://your-resource.openai.azure.com>",
        "api_version": settings.azure_openai_api_version or "<api-version>",
        "deployment": settings.azure_openai_deployment or "<deployment-name>",
        "status": "designed, not enabled: requires tenant, deployment and separate authorisation",
    }

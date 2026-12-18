"""Runtime settings. Defaults are offline and spend nothing; a key alone never enables live calls."""

from __future__ import annotations

import os
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]
# Hard ceiling for this repository's cumulative model spend; the env value may only lower it.
PROJECT_SPEND_CEILING_USD = Decimal("4.00")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(REPO_ROOT / ".env"), env_file_encoding="utf-8", extra="ignore")

    app_mode: Literal["offline", "mock", "live"] = "offline"
    llm_provider: Literal["openai", "azure_openai"] = "openai"
    openai_model: str = "gpt-5.4-mini"
    openai_api_key: SecretStr = SecretStr("")
    live_calls_enabled: bool = False
    llm_max_budget_usd: Decimal = Decimal("4.00")
    llm_max_iterations: int = Field(5, ge=1, le=20)
    llm_max_tool_calls: int = Field(8, ge=1, le=50)
    llm_max_input_tokens: int = Field(12000, ge=500, le=200000)
    llm_max_output_tokens: int = Field(2000, ge=100, le=32000)
    llm_timeout_seconds: int = Field(45, ge=5, le=300)

    azure_openai_endpoint: str = ""
    azure_openai_api_version: str = ""
    azure_openai_deployment: str = ""
    azure_openai_api_key: SecretStr = SecretStr("")

    database_url: str = "postgresql+psycopg://copilot:copilot@127.0.0.1:5434/copilot"
    ledger_path: Path = REPO_ROOT / "var" / "ledger" / "llm_cost_ledger.sqlite3"
    pricing_path: Path = REPO_ROOT / "config" / "model_pricing.json"
    pricing_max_age_days: int = 45
    data_dir: Path = REPO_ROOT / "data" / "generated"
    upload_dir: Path = REPO_ROOT / "var" / "uploads"
    max_upload_bytes: int = 5_000_000
    solver_time_limit_s: float = 20.0
    cors_origins: str = "http://127.0.0.1:3102,http://localhost:3102"
    approval_callback_secret: SecretStr = SecretStr("")

    # Bearer tokens for the seeded principals (COPILOT_<NAME>_TOKEN). A principal without a token is
    # not seeded, unless COPILOT_ALLOW_DEMO_TOKENS=true, which falls back to well-known local-dev values.
    copilot_allow_demo_tokens: bool = False
    copilot_director_token: SecretStr = SecretStr("")
    copilot_planner_token: SecretStr = SecretStr("")
    copilot_viewer_token: SecretStr = SecretStr("")
    copilot_connector_token: SecretStr = SecretStr("")
    copilot_oasis_planner_token: SecretStr = SecretStr("")

    @field_validator("llm_max_budget_usd")
    @classmethod
    def _cap(cls, v: Decimal) -> Decimal:
        if v < 0:
            raise ValueError("budget cannot be negative")
        return min(v, PROJECT_SPEND_CEILING_USD)

    def effective_budget_usd(self) -> Decimal:
        return min(self.llm_max_budget_usd, PROJECT_SPEND_CEILING_USD)

    def principal_token(self, name: str) -> str | None:
        token: SecretStr = getattr(self, f"copilot_{name}_token")
        if token.get_secret_value():
            return token.get_secret_value()
        return f"local-dev-{name.replace('_', '-')}-token" if self.copilot_allow_demo_tokens else None

    def live_ready(self) -> tuple[bool, list[str]]:
        """All preconditions for paid calls except per-run authorisation."""
        reasons = []
        if self.app_mode != "live":
            reasons.append("APP_MODE is not 'live'")
        if not self.live_calls_enabled:
            reasons.append("LIVE_CALLS_ENABLED is false")
        if self.llm_provider == "openai" and not self.openai_api_key.get_secret_value():
            reasons.append("OPENAI_API_KEY is not configured")
        if self.llm_provider == "azure_openai":
            reasons.append("Azure OpenAI is a placeholder configuration and is not enabled")
        return (not reasons, reasons)

    def public_view(self) -> dict[str, object]:
        ready, reasons = self.live_ready()
        return {
            "app_mode": self.app_mode,
            "llm_provider": self.llm_provider,
            "model": self.openai_model,
            "live_calls_enabled": self.live_calls_enabled,
            "key_configured": bool(self.openai_api_key.get_secret_value()),
            "live_ready": ready,
            "live_blockers": reasons,
            "budget_usd": str(self.effective_budget_usd()),
            "limits": {
                "max_iterations": self.llm_max_iterations,
                "max_tool_calls": self.llm_max_tool_calls,
                "max_input_tokens": self.llm_max_input_tokens,
                "max_output_tokens": self.llm_max_output_tokens,
                "timeout_seconds": self.llm_timeout_seconds,
            },
        }


@lru_cache
def get_settings() -> Settings:
    # tests and CI set COPILOT_IGNORE_DOTENV=1 so a developer's local .env is never read
    if os.environ.get("COPILOT_IGNORE_DOTENV") == "1":
        return Settings(_env_file=None)  # type: ignore[call-arg]
    return Settings()

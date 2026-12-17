"""Durable model-spend ledger with atomic reservations.

Stored in its own SQLite file (not the application database) so resetting the
application database never restores spending permission. Reservations use
``BEGIN IMMEDIATE`` so concurrent workers and processes serialise on the cap.
All amounts are integer micro-USD.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from typing import Any

MICRO = 1_000_000


class LedgerError(RuntimeError):
    """Spending refused; callers must fail closed."""


@dataclass(frozen=True)
class ModelPrice:
    model: str
    input_per_mtok: Decimal
    cached_input_per_mtok: Decimal
    output_per_mtok: Decimal
    source_url: str
    retrieved_on: date


def load_pricing(path: Path, model: str, max_age_days: int, today: date | None = None) -> ModelPrice:
    if not path.exists():
        raise LedgerError(f"pricing file missing: {path.name}")
    try:
        doc = json.loads(path.read_text())
        entry = doc["models"][model]
        price = ModelPrice(
            model=model,
            input_per_mtok=Decimal(str(entry["input_per_mtok_usd"])),
            cached_input_per_mtok=Decimal(str(entry["cached_input_per_mtok_usd"])),
            output_per_mtok=Decimal(str(entry["output_per_mtok_usd"])),
            source_url=entry.get("source_url", doc["source_url"]),
            retrieved_on=date.fromisoformat(doc["retrieved_on"]),
        )
    except (KeyError, ValueError, TypeError) as exc:
        raise LedgerError(f"no usable price for model '{model}'") from exc
    if min(price.input_per_mtok, price.output_per_mtok) <= 0:
        raise LedgerError("pricing must be positive")
    age = ((today or date.today()) - price.retrieved_on).days
    if age > max_age_days:
        raise LedgerError(f"pricing is {age} days old; re-validate against the official price page")
    return price


def micro_usd(tokens: int, per_mtok: Decimal) -> int:
    """Cost of tokens in micro-USD, rounded up so estimates never undercount."""
    return int((Decimal(tokens) * per_mtok).to_integral_value(rounding=ROUND_CEILING))


class CostLedger:
    def __init__(self, path: Path, cap_usd: Decimal) -> None:
        self.path = path
        self.cap = int(cap_usd * MICRO)

    @contextmanager
    def _conn(self, create: bool = False):  # type: ignore[no-untyped-def]
        if not create and not self.path.exists():
            raise LedgerError("cost ledger not initialised; run `python -m pmcopilot.cli ledger-init` deliberately")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=30000")
            yield conn
        finally:
            conn.close()

    def init(self) -> str:
        """Create the ledger once. Refuses to overwrite an existing file."""
        if self.path.exists():
            raise LedgerError("ledger already exists; it is never re-created in place")
        with self._conn(create=True) as c:
            c.execute("BEGIN IMMEDIATE")
            c.execute("""CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)""")
            c.execute(
                """CREATE TABLE entries (
                    id TEXT PRIMARY KEY, created_at TEXT NOT NULL, kind TEXT NOT NULL,
                    state TEXT NOT NULL, investigation_id TEXT, model TEXT, request_hash TEXT,
                    reserved_micro_usd INTEGER NOT NULL, actual_micro_usd INTEGER,
                    input_tokens INTEGER, cached_tokens INTEGER, output_tokens INTEGER, reasoning_tokens INTEGER,
                    detail TEXT)"""
            )
            ledger_id = uuid.uuid4().hex
            c.execute("INSERT INTO meta VALUES ('ledger_id', ?)", (ledger_id,))
            c.execute("INSERT INTO meta VALUES ('created_at', ?)", (datetime.now(UTC).isoformat(),))
            c.execute("COMMIT")
        return ledger_id

    def ledger_id(self) -> str:
        with self._conn() as c:
            row = c.execute("SELECT value FROM meta WHERE key='ledger_id'").fetchone()
        if row is None:
            raise LedgerError("ledger has no identity record")
        return str(row[0])

    def totals(self) -> dict[str, int]:
        with self._conn() as c:
            return self._totals(c)

    @staticmethod
    def _totals(c: sqlite3.Connection) -> dict[str, int]:
        committed = c.execute("SELECT COALESCE(SUM(actual_micro_usd),0) FROM entries WHERE state IN ('settled')").fetchone()[0]
        held = c.execute("SELECT COALESCE(SUM(reserved_micro_usd),0) FROM entries WHERE state IN ('reserved','uncertain')").fetchone()[0]
        return {"committed_micro_usd": int(committed), "held_micro_usd": int(held)}

    def reserve(self, amount: int, investigation_id: str, model: str, request_hash: str, detail: dict[str, Any]) -> str:
        if amount <= 0:
            raise LedgerError("reservation must be positive")
        entry = uuid.uuid4().hex
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                t = self._totals(c)
                if t["committed_micro_usd"] + t["held_micro_usd"] + amount > self.cap:
                    raise LedgerError(f"project allowance exhausted: committed {t['committed_micro_usd']}, held {t['held_micro_usd']}, request {amount}, cap {self.cap} micro-USD")
                c.execute(
                    "INSERT INTO entries (id, created_at, kind, state, investigation_id, model, request_hash, reserved_micro_usd, detail) VALUES (?,?,?,?,?,?,?,?,?)",
                    (entry, datetime.now(UTC).isoformat(), "llm_call", "reserved", investigation_id, model, request_hash, amount, json.dumps(detail)),
                )
                c.execute("COMMIT")
            except Exception:
                c.execute("ROLLBACK")
                raise
        return entry

    def settle(self, entry: str, price: ModelPrice, input_tokens: int, cached_tokens: int, output_tokens: int, reasoning_tokens: int) -> int:
        """Reconcile with provider usage. Reasoning tokens are already inside output_tokens; never add them again."""
        uncached = max(0, input_tokens - cached_tokens)
        actual = micro_usd(uncached, price.input_per_mtok) + micro_usd(cached_tokens, price.cached_input_per_mtok) + micro_usd(output_tokens, price.output_per_mtok)
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT state FROM entries WHERE id=?", (entry,)).fetchone()
            if row is None or row[0] != "reserved":
                c.execute("ROLLBACK")
                raise LedgerError("reservation not open")
            c.execute(
                "UPDATE entries SET state='settled', actual_micro_usd=?, input_tokens=?, cached_tokens=?, output_tokens=?, reasoning_tokens=? WHERE id=?",
                (actual, input_tokens, cached_tokens, output_tokens, reasoning_tokens, entry),
            )
            c.execute("COMMIT")
        return actual

    def mark_uncertain(self, entry: str, reason: str) -> None:
        """Timeouts and transport errors keep the full reservation as a possible charge."""
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            c.execute("UPDATE entries SET state='uncertain', detail=? WHERE id=? AND state='reserved'", (json.dumps({"reason": reason}), entry))
            c.execute("COMMIT")

    def release(self, entry: str, reason: str) -> None:
        """Only for calls that provably never left the process (rejected before sending)."""
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            c.execute("UPDATE entries SET state='released', detail=? WHERE id=? AND state='reserved'", (json.dumps({"reason": reason}), entry))
            c.execute("COMMIT")

    def entries(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._conn() as c:
            c.row_factory = sqlite3.Row
            rows = c.execute("SELECT * FROM entries ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def summary(self) -> dict[str, Any]:
        t = self.totals()
        remaining = self.cap - t["committed_micro_usd"] - t["held_micro_usd"]
        return {
            "ledger_id": self.ledger_id(),
            "cap_usd": f"{self.cap / MICRO:.6f}",
            "committed_usd": f"{t['committed_micro_usd'] / MICRO:.6f}",
            "held_usd": f"{t['held_micro_usd'] / MICRO:.6f}",
            "remaining_usd": f"{max(0, remaining) / MICRO:.6f}",
        }

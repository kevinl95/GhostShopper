"""Pick offers and Reply_Tokens (Requirements 6, 7, 9).

A token is `secrets.token_urlsafe(32)` (256 bits). Only its SHA-256 hash is stored. It expires
when the Decision_Window ends and is accepted for exactly one reply. Offering a pick (spend
check, transition to awaiting_approval, token row) and accepting a reply (transition, token
use) each happen in one transaction.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from ghostshopper.agent.store import Store, ts
from ghostshopper.common import from_cents
from ghostshopper.rules import Allow, State, decide_spend

log = logging.getLogger(__name__)

DEFAULT_WINDOW = timedelta(minutes=60)
SWEEP_INTERVAL = 5.0

RejectReason = Literal[
    "unknown", "used", "expired", "order_mismatch", "bad_decision", "order_not_awaiting"
]
Decision = Literal["bought", "skip"]


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class Reply:
    """A parsed reply. `decision` is kept raw so a bad value can be rejected and logged."""

    order_id: str
    token: str
    decision: str


@dataclass(frozen=True)
class Accepted:
    order_id: str
    decision: Decision


@dataclass(frozen=True)
class Rejected:
    order_id: str
    reason: RejectReason


ReplyOutcome = Accepted | Rejected


@dataclass(frozen=True)
class Offer:
    """Result of offering a Pick: a token to send, or the reason it was not offered."""

    token: str | None
    outcome: Literal["offered", "spend_cap", "not_quoted", "lock_timeout"]


class Approvals:
    def __init__(self, store: Store, window: timedelta = DEFAULT_WINDOW) -> None:
        self.store = store
        self.window = window

    def offer_pick(
        self, order_id: str, pick_fields: dict[str, Any], pick_price: Decimal, cap: Decimal
    ) -> Offer:
        """Spend check + `quoted -> awaiting_approval` (or `failed/spend_cap`) + token, atomically.

        The pick fields are stored either way, so a spend_cap notice can name the Pick.
        """
        token = secrets.token_urlsafe(32)
        now = self.store.clock.now()
        try:
            with self.store.tx(immediate=True) as c:
                row = c.execute("SELECT state FROM orders WHERE id = ?", (order_id,)).fetchone()
                if row is None or row["state"] != State.QUOTED.value:
                    return Offer(None, "not_quoted")
                spent = from_cents(self.store.placed_total_cents_in_tx(c))
                if not isinstance(decide_spend(spent, pick_price, cap), Allow):
                    self.store.transition_in_tx(c, order_id, State.FAILED, "spend_cap", pick_fields)
                    return Offer(None, "spend_cap")
                self.store.transition_in_tx(c, order_id, State.AWAITING_APPROVAL, None, pick_fields)
                c.execute(
                    "INSERT INTO approvals(token_hash, order_id, created_at, expires_at)"
                    " VALUES (?,?,?,?)",
                    (hash_token(token), order_id, ts(now), ts(now + self.window)),
                )
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc) or "busy" in str(exc):
                log.error("pick offer for order %s hit a lock timeout; left quoted", order_id)
                return Offer(None, "lock_timeout")
            raise
        return Offer(token, "offered")

    def expires_at(self, order_id: str) -> datetime | None:
        return self.store.approval_expiry(order_id)

    def handle_reply(self, reply: Reply) -> ReplyOutcome:
        outcome = self._handle(reply)
        if isinstance(outcome, Rejected):
            # Never log the token itself.
            log.warning("ignored reply for order %s: %s", outcome.order_id, outcome.reason)
        else:
            log.info("accepted %s for order %s", outcome.decision, outcome.order_id)
        return outcome

    def _handle(self, reply: Reply) -> ReplyOutcome:
        now = self.store.clock.now()
        with self.store.tx() as c:
            row = c.execute(
                "SELECT order_id, expires_at, used_at FROM approvals WHERE token_hash = ?",
                (hash_token(reply.token),),
            ).fetchone()
            if row is None:
                return Rejected(reply.order_id, "unknown")
            if row["order_id"] != reply.order_id:
                return Rejected(reply.order_id, "order_mismatch")
            if row["used_at"] is not None:
                return Rejected(reply.order_id, "used")
            if now >= datetime.fromisoformat(row["expires_at"]):
                return Rejected(reply.order_id, "expired")
            if reply.decision not in ("bought", "skip"):
                return Rejected(reply.order_id, "bad_decision")
            target, reason = (
                (State.PLACED, None)
                if reply.decision == "bought"
                else (State.DENIED, "user_skipped")
            )
            if not self.store.transition_in_tx(c, reply.order_id, target, reason, {}):
                return Rejected(reply.order_id, "order_not_awaiting")
            c.execute(
                "UPDATE approvals SET used_at = ? WHERE token_hash = ?",
                (ts(now), hash_token(reply.token)),
            )
            return Accepted(reply.order_id, reply.decision)  # type: ignore[arg-type]

    def sweep(self) -> list[str]:
        """Move every `awaiting_approval` Order past its window to `expired`. Returns their IDs."""
        now = ts(self.store.clock.now())
        expired: list[str] = []
        with self.store.tx() as c:
            rows = c.execute(
                "SELECT o.id FROM orders o WHERE o.state = 'awaiting_approval' AND NOT EXISTS ("
                " SELECT 1 FROM approvals a WHERE a.order_id = o.id AND a.used_at IS NULL"
                " AND a.expires_at > ?)",
                (now,),
            ).fetchall()
            for r in rows:
                if self.store.transition_in_tx(c, r["id"], State.EXPIRED, "decision_timeout", {}):
                    expired.append(r["id"])
        for order_id in expired:
            log.info("decision window for order %s expired", order_id)
        return expired

    async def run_sweeper(
        self,
        on_expired: Callable[[str], Awaitable[None]],
        interval: float = SWEEP_INTERVAL,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        while True:
            for order_id in await asyncio.to_thread(self.sweep):
                try:
                    await on_expired(order_id)
                except Exception:
                    log.exception("expiry notification failed for order %s", order_id)
            await sleep(interval)

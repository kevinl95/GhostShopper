"""Order orchestration (revision 2). Plain-Python rules pick; the Buyer only reads PriceCrow.

One asyncio task per Order. Blocking calls (Workflow_Client, ntfy publish, SQLite) run through
`asyncio.to_thread`. Every terminal failure sends exactly one notification.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypeVar

from ghostshopper.agent.approvals import Accepted, Approvals
from ghostshopper.agent.hub import Hub
from ghostshopper.agent.store import Order, PressOutcome, Store, pick_fields
from ghostshopper.buyer.client import BuyerUnavailable, JobRef, WorkflowClient
from ghostshopper.buyer.schemas import BuyerRequest, JobStatus, SearchResult
from ghostshopper.common import USER_AGENT
from ghostshopper.config import Config
from ghostshopper.notifier import Notifier, parse_reply
from ghostshopper.notifier import messages as m
from ghostshopper.rules import Accept, State, decide_press, pick

log = logging.getLogger(__name__)

T = TypeVar("T")

POLL_INTERVAL = 5.0
MAX_POLL_ERRORS = 6  # consecutive, about 30 seconds
JOB_LIMIT = 180.0

# Buyer error codes that are stored as reasons as-is; everything else is buyer_unavailable.
DIRECT_REASONS = {"invalid_listings", "site_blocked", "user_agent_unverified"}


@dataclass(frozen=True)
class JobOutcome:
    status: JobStatus | None  # None when the Buyer was unavailable or the limit was hit
    reason: str | None = None


class Orchestrator:
    def __init__(
        self,
        *,
        config: Config,
        store: Store,
        approvals: Approvals,
        client: WorkflowClient,
        notifier: Notifier,
        hub: Hub,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.config = config
        self.store = store
        self.approvals = approvals
        self.client = client
        self.notifier = notifier
        self.hub = hub
        self._sleep = sleep
        self._press_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[None]] = set()

    # --- helpers ----------------------------------------------------------------------

    async def _io(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        return await asyncio.to_thread(fn, *args, **kwargs)

    def _spawn(self, coro: Awaitable[None], name: str) -> None:
        task: asyncio.Task[None] = asyncio.ensure_future(coro)
        task.set_name(name)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)

    def _task_done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("task %s crashed", task.get_name(), exc_info=task.exception())

    async def wait_idle(self) -> None:
        """Wait for all running Order tasks (used by tests and shutdown)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    def _changed(self, kind: str, **data: Any) -> None:
        self.hub.publish({"kind": kind, **data})

    async def _get(self, order_id: str) -> Order:
        order = await self._io(self.store.get_order, order_id)
        assert order is not None, order_id
        return order

    async def _transition(
        self, order_id: str, target: State, reason: str | None = None, **fields: Any
    ) -> bool:
        ok = await self._io(self.store.transition, order_id, target, reason, **fields)
        if ok:
            self._changed("order", order_id=order_id, state=target.value)
        return ok

    async def _notify_final(self, order_id: str, detail: str | None = None) -> None:
        order = await self._get(order_id)
        await self._io(
            self.notifier.final, order.button_name, order.state.value, order.reason, detail=detail
        )

    async def _fail(self, order_id: str, reason: str, detail: str | None = None) -> None:
        if await self._transition(order_id, State.FAILED, reason):
            await self._notify_final(order_id, detail)

    # --- presses ----------------------------------------------------------------------

    async def handle_press(self, mac: str, pressed_at: datetime) -> PressOutcome:
        """Apply the press rules. Serialized so two presses cannot both create Orders."""
        async with self._press_lock:
            button = self.config.buttons.get(mac)
            in_flight = await self._io(self.store.has_in_flight, mac)
            last = await self._io(self.store.last_placed_at, mac)
            decision = decide_press(button, in_flight, last, self.store.clock.now())
            if not isinstance(decision, Accept) or button is None:
                outcome: PressOutcome = decision.reason  # type: ignore[union-attr]
                await self._io(self.store.record_press, mac, pressed_at, outcome)
                log.info("press from %s ignored: %s", mac, outcome)
                self._changed("press", mac=mac, outcome=outcome)
                return outcome
            order = await self._io(
                self.store.create_order,
                mac=mac,
                button_name=button.name,
                query=button.query,
                unit=button.unit,
                pressed_at=pressed_at,
            )
        log.info("press from %s accepted: order %s", mac, order.id)
        self._changed("press", mac=mac, outcome="accepted", order_id=order.id)
        self._spawn(self.run_order(order.id), f"order-{order.id}")
        return "accepted"

    # --- Buyer job --------------------------------------------------------------------

    async def run_job(self, order: Order, request: BuyerRequest) -> JobOutcome:
        try:
            ref: JobRef = await self._io(self.client.start, request)
        except BuyerUnavailable as exc:
            log.warning("buyer start failed for order %s: %s", order.id, exc)
            return JobOutcome(None, "buyer_unavailable")
        elapsed = 0.0
        errors = 0
        while True:
            await self._sleep(POLL_INTERVAL)
            elapsed += POLL_INTERVAL
            try:
                status = await self._io(self.client.poll, ref)
                errors = 0
            except BuyerUnavailable as exc:
                errors += 1
                log.warning("poll %d failed for %s: %s", errors, ref.job_id, exc)
                if errors >= MAX_POLL_ERRORS:
                    return JobOutcome(None, "buyer_unavailable")
                status = None
            if status is not None and status.state in ("succeeded", "failed"):
                return JobOutcome(status)
            if elapsed >= JOB_LIMIT:
                log.warning("job %s hit its %.0f s limit", ref.job_id, JOB_LIMIT)
                return JobOutcome(None, "buyer_unavailable")

    # --- the Order flow ---------------------------------------------------------------

    async def run_order(self, order_id: str) -> None:
        order = await self._get(order_id)
        button = self.config.buttons.get(order.mac)
        if button is None:  # config changed under us
            await self._fail(order_id, "interrupted")
            return
        rules = button.filters
        request = BuyerRequest(
            action="search",
            order_id=order.id,
            query=button.query,
            unit=button.unit,
            prime_only=rules.prime_only,
            max_price=rules.max_price,
            user_agent=USER_AGENT,
        )
        outcome = await self.run_job(order, request)
        if outcome.status is None:
            await self._fail(order_id, outcome.reason or "buyer_unavailable")
            return
        status = outcome.status
        if status.state == "failed":
            code = status.error_code or "buyer_unavailable"
            await self._fail(order_id, code if code in DIRECT_REASONS else "buyer_unavailable")
            return
        result = status.result
        if not isinstance(result, SearchResult):
            await self._fail(order_id, "invalid_listings")
            return

        chosen = pick(result.listings, rules)
        await self._io(self.store.save_listings, order_id, result.listings, chosen.verdicts)
        checked = len(result.listings)
        if not await self._transition(order_id, State.QUOTED, listings_checked=checked):
            return
        if chosen.pick is None:
            await self._fail(
                order_id, "no_match", m.no_match_detail(checked, chosen.top_rejection())
            )
            return

        listing = result.listings[[x.rank for x in result.listings].index(chosen.pick.rank)]
        offer = await self._io(
            self.approvals.offer_pick,
            order_id,
            pick_fields(listing, checked),
            listing.price,
            self.config.daily_spend_cap,
        )
        if offer.outcome == "spend_cap":
            self._changed("order", order_id=order_id, state=State.FAILED.value)
            spent = await self._io(self.store.placed_total_today)
            detail = m.spend_cap_detail(
                listing.title[:80], listing.price, spent, self.config.daily_spend_cap
            )
            await self._notify_final(order_id, detail)
            return
        if offer.token is None:
            log.warning("pick for order %s not offered: %s", order_id, offer.outcome)
            return
        self._changed("order", order_id=order_id, state=State.AWAITING_APPROVAL.value)
        sent = await self._io(
            self.notifier.pick,
            order_id=order_id,
            token=offer.token,
            button_name=order.button_name,
            title=listing.title[:160],
            price=listing.price,
            unit_price=listing.unit_price,
            unit_label=listing.unit_label,
            prime=listing.prime,
            price_as_of=listing.price_as_of,
            go_url=listing.go_url,
        )
        if not sent:
            log.error("pick notification for order %s was not delivered", order_id)

    # --- replies and expiry -----------------------------------------------------------

    async def handle_reply_message(self, message: str) -> None:
        """Handler for the ntfy reply stream."""
        reply = parse_reply(message)
        if reply is None:
            return
        outcome = await self._io(self.approvals.handle_reply, reply)
        if not isinstance(outcome, Accepted):
            return
        order = await self._get(outcome.order_id)
        self._changed("order", order_id=order.id, state=order.state.value)
        if outcome.decision == "skip":
            await self._notify_final(order.id)

    async def on_expired(self, order_id: str) -> None:
        """Callback for the decision-window sweeper."""
        self._changed("order", order_id=order_id, state=State.EXPIRED.value)
        await self._notify_final(order_id)

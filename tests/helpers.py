"""Shared builders for tests. No network: ntfy goes through httpx.MockTransport."""

from __future__ import annotations

import copy
import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import yaml

from fakes import FakeWorkflowClient
from ghostshopper.agent.approvals import Approvals
from ghostshopper.agent.hub import Hub
from ghostshopper.agent.orchestrator import Orchestrator
from ghostshopper.agent.store import Store
from ghostshopper.buyer.schemas import Attributes, JobStatus, Listing, SearchResult
from ghostshopper.common import FakeClock
from ghostshopper.config import Config, parse_config
from ghostshopper.notifier import Notifier, NtfyPublisher

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "config.example.yaml"
MAC = "ac:63:be:12:34:56"
NTFY_URL = "https://ntfy.example"
NTFY_TOKEN = "tk_test_token_value"


def base_config_dict() -> dict[str, Any]:
    return copy.deepcopy(yaml.safe_load(EXAMPLE.read_text()))


def make_config(filters: dict[str, Any] | None = None, **overrides: Any) -> Config:
    """Example config; `filters` replaces the example button's Filter_Rules."""
    d = base_config_dict()
    if filters is not None:
        d["buttons"][MAC]["filters"] = filters
    for key, value in overrides.items():
        if key.startswith("button__"):
            d["buttons"][MAC][key.removeprefix("button__")] = value
        else:
            d[key] = value
    return parse_config(d)


class Ntfy:
    """Captures ntfy publish requests; `fail_first` failures return HTTP 500."""

    def __init__(self, fail_first: int = 0) -> None:
        self.requests: list[httpx.Request] = []
        self.fail_first = fail_first

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if len(self.requests) <= self.fail_first:
            return httpx.Response(500)
        return httpx.Response(200, json={"id": "x"})

    @property
    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]

    def messages(self) -> list[str]:
        return [b.get("message", "") for b in self.bodies]


class Env:
    """Store + approvals + orchestrator wired with fakes and a FakeClock."""

    def __init__(self, tmp_path: Path, config: Config | None = None, **cfg: Any) -> None:
        self.clock = FakeClock()
        self.db = tmp_path / "gs.sqlite"
        self.store = Store(self.db, clock=self.clock)
        self.config = config or make_config(**cfg)
        self.ntfy = Ntfy()
        publisher = NtfyPublisher(
            NTFY_URL,
            NTFY_TOKEN,
            client=httpx.Client(transport=httpx.MockTransport(self.ntfy.handler)),
            clock=self.clock,
        )
        self.notifier = Notifier(
            publisher,
            ntfy_url=NTFY_URL,
            notification_topic="gs-notify",
            reply_topic="gs-reply",
            access_token=NTFY_TOKEN,
        )
        self.client = FakeWorkflowClient()
        self.hub = Hub()
        self.approvals = Approvals(
            self.store, window=timedelta(minutes=self.config.decision_minutes)
        )

        async def sleep(seconds: float) -> None:
            self.clock.advance(seconds)

        self.orch = Orchestrator(
            config=self.config,
            store=self.store,
            approvals=self.approvals,
            client=self.client,
            notifier=self.notifier,
            hub=self.hub,
            sleep=sleep,
        )

    def last_order(self):  # type: ignore[no-untyped-def]
        return self.store.recent_orders(1)[0]

    def reply_body(self, decision: str = "bought") -> str:
        payload = next(b for b in reversed(self.ntfy.bodies) if b.get("actions"))
        label = "Bought it" if decision == "bought" else "Skip"
        return next(a["body"] for a in payload["actions"] if a["label"] == label)


def listing(
    rank: int = 1,
    *,
    title: str = "Dawn Ultra Dish Soap 38 fl oz",
    price: str = "4.94",
    quantity: str = "38",
    unit_price: str | None = None,
    prime: bool = True,
    asin: str | None = None,
    brand: str | None = "Dawn",
    is_refill: bool | None = False,
    is_commercial: bool | None = False,
    attributes: bool = True,
) -> Listing:
    p, q = Decimal(price), Decimal(quantity)
    up = Decimal(unit_price) if unit_price is not None else (p / q).quantize(Decimal("0.000001"))
    code = asin or f"B0{rank:08d}"
    return Listing(
        rank=rank,
        asin=code,
        title=title,
        price=p,
        quantity=q,
        unit_label="fluid ounces",
        unit_price=up,
        prime=prime,
        price_as_of="Nov 28, 12:17 PM ET",
        go_path=f"/go/{code}?s=461545",
        attributes=Attributes(brand=brand, is_refill=is_refill, is_commercial=is_commercial)
        if attributes
        else None,
    )


def result(*items: Listing) -> SearchResult:
    return SearchResult(
        listings=tuple(items),
        dropped_cards=0,
        page_url="https://pricecrow.com/search?keywords=dawn+dish+soap&unit_type=Fluid+Ounces",
    )


def done(order_id: str, res: SearchResult) -> JobStatus:
    return JobStatus(job_id=f"{order_id}-search", state="succeeded", result=res)


def failed(order_id: str, code: str) -> JobStatus:
    return JobStatus(job_id=f"{order_id}-search", state="failed", error_code=code)  # type: ignore[arg-type]


def running(order_id: str) -> JobStatus:
    return JobStatus(job_id=f"{order_id}-search", state="running")


# A Dawn-only config with no other filters, used where the test controls the listings.
OPEN_FILTERS: dict[str, Any] = {}

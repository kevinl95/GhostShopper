"""Notifier rendering and publishing (Property 14) and the ntfy stream (Property 16)."""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from ghostshopper.agent.approvals import Reply
from ghostshopper.agent.ntfy_stream import META_LAST_ID, ReplyStream, backoff_delay
from ghostshopper.agent.store import Store
from ghostshopper.common import FakeClock
from ghostshopper.notifier import NtfyPublisher, parse_reply
from ghostshopper.notifier.messages import (
    final_text,
    no_match_detail,
    pick_payload,
    unit_price_text,
)
from helpers import NTFY_TOKEN, Ntfy

text = st.text(min_size=1, max_size=60)
GO = "https://pricecrow.com/go/B0BBPNPZTC?s=461545"


@given(
    title=text,
    price=st.decimals(min_value="0.01", max_value=99_999, places=2),
    unit_price=st.decimals(min_value="0.0001", max_value=50, places=6),
    prime=st.booleans(),
    as_of=text,
    order_id=st.text("0123456789abcdef", min_size=32, max_size=32),
    token=st.text(min_size=1, max_size=60),
)
def test_property_34_pick_notification(
    title, price, unit_price, prime, as_of, order_id, token
) -> None:  # type: ignore[no-untyped-def]
    """Feature: ghostshopper, Property 34: Pick notification."""
    p = pick_payload(
        notification_topic="n",
        ntfy_url="https://ntfy.example/",
        reply_topic="r",
        access_token=NTFY_TOKEN,
        order_id=order_id,
        token=token,
        button_name="Dish soap",
        title=title,
        price=price,
        unit_price=unit_price,
        unit_label="fluid ounces",
        prime=prime,
        price_as_of=as_of,
        go_url=GO,
    )
    msg = p["message"]
    assert msg.startswith(f"Dish soap: {title} is ${price:,.2f} (")
    assert f"{unit_price_text(unit_price)} per fluid ounce" in msg
    assert f"price as of {as_of}." in msg and "Amazon's price at checkout applies" in msg
    assert (", Prime," in msg) is prime
    assert [a["label"] for a in p["actions"]] == ["Open", "Bought it", "Skip"]
    view, bought, skip = p["actions"]
    assert view == {"action": "view", "label": "Open", "url": GO, "clear": False}
    assert p["click"] == GO
    for action, decision in ((bought, "bought"), (skip, "skip")):
        assert action["action"] == "http" and action["method"] == "POST"
        assert action["url"] == "https://ntfy.example/r"
        assert action["headers"]["Authorization"] == f"Bearer {NTFY_TOKEN}"
        assert parse_reply(action["body"]) == Reply(order_id, token, decision)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.amazon.com/dp/B0BBPNPZTC",
        "https://pricecrow.com/search?x",
        "javascript:alert(1)",
    ],
)
def test_pick_payload_requires_a_go_link(url: str) -> None:
    with pytest.raises(ValueError):
        pick_payload(
            notification_topic="n",
            ntfy_url="u",
            reply_topic="r",
            access_token="t",
            order_id="o",
            token="k",
            button_name="B",
            title="T",
            price=Decimal("1"),
            unit_price=Decimal("0.1"),
            unit_label="count",
            prime=False,
            price_as_of="now",
            go_url=url,
        )


def test_unit_price_formatting() -> None:
    assert unit_price_text(Decimal("0.066333")) == "6.63¢"
    assert unit_price_text(Decimal("0.133433")) == "13.3¢"
    assert unit_price_text(Decimal("2.5")) == "$2.50"


def test_publish_retries_three_times_two_seconds_apart() -> None:
    ntfy = Ntfy(fail_first=3)
    clock = FakeClock()
    pub = NtfyPublisher(
        "https://ntfy.example",
        NTFY_TOKEN,
        client=httpx.Client(transport=httpx.MockTransport(ntfy.handler)),
        clock=clock,
    )
    assert pub.publish({"topic": "n", "message": "m"})
    assert len(ntfy.requests) == 4 and clock.sleeps == [2.0, 2.0, 2.0]
    assert str(ntfy.requests[0].url) == "https://ntfy.example/"
    ntfy2 = Ntfy(fail_first=10)
    pub2 = NtfyPublisher(
        "https://ntfy.example",
        NTFY_TOKEN,
        client=httpx.Client(transport=httpx.MockTransport(ntfy2.handler)),
        clock=FakeClock(),
    )
    assert not pub2.publish({"topic": "n"}) and len(ntfy2.requests) == 4


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "nope",
        "[]",
        '{"order_id": 1, "token": "t", "decision": "approve"}',
        '{"order_id": "o", "token": "t"}',
    ],
)
def test_reply_parser_rejects_malformed(bad: str) -> None:
    assert parse_reply(bad) is None


def test_final_texts() -> None:
    t = final_text("Dish soap", "failed", "no_match", detail=no_match_detail(9, "require_brand"))
    assert "failed" in t and "no_match" in t and "Checked 9 listings" in t and "require_brand" in t
    assert "no listings" in no_match_detail(0, None)
    assert "spend cap" in final_text("B", "failed", "spend_cap")
    assert "skipped" in final_text("B", "denied", "user_skipped")


# --- Property 16 -----------------------------------------------------------------------


@given(n=st.integers(0, 200))
def test_property_16_backoff(n: int) -> None:
    """Feature: ghostshopper, Property 16: ntfy reconnect backoff and resume (delay)."""
    assert backoff_delay(n) == min(1.0 * 2**n, 60.0)


@given(
    batches=st.lists(
        st.lists(st.text("abcdef0123456789", min_size=4, max_size=8), max_size=3),
        min_size=1,
        max_size=5,
    )
)
def test_property_16_resume(tmp_path_factory, batches) -> None:  # type: ignore[no-untyped-def]
    """Feature: ghostshopper, Property 16: ntfy reconnect backoff and resume (since)."""
    store = Store(tmp_path_factory.mktemp("p16") / "db", clock=FakeClock())
    seen_since: list[str] = []
    handled: list[str] = []
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        seen_since.append(req.url.params["since"])
        assert req.headers["authorization"] == f"Bearer {NTFY_TOKEN}"
        i = calls["n"]
        calls["n"] += 1
        if i >= len(batches):
            return httpx.Response(503)
        lines = [json.dumps({"event": "open", "id": "o"})]
        lines += [json.dumps({"event": "message", "id": m, "message": m}) for m in batches[i]]
        return httpx.Response(200, content=("\n".join(lines) + "\n").encode())

    async def on_message(m: str) -> None:
        handled.append(m)

    sleeps: list[float] = []

    async def sleep(d: float) -> None:
        sleeps.append(d)
        if len(sleeps) > len(batches):
            raise asyncio.CancelledError

    stream = ReplyStream(
        url="https://ntfy.example",
        reply_topic="r",
        access_token=NTFY_TOKEN,
        store=store,
        handler=on_message,
        sleep=sleep,
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(stream.run())
    expected_since = ["latest"]
    last = None
    for batch in batches:
        if batch:
            last = batch[-1]
        expected_since.append(last or "latest")
    assert seen_since == expected_since[: len(seen_since)]
    assert handled == [m for b in batches for m in b]
    assert store.get_meta(META_LAST_ID) == last
    store.close()


def test_stream_ignores_non_messages_and_survives_handler_errors(tmp_path: Path) -> None:
    store = Store(tmp_path / "db", clock=FakeClock())
    body = (
        "\n".join(
            [
                json.dumps({"event": "keepalive", "id": "k"}),
                "not json",
                json.dumps({"event": "message", "id": "m1", "message": "boom"}),
                json.dumps({"event": "message", "id": "m2", "message": "ok"}),
            ]
        )
        + "\n"
    )
    got: list[str] = []

    async def on_message(m: str) -> None:
        if m == "boom":
            raise RuntimeError("handler failed")
        got.append(m)

    stream = ReplyStream(
        url="https://ntfy.example",
        reply_topic="r",
        access_token=NTFY_TOKEN,
        store=store,
        handler=on_message,
        client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body.encode()))
        ),
    )
    asyncio.run(stream.run_once())
    assert got == ["ok"] and store.get_meta(META_LAST_ID) == "m2"


def test_decimal_formatting_in_message() -> None:
    p = pick_payload(
        notification_topic="n",
        ntfy_url="u",
        reply_topic="r",
        access_token="t",
        order_id="o",
        token="k",
        button_name="B",
        title="T",
        price=Decimal("1234.5"),
        unit_price=Decimal("0.13"),
        unit_label="counts",
        prime=False,
        price_as_of="d",
        go_url=GO,
    )
    assert p["message"].startswith("B: T is $1,234.50 (13.0¢ per count), price as of d.")

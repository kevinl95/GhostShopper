"""Agent_Service routes and Status_Page (Property 24; SSE latency)."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import strategies as st

from ghostshopper.agent.app import PAGE, create_app, is_loopback, snapshot
from ghostshopper.agent.store import pick_fields
from ghostshopper.rules import State, Verdict
from helpers import MAC, Env, done, listing, result


def app_for(env: Env, trust: bool = True):  # type: ignore[no-untyped-def]
    return create_app(
        config=env.config, store=env.store, orchestrator=env.orch, hub=env.hub, trust_client=trust
    )


def test_loopback_only() -> None:
    assert is_loopback("127.0.0.1") and is_loopback("::1")
    assert not is_loopback("192.168.1.20") and not is_loopback("testclient")
    assert not is_loopback(None)


def test_press_route_rejects_non_loopback(tmp_path: Path) -> None:
    env = Env(tmp_path)
    with TestClient(app_for(env, trust=False)) as c:
        r = c.post("/internal/press", json={"mac": MAC, "pressed_at": "2026-01-01T00:00:00Z"})
        assert r.status_code == 403
    assert env.store.recent_presses() == []


def test_press_route_validates_body(tmp_path: Path) -> None:
    env = Env(tmp_path)
    with TestClient(app_for(env)) as c:
        bad_mac = {"mac": "zz", "pressed_at": "2026-01-01T00:00:00Z"}
        naive = {"mac": MAC, "pressed_at": "2026-01-01T00:00:00"}
        assert c.post("/internal/press", json=bad_mac).status_code == 422
        assert c.post("/internal/press", json=naive).status_code == 422
        r = c.post(
            "/internal/press",
            json={"mac": "11-22-33-44-55-66", "pressed_at": "2026-01-01T00:00:00Z"},
        )
        assert r.json() == {"outcome": "unconfigured"}


def test_page_is_static_and_safe(tmp_path: Path) -> None:
    env = Env(tmp_path)
    with TestClient(app_for(env)) as c:
        r = c.get("/")
    assert r.status_code == 200 and "default-src 'none'" in r.headers["content-security-policy"]
    assert "innerHTML" not in PAGE and "textContent" in PAGE
    assert "noopener noreferrer" in PAGE and "pricecrow" in PAGE and "EventSource" in PAGE
    assert "dry run" not in PAGE.lower()


@given(
    n_presses=st.integers(0, 4),
    states=st.lists(st.sampled_from(["placed", "failed", "awaiting"]), max_size=4),
)
def test_property_24_status_content(tmp_path_factory, n_presses, states) -> None:  # type: ignore[no-untyped-def]
    """Feature: ghostshopper, Property 24: Status page content."""
    from datetime import timedelta

    from ghostshopper.agent.approvals import Reply

    env = Env(tmp_path_factory.mktemp("p24"))
    for i in range(n_presses):
        env.store.record_press(
            f"00:00:00:00:00:{i:02x}", env.clock.now() + timedelta(seconds=i), "unconfigured"
        )
    placed = 0
    for i, s in enumerate(states):
        o = env.store.create_order(
            mac=f"aa:00:00:00:00:{i:02x}", button_name=f"Btn{i}", query="dawn", unit="Fluid Ounces"
        )
        item = listing(1, title=f"Prod{i}", price="1.23", quantity="10")
        env.store.save_listings(o.id, [item], [Verdict(1, True)])
        env.store.transition(o.id, State.QUOTED, listings_checked=1)
        if s == "failed":
            env.store.transition(o.id, State.FAILED, "no_match")
            continue
        offer = env.approvals.offer_pick(
            o.id, pick_fields(item, 1), item.price, env.config.daily_spend_cap
        )
        if s == "placed" and offer.token:
            env.approvals.handle_reply(Reply(o.id, offer.token, "bought"))
            placed += 1
    snap = snapshot(env.store, env.config)
    assert snap["spend_cap"] == "40.00" and snap["spend_today"] == f"{1.23 * placed:.2f}"
    assert len(snap["presses"]) == n_presses + len(states)
    assert all(set(p) >= {"mac", "at", "outcome"} for p in snap["presses"])
    assert len(snap["orders"]) == len(states)
    for o in snap["orders"]:
        assert set(o) >= {
            "button",
            "product",
            "state",
            "price",
            "unit_price",
            "go_url",
            "created_at",
            "updated_at",
        }
        if o["state"] in ("placed", "awaiting_approval"):
            assert o["product"].startswith("Prod") and o["price"] == "1.23"
            assert o["go_url"].startswith("https://pricecrow.com/go/")
    assert len(snap["latest_checks"]) == len(states)
    for c in snap["latest_checks"]:
        assert c["listings"] and c["listings"][0]["eligible"] is True


def test_state_api_matches_snapshot(tmp_path: Path) -> None:
    env = Env(tmp_path)
    with TestClient(app_for(env)) as c:
        assert c.get("/api/state").json() == snapshot(env.store, env.config)


def test_sse_update_within_two_seconds(tmp_path: Path) -> None:
    """A state change reaches a connected client within 2 seconds."""
    env = Env(tmp_path)
    app = app_for(env)

    async def go() -> float:
        chunks: asyncio.Queue[bytes] = asyncio.Queue()
        disconnect = asyncio.Event()

        async def receive():  # type: ignore[no-untyped-def]
            await disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(message):  # type: ignore[no-untyped-def]
            if message["type"] == "http.response.body" and message.get("body"):
                await chunks.put(message["body"])

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/events",
            "raw_path": b"/events",
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 5000),
            "server": ("127.0.0.1", 8080),
        }
        task = asyncio.create_task(app(scope, receive, send))
        assert b"retry" in await asyncio.wait_for(chunks.get(), 2)
        t0 = time.monotonic()
        await env.orch.handle_press(MAC, env.clock.now())
        oid = env.last_order().id
        env.client.script(oid, [done(oid, result(listing(1)))])
        while b'"kind":"press"' not in await asyncio.wait_for(chunks.get(), 2):
            pass
        elapsed = time.monotonic() - t0
        await env.orch.wait_idle()
        disconnect.set()
        await asyncio.wait_for(task, 5)
        return elapsed

    assert asyncio.run(go()) < 2.0

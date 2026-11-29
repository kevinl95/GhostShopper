"""Orchestrator (revision 2): result mapping (17), terminal notices (15), the full flow."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ghostshopper.buyer.client import BuyerUnavailable
from ghostshopper.rules import State
from helpers import MAC, Env, done, failed, listing, make_config, result, running

DAWN = listing(
    6, title="Dawn Original Dish Soap 38 Fl Oz", price="4.94", quantity="38", asin="B0BBPNPZTC"
)
AJAX = listing(
    1,
    title="Ajax Ultra Dish Soap 90 fl oz",
    price="5.97",
    quantity="90",
    prime=False,
    brand="Ajax",
    asin="B07HY4WKBS",
)
DAWN_PRO = listing(
    7,
    title="Dawn PRO Heavy Duty 1 gal 2 pack",
    price="33.97",
    quantity="256",
    is_commercial=True,
    asin="B0BS785YL6",
)
DAWN_REFILL = listing(
    9,
    title="Dawn Ultra Refill Jug 67oz",
    price="8.94",
    quantity="67",
    is_refill=True,
    asin="B0H2MZZ7JL",
)


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


async def press(env: Env, steps) -> str:  # type: ignore[no-untyped-def]
    assert await env.orch.handle_press(MAC, env.clock.now()) == "accepted"
    oid = env.last_order().id
    env.client.script(oid, steps(oid))
    await env.orch.wait_idle()
    return oid


def finals(env: Env) -> list[str]:
    return [m for m in env.ntfy.messages() if ": order " in m]


def test_full_flow_picks_cheapest_dawn_and_records_purchase(tmp_path: Path) -> None:
    env = Env(tmp_path)  # example config: Dawn, Prime, no commercial, 30-120 fl oz, <=15¢
    oid = run(
        press(env, lambda o: [running(o), done(o, result(AJAX, DAWN, DAWN_PRO, DAWN_REFILL))])
    )
    o = env.store.get_order(oid)
    assert o is not None and o.state is State.AWAITING_APPROVAL
    assert (o.pick_asin, o.pick_price, o.listings_checked) == ("B0BBPNPZTC", Decimal("4.94"), 4)
    payload = env.ntfy.bodies[-1]
    assert payload["actions"][0]["url"] == "https://pricecrow.com/go/B0BBPNPZTC?s=461545"
    assert payload["message"].startswith(
        "Dish soap: Dawn Original Dish Soap 38 Fl Oz is $4.94 (13.0¢"
    )
    verdicts = {x.rank: x.failed_rule for x in env.store.listings(oid)}
    assert verdicts == {1: "prime_only", 6: None, 7: "max_price", 9: None}
    req = env.client.started[0]
    assert (req.query, req.unit, req.prime_only, req.max_price) == (
        "dawn dish soap",
        "Fluid Ounces",
        True,
        Decimal("20.00"),
    )

    run(env.orch.handle_reply_message(env.reply_body("bought")))
    o = env.store.get_order(oid)
    assert o is not None and o.state is State.PLACED
    assert env.store.placed_total_today() == Decimal("4.94")
    assert run(env.orch.handle_press(MAC, env.clock.now())) == "cooldown"


def test_skip_notifies_and_allows_next_press(tmp_path: Path) -> None:
    env = Env(tmp_path)
    oid = run(press(env, lambda o: [done(o, result(DAWN))]))
    run(env.orch.handle_reply_message(env.reply_body("skip")))
    o = env.store.get_order(oid)
    assert o is not None and (o.state, o.reason) == (State.DENIED, "user_skipped")
    assert len(finals(env)) == 1 and "skipped" in finals(env)[0]
    assert run(env.orch.handle_press(MAC, env.clock.now())) == "accepted"


def test_in_flight_and_unconfigured_presses(tmp_path: Path) -> None:
    env = Env(tmp_path)

    async def go() -> None:
        await press(env, lambda o: [done(o, result(DAWN))])
        assert await env.orch.handle_press(MAC, env.clock.now()) == "in_flight"
        assert await env.orch.handle_press("00:00:00:00:00:01", env.clock.now()) == "unconfigured"

    run(go())
    assert len(env.store.recent_orders()) == 1
    assert sorted(p.outcome for p in env.store.recent_presses()) == [
        "accepted",
        "in_flight",
        "unconfigured",
    ]


def test_no_match_notice_names_count_and_reason(tmp_path: Path) -> None:
    env = Env(tmp_path)
    oid = run(press(env, lambda o: [done(o, result(AJAX, DAWN_PRO))]))
    o = env.store.get_order(oid)
    assert o is not None and (o.state, o.reason) == (State.FAILED, "no_match")
    assert "Checked 2 listings" in finals(env)[0]


def test_empty_results_are_no_match(tmp_path: Path) -> None:
    env = Env(tmp_path)
    oid = run(press(env, lambda o: [done(o, result())]))
    assert env.store.get_order(oid).reason == "no_match"  # type: ignore[union-attr]
    assert "no listings" in finals(env)[0]


def test_spend_cap_names_the_pick(tmp_path: Path) -> None:
    env = Env(tmp_path, daily_spend_cap="3.00")
    oid = run(press(env, lambda o: [done(o, result(DAWN))]))
    o = env.store.get_order(oid)
    assert o is not None and (o.state, o.reason) == (State.FAILED, "spend_cap")
    assert "Best pick was Dawn Original" in finals(env)[0] and "$4.94" in finals(env)[0]
    assert not any(b.get("actions") for b in env.ntfy.bodies)


def test_decision_timeout(tmp_path: Path) -> None:
    env = Env(tmp_path)
    oid = run(press(env, lambda o: [done(o, result(DAWN))]))
    env.clock.advance(60 * 60)

    async def sweep() -> None:
        for expired in env.approvals.sweep():
            await env.orch.on_expired(expired)

    run(sweep())
    o = env.store.get_order(oid)
    assert o is not None and (o.state, o.reason) == (State.EXPIRED, "decision_timeout")
    assert len(finals(env)) == 1


# --- Property 17: Buyer result mapping -------------------------------------------------

CASES = {
    "invalid_listings": (lambda o: [failed(o, "invalid_listings")], "invalid_listings"),
    "site_blocked": (lambda o: [failed(o, "site_blocked")], "site_blocked"),
    "ua": (lambda o: [failed(o, "user_agent_unverified")], "user_agent_unverified"),
    "buyer_error": (lambda o: [failed(o, "buyer_error")], "buyer_unavailable"),
    "unavailable": (lambda o: [BuyerUnavailable("down")], "buyer_unavailable"),
    "job_limit": (lambda o: [running(o)], "buyer_unavailable"),
    "ok": (lambda o: [done(o, result(DAWN))], None),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_result_mapping(tmp_path: Path, case: str) -> None:
    steps, reason = CASES[case]
    env = Env(tmp_path)
    oid = run(press(env, steps))
    o = env.store.get_order(oid)
    assert o is not None
    if reason is None:
        assert o.state is State.AWAITING_APPROVAL and not finals(env)
    else:
        assert (o.state, o.reason) == (State.FAILED, reason)
        assert len(finals(env)) == 1 and reason in finals(env)[0]


def test_poll_errors_tolerated_up_to_six(tmp_path: Path) -> None:
    env = Env(tmp_path)
    oid = run(press(env, lambda o: [BuyerUnavailable("x")] * 5 + [done(o, result(DAWN))]))
    assert env.store.get_order(oid).state is State.AWAITING_APPROVAL  # type: ignore[union-attr]


def test_start_failure_is_buyer_unavailable(tmp_path: Path) -> None:
    env = Env(tmp_path)

    async def go() -> str:
        orig = env.client.start
        seen: list[str] = []

        def failing_start(req):  # type: ignore[no-untyped-def]
            seen.append(req.order_id)
            orig(req)
            raise BuyerUnavailable("no")

        env.client.start = failing_start  # type: ignore[method-assign]
        await env.orch.handle_press(MAC, env.clock.now())
        await env.orch.wait_idle()
        return seen[0]

    oid = run(go())
    assert env.store.get_order(oid).reason == "buyer_unavailable"  # type: ignore[union-attr]
    assert env.client.polls == []


@given(case=st.sampled_from(sorted(CASES)), slow=st.integers(0, 4))
def test_property_17_result_mapping(tmp_path_factory, case, slow) -> None:  # type: ignore[no-untyped-def]
    """Feature: ghostshopper, Property 17: Buyer result mapping."""
    steps, reason = CASES[case]
    env = Env(tmp_path_factory.mktemp("p17"))
    if case == "job_limit":
        slow = 0
    oid = run(press(env, lambda o: [running(o)] * slow + steps(o)))
    o = env.store.get_order(oid)
    assert o is not None
    if reason is None:
        assert o.state is State.AWAITING_APPROVAL
    else:
        assert (o.state, o.reason) == (State.FAILED, reason)
    assert len(finals(env)) == (0 if reason is None else 1)


# --- Property 15: Terminal-state notification ------------------------------------------


@given(path=st.sampled_from(["skip", "expire", "no_match", "spend_cap", "site_blocked"]))
def test_property_15_terminal_notification(tmp_path_factory, path) -> None:  # type: ignore[no-untyped-def]
    """Feature: ghostshopper, Property 15: Terminal-state notification."""
    config = make_config(daily_spend_cap="1.00" if path == "spend_cap" else "40.00")
    env = Env(tmp_path_factory.mktemp("p15"), config=config)

    def steps(o):  # type: ignore[no-untyped-def]
        if path == "site_blocked":
            return [failed(o, "site_blocked")]
        return [done(o, result(AJAX if path == "no_match" else DAWN))]

    async def go() -> str:
        oid = await press(env, steps)
        if path == "skip":
            await env.orch.handle_reply_message(env.reply_body("skip"))
        elif path == "expire":
            env.clock.advance(60 * 60)
            for expired in env.approvals.sweep():
                await env.orch.on_expired(expired)
        return oid

    oid = run(go())
    o = env.store.get_order(oid)
    assert o is not None
    expected = {
        "skip": (State.DENIED, "user_skipped"),
        "expire": (State.EXPIRED, "decision_timeout"),
        "no_match": (State.FAILED, "no_match"),
        "spend_cap": (State.FAILED, "spend_cap"),
        "site_blocked": (State.FAILED, "site_blocked"),
    }[path]
    assert (o.state, o.reason) == expected
    notes = finals(env)
    assert len(notes) == 1 and expected[0].value in notes[0] and expected[1] in notes[0]

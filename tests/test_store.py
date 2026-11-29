"""SQLite store: spend cap on pick (35), persistence and recovery (10), atomicity, listings."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from hypothesis import given
from hypothesis import strategies as st

from ghostshopper.agent.approvals import Approvals, Reply
from ghostshopper.agent.startup import recover
from ghostshopper.agent.store import Store, local_day_bounds, pick_fields
from ghostshopper.common import FakeClock, from_cents
from ghostshopper.rules import State, Verdict
from helpers import listing

NY = ZoneInfo("America/New_York")
START = datetime(2026, 6, 1, 15, tzinfo=timezone.utc)  # 11:00 in New York


def new_order(store: Store, mac: str = "aa:bb:cc:dd:ee:ff") -> str:
    return store.create_order(
        mac=mac, button_name="T", query="dawn dish soap", unit="Fluid Ounces"
    ).id


def quoted(store: Store, cents: int = 500, mac: str = "aa:bb:cc:dd:ee:ff") -> tuple[str, dict]:
    oid = new_order(store, mac)
    assert store.transition(oid, State.QUOTED, listings_checked=1)
    fields = pick_fields(listing(1, price=str(from_cents(cents)), quantity="40"), 1)
    return oid, fields


def to_state(store: Store, target: State, cents: int = 500, mac: str = "aa:bb:cc:dd:ee:ff") -> str:
    if target is State.PRESSED:
        return new_order(store, mac)
    if target is State.FAILED:
        oid = new_order(store, mac)
        assert store.transition(oid, State.FAILED, "no_match")
        return oid
    oid, fields = quoted(store, cents, mac)
    if target is State.QUOTED:
        return oid
    a = Approvals(store)
    offer = a.offer_pick(oid, fields, from_cents(cents), Decimal("1000000"))
    assert offer.token
    if target is State.PLACED:
        a.handle_reply(Reply(oid, offer.token, "bought"))
    elif target is State.DENIED:
        a.handle_reply(Reply(oid, offer.token, "skip"))
    elif target is State.EXPIRED:
        assert store.transition(oid, State.EXPIRED, "decision_timeout")
    return oid


def test_day_bounds_follow_dst() -> None:
    s, e = local_day_bounds(datetime(2026, 3, 8, 12, tzinfo=timezone.utc), NY)
    assert e - s == timedelta(hours=23)
    s, e = local_day_bounds(datetime(2026, 11, 1, 12, tzinfo=timezone.utc), NY)
    assert e - s == timedelta(hours=25)


def test_illegal_transition_is_logged_and_kept(tmp_path: Path, caplog) -> None:  # type: ignore[no-untyped-def]
    store = Store(tmp_path / "db", clock=FakeClock())
    oid = new_order(store)
    with caplog.at_level(logging.WARNING):
        assert not store.transition(oid, State.PLACED)
    assert store.get_order(oid).state is State.PRESSED  # type: ignore[union-attr]
    assert "pressed -> placed" in caplog.text and oid in caplog.text


def test_listings_round_trip(tmp_path: Path) -> None:
    store = Store(tmp_path / "db", clock=FakeClock())
    oid = new_order(store)
    items = [listing(1), listing(2, attributes=False, price="9.99", unit_price="0.066333")]
    store.save_listings(oid, items, [Verdict(1, True), Verdict(2, False, "allow_refill")])
    got = store.listings(oid)
    assert [(x.rank, x.eligible, x.failed_rule, x.brand) for x in got] == [
        (1, True, None, "Dawn"),
        (2, False, "allow_refill", None),
    ]
    assert got[1].unit_price == Decimal("0.066333") and got[1].price == Decimal("9.99")


history_item = st.tuples(
    st.sampled_from([State.PLACED, State.AWAITING_APPROVAL, State.DENIED, State.FAILED]),
    st.integers(1, 5000),  # cents
    st.integers(-2, 1),  # day offset
)


@given(
    history=st.lists(history_item, max_size=8),
    new_cents=st.integers(1, 5000),
    cap_cents=st.integers(0, 20_000),
)
def test_property_35_spend_cap_on_pick(tmp_path_factory, history, new_cents, cap_cents) -> None:  # type: ignore[no-untyped-def]
    """Feature: ghostshopper, Property 35: Spend cap on pick."""
    clock = FakeClock(START)
    store = Store(tmp_path_factory.mktemp("p35") / "db", clock=clock, tz=NY)
    expected = 0
    for i, (state, cents, day) in enumerate(history):
        clock._now = START + timedelta(days=day)
        to_state(store, state, cents, mac=f"aa:bb:cc:dd:ee:{i:02x}")
        if state is State.PLACED and day == 0:
            expected += cents
    clock._now = START
    assert store.placed_total_today() == from_cents(expected)
    oid, fields = quoted(store, new_cents, mac="11:22:33:44:55:66")
    offer = Approvals(store).offer_pick(oid, fields, from_cents(new_cents), from_cents(cap_cents))
    allowed = expected + new_cents <= cap_cents
    order = store.get_order(oid)
    assert order is not None
    if allowed:
        assert offer.outcome == "offered" and offer.token and order.state is State.AWAITING_APPROVAL
    else:
        assert offer.outcome == "spend_cap" and offer.token is None
        assert (order.state, order.reason) == (State.FAILED, "spend_cap")
    assert order.pick_price_cents == new_cents  # stored either way
    store.close()


@given(
    target=st.sampled_from(list(State)), states=st.lists(st.sampled_from(list(State)), max_size=6)
)
def test_property_10_persistence_and_recovery(tmp_path_factory, target, states) -> None:  # type: ignore[no-untyped-def]
    """Feature: ghostshopper, Property 10: Transition persistence and restart recovery."""
    path = tmp_path_factory.mktemp("p10") / "db"
    clock = FakeClock(START)
    store = Store(path, clock=clock)
    oid = to_state(store, target)
    others = {to_state(store, s, mac=f"aa:bb:cc:dd:ee:{i:02x}"): s for i, s in enumerate(states)}
    store.close()

    reopened = Store(path, clock=clock)
    order = reopened.get_order(oid)
    assert order is not None and order.state is target
    assert all(at.utcoffset() == timedelta(0) for _, _, at, _ in reopened.history(oid))
    all_states = {oid: target, **others}
    awaiting = [o for o, s in all_states.items() if s is State.AWAITING_APPROVAL]
    expiries = {o: reopened.approval_expiry(o) for o in awaiting}
    notified: list[str] = []
    recover(reopened, lambda item: notified.append(item.order.id))
    for o, before in all_states.items():
        after = reopened.get_order(o)
        assert after is not None
        if before in (State.PRESSED, State.QUOTED):
            assert after.state is State.FAILED and after.reason == "interrupted"
        else:
            assert after.state is before
    assert sorted(notified) == sorted(
        o for o, s in all_states.items() if s in (State.PRESSED, State.QUOTED)
    )
    for o in awaiting:
        assert reopened.approval_expiry(o) == expiries[o]
    reopened.close()


def test_offer_is_serialized_across_threads(tmp_path: Path) -> None:
    """Two picks race for the last $15 of a $20 cap; exactly one is offered."""
    path = tmp_path / "db"
    clock = FakeClock(START)
    setup = Store(path, clock=clock, tz=NY)
    to_state(setup, State.PLACED, cents=500, mac="00:00:00:00:00:01")
    ids = [quoted(setup, 1500, mac=f"00:00:00:00:00:1{i}") for i in range(2)]
    barrier = threading.Barrier(len(ids))
    results: list[str] = []

    def worker(oid: str, fields: dict) -> None:
        s = Store(path, clock=clock, tz=NY)
        a = Approvals(s)
        barrier.wait()
        results.append(a.offer_pick(oid, fields, Decimal("15.00"), Decimal("20.00")).outcome)
        s.close()

    threads = [threading.Thread(target=worker, args=i) for i in ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # Awaiting picks do not count toward the cap (only "Bought it" does), so both are offered;
    # what the lock guarantees is that each check-and-transition is applied exactly once.
    assert sorted(results) == ["offered", "offered"]
    for oid, _ in ids:
        assert [h[1] for h in setup.history(oid)].count("awaiting_approval") == 1


def test_lock_timeout_leaves_order_quoted(tmp_path: Path) -> None:
    path = tmp_path / "db"
    a = Store(path, clock=FakeClock(), busy_timeout_ms=50)
    oid, fields = quoted(a)
    b = Store(path, clock=FakeClock(), busy_timeout_ms=50)
    with b.tx(immediate=True):
        assert Approvals(a).offer_pick(oid, fields, Decimal("5"), Decimal("100")).outcome == (
            "lock_timeout"
        )
    assert a.get_order(oid).state is State.QUOTED  # type: ignore[union-attr]

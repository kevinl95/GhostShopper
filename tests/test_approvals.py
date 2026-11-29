"""Reply tokens (Properties 11, 12, 13) with the Decision_Window."""

from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ghostshopper.agent.approvals import Accepted, Approvals, Rejected, Reply, hash_token
from ghostshopper.agent.store import Store, pick_fields
from ghostshopper.common import FakeClock
from ghostshopper.rules import State
from helpers import listing

WINDOW = 60 * 60  # seconds, the default decision_minutes


def awaiting(tmp: Path, window_min: int = 60) -> tuple[Store, Approvals, FakeClock, str, str]:
    clock = FakeClock()
    store = Store(tmp / "db", clock=clock)
    o = store.create_order(
        mac="aa:bb:cc:dd:ee:ff", button_name="T", query="dawn", unit="Fluid Ounces"
    )
    store.transition(o.id, State.QUOTED, listings_checked=1)
    approvals = Approvals(store, window=timedelta(minutes=window_min))
    offer = approvals.offer_pick(o.id, pick_fields(listing(1), 1), Decimal("4.94"), Decimal("100"))
    assert offer.token is not None
    return store, approvals, clock, o.id, offer.token


def db_bytes(tmp: Path) -> bytes:
    return b"".join(p.read_bytes() for p in tmp.glob("db*"))


def test_bought_places_and_starts_cooldown(tmp_path: Path) -> None:
    store, a, _, oid, tok = awaiting(tmp_path)
    assert a.handle_reply(Reply(oid, tok, "bought")) == Accepted(oid, "bought")
    o = store.get_order(oid)
    assert o is not None and o.state is State.PLACED and o.placed_at is not None
    assert store.last_placed_at("aa:bb:cc:dd:ee:ff") == o.placed_at
    assert store.placed_total_today() == Decimal("4.94")


def test_skip_denies(tmp_path: Path) -> None:
    store, a, _, oid, tok = awaiting(tmp_path)
    assert a.handle_reply(Reply(oid, tok, "skip")) == Accepted(oid, "skip")
    o = store.get_order(oid)
    assert o is not None and (o.state, o.reason) == (State.DENIED, "user_skipped")
    assert store.placed_total_today() == Decimal("0.00")


def test_unknown_used_expired(tmp_path: Path, caplog) -> None:  # type: ignore[no-untyped-def]
    _, a, _, oid, tok = awaiting(tmp_path)
    with caplog.at_level(logging.WARNING):
        assert a.handle_reply(Reply(oid, "x" * 43, "bought")) == Rejected(oid, "unknown")
        assert a.handle_reply(Reply(oid, tok, "approve")) == Rejected(oid, "bad_decision")
        assert a.handle_reply(Reply(oid, tok, "skip")) == Accepted(oid, "skip")
        assert a.handle_reply(Reply(oid, tok, "bought")) == Rejected(oid, "used")
    assert f"order {oid}: unknown" in caplog.text and tok not in caplog.text
    (tmp_path / "second").mkdir()
    _, a2, clock2, oid2, tok2 = awaiting(tmp_path / "second")
    clock2.advance(WINDOW)
    assert a2.handle_reply(Reply(oid2, tok2, "bought")) == Rejected(oid2, "expired")


def test_window_boundary_and_sweeper(tmp_path: Path) -> None:
    store, a, clock, oid, tok = awaiting(tmp_path, window_min=15)
    clock.advance(15 * 60 - 0.001)
    assert a.sweep() == []
    clock.advance(0.001)
    assert a.sweep() == [oid]
    o = store.get_order(oid)
    assert o is not None and (o.state, o.reason) == (State.EXPIRED, "decision_timeout")
    assert a.handle_reply(Reply(oid, tok, "bought")) == Rejected(oid, "expired")


@given(
    decision=st.sampled_from(["bought", "skip"]),
    elapsed=st.floats(0, 2 * WINDOW),
    again=st.booleans(),
)
def test_property_11_token_lifecycle(tmp_path_factory, decision, elapsed, again) -> None:  # type: ignore[no-untyped-def]
    """Feature: ghostshopper, Property 11: Reply token lifecycle."""
    tmp = tmp_path_factory.mktemp("p11")
    store, a, clock, oid, tok = awaiting(tmp)
    raw = db_bytes(tmp)
    assert len(tok) == 43 and tok.encode() not in raw and hash_token(tok).encode() in raw
    clock.advance(elapsed)
    out = a.handle_reply(Reply(oid, tok, decision))
    state = store.get_order(oid).state  # type: ignore[union-attr]
    if elapsed < WINDOW:
        assert out == Accepted(oid, decision)
        assert state is (State.PLACED if decision == "bought" else State.DENIED)
        if again:
            assert a.handle_reply(Reply(oid, tok, decision)) == Rejected(oid, "used")
    else:
        assert out == Rejected(oid, "expired") and state is State.AWAITING_APPROVAL
    store.close()


@given(
    kind=st.sampled_from(["unknown", "used", "expired", "order_mismatch", "bad_decision"]),
    bad=st.text(max_size=12).filter(lambda s: s not in ("bought", "skip")),
)
def test_property_12_invalid_reply(tmp_path_factory, caplog, kind, bad) -> None:  # type: ignore[no-untyped-def]
    """Feature: ghostshopper, Property 12: Invalid reply rejection."""
    store, a, clock, oid, tok = awaiting(tmp_path_factory.mktemp("p12"))
    if kind == "used":
        a.handle_reply(Reply(oid, tok, "skip"))
    before = store.get_order(oid).state  # type: ignore[union-attr]
    reply = {
        "unknown": Reply(oid, tok + "x", "bought"),
        "used": Reply(oid, tok, "bought"),
        "expired": Reply(oid, tok, "bought"),
        "order_mismatch": Reply("f" * 32, tok, "bought"),
        "bad_decision": Reply(oid, tok, bad),
    }[kind]
    if kind == "expired":
        clock.advance(WINDOW)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        out = a.handle_reply(reply)
    assert out == Rejected(reply.order_id, kind)  # type: ignore[arg-type]
    assert store.get_order(oid).state is before  # type: ignore[union-attr]
    assert f"order {reply.order_id}: {kind}" in caplog.text
    store.close()


@given(elapsed=st.floats(0, 3 * WINDOW))
def test_property_13_expiry(tmp_path_factory, elapsed) -> None:  # type: ignore[no-untyped-def]
    """Feature: ghostshopper, Property 13: Reply expiry."""
    store, a, clock, oid, _ = awaiting(tmp_path_factory.mktemp("p13"))
    clock.advance(elapsed)
    expired = a.sweep()
    state = store.get_order(oid).state  # type: ignore[union-attr]
    if elapsed >= WINDOW:
        assert expired == [oid] and state is State.EXPIRED
    else:
        assert expired == [] and state is State.AWAITING_APPROVAL
    store.close()


def test_expiry_survives_restart(tmp_path: Path) -> None:
    store, a, clock, oid, tok = awaiting(tmp_path)
    exp = a.expires_at(oid)
    store.close()
    store2 = Store(tmp_path / "db", clock=clock)
    a2 = Approvals(store2)
    assert a2.expires_at(oid) == exp
    clock.advance(30 * 60)
    assert a2.handle_reply(Reply(oid, tok, "bought")) == Accepted(oid, "bought")


@pytest.mark.parametrize("decision", ["bought", "skip"])
def test_token_cannot_be_used_for_another_order(tmp_path: Path, decision: str) -> None:
    store, a, _, oid, tok = awaiting(tmp_path)
    other = store.create_order(
        mac="11:11:11:11:11:11", button_name="T", query="dawn", unit="Fluid Ounces"
    )
    assert a.handle_reply(Reply(other.id, tok, decision)) == Rejected(other.id, "order_mismatch")

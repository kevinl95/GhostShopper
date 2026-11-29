"""Press rules, filter rules, pick, state machine (Properties 4, 9, 30, 31; Requirement 20)."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import product

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ghostshopper.rules import (
    ALLOWED,
    IN_FLIGHT,
    RULE_ORDER,
    TERMINAL,
    Accept,
    Allow,
    Fail,
    Ignore,
    IllegalTransition,
    State,
    apply,
    decide_press,
    decide_spend,
    evaluate,
    failed_rule,
    pick,
)

NOW = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)


@dataclass(frozen=True)
class B:
    cooldown_days: int = 7


@dataclass(frozen=True)
class A:
    brand: str | None = None
    is_refill: bool | None = None
    is_commercial: bool | None = None


@dataclass(frozen=True)
class L:
    rank: int
    title: str = "Dawn Ultra Dish Soap"
    price: Decimal = Decimal("5.00")
    quantity: Decimal = Decimal("40")
    unit_price: Decimal = Decimal("0.125")
    prime: bool = True
    attributes: A | None = field(default_factory=lambda: A("Dawn", False, False))


@dataclass(frozen=True)
class R:
    prime_only: bool = False
    max_price: Decimal | None = None
    max_unit_price: Decimal | None = None
    min_quantity: Decimal | None = None
    max_quantity: Decimal | None = None
    require_brand: str | None = None
    require_words: tuple[str, ...] = ()
    exclude_words: tuple[str, ...] = ()
    allow_refill: bool = True
    allow_commercial: bool = True


# --- press and spend (unit) ------------------------------------------------------------


def test_press_outcomes() -> None:
    assert decide_press(None, False, None, NOW) == Ignore("unconfigured")
    assert decide_press(B(), True, None, NOW) == Ignore("in_flight")
    assert decide_press(B(), False, NOW - timedelta(days=6, hours=23), NOW) == Ignore("cooldown")
    assert decide_press(B(), False, NOW - timedelta(days=7), NOW) == Accept()
    assert decide_press(B(cooldown_days=0), False, NOW, NOW) == Accept()
    assert decide_press(B(), False, None, NOW) == Accept()


def test_spend_cap_exceeded_and_exact() -> None:
    assert decide_spend(Decimal("20"), Decimal("5.01"), Decimal("25")) == Fail("spend_cap")
    assert decide_spend(Decimal("20"), Decimal("5.00"), Decimal("25")) == Allow()


# --- each filter rule (unit) -----------------------------------------------------------


@pytest.mark.parametrize(
    ("rules", "listing", "rule"),
    [
        (R(prime_only=True), L(1, prime=False), "prime_only"),
        (R(max_price=Decimal("4.99")), L(1), "max_price"),
        (R(max_unit_price=Decimal("0.12")), L(1), "max_unit_price"),
        (R(min_quantity=Decimal("41")), L(1), "min_quantity"),
        (R(max_quantity=Decimal("39")), L(1), "max_quantity"),
        (R(require_brand="Palmolive"), L(1), "require_brand"),
        (R(require_words=("platinum",)), L(1), "require_words"),
        (R(exclude_words=("ultra",)), L(1), "exclude_words"),
        (R(allow_refill=False), L(1, attributes=A("Dawn", True, False)), "allow_refill"),
        (R(allow_commercial=False), L(1, attributes=A("Dawn", False, True)), "allow_commercial"),
    ],
)
def test_each_rule_rejects(rules: R, listing: L, rule: str) -> None:
    assert failed_rule(listing, rules) == rule
    assert failed_rule(listing, R()) is None


def test_bounds_are_inclusive() -> None:
    r = R(
        max_price=Decimal("5.00"),
        max_unit_price=Decimal("0.125"),
        min_quantity=Decimal("40"),
        max_quantity=Decimal("40"),
    )
    assert evaluate(L(1), r).eligible


def test_words_are_whole_words_and_case_insensitive() -> None:
    assert failed_rule(L(1, title="Dawn PRO Heavy Duty"), R(exclude_words=("pro",))) == (
        "exclude_words"
    )
    assert failed_rule(L(1, title="Dawn Professional"), R(exclude_words=("pro",))) is None
    assert failed_rule(L(1, title="Dish Soap, Pack of 2"), R(require_words=("pack of",))) is None
    assert failed_rule(L(1, title="Pack 2 of"), R(require_words=("pack of",))) == "require_words"


def test_brand_uses_attribute_then_title() -> None:
    assert failed_rule(L(1, attributes=A("dawn")), R(require_brand="Dawn")) is None
    assert failed_rule(L(1, attributes=A("Ajax")), R(require_brand="Dawn")) == "require_brand"
    assert failed_rule(L(1, attributes=A("Dawn Ultra")), R(require_brand="Dawn")) is None
    assert failed_rule(L(1, attributes=A("Dawnstar")), R(require_brand="Dawn")) == "require_brand"
    no_brand = L(1, title="Dawn Original 38oz", attributes=A(None, False, False))
    assert failed_rule(no_brand, R(require_brand="dawn")) is None
    assert failed_rule(L(1, title="Ajax 90oz", attributes=None), R(require_brand="Dawn")) == (
        "require_brand"
    )


def test_unknown_attributes_fail_closed() -> None:
    assert failed_rule(L(1, attributes=None), R(allow_refill=False)) == "allow_refill"
    assert failed_rule(L(1, attributes=A("Dawn", None, False)), R(allow_refill=False)) == (
        "allow_refill"
    )
    assert failed_rule(L(1, attributes=None), R(allow_commercial=False)) == "allow_commercial"
    assert failed_rule(L(1, attributes=None), R()) is None


def test_first_failed_rule_is_recorded() -> None:
    r = R(prime_only=True, max_price=Decimal("1"))
    assert failed_rule(L(1, prime=False), r) == "prime_only"


def test_pick_tie_breaking() -> None:
    a = L(3, unit_price=Decimal("0.13"), price=Decimal("8.94"))
    b = L(2, unit_price=Decimal("0.13"), price=Decimal("4.94"))
    c = L(1, unit_price=Decimal("0.13"), price=Decimal("4.94"))
    assert pick([a, b, c], R()).pick is c
    assert pick([a, b], R()).pick is b
    assert (
        pick([L(1, unit_price=Decimal("0.2")), L(2, unit_price=Decimal("0.1"))], R()).pick.rank == 2
    )  # type: ignore[union-attr]


def test_no_match_and_top_rejection() -> None:
    res = pick(
        [L(1, prime=False), L(2, prime=False), L(3, price=Decimal("50"))],
        R(prime_only=True, max_price=Decimal("20")),
    )
    assert res.pick is None and res.top_rejection() == "prime_only"
    assert pick([], R()).pick is None and pick([], R()).top_rejection() is None


# --- state machine (unit) --------------------------------------------------------------

ALLOWED_LIST = [
    ("pressed", "quoted"),
    ("pressed", "failed"),
    ("quoted", "awaiting_approval"),
    ("quoted", "failed"),
    ("awaiting_approval", "placed"),
    ("awaiting_approval", "denied"),
    ("awaiting_approval", "expired"),
]


def test_exactly_the_seven_pairs() -> None:
    assert {(a.value, b.value) for a, b in ALLOWED} == set(ALLOWED_LIST)


@pytest.mark.parametrize(("cur", "tgt"), ALLOWED_LIST)
def test_allowed_transition(cur: str, tgt: str) -> None:
    assert apply(cur, tgt) is State(tgt)


DISALLOWED = [
    (a.value, b.value) for a, b in product(State, State) if (a.value, b.value) not in ALLOWED_LIST
]


@pytest.mark.parametrize(("cur", "tgt"), DISALLOWED)
def test_disallowed_transition(cur: str, tgt: str) -> None:
    with pytest.raises(IllegalTransition):
        apply(cur, tgt)


def test_terminal_and_in_flight_sets() -> None:
    assert {s.value for s in TERMINAL} == {"placed", "denied", "expired", "failed"}
    assert {s.value for s in IN_FLIGHT} == {"pressed", "quoted", "awaiting_approval"}


# --- properties ------------------------------------------------------------------------


@given(
    button=st.none() | st.builds(B, cooldown_days=st.integers(0, 60)),
    in_flight=st.booleans(),
    age_hours=st.none() | st.integers(0, 24 * 90),
)
def test_property_4_press_precedence(button, in_flight, age_hours) -> None:  # type: ignore[no-untyped-def]
    """Feature: ghostshopper, Property 4: Press decision precedence."""
    last = None if age_hours is None else NOW - timedelta(hours=age_hours)
    got = decide_press(button, in_flight, last, NOW)
    if button is None:
        assert got == Ignore("unconfigured")
    elif in_flight:
        assert got == Ignore("in_flight")
    elif last is not None and NOW < last + timedelta(days=button.cooldown_days):
        assert got == Ignore("cooldown")
    else:
        assert got == Accept()


@given(cur=st.sampled_from(list(State)), tgt=st.sampled_from(list(State)))
def test_property_9_state_machine(cur: State, tgt: State) -> None:
    """Feature: ghostshopper, Property 9: State machine."""
    if (cur, tgt) in ALLOWED:
        assert apply(cur, tgt) is tgt and cur not in TERMINAL
    else:
        with pytest.raises(IllegalTransition):
            apply(cur, tgt)


money = st.decimals(min_value="0.01", max_value=200, places=2)
words = st.sampled_from(["dawn", "ultra", "pro", "refill", "commercial", "original", "pack"])
attrs = st.none() | st.builds(
    A,
    brand=st.none() | st.sampled_from(["Dawn", "Ajax", "dawn", "Dawn Ultra", "Dawnstar"]),
    is_refill=st.none() | st.booleans(),
    is_commercial=st.none() | st.booleans(),
)
listings = st.builds(
    L,
    rank=st.integers(1, 60),
    title=st.lists(words, min_size=1, max_size=6).map(" ".join),
    price=money,
    quantity=st.decimals(min_value=1, max_value=700, places=1),
    unit_price=st.decimals(min_value="0.01", max_value=2, places=4),
    prime=st.booleans(),
    attributes=attrs,
)
rule_sets = st.builds(
    R,
    prime_only=st.booleans(),
    max_price=st.none() | money,
    max_unit_price=st.none() | st.decimals(min_value="0.01", max_value=2, places=4),
    min_quantity=st.none() | st.decimals(min_value=1, max_value=300, places=0),
    max_quantity=st.none() | st.decimals(min_value=1, max_value=700, places=0),
    require_brand=st.none() | st.sampled_from(["Dawn", "Ajax"]),
    require_words=st.lists(words, max_size=2).map(tuple),
    exclude_words=st.lists(words, max_size=2).map(tuple),
    allow_refill=st.booleans(),
    allow_commercial=st.booleans(),
)


def _reference(item: L, r: R) -> list[str]:
    """Independent restatement of the rule table; returns every failing rule in order."""
    t = item.title.casefold().split()
    a = item.attributes

    def has(w: str) -> bool:
        return w.casefold() in t

    brand_ok = True
    if r.require_brand:
        wanted = r.require_brand.casefold()
        brand_ok = (wanted in a.brand.casefold().split()) if (a and a.brand) else has(wanted)
    fails = {
        "prime_only": r.prime_only and not item.prime,
        "max_price": r.max_price is not None and item.price > r.max_price,
        "max_unit_price": r.max_unit_price is not None and item.unit_price > r.max_unit_price,
        "min_quantity": r.min_quantity is not None and item.quantity < r.min_quantity,
        "max_quantity": r.max_quantity is not None and item.quantity > r.max_quantity,
        "require_brand": not brand_ok,
        "require_words": not all(has(w) for w in r.require_words),
        "exclude_words": any(has(w) for w in r.exclude_words),
        "allow_refill": not r.allow_refill and not (a is not None and a.is_refill is False),
        "allow_commercial": not r.allow_commercial
        and not (a is not None and a.is_commercial is False),
    }
    return [name for name in RULE_ORDER if fails[name]]


@given(item=listings, rules=rule_sets)
def test_property_30_filter_evaluation(item: L, rules: R) -> None:
    """Feature: ghostshopper, Property 30: Filter evaluation."""
    v = evaluate(item, rules)
    expected = _reference(item, rules)
    assert v.eligible is (not expected)
    assert v.failed_rule == (expected[0] if expected else None)


@given(
    items=st.lists(listings, max_size=12, unique_by=lambda x: x.rank),
    rules=rule_sets,
    seed=st.integers(0, 1000),
)
def test_property_31_pick_selection(items: list[L], rules: R, seed: int) -> None:
    """Feature: ghostshopper, Property 31: Pick selection."""
    res = pick(items, rules)
    eligible = [x for x in items if not _reference(x, rules)]
    if not eligible:
        assert res.pick is None
    else:
        best = min(eligible, key=lambda x: (x.unit_price, x.price, x.rank))
        assert res.pick is best
    shuffled = items[:]
    random.Random(seed).shuffle(shuffled)
    assert pick(shuffled, rules).pick is res.pick
    assert [v.rank for v in res.verdicts] == sorted(x.rank for x in items)

"""Filter_Rules and the Pick (Requirement 5). Pure functions, no model, no I/O.

The Buyer describes listings; these rules decide which one the user is offered. Rules are
checked in a fixed order and the first failing rule is recorded for the Status_Page.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

RULE_ORDER = (
    "prime_only",
    "max_price",
    "max_unit_price",
    "min_quantity",
    "max_quantity",
    "require_brand",
    "require_words",
    "exclude_words",
    "allow_refill",
    "allow_commercial",
)


class AttributesLike(Protocol):
    @property
    def brand(self) -> str | None: ...
    @property
    def is_refill(self) -> bool | None: ...
    @property
    def is_commercial(self) -> bool | None: ...


class ListingLike(Protocol):
    @property
    def rank(self) -> int: ...
    @property
    def title(self) -> str: ...
    @property
    def price(self) -> Decimal: ...
    @property
    def quantity(self) -> Decimal: ...
    @property
    def unit_price(self) -> Decimal: ...
    @property
    def prime(self) -> bool: ...
    @property
    def attributes(self) -> AttributesLike | None: ...


class FilterRulesLike(Protocol):
    @property
    def prime_only(self) -> bool: ...
    @property
    def max_price(self) -> Decimal | None: ...
    @property
    def max_unit_price(self) -> Decimal | None: ...
    @property
    def min_quantity(self) -> Decimal | None: ...
    @property
    def max_quantity(self) -> Decimal | None: ...
    @property
    def require_brand(self) -> str | None: ...
    @property
    def require_words(self) -> Sequence[str]: ...
    @property
    def exclude_words(self) -> Sequence[str]: ...
    @property
    def allow_refill(self) -> bool: ...
    @property
    def allow_commercial(self) -> bool: ...


@dataclass(frozen=True)
class Verdict:
    rank: int
    eligible: bool
    failed_rule: str | None = None


@dataclass(frozen=True)
class PickResult:
    pick: ListingLike | None
    verdicts: tuple[Verdict, ...]

    def top_rejection(self) -> str | None:
        """The most common first-failed rule (ties broken by RULE_ORDER)."""
        counts = Counter(v.failed_rule for v in self.verdicts if v.failed_rule)
        if not counts:
            return None
        return max(counts, key=lambda r: (counts[r], -RULE_ORDER.index(r)))


_TOKEN = re.compile(r"[a-z0-9]+(?:['’][a-z0-9]+)*")


def _has_phrase(text: str, phrase: str) -> bool:
    """Whole-word match; a multi-word phrase must appear as consecutive words."""
    tokens = _TOKEN.findall(text.casefold())
    wanted = _TOKEN.findall(phrase.casefold())
    if not wanted:
        return True
    n = len(wanted)
    return any(tokens[i : i + n] == wanted for i in range(len(tokens) - n + 1))


def _brand_matches(listing: ListingLike, brand: str) -> bool:
    known = listing.attributes.brand if listing.attributes is not None else None
    if known:
        # Whole words: "Dawn Ultra" (a product line) is Dawn; "Dawnstar" is not.
        return _has_phrase(known, brand)
    return _has_phrase(listing.title, brand)


def failed_rule(listing: ListingLike, rules: FilterRulesLike) -> str | None:
    """The first rule `listing` fails, in RULE_ORDER, or None if it is eligible."""
    attrs = listing.attributes
    checks: dict[str, bool] = {
        "prime_only": (not rules.prime_only) or listing.prime,
        "max_price": rules.max_price is None or listing.price <= rules.max_price,
        "max_unit_price": rules.max_unit_price is None
        or listing.unit_price <= rules.max_unit_price,
        "min_quantity": rules.min_quantity is None or listing.quantity >= rules.min_quantity,
        "max_quantity": rules.max_quantity is None or listing.quantity <= rules.max_quantity,
        "require_brand": not rules.require_brand or _brand_matches(listing, rules.require_brand),
        "require_words": all(_has_phrase(listing.title, w) for w in rules.require_words),
        "exclude_words": not any(_has_phrase(listing.title, w) for w in rules.exclude_words),
        # Unknown attributes fail closed when the rule disallows the kind.
        "allow_refill": rules.allow_refill or (attrs is not None and attrs.is_refill is False),
        "allow_commercial": rules.allow_commercial
        or (attrs is not None and attrs.is_commercial is False),
    }
    for name in RULE_ORDER:
        if not checks[name]:
            return name
    return None


def evaluate(listing: ListingLike, rules: FilterRulesLike) -> Verdict:
    rule = failed_rule(listing, rules)
    return Verdict(rank=listing.rank, eligible=rule is None, failed_rule=rule)


def pick(listings: Iterable[ListingLike], rules: FilterRulesLike) -> PickResult:
    """The eligible Listing with the lowest (unit price, price, rank), or None."""
    items = list(listings)
    verdicts = tuple(evaluate(item, rules) for item in sorted(items, key=lambda x: x.rank))
    eligible_ranks = {v.rank for v in verdicts if v.eligible}
    eligible = [item for item in items if item.rank in eligible_ranks]
    best = min(eligible, key=lambda x: (x.unit_price, x.price, x.rank), default=None)
    return PickResult(pick=best, verdicts=verdicts)


__all__ = [
    "RULE_ORDER",
    "PickResult",
    "Verdict",
    "evaluate",
    "failed_rule",
    "pick",
]

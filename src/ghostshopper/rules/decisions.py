"""Press and spend rules (Requirements 3 and 9). Pure functions, no model, no I/O.

Imports only `ghostshopper.common`. Inputs are described by protocols so the rules do not
depend on the config package; `ButtonConfig` satisfies them. Money is Decimal.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal, Protocol


class ButtonLike(Protocol):
    @property
    def cooldown_days(self) -> int: ...


@dataclass(frozen=True)
class Accept:
    pass


@dataclass(frozen=True)
class Ignore:
    reason: Literal["in_flight", "cooldown", "unconfigured"]


@dataclass(frozen=True)
class Allow:
    pass


@dataclass(frozen=True)
class Fail:
    reason: Literal["spend_cap"]


PressDecision = Accept | Ignore
SpendDecision = Allow | Fail


def decide_press(
    button: ButtonLike | None,
    in_flight: bool,
    last_placed_at: datetime | None,
    now: datetime,
) -> PressDecision:
    """Precedence: unconfigured, then in flight, then cooldown.

    `last_placed_at` is the time of the Button's most recent Order in state placed.
    """
    if button is None:
        return Ignore("unconfigured")
    if in_flight:
        return Ignore("in_flight")
    if last_placed_at is not None and button.cooldown_days > 0:
        if now < last_placed_at + timedelta(days=button.cooldown_days):
            return Ignore("cooldown")
    return Accept()


def decide_spend(placed_total_today: Decimal, pick_price: Decimal, cap: Decimal) -> SpendDecision:
    """`placed_total_today` is the sum of today's placed Pick prices (Requirement 9.1)."""
    if placed_total_today + pick_price > cap:
        return Fail("spend_cap")
    return Allow()

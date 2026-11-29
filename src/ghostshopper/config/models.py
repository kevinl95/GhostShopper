"""Pydantic models for the YAML config file (Requirement 17, revision 2).

The file holds no secrets. `extra="forbid"` rejects unknown keys, which includes keys such as
`password` or `api_key` and the removed revision 1 keys (`dry_run`, `asin`, ...).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from ghostshopper.common.mac import normalize_mac

TOPIC_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
ARN_PATTERN = r"^arn:aws[a-z-]*:bedrock-agentcore:[a-z0-9-]+:\d{12}:runtime/[A-Za-z0-9_-]+$"
URL_PATTERN = r"^https?://[^\s/?#]+(/[^\s]*)?$"

# The unit values PriceCrow's search form accepts ("Auto" is left out: the Pick compares one
# known unit).
PriceCrowUnit = Literal[
    "Count",
    "Pounds",
    "Ounces",
    "Kilograms",
    "Grams",
    "Milligrams",
    "Fluid Ounces",
    "Gallons",
    "Liters",
    "Milliliters",
    "Cups",
    "Quarts",
    "Pints",
]


def _to_decimal(value: Any) -> Decimal:
    """Accept int, float, str or Decimal. Reject bool and anything else. Floats go via str."""
    if isinstance(value, bool):
        raise ValueError("must be a number, not a boolean")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, (int, str)):
        try:
            result = Decimal(value.strip() if isinstance(value, str) else value)
        except InvalidOperation as exc:
            raise ValueError("must be a decimal number") from exc
    elif isinstance(value, float):
        result = Decimal(str(value))
    else:
        raise ValueError("must be a number")
    if not result.is_finite():
        raise ValueError("must be a finite number")
    return result


def _check_places(places: int) -> Any:
    quantum = Decimal(1).scaleb(-places)

    def check(value: Decimal) -> Decimal:
        rounded = value.quantize(quantum)
        if value != rounded:
            raise ValueError(f"must have at most {places} decimal places")
        return rounded

    return check


Money = Annotated[Decimal, BeforeValidator(_to_decimal), AfterValidator(_check_places(2))]
# Unit prices go below a cent (PriceCrow shows 6.63¢), so allow 4 places.
UnitMoney = Annotated[Decimal, BeforeValidator(_to_decimal), AfterValidator(_check_places(4))]
Quantity = Annotated[Decimal, BeforeValidator(_to_decimal), AfterValidator(_check_places(3))]
Mac = Annotated[str, AfterValidator(normalize_mac)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


def _clean_words(value: list[str]) -> tuple[str, ...]:
    words = [w.strip() for w in value]
    if any(not w for w in words):
        raise ValueError("words must not be empty")
    return tuple(words)


class FilterRules(_Strict):
    """Per-Button Filter_Rules. Every rule is optional (Requirement 5.1)."""

    require_brand: str | None = Field(default=None, min_length=1, max_length=60)
    require_words: Annotated[tuple[str, ...], BeforeValidator(_clean_words)] = ()
    exclude_words: Annotated[tuple[str, ...], BeforeValidator(_clean_words)] = ()
    allow_refill: bool = True
    allow_commercial: bool = True
    min_quantity: Quantity | None = Field(default=None, gt=Decimal(0))
    max_quantity: Quantity | None = Field(default=None, gt=Decimal(0))
    max_unit_price: UnitMoney | None = Field(default=None, gt=Decimal(0))
    prime_only: bool = False
    max_price: Money | None = Field(default=None, gt=Decimal(0))

    @field_validator("require_words", "exclude_words", mode="before")
    @classmethod
    def _list_of_strings(cls, value: Any) -> Any:
        if not isinstance(value, (list, tuple)) or not all(isinstance(w, str) for w in value):
            raise ValueError("must be a list of words")
        return list(value)

    @model_validator(mode="after")
    def _quantity_range(self) -> FilterRules:
        if (
            self.min_quantity is not None
            and self.max_quantity is not None
            and self.min_quantity > self.max_quantity
        ):
            raise ValueError("min_quantity must not exceed max_quantity")
        return self


class ButtonConfig(_Strict):
    name: str = Field(min_length=1, max_length=60)
    query: str = Field(min_length=2, max_length=100, pattern=r"^[^\n\r\t]+$")
    unit: PriceCrowUnit
    cooldown_days: int = Field(ge=0)
    debounce_seconds: int | None = Field(default=None, ge=1, le=3600)
    filters: FilterRules = Field(default_factory=FilterRules)


class NtfyConfig(_Strict):
    url: str = Field(pattern=URL_PATTERN)
    notification_topic: str = Field(pattern=TOPIC_PATTERN)
    reply_topic: str = Field(pattern=TOPIC_PATTERN)

    @model_validator(mode="after")
    def _topics_differ(self) -> NtfyConfig:
        if self.notification_topic == self.reply_topic:
            raise ValueError("reply_topic must differ from notification_topic")
        return self


class BuyerConfig(_Strict):
    region: str = Field(pattern=r"^[a-z]{2}(-[a-z]+)+-\d$")
    runtime_arn: str = Field(pattern=ARN_PATTERN)
    endpoint_name: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,47}$")


class Config(_Strict):
    daily_spend_cap: Money = Field(ge=Decimal(0))
    decision_minutes: int = Field(default=60, ge=5, le=24 * 60)
    ntfy: NtfyConfig
    buyer: BuyerConfig
    buttons: dict[Mac, ButtonConfig] = Field(default_factory=dict)

    @field_validator("buttons", mode="before")
    @classmethod
    def _reject_duplicate_macs(cls, raw: Any) -> Any:
        """Two keys that normalize to the same MAC are rejected (Requirement 17.6)."""
        if not isinstance(raw, dict):
            return raw
        seen: dict[str, str] = {}
        duplicates: list[str] = []
        for key in raw:
            try:
                normalized = normalize_mac(key)
            except (ValueError, TypeError):
                continue  # reported per key by the Mac validator
            if normalized in seen:
                duplicates.append(f"{seen[normalized]!r} and {key!r} are both {normalized}")
            else:
                seen[normalized] = key
        if duplicates:
            raise ValueError("duplicate button MAC address: " + "; ".join(duplicates))
        return raw

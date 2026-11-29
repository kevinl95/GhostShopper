"""Wire protocol between the Agent_Service and the cloud Buyer (revision 2: PriceCrow search).

Shared by both sides. Must not import nova_act, playwright or bedrock_agentcore.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ghostshopper.common import AGENT_TOKEN
from ghostshopper.config.models import PriceCrowUnit

ASIN_PATTERN = r"^[A-Z0-9]{10}$"
ORDER_ID_PATTERN = r"^[0-9a-f]{32}$"
GO_PATH_PATTERN = r"^/go/[A-Z0-9]{10}(\?s=\d{1,12})?$"
GO_PATH_RE = re.compile(GO_PATH_PATTERN)

Action = Literal["search"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Attributes(_Model):
    """What Nova Act reads about a listing. Every field may be unknown."""

    brand: str | None = Field(default=None, max_length=60)
    is_refill: bool | None = None
    is_commercial: bool | None = None
    pack_count: int | None = Field(default=None, ge=1, le=1000)
    scent: str | None = Field(default=None, max_length=60)


class Listing(_Model):
    rank: int = Field(ge=1, le=500)
    asin: str = Field(pattern=ASIN_PATTERN)
    title: str = Field(min_length=1, max_length=600)
    price: Decimal = Field(gt=Decimal(0), max_digits=10, decimal_places=2)
    quantity: Decimal = Field(gt=Decimal(0))
    unit_label: str = Field(min_length=1, max_length=40)  # e.g. "fluid ounces"
    unit_price: Decimal = Field(gt=Decimal(0))  # dollars per unit
    prime: bool
    price_as_of: str = Field(min_length=1, max_length=60)
    go_path: str = Field(pattern=GO_PATH_PATTERN)
    attributes: Attributes | None = None

    @property
    def go_url(self) -> str:
        return f"https://pricecrow.com{self.go_path}"


class SearchResult(_Model):
    listings: tuple[Listing, ...] = Field(max_length=200)
    dropped_cards: int = Field(ge=0)
    page_url: str = Field(pattern=r"^https://pricecrow\.com/")

    @model_validator(mode="after")
    def _unique_ranks(self) -> SearchResult:
        ranks = [item.rank for item in self.listings]
        if len(ranks) != len(set(ranks)):
            raise ValueError("listing ranks must be unique")
        return self


def job_id_for(order_id: str, action: Action = "search") -> str:
    return f"{order_id}-{action}"


class BuyerRequest(_Model):
    action: Literal["search", "status"]
    order_id: str = Field(pattern=ORDER_ID_PATTERN)
    job_id: str | None = None
    query: str | None = Field(default=None, min_length=2, max_length=100)
    unit: PriceCrowUnit | None = None
    prime_only: bool = False
    max_price: Decimal | None = Field(default=None, gt=Decimal(0))
    user_agent: str

    @field_validator("user_agent")
    @classmethod
    def _has_agent_token(cls, value: str) -> str:
        if AGENT_TOKEN not in value:
            raise ValueError(f"user_agent must contain {AGENT_TOKEN}")
        return value

    @model_validator(mode="after")
    def _fields_for_action(self) -> BuyerRequest:
        need = {"search": ("query", "unit"), "status": ("job_id",)}[self.action]
        missing = [f for f in need if getattr(self, f) is None]
        if missing:
            raise ValueError(f"{self.action} request is missing: {', '.join(missing)}")
        return self


ErrorCode = Literal["invalid_listings", "site_blocked", "user_agent_unverified", "buyer_error"]

_SAFE_DETAIL = re.compile(r"[^\w .,:;()/#'-]")


class JobStatus(_Model):
    job_id: str
    state: Literal["running", "succeeded", "failed"]
    browser_session_id: str | None = None
    result: SearchResult | None = None
    error_code: ErrorCode | None = None
    error_detail: str | None = Field(default=None, max_length=300)

    @field_validator("error_detail")
    @classmethod
    def _plain_detail(cls, value: str | None) -> str | None:
        return None if value is None else _SAFE_DETAIL.sub("", value)[:300]

    @model_validator(mode="after")
    def _consistent(self) -> JobStatus:
        if self.state == "failed" and self.error_code is None:
            raise ValueError("a failed job needs an error_code")
        if self.state == "succeeded" and self.result is None:
            raise ValueError("a succeeded job needs a result")
        return self

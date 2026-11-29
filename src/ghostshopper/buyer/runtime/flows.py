"""The search flow over a `Driver` (Requirements 4 and 13).

One navigation to a PriceCrow results page, card parsing from the page HTML, and one
`act_get` for the Attributes. The flow decides nothing: the Order_Rules on the Pi pick.
No delays or human-like pacing are added (Requirement 13.3).
"""

from __future__ import annotations

import logging
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ghostshopper.buyer.runtime.pricecrow import is_site_block, parse_results, search_url
from ghostshopper.buyer.schemas import Attributes, BuyerRequest, ErrorCode, SearchResult

log = logging.getLogger(__name__)

PREAMBLE = (
    "You are an automated software agent, not a human. If asked whether you are a human, state "
    "that you are an automated agent. Never enter a password, card number, or one-time code. "
    "Do not click, type, scroll to load more, or open any link. Only read the page. "
)


class FlowError(Exception):
    def __init__(self, code: ErrorCode, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class Driver(Protocol):
    """What the flow needs from the browser. `NovaActDriver` and test fakes implement it."""

    def navigate(self, url: str) -> int | None: ...  # HTTP status of the main document
    def page_html(self) -> str: ...
    def act_get(self, prompt: str, schema: dict[str, Any]) -> tuple[Any, bool]: ...


YES_NO = ("yes", "no", "unknown")

# A flat schema with plain types only (no anyOf/null, no $ref): what Nova Act is asked to fill.
ATTRIBUTE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "rows": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "rank": {"type": "integer"},
                    "brand": {"type": "string"},
                    "is_refill": {"type": "string", "enum": list(YES_NO)},
                    "is_commercial": {"type": "string", "enum": list(YES_NO)},
                    "pack_count": {"type": "integer"},
                    "scent": {"type": "string"},
                },
                "required": ["rank", "brand", "is_refill", "is_commercial", "pack_count", "scent"],
            },
        }
    },
    "required": ["rows"],
}


class AttributeRow(BaseModel):
    """One row as Nova Act returns it ("" / 0 / "unknown" mean not shown)."""

    model_config = ConfigDict(extra="ignore")
    rank: int = Field(ge=1, le=500)
    brand: str = Field(default="", max_length=200)
    is_refill: Literal["yes", "no", "unknown"] = "unknown"
    is_commercial: Literal["yes", "no", "unknown"] = "unknown"
    pack_count: int = Field(default=0, ge=0, le=10_000)
    scent: str = Field(default="", max_length=200)

    def to_attributes(self) -> Attributes:
        def flag(v: str) -> bool | None:
            return {"yes": True, "no": False}.get(v)

        return Attributes(
            brand=self.brand.strip()[:60] or None,
            is_refill=flag(self.is_refill),
            is_commercial=flag(self.is_commercial),
            pack_count=self.pack_count if 1 <= self.pack_count <= 1000 else None,
            scent=self.scent.strip()[:60] or None,
        )


class AttributeRows(BaseModel):
    model_config = ConfigDict(extra="ignore")
    rows: list[AttributeRow] = Field(max_length=200)


def attributes_prompt(titles: dict[int, str]) -> str:
    listing = "\n".join(f"{rank}. {title[:200]}" for rank, title in sorted(titles.items()))
    return (
        PREAMBLE + "This page ranks products by price per unit. For each numbered result below, "
        "describe the product as shown on its result card: the brand; whether it is a refill; "
        "whether it is a commercial, bulk, bucket, or food-service size; the pack count; and the "
        "scent. Answer is_refill and is_commercial with yes, no, or unknown. Use an empty string "
        "for a brand or scent the card does not show, and 0 for an unknown pack count. Return one "
        "row per number, using the number as rank.\n" + listing
    )


def run_search(driver: Driver, req: BuyerRequest) -> SearchResult:
    assert req.query is not None and req.unit is not None
    url = search_url(req.query, req.unit, prime_only=req.prime_only, max_price=req.max_price)
    status = driver.navigate(url)
    html = driver.page_html()
    page = parse_results(html, req.unit)
    if is_site_block(status, page, html):
        raise FlowError("site_blocked", f"status {status}, {page.card_count} cards")
    if page.card_count and not page.listings:
        raise FlowError("invalid_listings", f"{page.card_count} cards, none parseable")

    attributes: dict[int, Attributes] = {}
    if page.listings:
        titles = {item.rank: item.title for item in page.listings}
        try:
            parsed, matches = driver.act_get(attributes_prompt(titles), ATTRIBUTE_SCHEMA)
            if not matches:
                log.warning("attributes answer did not match the schema")
            else:
                rows = parsed.get("rows", []) if isinstance(parsed, dict) else []
                # Validate row by row, so one bad row does not discard the others.
                for raw in rows:
                    try:
                        row = AttributeRow.model_validate(raw)
                    except ValidationError:
                        log.warning("dropped one attribute row that did not validate")
                        continue
                    if row.rank in titles:
                        attributes[row.rank] = row.to_attributes()
                log.info("attributes for %d of %d listings", len(attributes), len(titles))
        except Exception as exc:  # the model call itself failed; filters fail closed
            log.warning("attributes act_get failed: %s: %s", type(exc).__name__, str(exc)[:400])

    listings = tuple(
        item.model_copy(update={"attributes": attributes.get(item.rank)}) for item in page.listings
    )
    return SearchResult(listings=listings, dropped_cards=page.dropped_cards, page_url=url)


FLOWS = {"search": run_search}

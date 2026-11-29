"""Buyer wire schemas (revision 2) and request validation."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from ghostshopper.buyer.schemas import BuyerRequest, JobStatus, Listing, SearchResult
from ghostshopper.common import USER_AGENT
from helpers import listing, result

OID = "a" * 32


def test_search_request_requires_query_and_unit() -> None:
    with pytest.raises(ValidationError, match="missing"):
        BuyerRequest(action="search", order_id=OID, user_agent=USER_AGENT)
    with pytest.raises(ValidationError, match="Agent/ghostshopper"):
        BuyerRequest(action="search", order_id=OID, query="dawn", unit="Count", user_agent="x")
    with pytest.raises(ValidationError):
        BuyerRequest(
            action="search", order_id=OID, query="dawn", unit="fl oz", user_agent=USER_AGENT
        )  # type: ignore[arg-type]
    ok = BuyerRequest(
        action="search",
        order_id=OID,
        query="dawn",
        unit="Fluid Ounces",
        max_price=Decimal("20"),
        user_agent=USER_AGENT,
    )
    assert ok.prime_only is False


@pytest.mark.parametrize(
    "go_path",
    [
        "/go/B0000000",
        "https://pricecrow.com/go/B000000001",
        "/go/B000000001?s=1&x=2",
        "/go/b000000001",
        "/search?q=1",
        "/go/B000000001?s=abc",
    ],
)
def test_listing_rejects_bad_go_paths(go_path: str) -> None:
    good = listing(1).model_dump()
    with pytest.raises(ValidationError):
        Listing.model_validate({**good, "go_path": go_path})


def test_listing_go_url_and_extra_fields() -> None:
    item = listing(1, asin="B0BBPNPZTC")
    assert item.go_url == "https://pricecrow.com/go/B0BBPNPZTC?s=461545"
    with pytest.raises(ValidationError):
        Listing.model_validate({**item.model_dump(), "card_number": "4111"})


def test_search_result_ranks_unique_and_pricecrow_url() -> None:
    with pytest.raises(ValidationError, match="unique"):
        result(listing(1), listing(1, asin="B000000009"))
    with pytest.raises(ValidationError):
        SearchResult(listings=(), dropped_cards=0, page_url="https://www.amazon.com/")


def test_job_status_consistency_round_trip() -> None:
    st = JobStatus(job_id="j", state="succeeded", result=result(listing(1)))
    assert JobStatus.model_validate_json(st.model_dump_json()) == st
    with pytest.raises(ValidationError):
        JobStatus(job_id="j", state="failed")
    with pytest.raises(ValidationError):
        JobStatus(job_id="j", state="succeeded")
    s = JobStatus(job_id="j", state="failed", error_code="site_blocked", error_detail="<b>x</b>")
    assert "<" not in (s.error_detail or "")


def test_no_secret_fields_exist() -> None:
    names: set[str] = set()
    for model in (BuyerRequest, JobStatus, Listing, SearchResult):
        names |= set(model.model_fields)
    risky = {n for n in names if any(w in n for w in ("password", "card", "otp", "cookie"))}
    assert risky == {"dropped_cards"}  # a count of unparseable result cards, not a payment card

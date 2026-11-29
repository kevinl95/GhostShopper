"""Buyer runtime (revision 2): PriceCrow parsing (32), request policy (33), UA gate (20),
session cleanup (29), and the search flow over a fake driver."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

sys.path.insert(0, str(Path(__file__).parent / "fixtures"))
from make_pricecrow_fixture import CARDS, card, page  # noqa: E402

from ghostshopper.buyer.runtime.app import bootstrap_nova_act_key, handle  # noqa: E402
from ghostshopper.buyer.runtime.flows import PREAMBLE, FlowError, run_search  # noqa: E402
from ghostshopper.buyer.runtime.jobs import JobRunner  # noqa: E402
from ghostshopper.buyer.runtime.pricecrow import (  # noqa: E402
    is_blocked_request,
    is_site_block,
    parse_results,
    search_url,
)
from ghostshopper.buyer.runtime.session import BrowserSession  # noqa: E402
from ghostshopper.buyer.runtime.ua_keeper import browser_user_agent, verify_user_agent  # noqa: E402
from ghostshopper.buyer.schemas import BuyerRequest, SearchResult  # noqa: E402
from ghostshopper.common import USER_AGENT  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "pricecrow_results.html"
OID = "a" * 32


def req(**kw: Any) -> BuyerRequest:
    base = {
        "action": "search",
        "order_id": OID,
        "query": "test soap",
        "unit": "Fluid Ounces",
        "user_agent": USER_AGENT,
    }
    return BuyerRequest(**(base | kw))


# --- PriceCrow parsing -----------------------------------------------------------------


def test_fixture_parses() -> None:
    p = parse_results(FIXTURE.read_text(), "Fluid Ounces")
    assert (p.card_count, len(p.listings), p.dropped_cards, p.has_search_box) == (6, 6, 0, True)
    first, fourth = p.listings[0], p.listings[3]
    assert (first.asin, first.price, first.quantity, first.unit_price, first.prime) == (
        "B0TEST0001",
        Decimal("5.97"),
        Decimal("90"),
        Decimal("0.066333"),
        False,
    )
    assert (fourth.unit_price, fourth.prime, fourth.price_as_of) == (
        Decimal("0.130000"),
        True,
        "Nov 28, 12:17 PM ET",
    )
    assert fourth.go_path == "/go/B0TEST0004?s=4242" and fourth.unit_label == "fluid ounce"
    assert not is_site_block(200, p, FIXTURE.read_text())


def test_rounded_unit_prices_are_refined() -> None:
    p = parse_results(FIXTURE.read_text(), "Fluid Ounces")
    by = {x.rank: x.unit_price for x in p.listings}
    assert by[4] < by[6] < by[5]  # $0.13 / $0.13 / $0.13 on the page


def test_unit_mismatch_cards_are_dropped() -> None:
    p = parse_results(
        page([card(1, "B0TEST0001", "X", "$0.10", "ounce", "$1.00", "10 ounces", unit="Ounces")]),
        "Fluid Ounces",
    )
    assert p.listings == () and p.dropped_cards == 1


def test_inconsistent_rounding_keeps_shown_value() -> None:
    p = parse_results(
        page([card(1, "B0TEST0001", "X", "$0.50", "count", "$1.00", "10 count", unit="Count")]),
        "Count",
    )
    assert p.listings[0].unit_price == Decimal("0.50")


@st.composite
def card_specs(draw):  # type: ignore[no-untyped-def]
    rank = draw(st.integers(1, 69))
    asin = draw(st.from_regex(r"\AB0[A-Z0-9]{8}\Z"))
    cents = draw(st.integers(1, 99_999))
    qty = draw(st.integers(1, min(2000, cents * 100)))  # keeps the shown price >= 0.01¢
    unit_price = Decimal(cents) / 100 / qty
    shown = f"{unit_price * 100:.2f}¢" if unit_price < Decimal("0.10") else f"${unit_price:.2f}"
    valid = True
    fields = dict(
        rank=rank,
        asin=asin,
        title=draw(st.text("abcde XYZ,&\"'<>", min_size=1, max_size=30)).strip() or "t",
        unit_price=shown,
        unit_label="fluid ounce",
        price=f"${Decimal(cents) / 100:.2f}",
        quantity=f"{qty} fluid ounces",
        prime=draw(st.booleans()),
    )
    breakage = draw(st.sampled_from(["none", "none", "asin", "go", "price", "as_of", "unit"]))
    if breakage == "asin":
        fields["asin"], valid = "bad", False
    elif breakage == "go":
        fields["go"], valid = (
            draw(st.sampled_from(["/go/", "https://evil.example/go/x", "#"])),
            False,
        )
    elif breakage == "price":
        fields["price"], valid = "free", False
    elif breakage == "as_of":
        fields["as_of"], valid = "", False
    elif breakage == "unit":
        fields["unit_price"], valid = "cheap", False
    return fields, valid, unit_price


@given(specs=st.lists(card_specs(), max_size=10, unique_by=lambda s: s[0]["rank"]))
def test_property_32_parsing(specs) -> None:  # type: ignore[no-untyped-def]
    """Feature: ghostshopper, Property 32: PriceCrow parsing."""
    html = page([card(**f) for f, _, _ in specs])
    p = parse_results(html, "Fluid Ounces")
    expected = sorted((f["rank"], f["asin"]) for f, ok, _ in specs if ok)
    assert [(x.rank, x.asin) for x in p.listings] == expected
    assert p.card_count == len(specs) and p.dropped_cards == len(specs) - len(expected)
    for item in p.listings:
        spec = next(s for s in specs if s[0]["rank"] == item.rank)
        assert item.go_path == f"/go/{item.asin}?s=4242"
        assert abs(item.unit_price - spec[2]) <= Decimal("0.005")
        assert item.prime is spec[0]["prime"]


@pytest.mark.parametrize(
    ("status", "html", "blocked"),
    [
        (200, page([]), False),  # empty results page: a real "no results", not a block
        (503, page(CARDS), True),
        (200, "<html><title>Just a moment...</title>cf-challenge</html>", True),
        (200, "<html><title>Verify you are human</title><form></form></html>", True),
        (200, page([], search_box=False), True),
        (None, page(CARDS), False),
    ],
)
def test_site_block_detection(status: int | None, html: str, blocked: bool) -> None:
    assert is_site_block(status, parse_results(html), html) is blocked


# --- Property 33: request policy -------------------------------------------------------


@given(
    scheme=st.sampled_from(["https", "http"]),
    host=st.sampled_from(
        [
            "www.amazon.com",
            "amazon.com",
            "smile.amazon.com",
            "www.amazon.co.uk",
            "amzn.to",
            "a.co",
            "m.media-amazon.com",
            "pricecrow.com",
            "www.pricecrow.com",
            "example.com",
            "amazon.com.evil.example",
        ]
    ),
    path=st.sampled_from(["/", "/dp/B0TEST0001", "/go/B0TEST0001", "/search", "/gp/buy"]),
)
def test_property_33_no_amazon_store_requests(scheme: str, host: str, path: str) -> None:
    """Feature: ghostshopper, Property 33: No Amazon store requests."""
    amazon_store = host in (
        "www.amazon.com",
        "amazon.com",
        "smile.amazon.com",
        "www.amazon.co.uk",
        "amzn.to",
        "a.co",
    )
    go = host.endswith("pricecrow.com") and path.startswith("/go/")
    assert is_blocked_request(f"{scheme}://{host}{path}?x=1") is (amazon_store or go)


@given(
    query=st.text(min_size=2, max_size=40).filter(lambda q: q.strip()),
    unit=st.sampled_from(["Count", "Fluid Ounces", "Liters"]),
    prime=st.booleans(),
    max_price=st.none() | st.decimals(min_value="0.01", max_value=999, places=2),
)
def test_search_url_is_always_pricecrow_search(
    query: str, unit: str, prime: bool, max_price: Decimal | None
) -> None:
    from urllib.parse import parse_qs, urlsplit

    url = search_url(query, unit, prime_only=prime, max_price=max_price)
    parts = urlsplit(url)
    assert (parts.scheme, parts.netloc, parts.path) == ("https", "pricecrow.com", "/search")
    q = parse_qs(parts.query)
    assert q["keywords"] == [query.strip()] and q["unit_type"] == [unit]
    assert ("prime_only" in q) is prime and ("max_price" in q) is (max_price is not None)
    assert not is_blocked_request(url)


@pytest.mark.parametrize(
    ("url", "internal"),
    [
        ("http://192.168.101.1:8082/sign", True),
        ("http://10.0.0.5/x", True),
        ("http://172.16.3.4/", True),
        ("http://169.254.169.254/latest", True),
        ("http://127.0.0.1:9222/json", True),
        ("https://pricecrow.com/search", False),
        ("http://192.168.101.1.example.com/", False),
        ("https://8.8.8.8/", False),
    ],
)
def test_internal_requests(url: str, internal: bool) -> None:
    from ghostshopper.buyer.runtime.pricecrow import is_internal_request

    assert is_internal_request(url) is internal


# --- user agent ------------------------------------------------------------------------


@given(prefix=st.text(max_size=40), suffix=st.text(max_size=40), include=st.booleans())
def test_property_20_user_agent_gate(prefix: str, suffix: str, include: bool) -> None:
    """Feature: ghostshopper, Property 20: User agent gate."""
    ua = prefix + ("Agent/ghostshopper" if include else "") + suffix
    assert verify_user_agent(ua) is ("Agent/ghostshopper" in ua)


def test_browser_user_agent_keeps_browser_string() -> None:
    chrome = "Mozilla/5.0 (X11; Linux x86_64) Chrome/148.0.0.0 Amazon-Bedrock-AgentCore-Browser/1.0"
    ua = browser_user_agent(chrome)
    assert ua == chrome + " NovaAct Agent/ghostshopper" and browser_user_agent(ua) == ua
    with pytest.raises(ValueError):
        browser_user_agent("  ")


# --- search flow over a fake driver ----------------------------------------------------


class FakeDriver:
    def __init__(
        self,
        html: str,
        status: int | None = 200,
        attrs: Any = None,
        attrs_ok: bool = True,
        attrs_raise: bool = False,
    ) -> None:
        self.html, self.status = html, status
        self.attrs, self.attrs_ok, self.attrs_raise = attrs, attrs_ok, attrs_raise
        self.navigations: list[str] = []
        self.prompts: list[str] = []

    def navigate(self, url: str) -> int | None:
        self.navigations.append(url)
        return self.status

    def page_html(self) -> str:
        return self.html

    def act_get(self, prompt: str, schema: dict[str, Any]) -> tuple[Any, bool]:
        self.prompts.append(prompt)
        if self.attrs_raise:
            raise RuntimeError("model unavailable")
        return self.attrs, self.attrs_ok


ROWS = {
    "rows": [
        {"rank": 1, "brand": "Brightly", "is_refill": "no", "is_commercial": "no",
         "pack_count": 0, "scent": "lemon"},
        {"rank": 3, "brand": "Acme", "is_refill": "no", "is_commercial": "yes",
         "pack_count": 2, "scent": ""},
        {"rank": 5, "brand": "Sparkle", "is_refill": "yes", "is_commercial": "unknown",
         "pack_count": 1, "scent": ""},
        {"rank": 99, "brand": "Ghost", "is_refill": "no", "is_commercial": "no",
         "pack_count": 0, "scent": ""},
    ]
}  # fmt: skip


def test_run_search_merges_attributes_by_rank() -> None:
    d = FakeDriver(FIXTURE.read_text(), attrs=ROWS)
    res = run_search(d, req(prime_only=True))
    assert d.navigations == [search_url("test soap", "Fluid Ounces", prime_only=True)]
    assert len(d.prompts) == 1 and d.prompts[0].startswith(PREAMBLE)
    assert "4. Sparkle Original Dish Soap, 38 Fl Oz" in d.prompts[0]
    by = {x.rank: x.attributes for x in res.listings}
    assert by[3].is_commercial is True and by[3].pack_count == 2  # type: ignore[union-attr]
    assert by[5].is_refill is True and by[5].is_commercial is None and by[2] is None  # type: ignore[union-attr]
    assert by[1].brand == "Brightly" and by[1].pack_count is None and by[1].scent == "lemon"  # type: ignore[union-attr]
    assert by[3].scent is None  # type: ignore[union-attr]
    assert 99 not in by and res.page_url.startswith("https://pricecrow.com/search")


@pytest.mark.parametrize("kind", ["no_match_schema", "invalid_rows", "raises"])
def test_attribute_failures_leave_attributes_unknown(kind: str) -> None:
    d = FakeDriver(
        FIXTURE.read_text(),
        attrs={"rows": [{"rank": "x", "is_refill": "maybe"}]} if kind == "invalid_rows" else ROWS,
        attrs_ok=kind != "no_match_schema",
        attrs_raise=kind == "raises",
    )
    res = run_search(d, req())
    assert len(res.listings) == 6 and all(x.attributes is None for x in res.listings)


def test_run_search_errors() -> None:
    with pytest.raises(FlowError) as e:
        run_search(FakeDriver(FIXTURE.read_text(), status=403), req())
    assert e.value.code == "site_blocked"
    broken = page([card(1, "bad", "X", "$0.10", "count", "$1", "1 count")])
    with pytest.raises(FlowError) as e:
        run_search(FakeDriver(broken), req())
    assert e.value.code == "invalid_listings"
    empty = run_search(FakeDriver(page([])), req())
    assert empty.listings == ()


def test_attribute_schema_is_flat() -> None:
    import json

    from ghostshopper.buyer.runtime.flows import ATTRIBUTE_SCHEMA

    text = json.dumps(ATTRIBUTE_SCHEMA)
    for keyword in ("$ref", "$defs", "anyOf", "null"):
        assert keyword not in text


def test_flows_need_no_nova_act() -> None:
    assert "nova_act" not in sys.modules and "bedrock_agentcore" not in sys.modules


# --- sessions, jobs, entry point -------------------------------------------------------


class FakeSession:
    def __init__(self, driver: FakeDriver) -> None:
        self.driver = driver
        self.session_id = "BS1"
        self.stops = 0

    def __enter__(self) -> FakeSession:
        return self

    def __exit__(self, *a: object) -> None:
        self.stops += 1

    def gate(self) -> None:
        pass


def test_job_runner_success_and_failure() -> None:
    s = FakeSession(FakeDriver(FIXTURE.read_text(), attrs=ROWS))
    status = JobRunner(lambda r: s).start(req(), background=False)
    assert status.state == "succeeded" and isinstance(status.result, SearchResult)
    assert s.stops == 1
    s2 = FakeSession(FakeDriver("", status=503))
    st2 = JobRunner(lambda r: s2).start(req(), background=False)
    assert (st2.state, st2.error_code, s2.stops) == ("failed", "site_blocked", 1)

    class Boom(FakeSession):
        def gate(self) -> None:
            raise RuntimeError("browser died")

    st3 = JobRunner(lambda r: Boom(FakeDriver(""))).start(req(), background=False)
    assert st3.error_code == "buyer_error"


def test_handle_is_idempotent_and_reports_status() -> None:
    entered: list[int] = []

    class S(FakeSession):
        def __enter__(self) -> S:
            entered.append(1)
            return self

    runner = JobRunner(lambda r: S(FakeDriver(FIXTURE.read_text(), attrs=ROWS)))
    payload = req().model_dump(mode="json")
    first = runner.start(BuyerRequest.model_validate(payload), background=False)
    again = handle(runner, payload)
    assert entered == [1] and again["job_id"] == first.job_id == f"{OID}-search"
    status = handle(runner, req(action="status", job_id=f"{OID}-search").model_dump(mode="json"))
    assert status["state"] == "succeeded" and len(status["result"]["listings"]) == 6
    assert handle(runner, {"action": "search", "password": "x"})["error"] == "invalid_request"
    unknown = handle(runner, req(action="status", job_id="zz-search").model_dump(mode="json"))
    assert unknown["state"] == "failed" and unknown["error_code"] == "buyer_error"


class FakeClient:
    def __init__(self, region: str, fail: str | None) -> None:
        self.session_id: str | None = None
        self.fail = fail
        self.stops = 0
        self.start_kwargs: dict[str, Any] = {}

    def start(self, **kw: Any) -> str:
        self.start_kwargs = kw
        if self.fail == "start":
            raise RuntimeError("start")
        self.session_id = "BS1"
        return "BS1"

    def generate_ws_headers(self) -> tuple[str, dict[str, str]]:
        return "wss://x", {}

    def stop(self) -> bool:
        self.stops += 1
        return True


CHROME = "Mozilla/5.0 (X11; Linux x86_64) Chrome/148.0.0.0 Amazon-Bedrock-AgentCore-Browser/1.0"


class FakeCdp:
    def __init__(self, log: list[tuple[str, dict[str, Any]]]) -> None:
        self.log = log

    def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.log.append((method, params or {}))
        return {}


class FakeNova:
    def __init__(self, fail: str | None, **kw: Any) -> None:
        self.fail = fail
        self.routes: list[Any] = []
        self.handlers: dict[str, Any] = {}
        self.cdp_log: list[tuple[str, dict[str, Any]]] = []
        nova = self

        class Ctx:
            def on(self, event: str, handler: Any) -> None:
                nova.handlers[event] = handler

            def route(self, pattern: str, handler: Any) -> None:
                nova.routes.append(handler)

            def new_cdp_session(self, page: Any) -> FakeCdp:
                return FakeCdp(nova.cdp_log)

        class Page:
            context = Ctx()
            url = "about:blank"

            def evaluate(self, _: str) -> str:
                # Before the override the browser reports its own user agent.
                overridden = any(m == "Emulation.setUserAgentOverride" for m, _ in nova.cdp_log)
                return CHROME + " NovaAct Agent/ghostshopper" if overridden else CHROME

        self.page = Page()

    def start(self) -> None:
        if self.fail == "nova":
            raise RuntimeError("nova")

    def stop(self) -> None:
        pass


@given(fail=st.sampled_from([None, "start", "nova", "flow"]))
def test_property_29_session_cleanup(fail: str | None) -> None:
    """Feature: ghostshopper, Property 29: Browser session cleanup."""
    clients: list[FakeClient] = []

    def client_factory(region: str) -> FakeClient:
        clients.append(FakeClient(region, fail))
        return clients[-1]

    s = BrowserSession(
        region="us-east-1",
        name="n",
        client_factory=client_factory,
        nova_factory=lambda **kw: FakeNova(fail, **kw),
    )
    try:
        with s:
            s.gate()
            if fail == "flow":
                raise FlowError("site_blocked")
    except (RuntimeError, TimeoutError, FlowError):
        pass
    s.stop()
    assert clients[0].stops == (0 if fail == "start" else 1)
    assert "profile_configuration" not in clients[0].start_kwargs


def test_session_override_route_guard_and_header_fix() -> None:
    novas: list[FakeNova] = []

    def make_nova(**kw: Any) -> FakeNova:
        novas.append(FakeNova(None, **kw))
        return novas[-1]

    s = BrowserSession(
        region="us-east-1",
        name="n",
        client_factory=lambda r: FakeClient(r, None),
        nova_factory=make_nova,
    )

    class Route:
        def __init__(self, url: str, ua: str) -> None:
            self.request = type("R", (), {"url": url, "headers": {"user-agent": ua}})()
            self.result: Any = None

        def abort(self) -> None:
            self.result = "abort"

        def continue_(self, headers: dict[str, str] | None = None) -> None:
            self.result = ("continue", headers)

    with s:
        nova = novas[0]
        ua = CHROME + " NovaAct Agent/ghostshopper"
        assert s.user_agent == ua
        assert nova.cdp_log == [("Emulation.setUserAgentOverride", {"userAgent": ua})]
        s.gate()  # navigator.userAgent now carries the token
        nova.handlers["page"](nova.page)  # a popup gets the same override
        assert len(nova.cdp_log) == 2
        handler = nova.routes[0]
        routes = [
            Route("https://www.amazon.com/dp/B0", ua),
            Route("https://pricecrow.com/go/B0TEST0001", ua),
            Route("https://pricecrow.com/search?x", ua),
            Route("https://pricecrow.com/search?y", CHROME),
            Route("http://192.168.101.1:8082/sign", "Chrome-internal"),
        ]
        for r in routes:
            handler(r)
    assert routes[0].result == "abort" and routes[1].result == "abort"
    assert routes[2].result == ("continue", None)
    assert routes[3].result == ("continue", {"user-agent": ua})
    assert routes[4].result == ("continue", None)  # internal: passed through unchanged

    def request(url: str, ua: str) -> Any:
        return type("Q", (), {"url": url, "headers": {"user-agent": ua}})()

    check = nova.handlers["requestfinished"]
    check(request("http://192.168.101.1:8082/sign", "x"))  # AgentCore infrastructure
    check(routes[3].request)  # routed: the guard set the header
    assert s.ua_violation is False
    check(request("https://example.com/unrouted", CHROME))  # never routed, no token
    assert s.ua_violation is True
    assert s.blocked_requests == 2


def test_session_closes_stray_pages() -> None:
    closed: list[str] = []

    class Stray:
        def close(self) -> None:
            closed.append("stray")

    novas: list[FakeNova] = []

    def make_nova(**kw: Any) -> FakeNova:
        n = FakeNova(None, **kw)
        type(n.page).context.pages = [Stray(), n.page]  # type: ignore[attr-defined]
        novas.append(n)
        return n

    s = BrowserSession(
        region="us-east-1",
        name="n",
        client_factory=lambda r: FakeClient(r, None),
        nova_factory=make_nova,
    )
    with s:
        pass
    assert closed == ["stray"]


def test_bootstrap_reads_secret_and_rejects_placeholder() -> None:
    class SM:
        def __init__(self, value: str) -> None:
            self.value = value

        def get_secret_value(self, SecretId: str) -> dict[str, str]:  # noqa: N803
            return {"SecretString": self.value}

    env: dict[str, str] = {"NOVA_ACT_SECRET_ARN": "arn:x"}
    bootstrap_nova_act_key(env, SM("key-123\n"))
    assert env["NOVA_ACT_API_KEY"] == "key-123"
    with pytest.raises(RuntimeError, match="no key yet"):
        bootstrap_nova_act_key({"NOVA_ACT_SECRET_ARN": "a"}, SM("REPLACE_WITH_NOVA_ACT_API_KEY"))
    with pytest.raises(RuntimeError):
        bootstrap_nova_act_key({}, SM("x"))

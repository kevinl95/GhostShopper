"""PriceCrow results pages: URL building, card parsing, block detection, request policy.

Pure functions over strings, so they are tested offline. Card structure as observed on
2026-11-28:

    <article data-title-filter-target="card" data-title="…">
      <a data-amazon-click-asin="B07HY4WKBS" data-amazon-click-rank="1"
         data-amazon-click-unit="Fluid Ounces" href="/go/B07HY4WKBS?s=461545">…</a>
      <span>6.63¢</span><span>per fluid ounce</span>
      …<span>$5.97</span><span>90 fluid ounces</span> [<span>Prime</span>]
      <p>Price as of Nov 28, 12:17 PM ET · <a>Details</a></p>
    </article>
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from urllib.parse import urlencode, urlsplit

from ghostshopper.buyer.schemas import GO_PATH_RE, Listing

BASE = "https://pricecrow.com"
CARD_ATTR = ("data-title-filter-target", "card")

_CENTS = re.compile(r"^(\d+(?:\.\d+)?)¢$")
_DOLLARS = re.compile(r"^\$(\d{1,6}(?:,\d{3})*(?:\.\d{1,4})?)$")
_QUANTITY = re.compile(r"^(\d{1,7}(?:,\d{3})*(?:\.\d+)?)\s+([A-Za-z][A-Za-z ]{0,30})$")
_ASIN = re.compile(r"^[A-Z0-9]{10}$")
_CHALLENGE = re.compile(
    r"captcha|verify you are (a )?human|are you a robot|access denied|cf-challenge"
    r"|attention required|unusual traffic",
    re.IGNORECASE,
)
# Amazon retail hosts (amazon.com, smile.amazon.com, amazon.co.uk, …) and link shorteners.
_AMAZON_HOST = re.compile(
    r"(^|\.)amazon\.(com|ca|de|fr|it|es|nl|se|pl|in|sg|ae|sa|eg|com\.(au|br|mx|tr|be)|co\.(uk|jp|za))$"
    r"|(^|\.)(amzn\.to|amzn\.com|a\.co)$",
    re.IGNORECASE,
)


def search_url(
    query: str, unit: str, *, prime_only: bool = False, max_price: Decimal | None = None
) -> str:
    """The only URL the Buyer navigates to."""
    params: dict[str, str] = {"keywords": query.strip(), "unit_type": unit}
    if prime_only:
        params["prime_only"] = "1"
    if max_price is not None:
        params["max_price"] = f"{max_price:.2f}"
    return f"{BASE}/search?{urlencode(params)}"


def is_internal_request(url: str) -> bool:
    """True for requests to private, loopback or link-local IP addresses.

    The AgentCore Browser talks to its own infrastructure on such addresses (for example
    `http://192.168.101.1:8082/sign`, the request-signing service). They are not websites, so
    the Agent user agent rule for websites does not apply to them. Hostnames never match.
    """
    import ipaddress

    try:
        host = urlsplit(url).hostname or ""
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


def is_blocked_request(url: str) -> bool:
    """True for Amazon store hosts and PriceCrow `/go/` redirects (robots.txt Disallow)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return True
    host = (parts.hostname or "").lower()
    if _AMAZON_HOST.search(host):
        return True
    return (host == "pricecrow.com" or host.endswith(".pricecrow.com")) and (
        parts.path or "/"
    ).startswith("/go/")


@dataclass
class _Card:
    attrs: dict[str, str]
    texts: list[str] = field(default_factory=list)
    hrefs: list[str] = field(default_factory=list)
    link_attrs: list[dict[str, str]] = field(default_factory=list)


class _Parser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[_Card] = []
        self.title = ""
        self.has_search_box = False
        self._card: _Card | None = None
        self._depth = 0
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        if tag in ("script", "style", "template"):
            self._skip += 1
            return
        if self._skip:
            return  # markup inside <template> is not part of the page
        if tag == "title":
            self._in_title = True
        if tag == "input" and a.get("name") == "keywords":
            self.has_search_box = True
        if self._card is None:
            if tag == "article" and a.get(CARD_ATTR[0]) == CARD_ATTR[1]:
                self._card = _Card(attrs=a)
                self._depth = 1
            return
        if tag not in _VOID:
            self._depth += 1
        if tag == "a":
            self._card.hrefs.append(a.get("href", ""))
            self._card.link_attrs.append(a)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "template"):
            self._skip = max(0, self._skip - 1)
            return
        if tag == "title":
            self._in_title = False
        if self._card is not None and tag not in _VOID:
            self._depth -= 1
            if self._depth == 0:
                self.cards.append(self._card)
                self._card = None

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._in_title:
            self.title += data
        text = " ".join(data.split())
        if text and self._card is not None:
            self._card.texts.append(text)


_VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "source",
    "wbr",
}


def _money(token: str) -> Decimal | None:
    m = _CENTS.match(token)
    try:
        if m:
            return Decimal(m.group(1)) / 100
        m = _DOLLARS.match(token)
        if m:
            return Decimal(m.group(1).replace(",", ""))
    except InvalidOperation:
        return None
    return None


def _precise_unit_price(shown: Decimal, price: Decimal, quantity: Decimal) -> Decimal:
    """price / quantity when it agrees with PriceCrow's rounded figure, else the shown value.

    PriceCrow rounds unit prices of 10¢ and up to whole cents, so several listings can tie at
    "$0.13" although one is cheaper. Below 10¢ it shows hundredths of a cent.
    """
    exact = (price / quantity).quantize(Decimal("0.000001"))
    tolerance = Decimal("0.00005") if shown < Decimal("0.10") else Decimal("0.005")
    return exact if abs(exact - shown) <= tolerance else shown


def _card_to_listing(card: _Card, unit: str | None) -> Listing | None:
    link = next((la for la in card.link_attrs if la.get("data-amazon-click-asin")), {})
    asin = link.get("data-amazon-click-asin", "")
    if not _ASIN.match(asin):
        return None
    if unit is not None and link.get("data-amazon-click-unit") not in (None, "", unit):
        return None  # the page compared a different unit than requested
    try:
        rank = int(link.get("data-amazon-click-rank", ""))
    except ValueError:
        return None
    go_path = next((h for h in card.hrefs if GO_PATH_RE.match(h)), None)
    if go_path is None or f"/go/{asin}" not in go_path:
        return None
    title = " ".join(card.attrs.get("data-title", "").split())
    texts = card.texts

    unit_price = unit_label = price = quantity = None
    i = 0
    while i < len(texts) - 1:
        value = _money(texts[i])
        if value is not None and texts[i + 1].lower().startswith("per "):
            unit_price, unit_label = value, texts[i + 1][4:].strip()
            i += 2
            break
        i += 1
    while i < len(texts) - 1 and unit_price is not None:
        value = _money(texts[i])
        q = _QUANTITY.match(texts[i + 1])
        if value is not None and texts[i].startswith("$") and q:
            price = value
            quantity = Decimal(q.group(1).replace(",", ""))
            break
        i += 1
    as_of = next((t for t in texts if t.startswith("Price as of ")), "")
    as_of = as_of.removeprefix("Price as of ").rstrip(" ·").strip()
    if not (title and unit_price and unit_label and price and quantity and as_of):
        return None
    unit_price = _precise_unit_price(unit_price, price, quantity)
    try:
        return Listing(
            rank=rank,
            asin=asin,
            title=title[:600],
            price=price.quantize(Decimal("0.01")),
            quantity=quantity,
            unit_label=unit_label,
            unit_price=unit_price,
            prime="Prime" in texts,
            price_as_of=as_of[:60],
            go_path=go_path,
        )
    except ValueError:
        return None


@dataclass(frozen=True)
class ParsedPage:
    listings: tuple[Listing, ...]
    dropped_cards: int
    card_count: int
    has_search_box: bool
    title: str


def parse_results(html: str, unit: str | None = None) -> ParsedPage:
    p = _Parser()
    p.feed(html)
    p.close()
    seen: set[int] = set()
    listings: list[Listing] = []
    for card in p.cards:
        item = _card_to_listing(card, unit)
        if item is not None and item.rank not in seen:
            seen.add(item.rank)
            listings.append(item)
    listings.sort(key=lambda x: x.rank)
    return ParsedPage(
        listings=tuple(listings),
        dropped_cards=len(p.cards) - len(listings),
        card_count=len(p.cards),
        has_search_box=p.has_search_box,
        title=" ".join(p.title.split()),
    )


def is_site_block(status: int | None, page: ParsedPage, html: str) -> bool:
    """Not a results page: HTTP error, a challenge, or no cards and no PriceCrow search box."""
    if status is not None and status != 200:
        return True
    if page.card_count == 0 and _CHALLENGE.search(page.title + " " + html[:20000]):
        return True
    return page.card_count == 0 and not page.has_search_box

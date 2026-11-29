#!/usr/bin/env python3
"""Write `tests/fixtures/pricecrow_results.html`: a synthetic PriceCrow results page.

It reproduces the card structure observed on pricecrow.com on 2026-11-28 (see
src/ghostshopper/buyer/runtime/pricecrow.py) with invented products, ASINs and prices. No
page content is copied. `card()` is also imported by the tests to build pages.

Usage: python tests/fixtures/make_pricecrow_fixture.py
"""

from __future__ import annotations

from html import escape
from pathlib import Path

OUT = Path(__file__).with_name("pricecrow_results.html")


def card(
    rank: int,
    asin: str,
    title: str,
    unit_price: str,
    unit_label: str,
    price: str,
    quantity: str,
    *,
    prime: bool = False,
    as_of: str = "Nov 28, 12:17 PM ET",
    unit: str = "Fluid Ounces",
    go: str | None = None,
) -> str:
    href = go if go is not None else f"/go/{asin}?s=4242"
    t = escape(title, quote=True)
    common = (
        f'rel="nofollow noopener" data-turbo="false" data-outbound="true" '
        f'data-amazon-click="true" data-amazon-click-asin="{asin}" '
        f'data-amazon-click-search="test" data-amazon-click-unit="{unit}" '
        f'data-amazon-click-rank="{rank}" data-amazon-click-placement="results"'
    )
    prime_html = '<span class="badge">Prime</span>' if prime else ""
    return f"""
<article class="card" data-title-filter-target="card" data-title="{t}">
  <div class="rank"><span>{rank:02d}</span>{"<span>Lowest</span>" if rank == 1 else ""}</div>
  <a {common} tabindex="-1" aria-hidden="true" data-amazon-click-target="image" href="{href}">
    <div><img alt="" loading="lazy" width="160" height="160" src="https://m.media-amazon.com/images/I/x.jpg" /></div>
  </a>
  <div class="unit"><span>{unit_price}</span> <span>per {unit_label}</span></div>
  <p>40% below median</p>
  <h3><a {common} title="{t}" data-amazon-click-target="title" href="{href}">{escape(title)}</a></h3>
  <div><div><span>{price}</span><span aria-hidden="true"></span><span>{quantity}</span>{prime_html}</div>
  <p> Price as of {as_of} · <a href="#price-disclaimer" data-turbo="false">Details</a></p></div>
  <div><a {common} data-amazon-click-target="button" href="{href}"> Buy on Amazon <span aria-hidden="true">↗</span></a></div>
</article>"""


def page(cards: list[str], *, title: str = "Cheapest Test Soap per Fluid Ounce | PriceCrow",
         search_box: bool = True) -> str:  # fmt: skip
    box = (
        '<form role="search" action="/search" method="get">'
        '<input value="test" type="text" name="keywords" id="keywords" /></form>'
        if search_box
        else ""
    )
    return f"""<!doctype html><html><head><title>{escape(title)}</title>
<script>window.cards = "<article data-title-filter-target=\\"card\\">";</script></head>
<body>{box}
<template><article data-title-filter-target="card" data-title="template"></article></template>
<p class="hidden">No results match your strict filter. Switch to All Words, or turn the filter off.</p>
<section id="results">{"".join(cards)}</section>
<p>Loading more results…</p></body></html>"""


CARDS = [
    card(1, "B0TEST0001", "Brightly Dish Liquid Lemon 90 fl oz", "6.63¢", "fluid ounce",
         "$5.97", "90 fluid ounces"),
    card(2, "B0TEST0002", "Acme Basics Dish Soap, Fresh, 50 fl oz", "8.84¢", "fluid ounce",
         "$4.42", "50 fluid ounces"),
    card(3, "B0TEST0003", "Acme Commercial Dish Soap, 1 Gallon, Pack of 2", "$0.11",
         "fluid ounce", "$26.99", "256 fluid ounces"),
    card(4, "B0TEST0004", "Sparkle Original Dish Soap, 38 Fl Oz", "$0.13", "fluid ounce",
         "$4.94", "38 fluid ounces", prime=True),
    card(5, "B0TEST0005", "Sparkle Ultra Refill Jug, 67oz", "$0.13", "fluid ounce",
         "$8.94", "67 fluid ounces", prime=True),
    card(6, "B0TEST0006", "Sparkle PRO Heavy Duty, 1 gal, 2 pack", "$0.13", "fluid ounce",
         "$33.97", "256 fluid ounces", prime=True),
]  # fmt: skip


if __name__ == "__main__":
    OUT.write_text(page(CARDS), encoding="utf-8")
    print(f"wrote {OUT}")

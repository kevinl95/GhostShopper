"""Notification text and ntfy payload rendering (revision 2). Pure functions, no I/O."""

from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import Any

from ghostshopper.common import USER_AGENT

GO_URL = re.compile(r"^https://pricecrow\.com/go/[A-Z0-9]{10}(\?s=\d{1,12})?$")

REASON_TEXT = {
    "invalid_listings": "the PriceCrow page could not be read",
    "site_blocked": "PriceCrow did not return a results page",
    "user_agent_unverified": "the agent could not confirm its Agent user agent",
    "buyer_unavailable": "the cloud agent could not be reached",
    "no_match": "no listing passed your filter rules",
    "spend_cap": "it would exceed today's spend cap",
    "interrupted": "the service restarted mid-lookup",
    "user_skipped": "you skipped it",
    "decision_timeout": "no reply in time",
}


def money(value: Decimal) -> str:
    return f"${value:,.2f}"


def unit_price_text(value: Decimal) -> str:
    """13.3¢ under a dollar (one decimal, two below 10¢), otherwise dollars."""
    if value < Decimal("0.10"):
        return f"{value * 100:.2f}¢"
    if value < Decimal(1):
        return f"{value * 100:.1f}¢"
    return f"${value:,.2f}"


def singular(unit_label: str) -> str:
    """'fluid ounces' -> 'fluid ounce' for "per …" text."""
    label = unit_label.strip()
    return label[:-1] if label.endswith("s") and not label.endswith("ss") else label


def pick_text(
    *,
    button_name: str,
    title: str,
    price: Decimal,
    unit_price: Decimal,
    unit_label: str,
    prime: bool,
    price_as_of: str,
) -> str:
    prime_text = ", Prime" if prime else ""
    return (
        f"{button_name}: {title} is {money(price)} "
        f"({unit_price_text(unit_price)} per {singular(unit_label)}){prime_text}, "
        f"price as of {price_as_of}. Amazon's price at checkout applies."
    )


def reply_body(order_id: str, token: str, decision: str) -> str:
    return json.dumps(
        {"order_id": order_id, "token": token, "decision": decision}, separators=(",", ":")
    )


def pick_payload(
    *,
    notification_topic: str,
    ntfy_url: str,
    reply_topic: str,
    access_token: str,
    order_id: str,
    token: str,
    button_name: str,
    title: str,
    price: Decimal,
    unit_price: Decimal,
    unit_label: str,
    prime: bool,
    price_as_of: str,
    go_url: str,
) -> dict[str, Any]:
    """ntfy JSON publish body: Open (view) + Bought it + Skip (Requirements 6.2-6.5)."""
    if not GO_URL.match(go_url):
        raise ValueError("go_url must be a PriceCrow /go/ link")
    reply_url = f"{ntfy_url.rstrip('/')}/{reply_topic}"
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }

    def reply(label: str, decision: str) -> dict[str, Any]:
        return {
            "action": "http",
            "label": label,
            "url": reply_url,
            "method": "POST",
            "headers": headers,
            "body": reply_body(order_id, token, decision),
            "clear": True,
        }

    return {
        "topic": notification_topic,
        "title": f"{button_name}: best unit price",
        "message": pick_text(
            button_name=button_name,
            title=title,
            price=price,
            unit_price=unit_price,
            unit_label=unit_label,
            prime=prime,
            price_as_of=price_as_of,
        ),
        "click": go_url,
        "tags": ["shopping_cart"],
        "priority": 4,
        "actions": [
            {"action": "view", "label": "Open", "url": go_url, "clear": False},
            reply("Bought it", "bought"),
            reply("Skip", "skip"),
        ],
    }


def final_text(
    button_name: str, state: str, reason: str | None, *, detail: str | None = None
) -> str:
    """Notice for denied, expired and failed Orders (Requirement 6.9)."""
    why = REASON_TEXT.get(reason or "", reason or "no reason given")
    text = f"{button_name}: order {state} ({reason or 'none'}): {why}."
    if detail:
        text += f" {detail}"
    return text


def no_match_detail(checked: int, top_rule: str | None) -> str:
    if checked == 0:
        return "PriceCrow returned no listings for this search."
    rule = f" Most were rejected by {top_rule}." if top_rule else ""
    return f"Checked {checked} listings.{rule}"


def spend_cap_detail(title: str, price: Decimal, spent: Decimal, cap: Decimal) -> str:
    return f"Best pick was {title} at {money(price)}; spent today {money(spent)} of {money(cap)}."


def simple_payload(topic: str, title: str, message: str, tags: list[str]) -> dict[str, Any]:
    return {"topic": topic, "title": title, "message": message, "tags": tags}

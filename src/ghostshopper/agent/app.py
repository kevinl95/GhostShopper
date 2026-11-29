"""FastAPI routes and the Status_Page (Requirement 16).

`POST /internal/press` accepts loopback clients only. The page model is built from an explicit
field list, so token hashes, raw tokens and secrets cannot leak into it (Requirement 16.6).
The page renders values with `textContent`, so product titles from Amazon cannot inject markup.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from ipaddress import ip_address
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, field_validator

from ghostshopper.agent.hub import Hub
from ghostshopper.agent.orchestrator import Orchestrator
from ghostshopper.agent.store import Order, Press, Store, StoredListing
from ghostshopper.common import normalize_mac
from ghostshopper.config import Config


class PressIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mac: str
    pressed_at: AwareDatetime

    @field_validator("mac")
    @classmethod
    def _mac(cls, value: str) -> str:
        return normalize_mac(value)


def is_loopback(host: str | None) -> bool:
    if not host:
        return False
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _iso(dt: datetime | None) -> str | None:
    return None if dt is None else dt.isoformat()


def order_view(o: Order) -> dict[str, Any]:
    """Only these fields reach the page."""
    return {
        "id": o.id,
        "button": o.button_name,
        "query": o.query,
        "product": o.pick_title,
        "asin": o.pick_asin,
        "state": o.state.value,
        "reason": o.reason,
        "price": None if o.pick_price is None else str(o.pick_price),
        "unit_price": None if o.pick_unit_price is None else str(o.pick_unit_price),
        "unit_label": o.pick_unit_label,
        "prime": o.pick_prime,
        "price_as_of": o.pick_price_as_of,
        "go_url": o.go_url,
        "listings_checked": o.listings_checked,
        "created_at": _iso(o.created_at),
        "updated_at": _iso(o.updated_at),
        "placed_at": _iso(o.placed_at),
    }


def listing_view(item: StoredListing) -> dict[str, Any]:
    return {
        "rank": item.rank,
        "title": item.title,
        "price": str(item.price),
        "quantity": str(item.quantity),
        "unit_price": str(item.unit_price),
        "prime": item.prime,
        "brand": item.brand,
        "eligible": item.eligible,
        "failed_rule": item.failed_rule,
    }


def press_view(p: Press) -> dict[str, Any]:
    return {"mac": p.mac, "at": _iso(p.pressed_at), "outcome": p.outcome, "order_id": p.order_id}


def snapshot(store: Store, config: Config) -> dict[str, Any]:
    names = {mac: b.name for mac, b in config.buttons.items()}
    presses = [press_view(p) | {"button": names.get(p.mac)} for p in store.recent_presses(50)]
    latest = [
        {"order_id": o.id, "button": o.button_name,
         "listings": [listing_view(x) for x in store.listings(o.id)]}
        for o in store.latest_order_per_button()
    ]  # fmt: skip
    return {
        "spend_today": str(store.placed_total_today()),
        "spend_cap": str(config.daily_spend_cap),
        "presses": presses,
        "orders": [order_view(o) for o in store.recent_orders(50)],
        "latest_checks": latest,
    }


def create_app(
    *,
    config: Config,
    store: Store,
    orchestrator: Orchestrator,
    hub: Hub,
    trust_client: bool = False,
) -> FastAPI:
    """`trust_client=True` skips the loopback check (tests only)."""
    app = FastAPI(title="GhostShopper", docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/internal/press")
    async def press(body: PressIn, request: Request) -> dict[str, str]:
        host = request.client.host if request.client else None
        if not trust_client and not is_loopback(host):
            raise HTTPException(status_code=403, detail="loopback only")
        outcome = await orchestrator.handle_press(body.mac, body.pressed_at)
        return {"outcome": outcome}

    @app.get("/api/state")
    async def state() -> dict[str, Any]:
        return await asyncio.to_thread(snapshot, store, config)

    @app.get("/events")
    async def events() -> StreamingResponse:
        return StreamingResponse(
            hub.stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        return HTMLResponse(PAGE, headers={"Content-Security-Policy": CSP})

    return app


CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)

PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>GhostShopper</title>
<style>
 body{font:14px/1.4 system-ui,sans-serif;margin:1.5rem;background:#111;color:#ddd}
 h1{font-size:1.4rem;margin:0 0 .5rem} h2{font-size:1.1rem;margin:1.5rem 0 .5rem}
 table{border-collapse:collapse;width:100%} th,td{text-align:left;padding:.3rem .5rem;
 border-bottom:1px solid #333;vertical-align:top} th{color:#999;font-weight:600}
 .banner{background:#5a4600;color:#ffd75e;padding:.5rem .75rem;border-radius:4px;margin:.5rem 0}
 .tag{font-size:.8em;padding:0 .35em;border-radius:3px;background:#333;margin-left:.3em}
 .dry{background:#5a4600;color:#ffd75e} .placed{color:#7bd88f}
 .failed,.denied,.expired{color:#f47c7c}
 #status{color:#777;font-size:.85em}
</style></head><body>
<h1>GhostShopper</h1>
<div>Spent today: <b id="spend"></b> of <span id="cap"></span>
 <span id="status">connecting</span></div>
<h2>Orders</h2>
<table><thead><tr><th>Button</th><th>Pick</th><th>State</th><th>Price</th><th>Unit price</th>
<th>Created</th><th>Updated</th></tr></thead><tbody id="orders"></tbody></table>
<h2>Latest check per button</h2>
<div id="checks"></div>
<h2>Presses</h2>
<table><thead><tr><th>Time</th><th>MAC</th><th>Button</th><th>Outcome</th></tr></thead>
<tbody id="presses"></tbody></table>
<script>
"use strict";
const $ = (id) => document.getElementById(id);
const t = (s) => s ? new Date(s).toLocaleString() : "";
function cell(tr, text, cls) {
  const td = document.createElement("td"); td.textContent = text == null ? "" : String(text);
  if (cls) td.className = cls; tr.appendChild(td); return td;
}
function tag(td, text, cls) {
  const s = document.createElement("span");
  s.className = "tag " + (cls || ""); s.textContent = text;
  td.appendChild(s);
}
const GO = /^https:\/\/pricecrow\.com\/go\/[A-Z0-9]{10}(\?s=\d{1,12})?$/;
function cents(v) {
  const n = Number(v); return n < 1 ? (n * 100).toFixed(n < 0.1 ? 2 : 1) + "¢" : "$" + n.toFixed(2);
}
function render(st) {
  $("spend").textContent = "$" + st.spend_today; $("cap").textContent = "$" + st.spend_cap;
  const ob = $("orders"); ob.replaceChildren();
  for (const o of st.orders) {
    const tr = document.createElement("tr");
    cell(tr, o.button);
    const p = cell(tr, "");
    if (o.go_url && GO.test(o.go_url)) {
      const a = document.createElement("a"); a.href = o.go_url; a.rel = "noopener noreferrer";
      a.target = "_blank"; a.textContent = o.product || o.asin; p.appendChild(a);
    } else { p.textContent = o.product || o.query; }
    if (o.prime) tag(p, "Prime");
    cell(tr, o.state + (o.reason ? " (" + o.reason + ")" : ""), o.state);
    cell(tr, o.price ? "$" + o.price : "");
    cell(tr, o.unit_price ? cents(o.unit_price) + " / " + (o.unit_label || "") : "");
    cell(tr, t(o.created_at)); cell(tr, t(o.updated_at));
    ob.appendChild(tr);
  }
  const cb = $("checks"); cb.replaceChildren();
  for (const c of st.latest_checks) {
    const d = document.createElement("details");
    const s = document.createElement("summary");
    s.textContent = c.button + " (" + c.listings.length + " listings)"; d.appendChild(s);
    const tbl = document.createElement("table");
    for (const l of c.listings) {
      const tr = document.createElement("tr");
      cell(tr, l.rank); cell(tr, l.title); cell(tr, "$" + l.price); cell(tr, cents(l.unit_price));
      const verdict = l.eligible ? "eligible" : "rejected: " + l.failed_rule;
      cell(tr, verdict, l.eligible ? "placed" : "failed");
      tbl.appendChild(tr);
    }
    d.appendChild(tbl); cb.appendChild(d);
  }
  const pb = $("presses"); pb.replaceChildren();
  for (const p of st.presses) {
    const tr = document.createElement("tr");
    cell(tr, t(p.at)); cell(tr, p.mac);
    cell(tr, p.button || "(not configured)"); cell(tr, p.outcome);
    pb.appendChild(tr);
  }
}
let pending = false, again = false;
async function refresh() {
  if (pending) { again = true; return; }
  pending = true;
  try { const r = await fetch("/api/state", {cache: "no-store"}); render(await r.json()); }
  catch (e) { $("status").textContent = "refresh failed"; }
  finally { pending = false; if (again) { again = false; refresh(); } }
}
const es = new EventSource("/events");
es.onopen = () => { $("status").textContent = "live"; refresh(); };
es.onerror = () => { $("status").textContent = "reconnecting"; };
es.addEventListener("change", refresh);
refresh();
</script></body></html>
"""

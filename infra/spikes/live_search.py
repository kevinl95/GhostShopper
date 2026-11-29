#!/usr/bin/env python3
"""Live check (task 37): one PriceCrow search through the deployed Buyer, then the Pick.

Uses the same Workflow_Client as the Pi, with whatever AWS identity is active, and applies the
Filter_Rules of one Button from a config file. Loads exactly one PriceCrow results page.

    python infra/spikes/live_search.py --config config.example.yaml [--mac ac:63:be:12:34:56]

Writes infra/spikes/results/live_search.md.
"""

from __future__ import annotations

import argparse
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from ghostshopper.buyer.client import AgentCoreWorkflowClient  # noqa: E402
from ghostshopper.buyer.schemas import BuyerRequest, SearchResult  # noqa: E402
from ghostshopper.common import USER_AGENT  # noqa: E402
from ghostshopper.config import load_config  # noqa: E402
from ghostshopper.notifier.messages import unit_price_text  # noqa: E402
from ghostshopper.rules import pick  # noqa: E402

RESULT = Path(__file__).parent / "results" / "live_search.md"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--mac", default=None)
    ap.add_argument("--runtime-arn", default=None, help="override buyer.runtime_arn")
    ap.add_argument("--timeout", type=float, default=180)
    args = ap.parse_args()

    config = load_config(args.config)
    mac = args.mac or next(iter(config.buttons))
    button = config.buttons[mac]
    arn = args.runtime_arn or config.buyer.runtime_arn
    client = AgentCoreWorkflowClient(arn, config.buyer.endpoint_name, config.buyer.region)
    order_id = uuid.uuid4().hex
    request = BuyerRequest(action="search", order_id=order_id, query=button.query,
                           unit=button.unit, prime_only=button.filters.prime_only,
                           max_price=button.filters.max_price, user_agent=USER_AGENT)  # fmt: skip
    started = time.monotonic()
    ref = client.start(request)
    print(f"job {ref.job_id} started", flush=True)
    while True:
        time.sleep(5)
        status = client.poll(ref)
        print(f"  {time.monotonic() - started:5.0f}s {status.state}", flush=True)
        if status.state in ("succeeded", "failed") or time.monotonic() - started > args.timeout:
            break
    lines = [
        "# Live PriceCrow search through the deployed Buyer",
        "",
        f"- Run at: {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        f"- Runtime: `{arn}` endpoint `{config.buyer.endpoint_name}`",
        f"- Button: {button.name} — query `{button.query}`, unit `{button.unit}`",
        f"- Job state: **{status.state}** after {time.monotonic() - started:.0f} s"
        + (
            f", error `{status.error_code}` {status.error_detail or ''}"
            if status.error_code
            else ""
        ),
        f"- Browser session: `{status.browser_session_id}`",
    ]
    if isinstance(status.result, SearchResult):
        res = status.result
        chosen = pick(res.listings, button.filters)
        verdict = {v.rank: v for v in chosen.verdicts}
        tagged = sum(1 for x in res.listings if x.attributes is not None)
        lines += [
            f"- Page: `{res.page_url}`",
            f"- Listings: {len(res.listings)} (dropped cards {res.dropped_cards}, "
            f"with Attributes {tagged})",
            "",
            "| Rank | Title | Price | Unit price | Prime | Brand | Refill | Commercial | Verdict |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for x in res.listings:
            a = x.attributes
            v = verdict[x.rank]
            lines.append(
                f"| {x.rank} | {x.title[:60]} | ${x.price} | {unit_price_text(x.unit_price)} | "
                f"{'yes' if x.prime else ''} | {a.brand if a else '?'} | "
                f"{a.is_refill if a else '?'} | {a.is_commercial if a else '?'} | "
                f"{'eligible' if v.eligible else v.failed_rule} |"
            )
        p = chosen.pick
        lines += ["", "## Pick", ""]
        if p is None:
            lines.append(f"No match. Top rejection: `{chosen.top_rejection()}`.")
        else:
            lines.append(f"Rank {p.rank}: {p.title} — ${p.price}, "
                         f"{unit_price_text(p.unit_price)} per unit, link `https://pricecrow.com{p.go_path}`")  # type: ignore[attr-defined]  # fmt: skip
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    RESULT.write_text("\n".join(lines) + "\n")
    print("\n".join(lines[2:8]))
    print(f"wrote {RESULT}")
    return 0 if status.state == "succeeded" else 1


if __name__ == "__main__":
    sys.exit(main())

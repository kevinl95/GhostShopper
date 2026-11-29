# Design Document: GhostShopper

## Overview

A Dash button press on the home LAN becomes a PriceCrow lookup in the cloud, a deterministic pick of the cheapest listing that passes the Button's Filter_Rules, and a phone notification with a link to that listing on Amazon. The user buys on Amazon and replies **Bought it** or **Skip**.

**Revision 2026-11-28.** The first design had the Buyer read and buy on amazon.com. Amazon refuses the AgentCore Browser (HTTP 503 with and without Web Bot Auth), and its Agent Policy forbids circumventing that. The Buyer now reads only PriceCrow. These parts are removed: the Browser_Profile and login tool, re-verification and the profile save, Buy Now, the `price_changed` guard, substitutes, dry run, and the `approved` and `ordering` states. Everything else carries over: the Listener, ntfy channel and tokens, the SQLite store, the Status_Page, the CLI, the user agent mechanism, the AgentCore Runtime job pattern, the CDK stack (minus the profile), the Pi image, and CI.

### Key decisions

| Question | Decision |
|---|---|
| Where prices come from | PriceCrow results page for the Button's `query` and `unit`, one page per Order. |
| What reads the page | The Buyer parses the result cards from `page.content()` with a stdlib HTML parser (ASIN, rank, price, quantity, unit price, Prime, price-as-of, Go_Link). Nova Act `act_get` reads the Attributes (brand, refill, commercial, pack count, scent). |
| Who picks | `rules.filters.pick()` on the Pi. Plain Python. |
| Link to the user | The card's own `/go/<ASIN>?s=<n>` link, made absolute. Opened only by the user's phone. |
| Purchase signal | The user's **Bought it** reply. The Pick price counts as spent. |
| Reply window | `decision_minutes`, default 60. |
| User agent | Browser's own user agent + ` NovaAct Agent/ghostshopper` via CDP override, with the fail-closed gate (unchanged from revision 1). |
| IaC | AWS CDK in Python, L1 constructs (unchanged), without `CfnBrowserProfile`. |

## Architecture

```mermaid
flowchart LR
    B[Dash button] -- ARP/DHCP --> L[Listener<br/>scapy]
    L -- POST /internal/press<br/>loopback --> A[Agent_Service<br/>rules, SQLite, status page]
    A -- InvokeAgentRuntime<br/>Invoke_Credential --> R[AgentCore Runtime<br/>Buyer: Nova Act]
    R -- CDP --> W[AgentCore Browser]
    W -- HTTPS, Agent UA --> P[pricecrow.com<br/>results page only]
    A -- publish --> N[ntfy]
    N --> U[Phone]
    U -- Bought it / Skip --> N
    N -- outbound JSON stream --> A
    U -- Open (Go_Link) --> Z[pricecrow.com/go → Amazon<br/>human only]
```

```mermaid
sequenceDiagram
    participant L as Listener
    participant A as Agent_Service
    participant B as Buyer (AgentCore)
    participant P as PriceCrow
    participant N as ntfy
    participant U as User
    L->>A: press
    A->>A: decide_press → Order pressed
    A->>B: start search(query, unit, prime_only, max_price)
    B->>P: GET /search?keywords=…&unit_type=…
    B->>B: parse cards, act_get Attributes
    B-->>A: Listings (polled job)
    A->>A: quoted → pick() → spend check → awaiting_approval
    A->>N: "<button>: <title> is $X (Y¢/fl oz)…" + Open / Bought it / Skip
    U->>U: opens Go_Link, buys on Amazon
    U->>N: Bought it
    N-->>A: reply (stream)
    A->>A: verify token → placed
```

## Components and Interfaces

### Package layout (changes only)

```
src/ghostshopper/
├── rules/
│   ├── decisions.py   # decide_press, decide_spend (decide_quote/decide_substitute removed)
│   ├── filters.py     # NEW: evaluate(listing, rules) -> Verdict; pick(listings, rules) -> PickResult
│   └── state_machine.py  # 7 allowed pairs
├── buyer/
│   ├── schemas.py     # BuyerRequest(search), Listing, Attributes, SearchResult, JobStatus
│   ├── client.py      # unchanged contract (start/poll), action "search"
│   └── runtime/
│       ├── pricecrow.py   # NEW: search_url(), parse_results(html), is_site_block(html, status)
│       ├── flows.py       # run_search (quote/substitute/purchase removed)
│       ├── session.py     # no profile; same UA keeper, gate, request listener
│       ├── jobs.py        # no verification wait, no profile save
│       └── guards.py      # REMOVED (Amazon page guard no longer needed)
├── notifier/messages.py   # pick_payload with view + 2 http actions
└── config/models.py       # ButtonConfig with query/unit/Filter_Rules; decision_minutes; no dry_run
```

Import boundaries are unchanged: `rules/` imports only `common/`; only `buyer/runtime/` imports `nova_act`, `playwright`, or `bedrock_agentcore`.

### Listener, CLI, ntfy stream

Unchanged from revision 1 (capture filter, classifier, debounce, delivery queue, pcap mode, `undash setup`, `undash discover`, outbound JSON stream with backoff and resume).

### Buyer search flow (`buyer/runtime/flows.py`, `pricecrow.py`)

One job per Order (`job_id = <order_id>-search`), started and polled through the existing asynchronous job pattern.

1. Start an AgentCore Browser session on `aws.browser.v1` (no profile). Start the UA keeper, attach Nova Act over CDP, run the user agent gate. No navigation happens before the gate passes.
2. Build the URL: `https://pricecrow.com/search?keywords=<query>&unit_type=<Unit>` plus `prime_only=1` and `max_price=<n>` when configured. `<Unit>` is one of PriceCrow's display values (`Count`, `Pounds`, `Ounces`, `Kilograms`, `Grams`, `Milligrams`, `Fluid Ounces`, `Gallons`, `Liters`, `Milliliters`, `Cups`, `Quarts`, `Pints`). The host is fixed; the Buyer refuses any other host.
3. Navigate once with `nova.go_to_url`. A route guard (Playwright `context.route`) aborts any request whose host ends in an Amazon retail domain or whose path starts with `/go/` on pricecrow.com, and records it. The page itself loads images from `m.media-amazon.com`; image requests are allowed because they are part of rendering PriceCrow's page, not requests to Amazon's store. **Verify** during implementation that aborting them is not needed.
4. `is_site_block(status, html)`: true for a non-200 document, a page title or body that indicates a challenge (`captcha`, `verify you are human`, `access denied`, `cf-challenge`), or a page with no result card and no PriceCrow "no results" text. On a block the job fails with `site_blocked`. No retry, no further interaction.
5. `parse_results(html)` (stdlib `html.parser`): one `CardData` per `<article data-title-filter-target="card">`: `asin` from `data-amazon-click-asin` (`^[A-Z0-9]{10}$`), `rank` from `data-amazon-click-rank`, `title` from `data-title`, unit price (text like `6.63¢` or `$0.13`, converted to dollars), unit label (`per fluid ounce`), price (`$5.97`), quantity (`90 fluid ounces`), `prime` (card text contains `Prime`), `price_as_of` text, `go_path` from the first `href` matching `^/go/[A-Z0-9]{10}(\?s=\d+)?$`. Cards that fail any field are dropped and counted.
6. Attributes: one `act_get` on the same page, schema `list[AttributeRow]` keyed by rank: `brand`, `is_refill`, `is_commercial` (commercial, bulk, bucket, food-service sizes), `pack_count`, `scent`. The prompt lists the ranks and titles from step 5 so the model labels exactly those cards; it reads, it does not click. Rows for unknown ranks are dropped. If `act_get` fails or does not match the schema, Attributes are `None` and the job still succeeds.
7. Return `SearchResult(listings, dropped_cards, page_url)` and stop the session.

The prompt preamble stays: the actor is an automated agent, never enters credentials, answers truthfully if asked whether it is human.

### Filter rules (`rules/filters.py`)

Pure functions over `ListingLike` and `FilterRulesLike` protocols (so `rules/` imports nothing outside `common/`).

Evaluation order (the first failing rule is recorded):

| Rule | Passes when |
|---|---|
| `prime_only` | `listing.prime` |
| `max_price` | `price <= max_price` |
| `max_unit_price` | `unit_price <= max_unit_price` |
| `min_quantity` / `max_quantity` | quantity within bounds (in the Button's unit) |
| `require_brand` | brand Attribute equals it (case-insensitive), or, if brand is unknown, the title contains it as a whole word |
| `require_words` | every word appears in the title (case-insensitive, whole words) |
| `exclude_words` | no word appears in the title |
| `allow_refill: false` | `is_refill is False` (unknown fails) |
| `allow_commercial: false` | `is_commercial is False` (unknown fails) |

`pick(listings, rules)` returns `PickResult(pick | None, verdicts)` where the pick minimizes `(unit_price, price, rank)` over eligible listings. Money is `Decimal`.

### Order flow (`agent/orchestrator.py`)

| Step | Action |
|---|---|
| Press | `decide_press` (unchanged precedence: unconfigured, in flight, cooldown). Accept creates `pressed`. |
| Search | Start the `search` job, poll every 5 s, tolerate 6 consecutive poll errors, job limit 180 s. |
| Result | Invalid or wrong-typed result → `failed/invalid_listings`. `site_blocked`, `user_agent_unverified` → `failed` with that reason. Unavailable, poll errors, or job limit → `failed/buyer_unavailable`. Valid → store Listings and verdicts, `quoted`. |
| Pick | `pick()`. None → `failed/no_match`, notice with the count and the most common first-failed rule. |
| Spend | In one `BEGIN IMMEDIATE` transaction: spend today (placed Orders' Pick prices) + Pick price ≤ cap → create Reply_Token, `awaiting_approval`; else `failed/spend_cap`. |
| Notify | Pick notification (below). |
| Reply | bought → `placed` (Pick price is spent, Cooldown starts); skip → `denied/user_skipped`; no reply by `expires_at` → `expired/decision_timeout` (sweeper every 5 s). |

### State machine

```python
ALLOWED = {
  (pressed, quoted), (pressed, failed),
  (quoted, awaiting_approval), (quoted, failed),
  (awaiting_approval, placed), (awaiting_approval, denied), (awaiting_approval, expired),
}
TERMINAL = {placed, denied, expired, failed}
IN_FLIGHT = {pressed, quoted, awaiting_approval}
```

Restart recovery: `pressed`, `quoted` → `failed/interrupted` (notify). `awaiting_approval` kept with its original `expires_at`.

### Notifier

Pick notification, JSON publish to the server root:

```json
{
  "topic": "<notification_topic>",
  "title": "Dish soap",
  "message": "Dish soap: Dawn Ultra Refill 67oz is $8.94 (13.3¢ per fluid ounce), Prime, price as of Nov 28, 12:17 PM ET. Amazon's price at checkout applies.",
  "click": "https://pricecrow.com/go/B0…?s=461545",
  "actions": [
    {"action": "view", "label": "Open", "url": "https://pricecrow.com/go/B0…?s=461545", "clear": false},
    {"action": "http", "label": "Bought it", "url": "<ntfy_url>/<reply_topic>", "method": "POST",
     "headers": {"Authorization": "Bearer <token>"}, "body": "{\"order_id\":\"…\",\"token\":\"…\",\"decision\":\"bought\"}", "clear": true},
    {"action": "http", "label": "Skip", "…": "same with \"decision\":\"skip\""}
  ]
}
```

ntfy allows three actions per notification; this uses all three. Unit prices under $1 render in cents with one decimal (`13.3¢`), otherwise in dollars.

Reply tokens: unchanged mechanism (256-bit, SHA-256 stored, single use, bound to the Order). `expires_at = created_at + decision_minutes`. Rejection reasons: `unknown`, `used`, `expired`, `order_mismatch`, `bad_decision`, `order_not_awaiting`.

### Status_Page

Adds per Order: Pick title, price, unit price, Go_Link (as a link with `rel="noopener noreferrer"`), and for the latest Order of each Button a collapsible table of checked Listings with unit price and verdict. Values are still rendered with `textContent`; the Go_Link `href` is set only if it matches `^https://pricecrow\.com/go/[A-Z0-9]{10}(\?s=\d+)?$`.

### Configuration

```yaml
daily_spend_cap: 40.00
decision_minutes: 60
ntfy: {url: …, notification_topic: …, reply_topic: …}
buyer: {region: us-east-1, runtime_arn: …, endpoint_name: ghostshopper_live}
buttons:
  "ac:63:be:12:34:56":
    name: Dish soap
    query: dawn dish soap
    unit: Fluid Ounces
    cooldown_days: 14
    filters:
      require_brand: Dawn
      exclude_words: [commercial, bucket, pro]
      allow_commercial: false
      min_quantity: 30
      max_quantity: 120
      max_unit_price: 0.15
      prime_only: true
      max_price: 20.00
```

`extra="forbid"` still rejects unknown keys (including the removed `dry_run`, `asin`, `max_price` at button level, `allow_substitutes`), and the error names each one.

## Data Models

Changes to SQLite (a new database file is created; the revision 1 schema had no production data):

```
orders(id, mac, button_name, query, unit,
       pick_asin NULL, pick_title NULL, pick_price_cents NULL, pick_unit_price_micros NULL,
       pick_prime NULL, pick_price_as_of NULL, pick_go_path NULL,
       state, reason NULL, created_at, updated_at, placed_at NULL)
listings(order_id, rank, asin, title, price_cents, quantity_milli, unit_price_micros, prime,
         price_as_of, go_path, brand NULL, is_refill NULL, is_commercial NULL, pack_count NULL,
         scent NULL, eligible, failed_rule NULL, PRIMARY KEY(order_id, rank))
```

`press_log`, `order_history`, `approvals` (now Reply_Tokens), `meta` are unchanged. Unit prices are stored in micro-dollars because PriceCrow shows sub-cent precision (6.63¢).

Reason codes for `failed`: `invalid_listings`, `site_blocked`, `user_agent_unverified`, `buyer_unavailable`, `no_match`, `spend_cap`, `interrupted`. `denied`: `user_skipped`. `expired`: `decision_timeout`.

Wire schemas (`buyer/schemas.py`):

```python
class BuyerRequest(BaseModel):   # action: "search" | "status"
    order_id: str; job_id: str | None; query: str | None; unit: PriceCrowUnit | None
    prime_only: bool = False; max_price: Decimal | None; user_agent: str

class Attributes(BaseModel):
    brand: str | None; is_refill: bool | None; is_commercial: bool | None
    pack_count: int | None; scent: str | None

class Listing(BaseModel):
    rank: int; asin: str; title: str; price: Decimal; quantity: Decimal; unit_label: str
    unit_price: Decimal; prime: bool; price_as_of: str; go_path: str; attributes: Attributes | None

class SearchResult(BaseModel):
    listings: list[Listing]; dropped_cards: int; page_url: str

class JobStatus(BaseModel):
    job_id; state: "running" | "succeeded" | "failed"; result: SearchResult | None
    error_code: "invalid_listings" | "site_blocked" | "user_agent_unverified" | None
```

## Infrastructure (CDK)

Changes to the revision 1 stack:

- Remove `CfnBrowserProfile`, the profile ARN from the Buyer role, the `SaveBrowserSessionProfile` statement, and the `BROWSER_PROFILE_ID` variable.
- The Buyer role keeps `StartBrowserSession`, `StopBrowserSession`, `GetBrowserSession`, `ConnectBrowserAutomationStream` on `aws.browser.v1` only.
- The Invoke user is unchanged (one statement, runtime and `ghostshopper_live` endpoint ARNs).

Steps the stack cannot perform: storing the Nova Act key, creating Invoke_Credential access keys, ntfy topics and token, router and button setup. The Amazon login step no longer exists.

`infra/tools/login_session.py` is removed. `infra/tools/live_viewer.py` stays as a debugging aid for watching a Buyer session.

## Error Handling

| Condition | Handling |
|---|---|
| PriceCrow non-200, challenge, or empty page | `failed/site_blocked`, notify, no retry |
| Card markup changed (no parseable card but cards present) | `failed/invalid_listings`, notify; README explains |
| `act_get` for Attributes fails | Continue with Attributes `None`; `allow_refill`/`allow_commercial: false` rules fail closed |
| No eligible Listing | `failed/no_match`, notify with count and top reason |
| Request to Amazon store or `/go/` attempted by the page or model | Aborted by the route guard, logged; the job continues |
| Others | As revision 1 (ntfy retries, illegal transitions, restart recovery, lock timeout) |

## Correctness Properties

Kept from revision 1 with the same numbers: 1 Press classification, 2 Press delivery retry schedule, 3 Debounce, 4 Press decision precedence, 9 State machine (now 7 pairs), 10 Transition persistence and restart recovery, 11 Reply token lifecycle (bought → placed, skip → denied, window = decision_minutes), 12 Invalid reply rejection, 13 Reply expiry, 15 Terminal-state notification, 16 ntfy reconnect backoff and resume, 19 User agent on every outbound request, 20 User agent gate, 23 Secret non-disclosure, 24 Status page content, 25 Config validation, 26 MAC normalization, 27 Setup request encoding, 28 Discovery listing, 29 Browser session cleanup.

Removed: 5 Quote decision, 6 Substitute decision, 7 Purchase ASIN selection, 18 Dry-run handling, 21 Reverification detection, 22 Quote schema validation.

New and changed:

### Property 30: Filter evaluation

For any Listing and any Filter_Rules, `evaluate` marks the Listing eligible if and only if it passes every configured rule in the table, and when it is ineligible the recorded rule is the first failing one in table order. Unknown Attributes fail `allow_refill: false` and `allow_commercial: false` and fall back to the title for `require_brand`.

**Validates: Requirements 5.1, 5.2, 5.3, 5.6**

### Property 31: Pick selection

For any list of Listings and Filter_Rules, `pick` returns None exactly when no Listing is eligible, and otherwise the eligible Listing that minimizes (unit price, price, rank). The result does not depend on input order.

**Validates: Requirements 5.4, 5.5**

### Property 32: PriceCrow parsing

For any results page built from card fragments with valid and invalid fields, `parse_results` returns exactly the valid cards with their values (unit prices in ¢ and $ forms converted to dollars), and every returned `go_path` matches `^/go/[A-Z0-9]{10}(\?s=\d+)?$`. For any page that is a challenge, a non-200 response, or has no cards and no "no results" text, `is_site_block` is true.

**Validates: Requirements 4.3, 4.4, 4.5, 4.7, 20.6**

### Property 33: No Amazon store requests

For any URL, the route guard blocks it if and only if its host is an Amazon retail domain (amazon.com and its subdomains other than `m.media-amazon.com` images) or it is a `/go/` path on pricecrow.com; the search URL builder only ever produces `https://pricecrow.com/search?…`.

**Validates: Requirements 4.6, 11.1, 13.2**

### Property 34: Pick notification

For any Pick and Reply_Token, the notification text contains the button name, title, price, unit price with unit, and price-as-of text, names Prime only when the Pick is Prime, has exactly the actions Open (view, Go_Link) then Bought it then Skip, and the two http bodies decode to the order_id, token, and decision bought / skip.

**Validates: Requirements 6.2, 6.3, 6.4, 6.5**

### Property 35: Spend cap on pick

For any history of placed and non-placed Orders, Pick prices, and cap, the Order moves to `awaiting_approval` if and only if today's placed Pick prices plus the new Pick price do not exceed the cap; otherwise it fails with `spend_cap`.

**Validates: Requirements 9.1, 9.2, 9.3, 9.4**

### Property 17 (revised): Buyer result mapping

For any scripted Buyer outcome (valid SearchResult, each error code, BuyerUnavailable, poll errors beyond tolerance, job past its limit), the Order ends in the state and reason of the Order flow table and exactly one notification is sent for every failure.

**Validates: Requirements 4.7, 4.8, 4.9, 12.5, 15.4**

## Testing Strategy

- Property tests (Hypothesis, at least 100 examples) for 1–4, 9–13, 15–17, 19, 20, 23–35.
- PriceCrow parsing tests run against a **synthetic** fixture `tests/fixtures/pricecrow_results.html` that reproduces the card structure observed on 2026-11-28 (no copied page content), plus generated card fragments for Property 32.
- Buyer flow tests use a fake driver (`page_html`, `act_get`, route events). No network, no `nova_act` import.
- Orchestrator tests use `FakeWorkflowClient` with `SearchResult` scripts.
- The live checks that need AWS stay manual: Nova Act half of spike 3 (UA with Nova Act attached), and a first live search against PriceCrow from the deployed runtime.

## Migration from revision 1

| Area | Action |
|---|---|
| `rules/decisions.py` | Remove `decide_quote`, `decide_substitute`; keep `decide_press`, `decide_spend`. |
| `rules/state_machine.py` | Remove `approved`, `ordering`; 7 pairs. |
| `config/models.py` | New `ButtonConfig` (query, unit, filters), `decision_minutes`; remove `dry_run`, `asin`, `quantity`, `max_price`, `allow_substitutes`. |
| `buyer/` | New schemas; runtime flows → `run_search`; remove guards, profile, verification wait. |
| `agent/` | Store schema, orchestrator flow, approvals window, startup recovery, status page view. |
| `notifier/` | Pick payload; final texts for new reasons. |
| `infra/` | Remove profile and login tool; keep viewer. |
| Tests, README, `config.example.yaml` | Update to the new flow. |

## Implementation notes from the live checks (2026-11-29)

These change the revision 2 design where they conflict; the code follows them.

- **One CDP connection per browser session.** AgentCore refuses a second automation client with HTTP 429, so the separate user agent keeper connection was removed. The override uses Nova Act's Playwright connection: `Emulation.setUserAgentOverride` through a page CDP session before the first navigation, the same on every new page, and the route guard sets the `user-agent` header on any request that still lacks the token.
- **User agent check after routing.** The fail-closed check runs on `requestfinished`/`requestfailed`. A request the route guard saw had its header set by it; a request the guard never saw must carry the token. Requests to private, loopback or link-local IP addresses (AgentCore infrastructure such as `http://192.168.101.1:8082/sign`) are exempt; hostnames never are.
- **Stray tabs.** The managed browser opens with a New Tab page that sends Google background requests; the Buyer closes every page except Nova Act's before navigating.
- **Node.js runtime library.** The AgentCore Python runtime lacks `libatomic.so.1`. The zip ships it (Debian 12 `libatomic1`, pinned SHA-256) and Node starts through a `/tmp` wrapper set via `PLAYWRIGHT_NODEJS_PATH` that adds `ghostshopper_libs/` to `LD_LIBRARY_PATH` for Node only.
- **Attributes schema.** Nova Act rejected the Pydantic-generated schema (`ActBadRequestError`). The schema is now flat and plain-typed: `is_refill`/`is_commercial` as `yes`/`no`/`unknown`, `""` and `0` for unknown text and pack count. Rows are validated one by one.
- **Brand rule.** A known brand passes when it contains the required brand as whole words ("Dawn Ultra" is Dawn; "Dawnstar" is not).
- **Unit prices.** PriceCrow rounds unit prices of 10¢ and up to whole cents; the parser uses price ÷ quantity when it agrees with the shown value within rounding.
- **Empty results.** PriceCrow pages always contain hidden "No results" text, so a page with the search box and no cards is an empty result (no_match), and a page without the search box is a Site_Block.

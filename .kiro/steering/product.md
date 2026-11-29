# Product: GhostShopper

GhostShopper revives retired Amazon Dash buttons. A physical button press becomes a price-per-unit lookup on PriceCrow (pricecrow.com), a deterministic pick of the best-value listing that passes the button's filter rules, and a phone notification with a link to it on Amazon. The user buys on Amazon themselves and taps **Bought it** or **Skip**.

## Who it is for

A home user with old Dash buttons, a Raspberry Pi, and an AWS account.

## Core flow

1. A Raspberry Pi sniffs ARP/DHCP traffic and detects a button press.
2. The agent service applies plain-Python press rules (in flight, cooldown).
3. A cloud Buyer (Nova Act on AWS AgentCore Runtime with AgentCore Browser) opens one PriceCrow results page for the button's query and unit and returns the listings; Nova Act tags each listing's brand, refill, commercial size, pack count, and scent.
4. Plain-Python filter rules pick the cheapest listing per unit that passes; the spend cap is checked.
5. The user receives an ntfy notification: "<button>: <title> is $X (Y¢ per unit), price as of <time>." with **Open** (PriceCrow `/go/` link to Amazon), **Bought it**, and **Skip**. No reply within `decision_minutes` (default 60) expires the pick.

## Principles

- Rules are code, not model output. The model reads and labels; it never decides.
- A human makes every Amazon interaction. GhostShopper never automates amazon.com: Amazon blocks the AgentCore Browser (HTTP 503, also with Web Bot Auth) and its Agent Policy forbids circumventing that.
- GhostShopper holds no Amazon login, cookie, or card.
- GhostShopper identifies itself on every website request (`Agent/ghostshopper`). It does not solve CAPTCHAs, imitate human timing, or request PriceCrow's `/go/` links (robots.txt). It loads one PriceCrow page per press.
- The user opens PriceCrow's own `/go/` link so PriceCrow is credited through Amazon Associates.
- The home network accepts no inbound connections. ntfy replies arrive over an outbound stream.

## Out of scope

- Any automated request to amazon.com, mock stores, S3 static sites.
- Any x86 host or local Chrome/Playwright on the Pi.
- Multi-retailer comparison and price history.

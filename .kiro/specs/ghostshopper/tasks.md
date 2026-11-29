# Implementation Plan: GhostShopper

## Overview

Revision 2 (2026-11-28) replaces the Amazon buyer with a PriceCrow price scout and a human purchase (see requirements.md, Introduction). Work completed in revision 1 that still applies is listed first and stays checked. The revision 2 tasks follow the "Migration from revision 1" table in design.md.

Python 3.10+ on the Pi, Python 3.13 in the Buyer runtime. Tests run without network, AWS credentials, or a Nova Act key.

## Completed in revision 1 (still valid)

- [x] 1. Spike 1: user agent over CDP (passed: first page, popup, new tab)
- [x] 2. Checkpoint - Spike 1 gate
- [x] 3. Project scaffold and `common` (user agent, clock, money, MAC, redaction)
- [x] 6. Config loader mechanics (strict models, error listing, duplicate MACs)
- [x] 9. SQLite store mechanics, atomic spend step, reply tokens, restart recovery, sweeper
- [x] 10. Notifier publishing with retries, reply parser, ntfy stream with backoff and resume
- [x] 11. Buyer runtime base: job runner, entry point, Secrets Manager bootstrap, UA keeper and gate, request listener, session cleanup
- [x] 12. CDK stack, buyer zip build, live viewer tool
- [x] 15. Agent_Service app, SSE hub, status page base, service entry point
- [x] 16. Listener: classifier, debounce, delivery, pcap mode and fixture
- [x] 17. CLI: `undash setup`, `undash discover`
- [x] 20. README (revision 1)
- [x] 21. CustomPiOS image and systemd units
- [x] 22. GitHub Action for the Pi image
- [x] Deploy: stack `GhostShopper` in us-east-1; package size check (127 MB / 421 MB)
- [x] User agent fix: browser's own user agent + `NovaAct Agent/ghostshopper`
- [x] Amazon access check: HTTP 503 with and without Web Bot Auth (results in `infra/spikes/results/`)
- [x] PriceCrow access check: HTTP 200 with result cards from the AgentCore Browser

## Revision 2 tasks

- [x] 30. Rules and state machine
  - [x] 30.1 Update `rules/state_machine.py` to the 7 allowed pairs and `IN_FLIGHT = {pressed, quoted, awaiting_approval}`
    - _Requirements: 10.1, 10.2, 10.3_
  - [x] 30.2 Remove `decide_quote` and `decide_substitute` from `rules/decisions.py`
    - _Requirements: 3.1_
  - [x] 30.3 Implement `rules/filters.py`: `evaluate`, `pick`, `PickResult`, rule order from the design table
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.6_
  - [x] 30.4 Property tests 30 (filter evaluation) and 31 (pick selection); update Property 4 and 9 tests; unit tests for each rule and tie-breaking; keep the 95% coverage gate on `rules/`
    - _Requirements: 20.1, 20.2, 20.8_

- [x] 31. Configuration
  - [x] 31.1 New `ButtonConfig` (name, query, unit as PriceCrow unit, cooldown_days, debounce_seconds, `filters`), `FilterRules` model, `decision_minutes` (default 60); remove dry_run and the Amazon fields; update `config.example.yaml`
    - _Requirements: 5.1, 17.1, 17.2, 17.4_
  - [x] 31.2 Update config tests (Property 25, 26) and add a test that the removed keys are rejected by name
    - _Requirements: 17.5_

- [x] 32. Buyer wire schemas and client
  - [x] 32.1 New `buyer/schemas.py`: `BuyerRequest` (search, status), `Attributes`, `Listing`, `SearchResult`, `JobStatus` with the new error codes
    - _Requirements: 4.3, 4.8_
  - [x] 32.2 Update `buyer/client.py` and `tests/fakes.py` for the `search` action
    - _Requirements: 12.3_

- [x] 33. Buyer runtime
  - [x] 33.1 Implement `buyer/runtime/pricecrow.py`: `search_url`, `parse_results`, `is_site_block`, `is_blocked_request`
    - _Requirements: 4.2, 4.3, 4.4, 4.5, 4.7, 11.1, 13.2_
  - [x] 33.2 Rewrite `flows.py` as `run_search`: one navigation, route guard, parse, Attributes `act_get`, merge by rank
    - _Requirements: 4.2, 4.4, 13.1, 13.3, 13.4, 13.5_
  - [x] 33.3 Simplify `session.py` and `jobs.py`: no profile, no verification wait, no profile save; remove `guards.py`
    - _Requirements: 11.2, 12.7_
  - [x] 33.4 Synthetic fixture `tests/fixtures/pricecrow_results.html`; property tests 32 and 33; flow tests with a fake driver; keep property 20 and 29 tests
    - _Requirements: 20.6_

- [x] 34. Agent_Service
  - [x] 34.1 Store: new `orders` columns and `listings` table; spend sum over Pick prices; atomic pick-to-awaiting_approval step with the spend check
    - _Requirements: 4.9, 9.1, 9.2, 9.3, 9.4_
  - [x] 34.2 Approvals: decisions bought / skip, window = `decision_minutes`, reasons as in the design
    - _Requirements: 6.6, 6.7, 6.8, 7.1–7.7_
  - [x] 34.3 Orchestrator: search job, result mapping, pick, spend, notify, replies; restart recovery for pressed and quoted
    - _Requirements: 4.1, 4.7, 4.8, 4.9, 5.5, 6.1, 6.9, 10.5, 10.6, 12.5_
  - [x] 34.4 Status page: Pick, Go_Link (validated), Listing verdict table for the latest Order per Button
    - _Requirements: 16.2, 16.5, 16.6_
  - [x] 34.5 Tests: properties 10–13, 15, 17, 24, 35; SSE latency; secret non-disclosure (23) and user agent (19) updated
    - _Requirements: 20.1, 20.3, 20.4_

- [x] 35. Notifier
  - [x] 35.1 Pick payload (Open view action + Bought it + Skip), unit price formatting, final texts for the new reasons
    - _Requirements: 6.2, 6.3, 6.4, 6.5, 6.9_
  - [x] 35.2 Property test 34
    - _Requirements: 6.2–6.5_

- [x] 36. Infrastructure
  - [x] 36.1 Remove `CfnBrowserProfile`, profile permissions, `SaveBrowserSessionProfile`, `BROWSER_PROFILE_ID`; update CDK assertion tests
    - _Requirements: 11.3, 22.3, 22.4_
  - [x] 36.2 Remove `infra/tools/login_session.py`; keep `live_viewer.py`
    - _Requirements: 11.2_
  - [x] 36.3 Rebuild the Buyer zip and redeploy; confirm runtime and endpoint READY
    - _Requirements: 12.1, 22.1_

- [x] 37. Checkpoint - Live checks (needs AWS)
  - Run the Nova Act half of spike 3 (user agent with Nova Act attached) and one live PriceCrow search through the deployed runtime with the user's identity. Report the Listings and the Pick. Ask the user if questions arise.

- [x] 38. README and docs
  - [x] 38.1 Rewrite the flow, configuration, Filter_Rules example, compliance section (why no amazon.com automation, PriceCrow credit, freshness), and remove the Amazon login and re-verification sections
    - _Requirements: 15.5, 23.1–23.7_
  - [x] 38.2 Update the README checks in `tests/test_packaging.py`
    - _Requirements: 23_

- [x] 39. Final checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

## Notes

- No automated request goes to amazon.com in any task, test, or check. Live checks against PriceCrow load one results page each.
- The Pi side needs no Amazon or browser credentials at all; it holds only the ntfy token and the Invoke_Credential.

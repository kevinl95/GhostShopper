# Tech Stack

## Languages and runtimes

- Python 3.10+ on the Pi; Python 3.13 in the Buyer runtime (AgentCore direct code, arm64).
- Pydantic v2 for config models and wire schemas.

## Components and libraries

| Component | Technology |
|---|---|
| Listener (Pi) | scapy for ARP/DHCP sniffing, pcap-file input for tests |
| Agent service (Pi) | FastAPI, SQLite (WAL), httpx for ntfy publish and the JSON stream |
| Status page | Served by the agent service, Server-Sent Events |
| Buyer | Nova Act SDK on AWS AgentCore Runtime, AgentCore Browser (`aws.browser.v1`, no profile); PriceCrow cards parsed with stdlib `html.parser`; Nova Act `act_get` for listing attributes |
| Notifier | ntfy (self-hosted or ntfy.sh), view + http action buttons, access-token auth |
| CLI | `undash setup`, `undash discover` |
| Config | YAML, strict Pydantic validation |
| Image | CustomPiOS arm64 image built by a GitHub Action |
| AWS provisioning | AWS CDK in Python, L1 `Cfn*` constructs (`infra/`) |
| Tests | pytest, Hypothesis (≥100 examples), pytest-socket (no network), pytest-cov |
| Lint and types | ruff, mypy (strict on `rules/` and `config/`) |

## Architecture constraints

- The Pi runs the listener and the agent service only. It holds the ntfy token and an IAM credential that can invoke one AgentCore Runtime endpoint and nothing else.
- The Buyer sends no request to Amazon store domains or PriceCrow `/go/` paths (route guard). It closes stray browser tabs and uses only Nova Act's page.
- AgentCore allows one CDP connection per browser session: everything goes through Nova Act's Playwright connection.
- The AgentCore Python runtime lacks `libatomic.so.1`; the Buyer zip ships it and Node starts through a wrapper (`PLAYWRIGHT_NODEJS_PATH`).
- Nova Act schemas must be flat and plain-typed (no `anyOf`/null, no `$ref`).
- Secrets come from environment variables or Secrets Manager. Never in config files, logs, or SQLite.
- Buyer tests use fakes of the workflow client and a synthetic PriceCrow fixture.

## Conventions

- Every website request carries a user agent containing `Agent/ghostshopper`: the browser keeps its own user agent and appends `NovaAct Agent/ghostshopper`; Pi requests send `ghostshopper/0.1 Agent/ghostshopper`. Private-IP AgentCore infrastructure requests are exempt.
- Order rules, filter rules and the state machine are pure functions with no I/O.
- Order states: pressed, quoted, awaiting_approval, placed, denied, expired, failed.

```python
USER_AGENT = "ghostshopper/0.1 Agent/ghostshopper"
# Shape of the JSON body an ntfy action button POSTs to the reply topic.
reply_body = {"order_id": "…", "token": "…", "decision": "bought"}  # or "skip"
```

## Commands

- Tests: `.venv/bin/pytest` (rules gate: `--cov=ghostshopper.rules --cov-fail-under=95`)
- Lint and types: `.venv/bin/ruff check src tests infra`, `.venv/bin/mypy src/ghostshopper`
- Buyer zip: `infra/build_buyer.sh`; deploy: `npx aws-cdk@2 deploy GhostShopper --app ".venv/bin/python app.py" -c region=us-east-1 -c account=<id>` from `infra/`
- Live check: `python infra/spikes/live_search.py --config <config.yaml>`

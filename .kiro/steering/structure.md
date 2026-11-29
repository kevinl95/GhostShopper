# Project Structure

```
GhostShopper/
├── README.md
├── pyproject.toml
├── config.example.yaml
├── src/ghostshopper/
│   ├── common/          # user agent, clock, money, MAC normalization, log redaction
│   ├── listener/        # scapy classifier, debounce, delivery queue, pcap mode
│   ├── agent/           # FastAPI app, SSE hub, SQLite store, approvals (reply tokens),
│   │                    # orchestrator, ntfy stream, startup recovery
│   ├── rules/           # press/spend decisions, filter rules + pick, state machine (no I/O)
│   ├── buyer/
│   │   ├── schemas.py   # wire models (BuyerRequest, Listing, SearchResult, JobStatus)
│   │   ├── client.py    # WorkflowClient protocol + AgentCore client (boto3)
│   │   └── runtime/     # cloud only: entry point, jobs, session (CDP, UA, route guard),
│   │                    # flows (run_search), pricecrow (URL, parsing, request policy), ua_keeper helpers
│   ├── notifier/        # ntfy publisher, pick payload, reply parser
│   ├── config/          # YAML models and loader
│   └── cli/             # `undash setup`, `undash discover`
├── infra/               # CDK stack, buyer zip build, operator tools (live viewer), spikes + results
├── image/               # CustomPiOS distro and module
├── .github/workflows/   # Pi image build (workflow_dispatch and tags v*)
├── tests/               # one test module per area; fixtures/ holds pcap and PriceCrow generators
└── .kiro/
    ├── steering/        # product.md, tech.md, structure.md
    └── specs/ghostshopper/
```

## Boundaries

- `rules/` imports only `common/`.
- Only `buyer/runtime/` imports `nova_act`, `playwright`, or `bedrock_agentcore`; the Pi never installs them.
- `agent/` uses `buyer.client` and `buyer.schemas`, never `buyer.runtime`.
- Only `listener/` imports scapy.
- Only `infra/` contains AWS resource definitions.

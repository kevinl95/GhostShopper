"""Agent user agent helpers (Requirement 15).

Revision 1 kept the override with a second, browser-level CDP connection (spike 1). AgentCore
allows only one automation connection per browser session (a second client gets HTTP 429), so
the override now goes through Nova Act's own connection in `session.py`; only these helpers
remain here.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

# Nova Act asks custom user agents to keep its `NovaAct` marker; the Agent Terms need
# `Agent/<name>`. Both go at the end of the browser's own user agent, which stays intact.
AGENT_SUFFIX = "NovaAct Agent/ghostshopper"


def verify_user_agent(observed: str | None) -> bool:
    """The fail-closed gate: true only if the observed user agent carries the Agent token."""
    return isinstance(observed, str) and "Agent/ghostshopper" in observed


def browser_user_agent(base: str) -> str:
    """The browser's own user agent with the agent markers appended (once)."""
    base = " ".join(base.split())
    if not base:
        raise ValueError("the browser reported an empty user agent")
    missing = [part for part in AGENT_SUFFIX.split() if part not in base.split()]
    return f"{base} {' '.join(missing)}" if missing else base

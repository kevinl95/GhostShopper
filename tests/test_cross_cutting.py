"""Cross-cutting: user agent everywhere (Property 19) and secret non-disclosure (Property 23)."""

from __future__ import annotations

import asyncio
import json
import logging
import string
from pathlib import Path

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from ghostshopper.agent.app import PAGE, snapshot
from ghostshopper.agent.ntfy_stream import ReplyStream
from ghostshopper.cli.setup import configure
from ghostshopper.common import AGENT_TOKEN, FakeClock, install_redaction, redact
from ghostshopper.config import dump_config
from ghostshopper.listener.classify import Candidate
from ghostshopper.listener.delivery import PressSender
from ghostshopper.notifier import NtfyPublisher
from helpers import MAC, NTFY_TOKEN, Env, done, listing, result


def test_property_19_user_agent_everywhere(tmp_path: Path) -> None:
    """Feature: ghostshopper, Property 19: User agent on every outbound request."""
    seen: list[httpx.Request] = []

    def record(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.path.endswith("/json"):
            return httpx.Response(200, content=b"")
        return httpx.Response(200, text="Serial Number: X")

    transport = httpx.MockTransport(record)
    # Listener
    PressSender(
        "http://127.0.0.1:1/internal/press",
        client=httpx.Client(transport=transport),
        sleep=lambda s: None,
    ).deliver(Candidate(MAC, 0.0))
    # Notifier
    NtfyPublisher(
        "https://ntfy.example",
        NTFY_TOKEN,
        client=httpx.Client(transport=transport),
        clock=FakeClock(),
    ).publish({"topic": "n"})
    # ntfy stream
    env = Env(tmp_path)

    async def noop(_: str) -> None:
        pass

    stream = ReplyStream(
        url="https://ntfy.example",
        reply_topic="r",
        access_token=NTFY_TOKEN,
        store=env.store,
        handler=noop,
        client_factory=lambda: httpx.AsyncClient(transport=transport),
    )
    asyncio.run(stream.run_once())
    # CLI
    configure("ssid", "pw", client=httpx.Client(transport=transport))

    assert len(seen) == 5  # the CLI reads the info page, then sends the settings
    for req in seen:
        assert AGENT_TOKEN in req.headers["user-agent"], req.url
        if req.url.host == "ntfy.example":
            assert req.headers["authorization"] == f"Bearer {NTFY_TOKEN}"


@pytest.mark.allow_secret_env
def test_workflow_client_user_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAFAKEFAKEFAKE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fake")
    from ghostshopper.buyer.client import AgentCoreWorkflowClient

    c = AgentCoreWorkflowClient(
        "arn:aws:bedrock-agentcore:us-west-2:111122223333:runtime/x",
        "ghostshopper_live",
        "us-west-2",
    )
    assert AGENT_TOKEN in c._client.meta.config.user_agent_extra
    captured: list[str] = []

    def before_send(request, **kw):  # type: ignore[no-untyped-def]
        captured.append(
            request.headers["User-Agent"].decode()
            if isinstance(request.headers["User-Agent"], bytes)
            else request.headers["User-Agent"]
        )
        return __import__("botocore.awsrequest", fromlist=["AWSResponse"]).AWSResponse(
            request.url, 200, {}, None
        )

    c._client.meta.events.register("before-send", before_send)
    try:
        c._client.invoke_agent_runtime(
            agentRuntimeArn="arn:aws:bedrock-agentcore:us-west-2:111122223333:runtime/x",
            runtimeSessionId="s" * 33,
            payload=b"{}",
        )
    except Exception:
        pass  # the empty fake response does not parse; only the header matters here
    assert captured and AGENT_TOKEN in captured[0]


alnum = st.text(string.ascii_letters + string.digits, min_size=20, max_size=30)


@pytest.mark.allow_secret_env
@given(ntfy=alnum, nova=alnum, aws_secret=alnum, aws_session=alnum, wifi=alnum)
def test_property_23_secret_non_disclosure(
    tmp_path_factory, monkeypatch, caplog, ntfy, nova, aws_secret, aws_session, wifi
) -> None:  # type: ignore[no-untyped-def]
    """Feature: ghostshopper, Property 23: Secret non-disclosure."""
    monkeypatch.setenv("NTFY_ACCESS_TOKEN", ntfy)
    monkeypatch.setenv("NOVA_ACT_API_KEY", nova)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", aws_secret)
    monkeypatch.setenv("AWS_SESSION_TOKEN", aws_session)
    tmp = tmp_path_factory.mktemp("p23")
    env = Env(tmp)
    # Use the sentinel as the ntfy token everywhere.
    env.notifier._token = ntfy
    env.notifier.publisher._token = ntfy
    caplog.clear()
    caplog.set_level(logging.DEBUG)
    install_redaction(logging.getLogger("ghostshopper"))
    approval_tokens: list[str] = []

    async def go() -> None:
        await env.orch.handle_press(MAC, env.clock.now())
        oid = env.last_order().id
        env.client.script(oid, [done(oid, result(listing(1)))])
        await env.orch.wait_idle()
        body = env.reply_body("bought")
        approval_tokens.append(json.loads(body)["token"])
        await env.orch.handle_reply_message(body)
        await env.orch.wait_idle()

    asyncio.run(go())
    seen_setup: list[httpx.Request] = []
    configure(
        "Home",
        wifi,
        client=httpx.Client(
            transport=httpx.MockTransport(
                lambda r: seen_setup.append(r) or httpx.Response(200, text="ok")
            )
        ),
    )

    token = approval_tokens[0]
    sentinels = [ntfy, nova, aws_secret, aws_session, wifi, token]
    env.store.close()
    db = b"".join(p.read_bytes() for p in tmp.glob("gs.sqlite*"))
    logs = caplog.text
    payloads = "".join(r.model_dump_json() for r in env.client.started)
    config_out = dump_config(env.config)
    page = PAGE + json.dumps(snapshot(type(env.store)(env.db, clock=env.clock), env.config))
    for s in sentinels:
        assert s.encode() not in db
        assert s not in logs
        assert s not in payloads
        assert s not in config_out
        assert s not in page
    # The allowed places: ntfy headers and the approval action body, and the setup URL.
    assert all(r.headers["authorization"] == f"Bearer {ntfy}" for r in env.ntfy.requests)
    assert token in env.reply_body("bought")
    assert wifi in str(seen_setup[-1].url)  # [0] is the info page


@pytest.mark.allow_secret_env
def test_redaction_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_ACT_API_KEY", "nova-key-value")
    assert redact("key=nova-key-value end") == "key=[REDACTED] end"
    assert redact("t=" + "A" * 43) == "t=[REDACTED]"

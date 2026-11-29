"""Agent_Service entry point (`undash-agent`)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import timedelta
from pathlib import Path

from ghostshopper.common import SystemClock, install_redaction
from ghostshopper.common.paths import DEFAULT_CONFIG, DEFAULT_DB, DEFAULT_PORT
from ghostshopper.config import ConfigError, load_config

log = logging.getLogger("ghostshopper.agent")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="undash-agent", description="GhostShopper agent service")
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--host", default="0.0.0.0", help="LAN address for the status page")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--log-level", default="INFO")
    return ap.parse_args(argv)


async def serve(args: argparse.Namespace) -> None:
    import uvicorn

    from ghostshopper.agent.app import create_app
    from ghostshopper.agent.approvals import Approvals
    from ghostshopper.agent.hub import Hub
    from ghostshopper.agent.ntfy_stream import ReplyStream
    from ghostshopper.agent.orchestrator import Orchestrator
    from ghostshopper.agent.startup import Interrupted, recover, require_env
    from ghostshopper.agent.store import Store
    from ghostshopper.buyer.client import AgentCoreWorkflowClient
    from ghostshopper.notifier import Notifier, NtfyPublisher

    config = load_config(args.config)
    token = require_env(os.environ)
    clock = SystemClock()

    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    store = Store(args.db, clock=clock)
    approvals = Approvals(store, window=timedelta(minutes=config.decision_minutes))
    publisher = NtfyPublisher(config.ntfy.url, token, clock=clock)
    notifier = Notifier(
        publisher,
        ntfy_url=config.ntfy.url,
        notification_topic=config.ntfy.notification_topic,
        reply_topic=config.ntfy.reply_topic,
        access_token=token,
    )

    def notify_interrupted(item: Interrupted) -> None:
        notifier.final(item.order.button_name, item.order.state.value, item.order.reason)

    recovery = recover(store, notify_interrupted)
    log.info(
        "startup: %d interrupted orders failed, %d awaiting approval kept",
        len(recovery.failed),
        len(recovery.kept_awaiting),
    )

    client = AgentCoreWorkflowClient(
        config.buyer.runtime_arn, config.buyer.endpoint_name, config.buyer.region, clock=clock
    )
    hub = Hub()
    orchestrator = Orchestrator(
        config=config,
        store=store,
        approvals=approvals,
        client=client,
        notifier=notifier,
        hub=hub,
    )
    stream = ReplyStream(
        url=config.ntfy.url,
        reply_topic=config.ntfy.reply_topic,
        access_token=token,
        store=store,
        handler=orchestrator.handle_reply_message,
    )
    app = create_app(config=config, store=store, orchestrator=orchestrator, hub=hub)
    server = uvicorn.Server(
        uvicorn.Config(app, host=args.host, port=args.port, log_level="warning", access_log=False)
    )
    background = [
        asyncio.create_task(stream.run(), name="ntfy-stream"),
        asyncio.create_task(approvals.run_sweeper(orchestrator.on_expired), name="expiry-sweeper"),
    ]
    try:
        await server.serve()
    finally:
        for task in background:
            task.cancel()
        await asyncio.gather(*background, return_exceptions=True)
        store.close()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=args.log_level.upper(), format="%(levelname)s %(name)s: %(message)s")
    install_redaction()
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        asyncio.run(serve(args))
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())

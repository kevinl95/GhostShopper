"""Listener entry point (`undash-listener`).

Live mode sniffs the interface with the capture filter (needs CAP_NET_RAW). `--pcap FILE`
replays a capture instead, drains the delivery queue, and exits 0.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Callable, Iterable
from typing import Any

from ghostshopper.common import install_redaction
from ghostshopper.common.paths import DEFAULT_CONFIG, DEFAULT_PORT
from ghostshopper.config import ConfigError, load_config
from ghostshopper.listener.classify import (
    CAPTURE_FILTER,
    DEFAULT_DEBOUNCE,
    Candidate,
    Debouncer,
    classify,
)
from ghostshopper.listener.delivery import PressSender

log = logging.getLogger("ghostshopper.listener")


def make_handler(
    debouncer: Debouncer, submit: Callable[[Candidate], None]
) -> Callable[[Any], None]:
    def handle(packet: Any) -> None:
        c = classify(packet)
        if c is None:
            return
        if debouncer.accept(c.mac, c.time):
            log.info("press from %s", c.mac)
            submit(c)
        else:
            log.debug("debounced packet from %s", c.mac)

    return handle


def replay(packets: Iterable[Any], debouncer: Debouncer) -> list[Candidate]:
    """Classify and debounce packets; return accepted presses (used by pcap mode and tests)."""
    accepted: list[Candidate] = []
    handle = make_handler(debouncer, accepted.append)
    for p in packets:
        handle(p)
    return accepted


def debouncer_from_config(path: str | None) -> Debouncer:
    if not path:
        return Debouncer(DEFAULT_DEBOUNCE)
    config = load_config(path)
    windows = {
        mac: float(b.debounce_seconds)
        for mac, b in config.buttons.items()
        if b.debounce_seconds is not None
    }
    return Debouncer(DEFAULT_DEBOUNCE, windows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="undash-listener", description="Detect Dash button presses")
    ap.add_argument("--config", default=DEFAULT_CONFIG, help="for per-button debounce_seconds")
    ap.add_argument("--iface", default=None, help="interface to sniff (default: scapy's choice)")
    ap.add_argument("--pcap", default=None, help="read packets from this capture file")
    ap.add_argument("--agent-port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--log-level", default="INFO")
    args = ap.parse_args(argv)
    logging.basicConfig(level=args.log_level.upper(), format="%(levelname)s %(name)s: %(message)s")
    install_redaction()
    logging.getLogger("httpx").setLevel(logging.WARNING)

    try:
        debouncer = debouncer_from_config(args.config)
    except ConfigError as exc:
        if args.pcap:  # tests and discovery replays may run without a config file
            log.warning("config not loaded, using the default debounce: %s", exc.errors[0])
            debouncer = Debouncer(DEFAULT_DEBOUNCE)
        else:
            print(exc, file=sys.stderr)
            return 2

    sender = PressSender(f"http://127.0.0.1:{args.agent_port}/internal/press").start()
    handle = make_handler(debouncer, sender.submit)

    if args.pcap:
        from scapy.utils import PcapReader

        try:
            with PcapReader(args.pcap) as reader:
                for packet in reader:
                    handle(packet)
        except (OSError, EOFError) as exc:
            print(f"cannot read {args.pcap}: {exc}", file=sys.stderr)
            sender.drain()
            return 1
        sender.drain()
        log.info("pcap done: %d delivered, %d dropped", sender.delivered, sender.dropped)
        return 0

    from scapy.sendrecv import sniff

    log.info("sniffing %s with filter %r", args.iface or "default interface", CAPTURE_FILTER)
    try:
        sniff(iface=args.iface, filter=CAPTURE_FILTER, prn=handle, store=False)
    except KeyboardInterrupt:
        pass
    except PermissionError:
        print("sniffing needs CAP_NET_RAW (run via the systemd unit or as root)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

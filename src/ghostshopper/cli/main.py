"""`undash` command line: `setup` and `discover`."""

from __future__ import annotations

import argparse
import getpass
import sys
from datetime import datetime

from ghostshopper.common.paths import DEFAULT_CONFIG, DEFAULT_DB


def cmd_setup(args: argparse.Namespace) -> int:
    from ghostshopper.cli.setup import Unreachable, configure

    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass(f"Wi-Fi password for {args.ssid}: ")
    try:
        info = configure(args.ssid, password)
    except Unreachable as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        password = ""  # drop the reference
    print(f"Sent Wi-Fi settings for {args.ssid!r} to the button.")
    for line in info.lines():
        print(line)
    if info.mac:
        print("Add this MAC under `buttons:` in config.yaml.")
    return 0


def configured_macs(path: str) -> set[str]:
    from ghostshopper.config import ConfigError, load_config

    try:
        return set(load_config(path).buttons)
    except ConfigError as exc:
        print(f"warning: config not loaded, showing all unconfigured presses ({exc.errors[0]})",
              file=sys.stderr)  # fmt: skip
        return set()


def discover_from_pcap(path: str, known: set[str]) -> list[tuple[str, int, datetime]]:
    from scapy.utils import PcapReader

    from ghostshopper.listener.classify import Debouncer
    from ghostshopper.listener.main import replay

    with PcapReader(path) as reader:
        presses = replay(reader, Debouncer())
    seen: dict[str, tuple[int, datetime]] = {}
    for c in presses:
        if c.mac in known:
            continue
        n, latest = seen.get(c.mac, (0, c.at))
        seen[c.mac] = (n + 1, max(latest, c.at))
    return sorted(((m, n, t) for m, (n, t) in seen.items()), key=lambda r: r[2], reverse=True)


def discover_from_db(path: str, known: set[str]) -> list[tuple[str, int, datetime]]:
    from pathlib import Path

    from ghostshopper.agent.store import Store

    if not Path(path).exists():
        return []
    store = Store(path)
    try:
        return [r for r in store.unconfigured_presses() if r[0] not in known]
    finally:
        store.close()


def cmd_discover(args: argparse.Namespace) -> int:
    known = configured_macs(args.config)
    try:
        rows = (
            discover_from_pcap(args.pcap, known) if args.pcap else discover_from_db(args.db, known)
        )
    except (OSError, EOFError) as exc:
        print(f"cannot read {args.pcap or args.db}: {exc}", file=sys.stderr)
        return 1
    if not rows:
        print("No unconfigured buttons were seen.")
        return 0
    print(f"{'MAC':<19}{'presses':>8}  last press")
    for mac, count, latest in rows:
        print(f"{mac:<19}{count:>8}  {latest.astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="undash", description="GhostShopper Dash button tools")
    sub = ap.add_subparsers(dest="command", required=True)

    s = sub.add_parser("setup", help="join a button to Wi-Fi via its ConfigureMe access point")
    s.add_argument("--ssid", required=True)
    s.add_argument(
        "--password-stdin", action="store_true", help="read the Wi-Fi password from stdin"
    )
    s.set_defaults(func=cmd_setup)

    d = sub.add_parser("discover", help="list MACs of presses that are not in the config")
    d.add_argument("--config", default=DEFAULT_CONFIG)
    d.add_argument("--db", default=DEFAULT_DB)
    d.add_argument("--pcap", default=None, help="discover from a capture file instead")
    d.set_defaults(func=cmd_discover)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())

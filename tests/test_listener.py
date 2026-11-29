"""Listener: classification (1), delivery retries (2), debounce (3), pcap mode (16.5, 16.7)."""

from __future__ import annotations

import http.server
import json
import logging
import subprocess
import sys
import threading
from pathlib import Path

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st
from scapy.layers.dhcp import BOOTP, DHCP
from scapy.layers.inet import IP, UDP
from scapy.layers.l2 import ARP, Ether
from scapy.utils import rdpcap

from ghostshopper.listener.classify import Candidate, Debouncer, classify
from ghostshopper.listener.delivery import PressSender
from ghostshopper.listener.main import replay

FIXTURE = Path(__file__).parent / "fixtures" / "dash_press.pcap"
T0 = 1767225600.0
A, B = "ac:63:be:00:00:0a", "68:54:fd:00:00:0b"

macs = st.lists(st.integers(0, 255), min_size=6, max_size=6).map(
    lambda b: ":".join(f"{x:02x}" for x in b)
)


@st.composite
def packets(draw):  # type: ignore[no-untyped-def]
    mac = draw(macs)
    kind = draw(
        st.sampled_from(
            [
                "arp_probe",
                "arp_req",
                "arp_reply",
                "dhcp_req",
                "dhcp_disc",
                "dhcp_req_to_client",
                "dhcp_ack",
            ]
        )
    )
    t = draw(st.floats(0, 1e6))
    if kind.startswith("arp"):
        op = 2 if kind == "arp_reply" else 1
        psrc = "0.0.0.0" if kind == "arp_probe" else "192.168.1.9"
        p = Ether(src=mac) / ARP(op=op, hwsrc=mac, psrc=psrc)
    else:
        msg = {
            "dhcp_req": "request",
            "dhcp_disc": "discover",
            "dhcp_req_to_client": "request",
            "dhcp_ack": "ack",
        }[kind]
        dport = 68 if kind in ("dhcp_req_to_client", "dhcp_ack") else 67
        p = (
            Ether(src=mac)
            / IP()
            / UDP(sport=68, dport=dport)
            / BOOTP()
            / DHCP(options=[("message-type", msg), "end"])
        )
    p.time = t
    return p, mac, t, kind in ("arp_probe", "dhcp_req")


@given(packets())
def test_property_1_classification(case) -> None:  # type: ignore[no-untyped-def]
    """Feature: ghostshopper, Property 1: Press classification."""
    packet, mac, t, is_press = case
    got = classify(packet)
    if is_press:
        assert got == Candidate(mac, float(t))
    else:
        assert got is None


presses = st.lists(
    st.tuples(st.sampled_from([A, B, "11:11:11:11:11:11"]), st.floats(0, 500)), max_size=40
)


@given(seq=presses, default=st.floats(1, 60), override=st.none() | st.floats(1, 60))
def test_property_3_debounce(seq, default, override) -> None:  # type: ignore[no-untyped-def]
    """Feature: ghostshopper, Property 3: Debounce."""
    seq = sorted(seq, key=lambda x: x[1])
    windows = {} if override is None else {A: override}
    d = Debouncer(default, windows)
    accepted = [(m, t) for m, t in seq if d.accept(m, t)]
    for mac in {m for m, _ in seq}:
        w = windows.get(mac, default)
        times = [t for m, t in accepted if m == mac]
        assert all(b - a >= w for a, b in zip(times, times[1:], strict=False))
        # Same result when only this MAC's presses are fed: windows are independent.
        alone = Debouncer(default, windows)
        assert [t for m, t in seq if m == mac and alone.accept(m, t)] == times
        # Greedy rule: a press is accepted iff its window since the last accepted one passed.
        greedy: list[float] = []
        for m, t in seq:
            if m == mac and (not greedy or t - greedy[-1] >= w):
                greedy.append(t)
        assert times == greedy
    assert Debouncer().default_window == 30.0


def test_pcap_replay_with_default_window() -> None:
    got = [(c.mac, c.time - T0) for c in replay(rdpcap(str(FIXTURE)), Debouncer())]
    assert got == [(A, 0.0), (B, 5.0), (B, 40.0), (A, 45.0)]


def test_pcap_replay_with_per_mac_window() -> None:
    got = [(c.mac, c.time - T0) for c in replay(rdpcap(str(FIXTURE)), Debouncer(30, {A: 5}))]
    assert got == [(A, 0.0), (B, 5.0), (A, 10.0), (B, 40.0), (A, 45.0)]


@given(outcomes=st.lists(st.sampled_from(["ok", "500", "error"]), min_size=1, max_size=6))
def test_property_2_delivery_retry(outcomes) -> None:  # type: ignore[no-untyped-def]
    """Feature: ghostshopper, Property 2: Press delivery retry schedule."""
    calls: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        i = len(calls)
        calls.append(req)
        o = outcomes[i] if i < len(outcomes) else outcomes[-1]
        if o == "error":
            raise httpx.ConnectError("refused")
        return httpx.Response(200 if o == "ok" else 500)

    sleeps: list[float] = []
    sender = PressSender(
        "http://127.0.0.1:1/internal/press",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=sleeps.append,
    )
    c = Candidate(A, T0)
    ok = sender.deliver(c)
    first_ok = next((i for i, o in enumerate(outcomes[:4]) if o == "ok"), None)
    if first_ok is not None:
        assert ok and len(calls) == first_ok + 1
    else:
        assert not ok and len(calls) == 4 and sender.dropped == 1
    assert sleeps == [5.0] * (len(calls) - 1)
    assert all(r.headers["user-agent"].endswith("Agent/ghostshopper") for r in calls)
    body = json.loads(calls[0].content)
    assert body == {"mac": A, "pressed_at": "2026-01-01T00:00:00+00:00"}
    # The next event is still processed.
    calls.clear()
    outcomes[:] = ["ok"]
    assert sender.deliver(Candidate(B, T0))


def test_drop_is_logged(caplog) -> None:  # type: ignore[no-untyped-def]
    sender = PressSender(
        "http://x/",
        client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503))),
        sleep=lambda s: None,
    )
    with caplog.at_level(logging.WARNING):
        assert not sender.deliver(Candidate(A, T0))
    assert caplog.text.count("returned HTTP 503") == 4 and "dropped press" in caplog.text


@pytest.mark.enable_socket
def test_pcap_mode_posts_and_exits_zero() -> None:
    """Task 16.7: reading the fixture posts the expected events to loopback, then exits 0."""
    got: list[tuple[dict, str]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            got.append((body, self.headers["User-Agent"]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args: object) -> None:
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = subprocess.run(
            [
                sys.executable,
                "-m",
                "ghostshopper.listener.main",
                "--pcap",
                str(FIXTURE),
                "--config",
                "/nonexistent",
                "--agent-port",
                str(srv.server_port),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
    finally:
        srv.shutdown()
    assert r.returncode == 0, r.stderr
    assert [(b["mac"], b["pressed_at"]) for b, _ in got] == [
        (A, "2026-01-01T00:00:00+00:00"),
        (B, "2026-01-01T00:00:05+00:00"),
        (B, "2026-01-01T00:00:40+00:00"),
        (A, "2026-01-01T00:00:45+00:00"),
    ]
    assert all(ua.endswith("Agent/ghostshopper") for _, ua in got)

#!/usr/bin/env python3
"""Write `tests/fixtures/dash_press.pcap` deterministically.

Contents (timestamps relative to T0 = 2026-01-01T00:00:00Z):

Button A (ac:63:be:00:00:0a):
  press 1 at t=0: DHCP Request, then 3 ARP probes over 2 s   -> 1 accepted press
  press 2 at t=10: ARP probe (inside the 30 s window)        -> dropped
  press 3 at t=45: DHCP Request + ARP probe                  -> 1 accepted press
Button B (68:54:fd:00:00:0b):
  press 1 at t=5: 2 ARP probes                               -> 1 accepted press
  press 2 at t=40: DHCP Request                              -> 1 accepted press
Noise (never a press):
  ARP request with a real sender IP, ARP reply, DHCP Discover, DHCP ACK from the router,
  a DHCP Request sent to port 68, and a UDP packet on port 5353.

Expected with the default 30 s debounce: A at t=0 and t=45, B at t=5 and t=40.

Usage: python tests/fixtures/make_dash_pcap.py
"""

from __future__ import annotations

from pathlib import Path

from scapy.layers.dhcp import BOOTP, DHCP
from scapy.layers.inet import IP, UDP
from scapy.layers.l2 import ARP, Ether
from scapy.utils import wrpcap

T0 = 1767225600.0  # 2026-01-01T00:00:00Z
A = "ac:63:be:00:00:0a"
B = "68:54:fd:00:00:0b"
ROUTER = "00:11:22:33:44:55"
BCAST = "ff:ff:ff:ff:ff:ff"
OUT = Path(__file__).with_name("dash_press.pcap")


def mac_bytes(mac: str) -> bytes:
    return bytes.fromhex(mac.replace(":", ""))


def arp_probe(mac: str, t: float):
    p = Ether(src=mac, dst=BCAST) / ARP(op=1, hwsrc=mac, psrc="0.0.0.0", pdst="192.168.1.50")
    p.time = T0 + t
    return p


def dhcp(mac: str, t: float, msg: str, dport: int = 67, src: str | None = None):
    p = (
        Ether(src=src or mac, dst=BCAST)
        / IP(src="0.0.0.0", dst="255.255.255.255")
        / UDP(sport=68 if dport == 67 else 67, dport=dport)
        / BOOTP(chaddr=mac_bytes(mac) + b"\x00" * 10, xid=0x1234)
        / DHCP(options=[("message-type", msg), "end"])
    )
    p.time = T0 + t
    return p


def build() -> list:
    pkts = [
        dhcp(A, 0.0, "request"),
        arp_probe(A, 0.5),
        arp_probe(A, 1.2),
        arp_probe(A, 2.0),
        arp_probe(B, 5.0),
        arp_probe(B, 5.6),
        arp_probe(A, 10.0),
        dhcp(B, 40.0, "request"),
        dhcp(A, 45.0, "request"),
        arp_probe(A, 45.4),
    ]
    noise_a = Ether(src=A, dst=BCAST) / ARP(op=1, hwsrc=A, psrc="192.168.1.50", pdst="192.168.1.1")
    noise_a.time = T0 + 3.0
    reply = Ether(src=ROUTER, dst=A) / ARP(
        op=2, hwsrc=ROUTER, psrc="192.168.1.1", pdst="192.168.1.50"
    )
    reply.time = T0 + 3.1
    mdns = (
        Ether(src=B, dst="01:00:5e:00:00:fb")
        / IP(src="192.168.1.51", dst="224.0.0.251")
        / UDP(sport=5353, dport=5353)
    )
    mdns.time = T0 + 20.0
    pkts += [
        noise_a,
        reply,
        dhcp(B, 4.5, "discover"),
        dhcp(A, 0.2, "ack", dport=68, src=ROUTER),
        dhcp(B, 30.0, "request", dport=68),
        mdns,
    ]
    return sorted(pkts, key=lambda p: p.time)


if __name__ == "__main__":
    wrpcap(str(OUT), build())
    print(f"wrote {OUT}")

"""Dash press signature and debounce. The only module (with `main`) that imports scapy.

A pressed Dash button wakes, joins Wi-Fi, and sends a DHCP Request and ARP probes. Either
counts as a press candidate. No vendor OUI filter: the Agent_Service decides by config, which
also lets `undash discover` see new buttons.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

# Importing the layers registers them with scapy, so pcap files decode to Ether/ARP/DHCP.
from scapy.layers.dhcp import DHCP
from scapy.layers.inet import UDP
from scapy.layers.l2 import ARP, Ether

from ghostshopper.common import normalize_mac

CAPTURE_FILTER = "arp or (udp and (port 67 or 68))"
DEFAULT_DEBOUNCE = 30.0
DHCP_REQUEST = 3


@dataclass(frozen=True)
class Candidate:
    mac: str
    time: float  # packet timestamp, seconds since the epoch

    @property
    def at(self) -> datetime:
        return datetime.fromtimestamp(self.time, tz=timezone.utc)


_DHCP_TYPE_NAMES = {"request": DHCP_REQUEST}


def _dhcp_message_type(dhcp: Any) -> int | None:
    """Decoded packets carry the number (3); packets built in code may carry the name."""
    for opt in dhcp.options:
        if isinstance(opt, tuple) and opt and opt[0] == "message-type":
            value = opt[1]
            if isinstance(value, int):
                return value
            if isinstance(value, str):
                return _DHCP_TYPE_NAMES.get(value.lower())
            return None
    return None


def classify(packet: Any) -> Candidate | None:
    """Return a Candidate for an ARP probe (sender IP 0.0.0.0) or a DHCP Request."""
    mac: str | None = None
    if packet.haslayer(ARP):
        arp = packet[ARP]
        if arp.op == 1 and arp.psrc == "0.0.0.0":
            mac = arp.hwsrc
    elif packet.haslayer(DHCP) and packet.haslayer(UDP) and packet[UDP].dport == 67:
        if _dhcp_message_type(packet[DHCP]) == DHCP_REQUEST:
            mac = packet[Ether].src if packet.haslayer(Ether) else None
    if mac is None:
        return None
    try:
        return Candidate(normalize_mac(mac), float(packet.time))
    except ValueError:
        return None


@dataclass
class Debouncer:
    """Accept a press per MAC only after its window has passed since the last accepted one.

    Driven by packet timestamps, so a pcap replay is deterministic.
    """

    default_window: float = DEFAULT_DEBOUNCE
    windows: dict[str, float] = field(default_factory=dict)
    last_accepted: dict[str, float] = field(default_factory=dict)

    def accept(self, mac: str, t: float) -> bool:
        window = self.windows.get(mac, self.default_window)
        last = self.last_accepted.get(mac)
        if last is not None and t - last < window:
            return False
        self.last_accepted[mac] = t
        return True

"""`undash setup`: put a Dash button on Wi-Fi through its "Amazon ConfigureMe" access point.

Hold the button for about 6 seconds until the LED pulses blue, join the "Amazon ConfigureMe"
network, then run this. The button page is plain HTTP on 192.168.0.1.

The Wi-Fi password goes only into the request URL the device requires. It is never printed,
logged, or written to a file, and request logging is turned off for this call.
"""

from __future__ import annotations

import html
import json
import logging
import re
from dataclasses import dataclass
from urllib.parse import quote, urlencode

import httpx

from ghostshopper.common import USER_AGENT

BUTTON_URL = "http://192.168.0.1/"
TIMEOUT = 10.0

FIELDS = {
    "serial": ("Serial Number", r"serial(?:\s*(?:number|no\.?|#))?"),
    "mac": ("MAC Address", r"mac(?:\s*address)?"),
    "firmware": ("Firmware Version", r"firmware(?:\s*version)?"),
    "battery": ("Battery Level", r"battery(?:\s*(?:level|status))?"),
}
JSON_KEYS = {
    "serial": ("serialNumber", "serial", "dsn"),
    "mac": ("macAddress", "mac"),
    "firmware": ("firmwareVersion", "firmware", "softwareVersion"),
    "battery": ("batteryLevel", "battery"),
}


class Unreachable(Exception):
    pass


@dataclass(frozen=True)
class ButtonInfo:
    serial: str | None
    mac: str | None
    firmware: str | None
    battery: str | None

    def lines(self) -> list[str]:
        return [f"{FIELDS[k][0]}: {getattr(self, k) or 'not shown'}" for k in FIELDS]


def setup_url(ssid: str, password: str) -> str:
    """Both values are percent-encoded (spaces as %20, not +)."""
    return BUTTON_URL + "?" + urlencode({"amzn_ssid": ssid, "amzn_pw": password}, quote_via=quote)


def _text(body: str) -> str:
    body = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", body)
    body = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|td|th|h\d)>", "\n", body)
    return html.unescape(re.sub(r"<[^>]+>", " ", body))


def parse_info(body: str) -> ButtonInfo:
    """Read the four values from the device page. Tolerates JSON or label/value HTML."""
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if isinstance(data, dict):
        found = {
            k: next((str(data[j]) for j in keys if data.get(j) not in (None, "")), None)
            for k, keys in JSON_KEYS.items()
        }
        return ButtonInfo(**found)
    text = _text(body)
    found = {}
    for key, (_, label) in FIELDS.items():
        m = re.search(rf"(?im)^\s*{label}\s*[:=]?\s*([^\n]+?)\s*$", text) or re.search(
            rf"(?i)\b{label}\b\s*[:=]\s*(\S+)", text
        )
        found[key] = m.group(1).strip() if m else None
    return ButtonInfo(**found)


def configure(ssid: str, password: str, *, client: httpx.Client | None = None) -> ButtonInfo:
    for name in ("httpx", "httpcore"):  # these log request URLs at INFO/DEBUG
        logging.getLogger(name).setLevel(logging.WARNING)
    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT, headers={"User-Agent": USER_AGENT})
    try:
        resp = client.get(setup_url(ssid, password), headers={"User-Agent": USER_AGENT})
    except httpx.HTTPError:
        # Deliberately drop the exception text: it can include the URL with the password.
        raise Unreachable(
            "The ConfigureMe access point at 192.168.0.1 is unreachable. Hold the button until "
            "the LED pulses blue and join the 'Amazon ConfigureMe' Wi-Fi network first."
        ) from None
    finally:
        if own:
            client.close()
    if resp.status_code >= 400:
        raise Unreachable(f"The button answered HTTP {resp.status_code}.")
    return parse_info(resp.text)

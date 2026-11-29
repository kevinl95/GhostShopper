"""`undash` CLI: setup encoding (27), discovery listing (28), setup behavior."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from ghostshopper.agent.store import Store
from ghostshopper.cli.main import main
from ghostshopper.cli.setup import Unreachable, configure, parse_info, setup_url
from ghostshopper.common import FakeClock
from helpers import EXAMPLE, MAC

FIXTURE = Path(__file__).parent / "fixtures" / "dash_press.pcap"
tricky = st.text(
    alphabet=st.characters(codec="utf-8", exclude_categories=["Cs", "Cc"]), min_size=1, max_size=40
) | st.sampled_from(["my wifi", "a&b=c", "#hash", "pässwörd", "+plus+", "%41"])


@given(ssid=tricky, password=tricky)
def test_property_27_setup_encoding(ssid: str, password: str) -> None:
    """Feature: ghostshopper, Property 27: Setup request encoding."""
    url = setup_url(ssid, password)
    parts = urlsplit(url)
    assert (parts.scheme, parts.netloc, parts.path) == ("http", "192.168.0.1", "/")
    q = parse_qs(parts.query, keep_blank_values=True, strict_parsing=True)
    assert q == {"amzn_ssid": [ssid], "amzn_pw": [password]}
    assert " " not in url and "+" not in parts.query.replace("%2B", "")


PAGE = """<html><body><h2>Amazon Dash Button</h2>
<p>Serial Number: G030QC0123456789</p><p>MAC Address: AC:63:BE:12:34:56</p>
<p>Firmware: 60019520_US</p><p>Battery: 77</p></body></html>"""


def test_setup_prints_device_info(caplog) -> None:  # type: ignore[no-untyped-def]
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, text=PAGE)

    with caplog.at_level(logging.DEBUG):
        info = configure(
            "Home", "s3cret pw", client=httpx.Client(transport=httpx.MockTransport(handler))
        )
    assert (info.serial, info.mac, info.firmware, info.battery) == (
        "G030QC0123456789",
        "ac:63:be:12:34:56",
        "60019520_US",
        "77",
    )
    assert seen[0].headers["user-agent"].endswith("Agent/ghostshopper")
    assert "s3cret" not in caplog.text


def test_setup_reads_info_page_before_sending_settings() -> None:
    """Real Device Info page (identifiers replaced); the settings reply has no details."""
    real = (Path(__file__).parent / "fixtures" / "dash_device_info.html").read_text()
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, text="ok" if req.url.query else real)

    info = configure("Home", "pw", client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert [bool(r.url.query) for r in seen] == [False, True]
    assert info.lines() == [
        "Serial Number: G030QC0123456789",
        "MAC Address: ac:63:be:12:34:56",
        "Firmware Version: 40018220_US",
        "Battery Level: 43",
    ]


def test_setup_settings_request_failure_hides_password() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.query:
            raise httpx.ReadError(f"reset: {req.url}")
        return httpx.Response(200, text=PAGE)

    with pytest.raises(Unreachable) as e:
        configure("Home", "TOPSECRET", client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert "TOPSECRET" not in str(e.value) and "stopped answering" in str(e.value)


def test_setup_unreachable_hides_password() -> None:
    def down(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout(f"timed out: {req.url}")

    with pytest.raises(Unreachable) as e:
        configure("Home", "TOPSECRET", client=httpx.Client(transport=httpx.MockTransport(down)))
    assert "TOPSECRET" not in str(e.value) and "unreachable" in str(e.value)


def test_setup_cli_exit_code(monkeypatch, capsys) -> None:  # type: ignore[no-untyped-def]
    import ghostshopper.cli.setup as setup_mod

    def boom(*a, **k):  # type: ignore[no-untyped-def]
        raise Unreachable("The ConfigureMe access point at 192.168.0.1 is unreachable.")

    monkeypatch.setattr(setup_mod, "configure", boom)
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("pw\n"))
    assert main(["setup", "--ssid", "Home", "--password-stdin"]) == 1
    assert "unreachable" in capsys.readouterr().err


def test_parse_info_json_and_missing() -> None:
    info = parse_info(
        '{"serialNumber": "G0", "macAddress": "aa", "firmwareVersion": "1", "batteryLevel": 50}'
    )
    assert info.lines() == [
        "Serial Number: G0",
        "MAC Address: aa",
        "Firmware Version: 1",
        "Battery Level: 50",
    ]
    assert parse_info("<html>nothing</html>").lines()[0] == "Serial Number: not shown"


log_entries = st.lists(
    st.tuples(
        st.sampled_from([MAC, "11:11:11:11:11:11", "22:22:22:22:22:22"]),
        st.sampled_from(["unconfigured", "accepted", "cooldown"]),
        st.integers(0, 10_000),
    ),
    max_size=15,
)


@given(entries=log_entries)
def test_property_28_discovery(tmp_path_factory, capsys, entries) -> None:  # type: ignore[no-untyped-def]
    """Feature: ghostshopper, Property 28: Discovery listing."""
    db = tmp_path_factory.mktemp("p28") / "db"
    store = Store(db, clock=FakeClock())
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for mac, outcome, sec in entries:
        store.record_press(mac, base + timedelta(seconds=sec), outcome)  # type: ignore[arg-type]
    store.close()
    capsys.readouterr()
    assert main(["discover", "--db", str(db), "--config", str(EXAMPLE)]) == 0
    out = capsys.readouterr().out
    expected: dict[str, tuple[int, int]] = {}
    for mac, outcome, sec in entries:
        if outcome == "unconfigured" and mac != MAC:
            n, latest = expected.get(mac, (0, sec))
            expected[mac] = (n + 1, max(latest, sec))
    if not expected:
        assert out.strip() == "No unconfigured buttons were seen."
        return
    rows = {line.split()[0]: line.split() for line in out.splitlines()[1:]}
    assert set(rows) == set(expected)
    for mac, (n, latest) in expected.items():
        assert rows[mac][1] == str(n)
        shown = (base + timedelta(seconds=latest)).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        assert " ".join(rows[mac][2:4]) == shown


def test_discover_from_pcap(capsys) -> None:  # type: ignore[no-untyped-def]
    assert main(["discover", "--pcap", str(FIXTURE), "--config", str(EXAMPLE)]) == 0
    rows = {line.split()[0]: line.split()[1] for line in capsys.readouterr().out.splitlines()[1:]}
    assert rows == {"ac:63:be:00:00:0a": "2", "68:54:fd:00:00:0b": "2"}


def test_discover_missing_db(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    assert main(["discover", "--db", str(tmp_path / "none"), "--config", str(EXAMPLE)]) == 0
    assert "No unconfigured buttons were seen." in capsys.readouterr().out

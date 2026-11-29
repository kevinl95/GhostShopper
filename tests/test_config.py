"""Config models and loader (Properties 25, 26; task 6.3)."""

from __future__ import annotations

import copy
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st

from ghostshopper.common import normalize_mac
from ghostshopper.config import ConfigError, dump_config, load_config, parse_config
from helpers import EXAMPLE, MAC, base_config_dict


def test_example_loads() -> None:
    c = load_config(EXAMPLE)
    assert MAC in c.buttons and c.decision_minutes == 60
    assert c.daily_spend_cap == Decimal("40.00")
    b = c.buttons[MAC]
    assert b.unit == "Fluid Ounces" and b.filters.require_brand == "Dawn"


def test_defaults() -> None:
    d = base_config_dict()
    del d["decision_minutes"]
    del d["buttons"][MAC]["filters"]
    c = parse_config(d)
    f = c.buttons[MAC].filters
    assert c.decision_minutes == 60
    assert (f.prime_only, f.allow_refill, f.allow_commercial, f.require_words) == (
        False,
        True,
        True,
        (),
    )


@pytest.mark.parametrize("key", ["dry_run"])
def test_removed_global_keys_are_rejected_by_name(key: str) -> None:
    d = base_config_dict()
    d[key] = True
    with pytest.raises(ConfigError) as e:
        parse_config(d)
    assert any(err.startswith(key) for err in e.value.errors)


@pytest.mark.parametrize("key", ["asin", "quantity", "max_price", "allow_substitutes"])
def test_removed_button_keys_are_rejected_by_name(key: str) -> None:
    d = base_config_dict()
    d["buttons"][MAC][key] = 1
    with pytest.raises(ConfigError) as e:
        parse_config(d)
    assert any(err.endswith(f"{key}: Extra inputs are not permitted") for err in e.value.errors)


def test_unit_must_be_a_pricecrow_unit() -> None:
    d = base_config_dict()
    d["buttons"][MAC]["unit"] = "fl oz"
    with pytest.raises(ConfigError, match="unit"):
        parse_config(d)


def test_quantity_range_checked() -> None:
    d = base_config_dict()
    d["buttons"][MAC]["filters"].update(min_quantity=100, max_quantity=50)
    with pytest.raises(ConfigError, match="min_quantity"):
        parse_config(d)


@pytest.mark.parametrize("key", ["password", "api_key", "nova_act_api_key", "ntfy_token"])
def test_secret_like_keys_are_rejected(key: str) -> None:
    d = base_config_dict()
    d[key] = "x"
    with pytest.raises(ConfigError) as e:
        parse_config(d)
    assert any(err.startswith(key) for err in e.value.errors)


def test_secret_key_inside_ntfy_is_rejected() -> None:
    d = base_config_dict()
    d["ntfy"]["access_token"] = "x"
    with pytest.raises(ConfigError) as e:
        parse_config(d)
    assert any("ntfy.access_token" in err for err in e.value.errors)


def test_duplicate_mac_after_case_normalization() -> None:
    d = base_config_dict()
    d["buttons"][MAC.upper().replace(":", "-")] = d["buttons"][MAC]
    with pytest.raises(ConfigError) as e:
        parse_config(d)
    assert "duplicate" in str(e.value)


def test_duplicate_yaml_key(tmp_path: Path) -> None:
    p = tmp_path / "c.yaml"
    p.write_text(EXAMPLE.read_text() + "\ndecision_minutes: 30\n")
    with pytest.raises(ConfigError, match="duplicate key"):
        load_config(p)


def test_every_invalid_field_is_named() -> None:
    d = base_config_dict()
    d["buttons"][MAC].update(query="", unit="Bushels", cooldown_days=-1)
    d["buttons"][MAC]["filters"].update(max_price=True, max_unit_price="0.123456")
    d["daily_spend_cap"] = "lots"
    with pytest.raises(ConfigError) as e:
        parse_config(d)
    text = "\n".join(e.value.errors)
    for field in (
        "query",
        "unit",
        "cooldown_days",
        "max_price",
        "max_unit_price",
        "daily_spend_cap",
    ):
        assert field in text


def test_unreadable_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(tmp_path / "missing.yaml")


def test_topics_must_differ() -> None:
    d = base_config_dict()
    d["ntfy"]["reply_topic"] = d["ntfy"]["notification_topic"]
    with pytest.raises(ConfigError):
        parse_config(d)


# --- Property 25 -----------------------------------------------------------------------

FIELD_CASES = {
    ("buttons", "name"): (st.text(min_size=1, max_size=40).filter(str.strip), st.just("")),
    ("buttons", "query"): (st.from_regex(r"\A[a-z]{2,10}( [a-z]{2,10}){0,3}\Z"), st.just("x")),
    ("buttons", "unit"): (
        st.sampled_from(["Count", "Ounces", "Fluid Ounces", "Liters"]),
        st.sampled_from(["fl oz", "Auto", "", 3]),
    ),
    ("buttons", "cooldown_days"): (st.integers(0, 365), st.integers(-10, -1)),
    ("filters", "max_price"): (
        st.decimals(min_value="0.01", max_value=1000, places=2).map(str),
        st.just(True) | st.just("-1") | st.just("1.234"),
    ),
    ("filters", "max_unit_price"): (
        st.decimals(min_value="0.0001", max_value=5, places=4).map(str),
        st.just("0") | st.just("0.123456"),
    ),
    ("filters", "prime_only"): (st.booleans(), st.just("yes") | st.just(1)),
    ("filters", "exclude_words"): (
        st.lists(st.sampled_from(["pro", "bucket"]), max_size=2),
        st.just("pro") | st.just([""]),
    ),
    ("root", "decision_minutes"): (st.integers(5, 1440), st.integers(-5, 4)),
    ("root", "daily_spend_cap"): (
        st.decimals(min_value=0, max_value=10_000, places=2).map(str),
        st.just(-1) | st.just("x"),
    ),
}


@st.composite
def config_dicts(draw):  # type: ignore[no-untyped-def]
    d = base_config_dict()
    bad: set[str] = set()
    for (where, field), (good, invalid) in FIELD_CASES.items():
        make_bad = draw(st.booleans()) and draw(st.integers(0, 3)) == 0
        value = draw(invalid if make_bad else good)
        if make_bad:
            bad.add(field)
        target = {"buttons": d["buttons"][MAC], "filters": d["buttons"][MAC]["filters"], "root": d}[
            where
        ]
        target[field] = value
    return d, bad


@given(config_dicts())
def test_property_25_config_validation(case) -> None:  # type: ignore[no-untyped-def]
    """Feature: ghostshopper, Property 25: Config validation."""
    d, bad = case
    if not bad:
        c = parse_config(copy.deepcopy(d))
        assert parse_config(yaml.safe_load(dump_config(c))) == c
    else:
        with pytest.raises(ConfigError) as e:
            parse_config(d)
        named = {err.split(": ", 1)[0].split(".")[-1] for err in e.value.errors}
        assert bad <= named


# --- Property 26 -----------------------------------------------------------------------

hex_pairs = st.lists(
    st.text("0123456789abcdefABCDEF", min_size=2, max_size=2), min_size=6, max_size=6
)


@given(pairs=hex_pairs, sep=st.sampled_from([":", "-"]), upper=st.booleans())
def test_property_26_mac_normalization(pairs: list[str], sep: str, upper: bool) -> None:
    """Feature: ghostshopper, Property 26: MAC normalization."""
    raw = sep.join(pairs)
    raw = raw.upper() if upper else raw
    norm = normalize_mac(raw)
    assert norm == ":".join(p.lower() for p in pairs)
    assert normalize_mac(norm) == norm
    d = base_config_dict()
    d["buttons"] = {raw: d["buttons"][MAC], norm: d["buttons"][MAC]}
    if raw == norm:  # same key, so the dict holds one entry
        assert list(parse_config(d).buttons) == [norm]
    else:
        with pytest.raises(ConfigError, match="duplicate"):
            parse_config(d)

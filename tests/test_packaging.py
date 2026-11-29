"""README content (task 20.2), image workflow (task 22.2), and Pi image module checks."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text()
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "image.yml"
MODULE = ROOT / "image" / "src" / "modules" / "ghostshopper"
UNITS = MODULE / "filesystem" / "root" / "etc" / "systemd" / "system"


# --- README (Requirement 23 and friends) -----------------------------------------------


def section(title: str) -> str:
    m = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", README, re.S | re.M)
    assert m, f"missing README section: {title}"
    return m.group(1)


def test_readme_hardware_setup() -> None:
    s = section("Hardware setup")
    assert "Raspberry Pi" in s and "undash setup" in s and "same local network" in s


def test_readme_router_blocking_and_dns() -> None:
    s = section("Block the buttons from the internet")
    assert "router" in s.lower() and "1.1.1.1" in s and "Pi-hole" in s


def test_readme_environment_variables() -> None:
    s = section("Environment variables")
    for var in (
        "NOVA_ACT_API_KEY",
        "NTFY_ACCESS_TOKEN",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
    ):
        assert var in s


def test_readme_filter_rules_example() -> None:
    s = section("Configuration and filter rules")
    for rule in ("require_brand", "exclude_words", "allow_commercial", "min_quantity",
                 "max_unit_price", "prime_only", "max_price"):  # fmt: skip
        assert rule in s
    assert "lowest price per unit" in s


def test_readme_human_purchase_and_compliance() -> None:
    s = section("Agent identification and why GhostShopper does not automate Amazon")
    for needle in ("Agent/ghostshopper", "HTTP 503", "Agent Policy", "robots.txt", "/go/",
                   "navigator.userAgent", "not a human", "delays"):  # fmt: skip
        assert needle in s
    use = section("Using it")
    assert "Amazon Associates" in use and "PriceCrow" in use
    assert "24 hours" in use and "checkout is the one that applies" in use


def test_readme_risks_and_deploy() -> None:
    assert "Concurrent picks can exceed the daily spend cap" in section(
        "Security notes and known risks"
    )
    aws = section("AWS setup")
    for needle in ("aws-cdk@2 deploy", "create-access-key", "simulate-principal-policy"):
        assert needle in aws
    assert "no login" in section("Security notes and known risks")
    for gone in ("Sign in to Amazon once", "Dry run and going live", "Re-verification"):
        assert f"## {gone}" not in README and f"### {gone}" not in README


# --- workflow (Requirement 21) ---------------------------------------------------------


def workflow() -> dict[Any, Any]:
    data = yaml.safe_load(WORKFLOW_PATH.read_text())
    assert isinstance(data, dict)
    return data


def test_workflow_triggers() -> None:
    w = workflow()
    on = w.get("on", w.get(True))  # YAML 1.1 reads a bare `on` key as True
    assert set(on) == {"workflow_dispatch", "push"}
    assert on["push"] == {"tags": ["v*"]}  # no branches: ordinary pushes do not build


def test_workflow_uploads_artifact_and_releases_on_tags() -> None:
    w = workflow()
    steps = w["jobs"]["build"]["steps"]
    assert any(str(s.get("uses", "")).startswith("actions/upload-artifact") for s in steps)
    assert any("build_dist" in str(s.get("run", "")) for s in steps)
    release = w["jobs"]["release"]
    assert release["if"] == "startsWith(github.ref, 'refs/tags/v')"
    assert any("gh release upload" in str(s.get("run", "")) for s in release["steps"])


def test_workflow_passes_no_secrets_into_the_build() -> None:
    text = WORKFLOW_PATH.read_text()
    assert "secrets." not in text
    build_text = yaml.safe_dump(workflow()["jobs"]["build"])
    assert "github.token" not in build_text and "GH_TOKEN" not in build_text


# --- image module (Requirements 21.1, 21.6) --------------------------------------------


def test_units() -> None:
    listener = (UNITS / "ghostshopper-listener.service").read_text()
    agent = (UNITS / "ghostshopper-agent.service").read_text()
    assert "AmbientCapabilities=CAP_NET_RAW CAP_NET_ADMIN" in listener
    assert "User=ghostshopper" in agent and "EnvironmentFile=/etc/ghostshopper/env" in agent
    assert re.search(r"^AmbientCapabilities=$", agent, re.M)
    assert "AWS_SHARED_CREDENTIALS_FILE=/dev/null" in agent


def test_env_template_has_no_values() -> None:
    env = (MODULE / "filesystem" / "root" / "etc" / "ghostshopper" / "env").read_text()
    assignments = [line for line in env.splitlines() if line and not line.startswith("#")]
    assert assignments and all(line.endswith("=") for line in assignments)


def test_chroot_installs_pi_extra_only() -> None:
    script = (MODULE / "start_chroot_script").read_text()
    assert "[pi]" in script and "[buyer]" not in script
    assert "systemctl enable ghostshopper-agent.service" in script
    assert "systemctl enable ghostshopper-listener.service" in script
    code = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))
    for banned in ("chromium", "google-chrome", "playwright install", "nova-act"):
        assert banned not in code.lower()
    config = (ROOT / "image" / "src" / "config").read_text()
    modules = re.search(r'^export MODULES="(.*)"$', config, re.M)
    assert modules and modules.group(1) == "base(network, ghostshopper)"

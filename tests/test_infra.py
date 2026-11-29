"""CDK assertions for the Buyer stack (task 12.4). Skipped when aws-cdk-lib is not installed."""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

cdk = pytest.importorskip("aws_cdk")
from aws_cdk.assertions import Template  # noqa: E402

INFRA = Path(__file__).resolve().parents[1] / "infra"


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    sys.path.insert(0, str(INFRA))
    try:
        from ghostshopper_stack import GhostShopperStack
    finally:
        sys.path.remove(str(INFRA))
    tmp = tmp_path_factory.mktemp("cdk")
    zip_path = tmp / "buyer.zip"
    with zipfile.ZipFile(zip_path, "w") as z:
        z.writestr("main.py", "")
    app = cdk.App(outdir=str(tmp / "out"))
    stack = GhostShopperStack(
        app,
        "GhostShopper",
        buyer_zip=str(zip_path),
        env=cdk.Environment(account="111122223333", region="us-west-2"),
    )
    return Template.from_stack(stack).to_json()


def resources(t: dict[str, Any], kind: str) -> dict[str, Any]:
    return {k: v for k, v in t["Resources"].items() if v["Type"] == kind}


def statements(t: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for name, pol in resources(t, "AWS::IAM::Policy").items():
        for s in pol["Properties"]["PolicyDocument"]["Statement"]:
            out.append((name, s))
    return out


def invoke_user_statements(t: dict[str, Any]) -> list[dict[str, Any]]:
    users = set(resources(t, "AWS::IAM::User"))
    return [
        s
        for name, pol in resources(t, "AWS::IAM::Policy").items()
        for s in pol["Properties"]["PolicyDocument"]["Statement"]
        if {u["Ref"] for u in pol["Properties"].get("Users", [])} & users
    ]


def test_no_wildcard_resources(template: dict[str, Any]) -> None:
    for _, s in statements(template):
        res = s["Resource"] if isinstance(s["Resource"], list) else [s["Resource"]]
        assert "*" not in res, s


def test_invoke_identity_has_one_statement_on_two_arns(template: dict[str, Any]) -> None:
    stmts = invoke_user_statements(template)
    assert len(stmts) == 1
    s = stmts[0]
    assert s["Action"] == "bedrock-agentcore:InvokeAgentRuntime"
    assert s["Resource"] == [
        {"Fn::GetAtt": ["BuyerRuntime", "AgentRuntimeArn"]},
        {"Fn::GetAtt": ["BuyerEndpoint", "AgentRuntimeEndpointArn"]},
    ]


def test_invoke_identity_cannot_touch_browsers_or_profiles(template: dict[str, Any]) -> None:
    actions = {
        a
        for s in invoke_user_statements(template)
        for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])
    }
    assert actions == {"bedrock-agentcore:InvokeAgentRuntime"}
    assert not resources(template, "AWS::IAM::AccessKey")


def test_buyer_role_scoped_to_managed_browser(template: dict[str, Any]) -> None:
    stmts = {s.get("Sid"): s for _, s in statements(template)}
    assert stmts["BrowserSessions"]["Resource"] == (
        "arn:aws:bedrock-agentcore:us-west-2:aws:browser/aws.browser.v1"
    )
    assert "ProfileSave" not in stmts
    all_actions = {
        a
        for _, s in statements(template)
        for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])
    }
    for forbidden in (
        "bedrock-agentcore:CreateBrowserProfile",
        "bedrock-agentcore:DeleteBrowserProfile",
        "bedrock-agentcore:SaveBrowserSessionProfile",
    ):
        assert forbidden not in all_actions
    role_policies = [s for name, s in statements(template) if name.startswith("BuyerRole")]
    assert not any("InvokeAgentRuntime" in str(s["Action"]) for s in role_policies)


def test_runtime_configuration(template: dict[str, Any]) -> None:
    (rt,) = resources(template, "AWS::BedrockAgentCore::Runtime").values()
    p = rt["Properties"]
    assert p["AgentRuntimeArtifact"]["CodeConfiguration"]["Runtime"] == "PYTHON_3_13"
    assert p["LifecycleConfiguration"] == {"IdleRuntimeSessionTimeout": 300, "MaxLifetime": 3600}
    assert "AuthorizerConfiguration" not in p  # IAM (SigV4) inbound auth
    assert "BROWSER_PROFILE_ID" not in p["EnvironmentVariables"]
    (ep,) = resources(template, "AWS::BedrockAgentCore::RuntimeEndpoint").values()
    assert ep["Properties"]["Name"] == "ghostshopper_live"
    assert not resources(template, "AWS::BedrockAgentCore::BrowserProfile")
    assert set(template["Outputs"]) >= {
        "RuntimeArn",
        "EndpointName",
        "NovaActSecretArn",
        "InvokeUserName",
    }

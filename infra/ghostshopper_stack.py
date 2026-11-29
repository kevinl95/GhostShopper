"""GhostShopper Buyer infrastructure (L1 `Cfn*` constructs for AgentCore).

Creates: the Buyer code asset, a placeholder Nova Act key secret, the Buyer execution role,
the AgentCore Runtime and its `ghostshopper_live` endpoint, and an Invoke user that can call
only that runtime endpoint. It creates no access keys and no browser profile (revision 2: the
Buyer reads PriceCrow only and holds no Amazon login).
"""

from __future__ import annotations

from pathlib import Path

import aws_cdk as cdk
from aws_cdk import aws_bedrockagentcore as agentcore
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3_assets as s3_assets
from aws_cdk import aws_secretsmanager as secretsmanager
from constructs import Construct

RUNTIME_NAME = "ghostshopper_buyer"
ENDPOINT_NAME = "ghostshopper_live"
SECRET_PLACEHOLDER = "REPLACE_WITH_NOVA_ACT_API_KEY"


class GhostShopperStack(cdk.Stack):
    def __init__(self, scope: Construct, construct_id: str, *, buyer_zip: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        region, account = self.region, self.account

        if not Path(buyer_zip).is_file():
            raise FileNotFoundError(f"{buyer_zip} not found; run infra/build_buyer.sh first")
        code = s3_assets.Asset(self, "BuyerCode", path=buyer_zip)

        # The user stores the real key with `aws secretsmanager put-secret-value`.
        secret = secretsmanager.Secret(
            self,
            "NovaActKey",
            description="Nova Act API key for the GhostShopper Buyer",
            secret_string_value=cdk.SecretValue.unsafe_plain_text(SECRET_PLACEHOLDER),
        )

        role = iam.Role(
            self,
            "BuyerRole",
            assumed_by=iam.ServicePrincipal(
                "bedrock-agentcore.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": account},
                    "ArnLike": {"aws:SourceArn": f"arn:aws:bedrock-agentcore:{region}:{account}:*"},
                },
            ),
            description="GhostShopper Buyer execution role",
        )
        browser_arns = [f"arn:aws:bedrock-agentcore:{region}:aws:browser/aws.browser.v1"]
        role.add_to_policy(
            iam.PolicyStatement(
                sid="BrowserSessions",
                actions=[
                    "bedrock-agentcore:StartBrowserSession",
                    "bedrock-agentcore:StopBrowserSession",
                    "bedrock-agentcore:GetBrowserSession",
                    "bedrock-agentcore:ConnectBrowserAutomationStream",
                ],
                resources=browser_arns,
            )
        )
        secret.grant_read(role)
        role.add_to_policy(
            iam.PolicyStatement(
                sid="BuyerCodeRead",
                actions=["s3:GetObject"],
                resources=[code.bucket.arn_for_objects(code.s3_object_key)],
            )
        )
        log_group_arn = (
            f"arn:aws:logs:{region}:{account}:log-group:/aws/bedrock-agentcore/runtimes/*"
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="Logs",
                actions=["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
                resources=[log_group_arn, f"{log_group_arn}:log-stream:*"],
            )
        )

        runtime = agentcore.CfnRuntime(
            self,
            "BuyerRuntime",
            agent_runtime_name=RUNTIME_NAME,
            description="GhostShopper Buyer (Nova Act reads PriceCrow over AgentCore Browser)",
            role_arn=role.role_arn,
            agent_runtime_artifact=agentcore.CfnRuntime.AgentRuntimeArtifactProperty(
                code_configuration=agentcore.CfnRuntime.CodeConfigurationProperty(
                    code=agentcore.CfnRuntime.CodeProperty(
                        s3=agentcore.CfnRuntime.S3LocationProperty(
                            bucket=code.s3_bucket_name, prefix=code.s3_object_key
                        )
                    ),
                    entry_point=["main.py"],
                    runtime="PYTHON_3_13",
                )
            ),
            # No authorizer_configuration: inbound auth is IAM (SigV4).
            network_configuration=agentcore.CfnRuntime.NetworkConfigurationProperty(
                network_mode="PUBLIC"
            ),
            protocol_configuration="HTTP",
            environment_variables={
                "NOVA_ACT_SECRET_ARN": secret.secret_arn,
                "GS_REGION": region,
            },
            lifecycle_configuration=agentcore.CfnRuntime.LifecycleConfigurationProperty(
                idle_runtime_session_timeout=300, max_lifetime=3600
            ),
        )
        runtime.node.add_dependency(role)

        endpoint = agentcore.CfnRuntimeEndpoint(
            self,
            "BuyerEndpoint",
            agent_runtime_id=runtime.attr_agent_runtime_id,
            agent_runtime_version=runtime.attr_agent_runtime_version,
            name=ENDPOINT_NAME,
            description="Endpoint the Pi invokes",
        )

        # The Pi's identity: one statement, two resources, nothing else.
        invoke_user = iam.User(self, "InvokeUser")
        invoke_user.attach_inline_policy(
            iam.Policy(
                self,
                "InvokeOnly",
                statements=[
                    iam.PolicyStatement(
                        sid="InvokeBuyerEndpoint",
                        actions=["bedrock-agentcore:InvokeAgentRuntime"],
                        resources=[
                            runtime.attr_agent_runtime_arn,
                            endpoint.attr_agent_runtime_endpoint_arn,
                        ],
                    )
                ],
            )
        )

        cdk.CfnOutput(self, "Region", value=region)
        cdk.CfnOutput(self, "RuntimeArn", value=runtime.attr_agent_runtime_arn)
        cdk.CfnOutput(self, "EndpointName", value=ENDPOINT_NAME)
        cdk.CfnOutput(self, "NovaActSecretArn", value=secret.secret_arn)
        cdk.CfnOutput(self, "InvokeUserName", value=invoke_user.user_name)

#!/usr/bin/env python3
"""CDK app for the GhostShopper Buyer. Run from `infra/`: `cdk deploy`.

Build the Buyer zip first (`infra/build_buyer.sh`). Region and account come from the
standard CDK environment (`CDK_DEFAULT_REGION`, `CDK_DEFAULT_ACCOUNT`).
"""

import os
from pathlib import Path

import aws_cdk as cdk
from ghostshopper_stack import GhostShopperStack

ZIP = Path(__file__).resolve().parents[1] / "build" / "buyer.zip"

app = cdk.App()
# `-c region=... -c account=...` win over the CLI's defaults, which come from the AWS profile.
GhostShopperStack(
    app,
    "GhostShopper",
    buyer_zip=str(app.node.try_get_context("buyer_zip") or ZIP),
    env=cdk.Environment(
        account=app.node.try_get_context("account") or os.environ.get("CDK_DEFAULT_ACCOUNT"),
        region=app.node.try_get_context("region") or os.environ.get("CDK_DEFAULT_REGION"),
    ),
)
app.synth()

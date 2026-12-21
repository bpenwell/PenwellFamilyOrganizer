#!/usr/bin/env python3
"""CDK app for the Hand-Down Drive website. `cdk synth` needs no AWS account; `cdk deploy` does."""
import os

import aws_cdk as cdk

from handdowndrive_infra.site_stack import HandDownDriveSiteStack

app = cdk.App()
# not CDK_DEFAULT_REGION: the CDK command line sets that to us-east-1 when no region is configured
HandDownDriveSiteStack(app, "HandDownDriveSite",
                  env=cdk.Environment(account=os.environ.get("CDK_DEFAULT_ACCOUNT"),
                                      region=os.environ.get("AWS_REGION") or "us-east-2"))
app.synth()

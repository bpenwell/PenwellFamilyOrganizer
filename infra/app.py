#!/usr/bin/env python3
"""CDK app for the Hand-Down Drive website. `cdk synth` needs no AWS account; `cdk deploy` does."""
import os

import aws_cdk as cdk

from kinshelf_infra.site_stack import KinshelfSiteStack

app = cdk.App()
KinshelfSiteStack(app, "KinshelfSite",
                  env=cdk.Environment(account=os.environ.get("CDK_DEFAULT_ACCOUNT"),
                                      region=os.environ.get("CDK_DEFAULT_REGION", "us-east-1")))
app.synth()

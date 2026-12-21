"""Hand-Down Drive website on AWS, built to cost close to nothing at low traffic.

  CloudFront ── /*      ──> S3 bucket (private, Origin Access Control)       static site
             └─ /api/*  ──> Lambda function URL (Python, arm64)              website/backend
                               ├─ DynamoDB table (on-demand)                  orders, licence keys, family invites
                               ├─ DynamoDB table (on-demand)                  waitlists for Mac, Linux, iPhone, Android
                               ├─ SES                                         key and invite emails
                               └─ SSM Parameter Store (SecureString)          licence signing key, Stripe secrets

No API Gateway, NAT, load balancer, VPC or always-on server: every piece is pay-per-use, and most
of it sits inside the AWS always-free allowances. See infra/README.md for the cost estimate.
"""
from pathlib import Path

import aws_cdk as cdk
from aws_cdk import (
    aws_budgets as budgets,
    aws_certificatemanager as acm,
    aws_cloudfront as cf,
    aws_cloudfront_origins as origins,
    aws_dynamodb as ddb,
    aws_iam as iam,
    aws_lambda as lambda_,
    aws_logs as logs,
    aws_s3 as s3,
    aws_s3_deployment as s3deploy,
    aws_ses as ses,
    aws_ssm as ssm,
)
from constructs import Construct

WEBSITE = Path(__file__).resolve().parents[2] / "website"
LOCAL_ONLY_PAGES = ["mock-checkout.html", "dev-inbox.html"]


class KinshelfSiteStack(cdk.Stack):
    def __init__(self, scope: Construct, cid: str, **kw):
        super().__init__(scope, cid, **kw)
        ctx = lambda k, d="": self.node.try_get_context(k) or d  # noqa: E731
        prefix = ctx("ssmPrefix", "/kinshelf").rstrip("/")
        domain, cert_arn = ctx("domainName"), ctx("certificateArn")

        stripe_products = ",".join(f"{k}={v}" for k, v in (ctx("stripeProducts", {}) or {}).items() if v)

        # ---- data ----
        table = ddb.TableV2(
            self, "Accounts",
            partition_key=ddb.Attribute(name="pk", type=ddb.AttributeType.STRING),
            sort_key=ddb.Attribute(name="sk", type=ddb.AttributeType.STRING),
            billing=ddb.Billing.on_demand(),
            point_in_time_recovery_specification=ddb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True),
            removal_policy=cdk.RemovalPolicy.RETAIN,  # paid orders and keys must survive a stack delete
        )

        # people waiting for a platform: platform / email. Its own table, so it can be exported or emptied alone
        # (website/waitlist_export.py reads it).
        waitlist_table = ddb.TableV2(
            self, "Waitlist",
            partition_key=ddb.Attribute(name="platform", type=ddb.AttributeType.STRING),
            sort_key=ddb.Attribute(name="email", type=ddb.AttributeType.STRING),
            billing=ddb.Billing.on_demand(),
            point_in_time_recovery_specification=ddb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True),
            removal_policy=cdk.RemovalPolicy.RETAIN,  # the list must survive a stack delete
        )

        # ---- static site ----
        bucket = s3.Bucket(
            self, "Site",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            removal_policy=cdk.RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )

        # A per-stack value CloudFront adds to every /api request; the function refuses calls
        # without it, so the public function URL can't be used to skip CloudFront.
        origin_secret = cdk.Fn.select(2, cdk.Fn.split("/", self.stack_id))

        # ---- API ----
        log_group = logs.LogGroup(self, "ApiLogs", retention=logs.RetentionDays.ONE_MONTH,
                                  removal_policy=cdk.RemovalPolicy.DESTROY)
        fn = lambda_.Function(
            self, "Api",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="kinshelf_web.lambda_entry.handler",
            code=lambda_.Code.from_asset(str(WEBSITE / "backend"), exclude=["**/__pycache__", "*.pyc"]),
            memory_size=256,   # signing a licence key takes a few milliseconds of plain Python
            timeout=cdk.Duration.seconds(10),
            log_group=log_group,
            environment={
                "KINSHELF_STORE": "dynamodb",
                "KINSHELF_TABLE": table.table_name,
                "KINSHELF_WAITLIST_TABLE": waitlist_table.table_name,
                "KINSHELF_MAIL": "ses",
                "KINSHELF_MAIL_FROM": ctx("mailFrom", "Hand-Down Drive <hello@example.com>"),
                "KINSHELF_PAYMENTS": "stripe",
                # not secret: which Stripe products the plans sell, and Stripe Tax on or off
                "STRIPE_PRODUCTS": stripe_products,
                "STRIPE_AUTOMATIC_TAX": "1" if ctx("stripeAutomaticTax", False) else "0",
                # public too: the PostHog project key the pages send page views with (empty = no analytics)
                "POSTHOG_KEY": ctx("posthogKey"),
                "POSTHOG_HOST": ctx("posthogHost", "https://us.i.posthog.com"),
                "KINSHELF_SSM_PREFIX": prefix,
                "KINSHELF_ORIGIN_SECRET": origin_secret,
                **({"KINSHELF_SITE_URL": f"https://{domain}"} if domain else {}),
            },
        )
        table.grant_read_write_data(fn)
        waitlist_table.grant_write_data(fn)   # the site only adds people; reading the list is for the export
        # ARNs built from names (not references) so the function doesn't depend on the distribution
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["ssm:GetParameters", "ssm:GetParameter"],
            resources=[self.format_arn(service="ssm", resource="parameter", resource_name=prefix.lstrip("/") + "/*")]))
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["kms:Decrypt"], resources=["*"],
            conditions={"StringEquals": {"kms:ViaService": f"ssm.{self.region}.amazonaws.com"}}))
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["ses:SendEmail"],
            resources=[self.format_arn(service="ses", resource="identity", resource_name="*")]))
        fn_url = fn.add_function_url(auth_type=lambda_.FunctionUrlAuthType.NONE)

        # ---- CDN ----
        api = cf.BehaviorOptions(
            origin=origins.FunctionUrlOrigin(fn_url, custom_headers={"X-Origin-Secret": origin_secret}),
            allowed_methods=cf.AllowedMethods.ALLOW_ALL,
            cache_policy=cf.CachePolicy.CACHING_DISABLED,
            origin_request_policy=cf.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
            viewer_protocol_policy=cf.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
        )
        dist = cf.Distribution(
            self, "Cdn",
            default_root_object="index.html",
            default_behavior=cf.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(bucket),
                viewer_protocol_policy=cf.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                cache_policy=cf.CachePolicy.CACHING_OPTIMIZED,
                response_headers_policy=cf.ResponseHeadersPolicy.SECURITY_HEADERS,
                compress=True,
            ),
            additional_behaviors={"/api/*": api},
            error_responses=[cf.ErrorResponse(http_status=404, response_http_status=404,
                                              response_page_path="/404.html", ttl=cdk.Duration.minutes(5))],
            price_class=cf.PriceClass.PRICE_CLASS_100,   # US, Canada, Europe edges only: cheapest
            http_version=cf.HttpVersion.HTTP2_AND_3,
            domain_names=[domain] if domain and cert_arn else None,
            certificate=acm.Certificate.from_certificate_arn(self, "Cert", cert_arn) if domain and cert_arn else None,
        )
        # let CloudFront see that a missing page is missing (404), not forbidden (403)
        bucket.add_to_resource_policy(iam.PolicyStatement(
            actions=["s3:ListBucket"], resources=[bucket.bucket_arn],
            principals=[iam.ServicePrincipal("cloudfront.amazonaws.com")],
            conditions={"StringEquals": {"AWS:SourceArn": self.format_arn(
                service="cloudfront", region="", resource="distribution", resource_name=dist.distribution_id)}}))

        site_url = f"https://{domain}" if domain else f"https://{dist.distribution_domain_name}"
        ssm.StringParameter(self, "SiteUrl", parameter_name=f"{prefix}/site-url", string_value=site_url)

        s3deploy.BucketDeployment(
            self, "Deploy",
            sources=[s3deploy.Source.asset(str(WEBSITE / "site"), exclude=LOCAL_ONLY_PAGES)],
            destination_bucket=bucket,
            distribution=dist,
            distribution_paths=["/*"],
            memory_limit=256,
        )

        # ---- email ----
        if ctx("mailDomain"):
            ses.EmailIdentity(self, "MailDomain", identity=ses.Identity.domain(ctx("mailDomain")))

        # ---- cost alarm (AWS Budgets: the first two budgets are free) ----
        if ctx("alertEmail"):
            limit = float(ctx("monthlyBudgetUsd", 5))
            budgets.CfnBudget(
                self, "Budget",
                budget=budgets.CfnBudget.BudgetDataProperty(
                    budget_type="COST", time_unit="MONTHLY",
                    budget_limit=budgets.CfnBudget.SpendProperty(amount=limit, unit="USD")),
                notifications_with_subscribers=[
                    budgets.CfnBudget.NotificationWithSubscribersProperty(
                        notification=budgets.CfnBudget.NotificationProperty(
                            notification_type=kind, comparison_operator="GREATER_THAN", threshold=pct),
                        subscribers=[budgets.CfnBudget.SubscriberProperty(
                            subscription_type="EMAIL", address=ctx("alertEmail"))])
                    for kind, pct in (("ACTUAL", 80), ("FORECASTED", 100))])

        cdk.CfnOutput(self, "SiteUrlOut", value=site_url)
        cdk.CfnOutput(self, "StripeWebhookUrl", value=f"{site_url}/api/stripe/webhook")
        cdk.CfnOutput(self, "TableName", value=table.table_name)
        cdk.CfnOutput(self, "WaitlistTableName", value=waitlist_table.table_name)

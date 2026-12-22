"""Hand-Down Drive website on AWS, built to cost close to nothing at low traffic.

  CloudFront ── /*      ──> S3 bucket (private, Origin Access Control)       static site
             └─ /api/*  ──> Lambda function URL (Python, arm64)              website/backend
                               ├─ DynamoDB table (on-demand)                  orders, licence keys, family invites
                               ├─ DynamoDB table (on-demand)                  waitlists: launch, Mac, Linux, iPhone, Android
                               ├─ SES                                         key and invite emails
                               ├─ SSM Parameter Store (SecureString)          licence signing key, Stripe secrets,
                               │                                              Anthropic API key (cloud tagging)
                               └─ Anthropic Messages API                      POST /api/tag: AI tags for the app

No API Gateway, NAT, load balancer, VPC or always-on server: every piece is pay-per-use, and most
of it sits inside the AWS always-free allowances. See infra/README.md for the cost estimate.
"""
import json
import os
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
    aws_route53 as r53,
    aws_route53_targets as r53t,
    aws_s3 as s3,
    aws_s3_deployment as s3deploy,
    aws_ses as ses,
    aws_ssm as ssm,
)
from constructs import Construct

WEBSITE = Path(__file__).resolve().parents[2] / "website"
LOCAL_ONLY_PAGES = ["mock-checkout.html", "dev-inbox.html"]
# pages search engines should list (the rest are for buyers, or are errors)
PUBLIC_PAGES = ["", "privacy.html", "terms.html", "refunds.html"]
# CloudFront waits up to 60 s for the function (its most without a quota raise); the function gets a little more
ORIGIN_READ_TIMEOUT = 60
API_TIMEOUT = 70


def sales_open():
    """The launch switch (tiers.json): false = the site only takes waitlist sign-ups."""
    return json.loads((WEBSITE / "backend" / "tiers.json").read_text("utf-8")).get("sales_open") is True


def page_with_site_url(text, site_url, on_sale=False):
    """index.html as deployed: link previews (Facebook, iMessage, Slack) need the full address of og:image,
    and search engines a canonical address. Once sales are open it starts with its buy buttons showing."""
    if on_sale:
        text = text.replace('<html lang="en">', '<html lang="en" class="on-sale">', 1)
    text = text.replace('content="/assets/og.png"', f'content="{site_url}/assets/og.png"')
    if 'rel="canonical"' not in text:
        text = text.replace("</head>", f'<link rel="canonical" href="{site_url}/">\n'
                                       f'<meta property="og:url" content="{site_url}/">\n</head>', 1)
    return text


def sitemap(site_url):
    urls = "".join(f"  <url><loc>{site_url}/{p}</loc></url>\n" for p in PUBLIC_PAGES)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + urls + "</urlset>\n")


class HandDownDriveSiteStack(cdk.Stack):
    def __init__(self, scope: Construct, cid: str, **kw):
        super().__init__(scope, cid, **kw)
        ctx = lambda k, d="": self.node.try_get_context(k) or d  # noqa: E731
        prefix = ctx("ssmPrefix", "/handdowndrive").rstrip("/")
        domain, cert_arn, zone_id = ctx("domainName"), ctx("certificateArn"), ctx("hostedZoneId")
        # With a Route 53 hosted zone for the domain the stack makes the certificate, the www name,
        # the DNS records and the SES DKIM records itself. Without one, a certificateArn is needed.
        zone = (r53.HostedZone.from_hosted_zone_attributes(self, "Zone", hosted_zone_id=zone_id, zone_name=domain)
                if domain and zone_id else None)
        names = [domain, f"www.{domain}"] if zone else [domain]
        mail_domain = ctx("mailDomain") or (domain if zone else "")
        mail_from = ctx("mailFrom", "")
        if (not mail_from or "example.com" in mail_from) and mail_domain:
            mail_from = f"Hand-Down Drive <hello@{mail_domain}>"
        mail_from = mail_from or "Hand-Down Drive <hello@example.com>"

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
            # cloud tagging (POST /api/tag) waits on the Anthropic API for one event's previews; the rest is quick
            timeout=cdk.Duration.seconds(API_TIMEOUT),
            log_group=log_group,
            environment={
                "KINSHELF_STORE": "dynamodb",
                "KINSHELF_TABLE": table.table_name,
                "KINSHELF_WAITLIST_TABLE": waitlist_table.table_name,
                "KINSHELF_MAIL": "ses",
                "KINSHELF_MAIL_FROM": mail_from,
                "KINSHELF_REPLY_TO": ctx("supportEmail"),
                "KINSHELF_PAYMENTS": "stripe",
                # not secret: which Stripe products the plans sell, and Stripe Tax on or off
                "STRIPE_PRODUCTS": stripe_products,
                "STRIPE_AUTOMATIC_TAX": "1" if ctx("stripeAutomaticTax", False) else "0",
                # public too: the PostHog project key the pages send page views with (empty = no analytics)
                "POSTHOG_KEY": ctx("posthogKey"),
                "POSTHOG_HOST": ctx("posthogHost", "https://us.i.posthog.com"),
                "KINSHELF_SSM_PREFIX": prefix,
                # cloud tagging: which Claude model and effort (the Anthropic key is SSM <prefix>/anthropic-api-key)
                "KINSHELF_AI_MODEL": ctx("aiModel", "claude-opus-5-5"),
                "KINSHELF_AI_EFFORT": ctx("aiEffort", "low"),
                "KINSHELF_AI_MONTHLY_REQUESTS": str(ctx("aiMonthlyRequests", 3000)),
                "KINSHELF_ORIGIN_SECRET": origin_secret,
                **({"KINSHELF_SITE_URL": f"https://{domain}"} if domain and (cert_arn or zone) else {}),
            },
        )
        table.grant_read_write_data(fn)
        waitlist_table.grant_write_data(fn)   # the site only adds people; reading the list is for the export
        fn.add_to_role_policy(iam.PolicyStatement(   # the numbers page counts sign-ups, and can't read an email
            actions=["dynamodb:Scan"], resources=[waitlist_table.table_arn],
            conditions={"ForAllValues:StringEquals": {"dynamodb:Attributes": ["platform", "joined_at", "wants", "ref"]},
                        "StringEquals": {"dynamodb:Select": "SPECIFIC_ATTRIBUTES"}}))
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
        fn.add_to_role_policy(iam.PolicyStatement(   # GET /api/ready: may SES email everyone yet
            actions=["ses:GetAccount"], resources=["*"]))
        fn_url = fn.add_function_url(auth_type=lambda_.FunctionUrlAuthType.NONE)

        # ---- CDN ----
        if domain and cert_arn:
            certificate = acm.Certificate.from_certificate_arn(self, "Cert", cert_arn)
        elif zone:
            # CloudFront only takes certificates from us-east-1, and this stack deploys elsewhere. CDK marks this
            # construct deprecated, but its replacement is a second stack with us-east-1 bootstrapped too.
            certificate = acm.DnsValidatedCertificate(self, "Cert", domain_name=domain,
                                                      subject_alternative_names=names[1:],
                                                      hosted_zone=zone, region="us-east-1")
        else:
            certificate = None
        api = cf.BehaviorOptions(
            origin=origins.FunctionUrlOrigin(fn_url, custom_headers={"X-Origin-Secret": origin_secret},
                                             read_timeout=cdk.Duration.seconds(ORIGIN_READ_TIMEOUT)),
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
            domain_names=names if domain and (cert_arn or zone) else None,
            certificate=certificate,
        )
        if zone:
            target = r53.RecordTarget.from_alias(r53t.CloudFrontTarget(dist))
            for i, name in enumerate(names):
                r53.ARecord(self, f"Alias{i}", zone=zone, record_name=name, target=target)
                r53.AaaaRecord(self, f"Alias{i}v6", zone=zone, record_name=name, target=target)
        # let CloudFront see that a missing page is missing (404), not forbidden (403)
        bucket.add_to_resource_policy(iam.PolicyStatement(
            actions=["s3:ListBucket"], resources=[bucket.bucket_arn],
            principals=[iam.ServicePrincipal("cloudfront.amazonaws.com")],
            conditions={"StringEquals": {"AWS:SourceArn": self.format_arn(
                service="cloudfront", region="", resource="distribution", resource_name=dist.distribution_id)}}))

        site_url = f"https://{domain}" if domain and (cert_arn or zone) else f"https://{dist.distribution_domain_name}"
        ssm.StringParameter(self, "SiteUrl", parameter_name=f"{prefix}/site-url", string_value=site_url)

        s3deploy.BucketDeployment(
            self, "Deploy",
            sources=[
                s3deploy.Source.asset(str(WEBSITE / "site"), exclude=LOCAL_ONLY_PAGES + ["index.html", "robots.txt"]),
                s3deploy.Source.data("index.html", page_with_site_url(
                    (WEBSITE / "site" / "index.html").read_text("utf-8"), site_url, sales_open())),
                s3deploy.Source.data("sitemap.xml", sitemap(site_url)),
                s3deploy.Source.data("robots.txt", (WEBSITE / "site" / "robots.txt").read_text("utf-8").rstrip()
                                     + f"\nSitemap: {site_url}/sitemap.xml\n"),
            ],
            destination_bucket=bucket,
            distribution=dist,
            distribution_paths=["/*"],
            memory_limit=256,
        )

        # ---- email ----
        if mail_domain:   # with the hosted zone, the DKIM records are added for you
            ses.EmailIdentity(self, "MailDomain", identity=ses.Identity.public_hosted_zone(zone)
                              if zone and mail_domain == domain else ses.Identity.domain(mail_domain))

        # ---- cost alarm (AWS Budgets: the first two budgets are free) ----
        # personal, so it can stay out of the public repo: the ALERT_EMAIL repository variable reaches it this way
        alert_email = ctx("alertEmail") or os.environ.get("KINSHELF_ALERT_EMAIL", "")
        if alert_email:
            limit = float(ctx("monthlyBudgetUsd", 1))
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
                            subscription_type="EMAIL", address=alert_email)])
                    for kind, pct in (("ACTUAL", 80), ("FORECASTED", 100))])

        cdk.Tags.of(self).add("app", "handdowndrive")
        cdk.CfnOutput(self, "SiteUrlOut", value=site_url)
        cdk.CfnOutput(self, "CloudFrontDomain", value=dist.distribution_domain_name)
        cdk.CfnOutput(self, "StripeWebhookUrl", value=f"{site_url}/api/stripe/webhook")
        cdk.CfnOutput(self, "ApiFunctionName", value=fn.function_name)   # deploy.py restarts it after a secret changes
        cdk.CfnOutput(self, "TableName", value=table.table_name)
        cdk.CfnOutput(self, "WaitlistTableName", value=waitlist_table.table_name)

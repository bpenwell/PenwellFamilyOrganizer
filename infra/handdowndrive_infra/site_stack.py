"""Hand-Down Drive website on AWS, built to cost close to nothing at low traffic.

  CloudFront ── /*      ──> S3 bucket (private, Origin Access Control)       static site
             └─ /api/*  ──> Lambda function URL (Python, arm64)              website/backend
                               ├─ DynamoDB table (on-demand)                  orders, licence keys, family invites
                               ├─ DynamoDB table (on-demand)                  waitlists: launch, iPhone, Android       
                               ├─ SES                                         key and invite emails
                               ├─ SSM Parameter Store (SecureString)          licence signing key, Stripe secrets
                               └─ Amazon Bedrock (Claude Haiku)               POST /api/tag: AI tags for the app

No API Gateway, NAT, load balancer, VPC or always-on server: every piece is pay-per-use, and most
of it sits inside the AWS always-free allowances. See infra/README.md for the cost estimate.
"""
import json
import os
import re
from pathlib import Path

import aws_cdk as cdk
from aws_cdk import (
    aws_budgets as budgets,
    aws_certificatemanager as acm,
    aws_cloudfront as cf,
    aws_cloudfront_origins as origins,
    aws_cloudwatch as cw,
    aws_cloudwatch_actions as cw_actions,
    aws_dynamodb as ddb,
    aws_events as events,
    aws_events_targets as targets,
    aws_iam as iam,
    aws_lambda as lambda_,
    aws_logs as logs,
    aws_route53 as r53,
    aws_route53_targets as r53t,
    aws_s3 as s3,
    aws_s3_deployment as s3deploy,
    aws_ses as ses,
    aws_ses_actions as ses_actions,
    aws_sns as sns,
    aws_ssm as ssm,
    custom_resources as cr,
)
from constructs import Construct

WEBSITE = Path(__file__).resolve().parents[2] / "website"
LOCAL_ONLY_PAGES = ["mock-checkout.html", "dev-inbox.html"]
# pages search engines should list (the rest are for buyers, or are errors)
GUIDES = ["guide-phone-photos-to-pc-without-cable.html",
          "guide-parents-photos.html", "guide-label-scanned-photos.html", "guide-copy-photos-with-names.html",
          "guide-picasa-alternative-windows.html"]
# the blog's list, then its posts (website/tools/make_blog.py writes the pages)
BLOG = ["blog.html", *(f"blog-{p['slug']}.html" for p in json.loads((WEBSITE / "blog" / "posts.json").read_text("utf-8")))]
PUBLIC_PAGES = ["", "phone-photos.html", "prices.html", *GUIDES, *BLOG, "contact.html", "privacy.html", "terms.html", "refunds.html"]
# CloudFront waits up to 60 s for the function (its most without a quota raise); the function gets a little more
ORIGIN_READ_TIMEOUT = 60
API_TIMEOUT = 70
# lines in the API's log that mean somebody has to look (app.handle turns every error into a 500 answer, so Lambda's own
# "Errors" count stays at 0). The last two are Lambda's words for a function that ran out of time or memory.
TROUBLE = ("wasn't sent", "AI TAGS STOPPED", "NOBODY WAS TOLD", "CHECKOUT FAILED", "Traceback", "Task timed out", "Runtime.ExitError")
# x-viewer-ip is always who really connected: whatever a visitor put in it, or first in X-Forwarded-For, is made up
VIEWER_IP_JS = """function handler(event) {
  var request = event.request;
  request.headers['x-viewer-ip'] = { value: event.viewer.ip };
  return request;
}
"""
# Page addresses go without .html: /contact shows contact.html, and the old /contact.html leads there for good, so links in
# emails, search engines and other sites keep working (a browser carries the part after # along by itself).
# EXPERIMENTS: an ad's visitors split between versions of a page (website/backend/experiments.json). Which one is worked out from the visitor's address and browser,
# the same way as in website/backend/kinshelf_web/experiments.py, and written into the link's name; nothing is kept. Programs that make link previews get the page itself.
# ADS: the ads whose link opens the home page but have a page of their own (?ref=ad-full-2). Sent on for now (302), not for good.
PAGE_ADDRESS_JS = """var EXPERIMENTS = []/*EXPERIMENTS*/;
function split(event, uri, ref) {
  var agent = (event.request.headers && event.request.headers['user-agent'] || {}).value || '';
  if (!ref || /-x\\d+[a-z]$/.test(ref) || /bot|facebookexternalhit|meta-external|crawl|spider|preview/i.test(agent)) return null;
  for (var i = 0; i < EXPERIMENTS.length; i++) {
    var e = EXPERIMENTS[i], text = (event.viewer || {}).ip + '|' + agent + '|' + e.id, h = 7;
    if (uri !== e.page || (ref + '-x' + e.id + 'a').length > 20 || !e.refs.some(function (r) { return ref === r || ref.indexOf(r + '-') === 0; })) continue;
    for (var c = 0; c < text.length; c++) h = (h * 1000003 + text.charCodeAt(c)) % 2147483647;
    h = h % 100;
    for (var n = 0; n < e.versions.length; n++) if ((h -= e.versions[n].share) < 0) return { to: e.versions[n].page, ref: ref + '-x' + e.id + e.versions[n].id };
  }
  return null;
}
function handler(event) {
  var request = event.request, uri = request.uri, q = [], ADS = { full: '/phone-photos', bill: '/phone-photos' };
  var ref = uri === '/' && request.querystring.ref, ad = ref && /^ad-(full|bill)(-|$)/.exec((ref.value || '').toLowerCase());
  var to = /\\.html$/.test(uri) ? uri.replace(/(\\/index)?\\.html$/, '') : uri.length > 1 && /\\/$/.test(uri) ? uri.replace(/\\/+$/, '') : ad ? ADS[ad[1]] : null;
  var one = to === null && request.querystring.ref ? split(event, uri, (request.querystring.ref.value || '').toLowerCase()) : null;
  if (one) { to = one.to; request.querystring.ref = { value: one.ref }; }
  if (to !== null) {
    for (var k in request.querystring) {
      var v = request.querystring[k];
      (v.multiValue || [v]).forEach(function (one) { q.push(one.value === '' ? k : k + '=' + one.value); });
    }
    to = '/' + to.replace(/^[\\/\\\\]+/, '');
    var now = ad || one;
    return { statusCode: now ? 302 : 301, statusDescription: now ? 'Found' : 'Moved Permanently',
             headers: Object.assign({ location: { value: to + (q.length ? '?' + q.join('&') : '') } }, one ? { 'cache-control': { value: 'no-store' } } : {}) };
  }
  if (uri !== '/' && uri.split('/').pop().indexOf('.') < 0) request.uri = uri + '.html';
  return request;
}
"""


def address_js(experiments=None):
    """The address function with the experiments that are running written into it."""
    if experiments is None:
        experiments = json.loads((WEBSITE / "backend" / "experiments.json").read_text("utf-8"))["experiments"]
    small = [{"id": e["id"], "page": e["page"], "refs": e["refs"], "versions": [{k: v[k] for k in ("id", "page", "share")} for v in e["versions"]]} for e in experiments if e["running"]]
    return PAGE_ADDRESS_JS.replace("[]/*EXPERIMENTS*/", json.dumps(small))


def sales_open():
    """The launch switch (tiers.json): false = the site only takes waitlist sign-ups."""
    return json.loads((WEBSITE / "backend" / "tiers.json").read_text("utf-8")).get("sales_open") is True


def page_with_site_url(text, site_url, on_sale=False, path="/"):
    """index.html, prices.html and download.html as deployed: link previews (Facebook, iMessage, Slack) need the full address of og:image,
    and search engines a canonical address. Once sales are open it starts with its buy buttons showing."""
    if on_sale:
        text = text.replace('<html lang="en">', '<html lang="en" class="on-sale">', 1)
        for name, url in json.loads((WEBSITE / "backend" / "tiers.json").read_text("utf-8"))["viewer"]["downloads"].items():
            text = text.replace(f'data-file="{name}"', f'data-file="{name}" href="{url}"')   # works before (and without) the script
    text = text.replace('content="/assets/og.png"', f'content="{site_url}/assets/og.png"')
    if 'rel="canonical"' not in text:
        text = text.replace("</head>", f'<link rel="canonical" href="{site_url}{path}">\n'
                                       f'<meta property="og:url" content="{site_url}{path}">\n</head>', 1)
    return text


def sitemap(site_url):
    pages = PUBLIC_PAGES + (["download.html"] if sales_open() else [])   # before that it only says "not out yet"
    urls = "".join(f"  <url><loc>{site_url}/{p.removesuffix('.html')}</loc></url>\n" for p in pages)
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
            time_to_live_attribute="expires",   # only on rows that may go: SHARES, AIUSE by the minute and the numbers page's hours (store.py)
            point_in_time_recovery_specification=ddb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True),
            deletion_protection=True,   # restoring one: website/PRODUCTION.md, When something breaks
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
            deletion_protection=True,   # restoring one: website/PRODUCTION.md, When something breaks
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
        ai_model = ctx("aiModel", "google.gemma-4-31b")   # the one setting for who is asked: docs/ai-tags.md, "Which AI"
        log_group = logs.LogGroup(self, "ApiLogs", retention=logs.RetentionDays.ONE_MONTH,
                                  removal_policy=cdk.RemovalPolicy.DESTROY)
        fn = lambda_.Function(
            self, "Api",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="kinshelf_web.lambda_entry.handler",
            code=lambda_.Code.from_asset(str(WEBSITE / "backend"), exclude=["**/__pycache__", "*.pyc"]),
            memory_size=256,   # signing a licence key takes a few milliseconds of plain Python
            # cloud tagging (POST /api/tag) waits for the AI to look at up to 12 previews; the rest is quick
            timeout=cdk.Duration.seconds(API_TIMEOUT),
            log_group=log_group,
            environment={
                "KINSHELF_STORE": "dynamodb",
                "KINSHELF_TABLE": table.table_name,
                "KINSHELF_WAITLIST_TABLE": waitlist_table.table_name,
                "KINSHELF_MAIL": "ses",
                "KINSHELF_MAIL_FROM": mail_from,
                "KINSHELF_REPLY_TO": ctx("supportEmail"),
                "KINSHELF_NUMBERS_EMAIL": ctx("numbersEmail"),
                "KINSHELF_PAYMENTS": "stripe",
                # not secret: which Stripe products the plans sell, and Stripe Tax on or off
                "STRIPE_PRODUCTS": stripe_products,
                "STRIPE_AUTOMATIC_TAX": "1" if ctx("stripeAutomaticTax", False) else "0",
                # public too: the PostHog project key the pages send page views with (empty = no analytics)
                "POSTHOG_KEY": ctx("posthogKey"),
                "POSTHOG_HOST": ctx("posthogHost", "https://us.i.posthog.com"),
                "KINSHELF_SSM_PREFIX": prefix,
                # cloud tagging: the model, and the most all of it may cost in a day and in a month (_ai adds the project)
                "KINSHELF_AI_MODEL": ai_model,
                "KINSHELF_AI_EFFORT": ctx("aiEffort", "low"),
                "KINSHELF_AI_DAILY_USD": str(ctx("aiDailyUsd", 5)),
                "KINSHELF_AI_MONTHLY_USD": str(ctx("aiMonthlyUsd", 25)),
                "KINSHELF_ORIGIN_SECRET": origin_secret,
                **({"KINSHELF_SITE_URL": f"https://{domain}"} if domain and (cert_arn or zone) else {}),
            },
        )
        table.grant_read_write_data(fn)
        waitlist_table.grant_write_data(fn)   # the site only adds people; reading the list is for the export
        # The numbers page counts sign-ups. AWS wants every key of the table in this list ("email" is one) or it refuses the
        # whole read, even though the page never asks for the addresses (store.WAITLIST_FACTS).
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["dynamodb:Scan"], resources=[waitlist_table.table_arn],
            conditions={"ForAllValues:StringEquals": {"dynamodb:Attributes": [
                            "platform", "email", "joined_at", "wants", "ref"]},
                        "StringEquals": {"dynamodb:Select": "SPECIFIC_ATTRIBUTES"}}))
        # ARNs built from names (not references) so the function doesn't depend on the distribution
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["ssm:GetParameters", "ssm:GetParameter"],
            resources=[self.format_arn(service="ssm", resource="parameter", resource_name=prefix.lstrip("/") + "/*")]))
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["kms:Decrypt"], resources=["*"],
            conditions={"StringEquals": {"kms:ViaService": f"ssm.{self.region}.amazonaws.com"}}))
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["ses:SendEmail", "ses:SendRawEmail"],   # raw: an email with a file, from Share people
            resources=[self.format_arn(service="ses", resource="identity", resource_name="*")]))
        fn.add_to_role_policy(iam.PolicyStatement(   # GET /api/ready: may SES email everyone yet
            actions=["ses:GetAccount"], resources=["*"]))
        if not ai_model.startswith("claude-"):   # that is Anthropic's own name: asked there with a key, nothing to set up here
            self._ai(fn, ai_model)
        if ctx("aiCompare", ""):
            self._compare_ais(ctx("aiCompare").split())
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
            function_associations=[cf.FunctionAssociation(
                event_type=cf.FunctionEventType.VIEWER_REQUEST,   # 2 million free a month
                function=cf.Function(self, "ViewerIp", code=cf.FunctionCode.from_inline(VIEWER_IP_JS),
                                     runtime=cf.FunctionRuntime.JS_2_0))],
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
                function_associations=[cf.FunctionAssociation(
                    event_type=cf.FunctionEventType.VIEWER_REQUEST,
                    function=cf.Function(self, "PageAddress", code=cf.FunctionCode.from_inline(address_js()),
                                         runtime=cf.FunctionRuntime.JS_2_0))],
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
                s3deploy.Source.asset(str(WEBSITE / "site"), exclude=LOCAL_ONLY_PAGES + ["index.html", "prices.html", "download.html", "robots.txt"]),
                s3deploy.Source.data("index.html", page_with_site_url(
                    (WEBSITE / "site" / "index.html").read_text("utf-8"), site_url, sales_open())),
                *(s3deploy.Source.data(f"{p}.html", page_with_site_url(
                    (WEBSITE / "site" / f"{p}.html").read_text("utf-8"), site_url, sales_open(), f"/{p}")) for p in ("prices", "download")),
                s3deploy.Source.data("sitemap.xml", sitemap(site_url)),
                s3deploy.Source.data("robots.txt", (WEBSITE / "site" / "robots.txt").read_text("utf-8").rstrip()
                                     + f"\nSitemap: {site_url}/sitemap.xml\n"),
            ],
            destination_bucket=bucket,
            distribution=dist,
            distribution_paths=["/*"],
            memory_limit=256,
        )

        # personal, so it can stay out of the public repo: the ALERT_EMAIL repository variable reaches it this way
        alert_email = ctx("alertEmail") or os.environ.get("KINSHELF_ALERT_EMAIL", "")
        alerts = self._alerts(alert_email, fn, log_group) if alert_email else None

        # ---- email ----
        if mail_domain:   # with the hosted zone, the DKIM and MAIL FROM records are added for you
            ours = bool(zone) and mail_domain == domain
            bounces = self._bounce_alerts(alerts) if alerts else None
            identity = ses.EmailIdentity(
                self, "MailDomain",
                identity=ses.Identity.public_hosted_zone(zone) if ours else ses.Identity.domain(mail_domain),
                configuration_set=bounces,   # the default for everything this domain sends: the API names none
                mail_from_domain=f"bounce.{domain}" if ours else None)   # SPF passes for our own name, not amazonses.com
            if bounces:   # the API may use the set before the domain starts to: no email is refused in between
                grant = iam.Policy(self, "MayUseBounceAlerts", roles=[fn.role], statements=[iam.PolicyStatement(
                    actions=["ses:SendEmail", "ses:SendRawEmail"], resources=[self.format_arn(
                        service="ses", resource="configuration-set", resource_name=bounces.configuration_set_name)])])
                identity.node.add_dependency(grant)
            if ours:
                self._dmarc(zone, domain)
                if ctx("mailbox") and ctx("forwardTo"):
                    self._mailbox(zone, domain, ctx("mailbox"), ctx("forwardTo"), bounces, alerts)

        # ---- cost alarm (AWS Budgets: the first two budgets are free) ----
        if alert_email:
            limit = float(ctx("monthlyBudgetUsd", 10))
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

    def _ai(self, fn, model):
        """The AI behind POST /api/tag: a Bedrock project that keeps nothing (ai_setup/setup.py makes it), and permission for the site to ask
        this one model through it. No key. SETUP goes up to have a deploy try again when the first one couldn't finish."""
        SETUP = "5"
        us, claude, mantle = model.startswith("us."), "anthropic." in model, model.startswith("google.")   # Gemma is only on bedrock-mantle
        bedrock = lambda kind, name, **kw: self.format_arn(service="bedrock", resource=kind, resource_name=name, **kw)  # noqa: E731
        setup = lambda_.Function(
            self, "AiSetup", runtime=lambda_.Runtime.PYTHON_3_13, architecture=lambda_.Architecture.ARM_64, handler="setup.handler",
            code=lambda_.Code.from_asset(str(Path(__file__).resolve().parent / "ai_setup"), exclude=["__pycache__", "*.pyc"]),
            timeout=cdk.Duration.minutes(4), log_group=logs.LogGroup(
                self, "AiSetupLogs", retention=logs.RetentionDays.ONE_MONTH, removal_policy=cdk.RemovalPolicy.DESTROY))
        if mantle:
            projects = self.format_arn(service="bedrock-mantle", resource="project", resource_name="*")
            setup.add_to_role_policy(iam.PolicyStatement(resources=[projects], actions=[
                "bedrock-mantle:" + a for a in ("ListProjects", "CreateProject", "GetProject", "UpdateProject", "CreateInference",
                                          "ListTagsForResource")]))   # reading a project reads its tags too
        else:
            # the US profile sends a request to whichever of these three has room
            may_ask = [bedrock("foundation-model", model.removeprefix("us."), region=r, account="")
                       for r in (("us-east-1", "us-east-2", "us-west-2") if us else (self.region,))]
            if us:
                may_ask.append(bedrock("inference-profile", model))
            ask = iam.PolicyStatement(actions=["bedrock:InvokeModel"], resources=[*may_ask, bedrock("project", "*")])
            setup.add_to_role_policy(iam.PolicyStatement(
                actions=["bedrock:ListProjects", "bedrock:CreateProject", "bedrock:GetProject", "bedrock:UpdateProject",
                         "bedrock:GetFoundationModelAvailability"], resources=["*"]))
            setup.add_to_role_policy(ask)
        if claude:
            # the first call to a model signs the account up for it. Only this function may, and nobody outside can reach it
            setup.add_to_role_policy(iam.PolicyStatement(
                actions=["aws-marketplace:Subscribe", "aws-marketplace:Unsubscribe", "aws-marketplace:ViewSubscriptions"], resources=["*"]))
            # one small hello an hour (under a cent a month): the day AWS offers the model to this account, it opens by itself
            events.Rule(self, "AiTryAgain", schedule=events.Schedule.rate(cdk.Duration.hours(1)), targets=[
                targets.LambdaFunction(setup, event=events.RuleTargetInput.from_object({"TryAgain": model}), retry_attempts=0)])
        project = cdk.CustomResource(
            self, "AiProject", resource_type="Custom::AiProject", properties={"Model": model, "Setup": SETUP},
            service_token=cr.Provider(self, "AiSetupProvider", on_event_handler=setup).service_token)
        project.node.add_dependency(setup.role)
        fn.add_environment("KINSHELF_AI_PROJECT", project.get_att_string("ProjectId"))
        cdk.CfnOutput(self, "AiSetupSays", value=project.get_att_string("Says"))   # why not, when the AI doesn't answer
        # only through a project of ours; the site can't make one or change what it keeps
        fn.add_to_role_policy(iam.PolicyStatement(actions=["bedrock-mantle:CreateInference"], resources=[self.format_arn(
            service="bedrock-mantle", resource="project", resource_name=project.get_att_string("ProjectId"))]) if mantle else ask)

    def _compare_ais(self, models):
        """Other AIs on Bedrock that can look at photos, each asked once about the same public photos when a deploy first names it, or when RUN
        goes up (website/backend/kinshelf_web/ai_compare.py). "name=8" asks 8 times and says how many answers were good. Their tags, time and cost are in the deploy's outputs."""
        RUN = "3"
        log = logs.LogGroup(self, "AiCompareLogs", retention=logs.RetentionDays.ONE_MONTH, removal_policy=cdk.RemovalPolicy.DESTROY)
        ask = lambda_.Function(
            self, "AiCompare", runtime=lambda_.Runtime.PYTHON_3_13, architecture=lambda_.Architecture.ARM_64,
            handler="kinshelf_web.ai_compare.handler", memory_size=512, timeout=cdk.Duration.minutes(6), log_group=log,
            code=lambda_.Code.from_asset(str(WEBSITE / "backend"), exclude=["**/__pycache__", "*.pyc"]))
        names = [m.split("=")[0].removeprefix("us.") for m in models]
        ask.add_to_role_policy(iam.PolicyStatement(actions=["bedrock:InvokeModel"], resources=[
            *(f"arn:{self.partition}:bedrock:*::foundation-model/{m}" for m in names),
            *(f"arn:{self.partition}:bedrock:*:{self.account}:inference-profile/us.{m}" for m in names),
            f"arn:{self.partition}:bedrock:*:{self.account}:project/default"]))
        ask.add_to_role_policy(iam.PolicyStatement(
            actions=["bedrock-mantle:CreateInference"], resources=[f"arn:{self.partition}:bedrock-mantle:{self.region}:{self.account}:project/*"]))
        token = cr.Provider(self, "AiCompareProvider", on_event_handler=ask).service_token
        for m in models:
            m, _, times = m.partition("=")
            name = "".join(w.capitalize() for w in re.split(r"\W+", m)) + ("Steady" if times else "")
            said = cdk.CustomResource(self, "Compare" + name, resource_type="Custom::AiCompare", service_token=token, properties={"Model": m, "Run": RUN, **({"Times": times} if times else {})})
            said.node.add_dependency(ask.role)
            cdk.CfnOutput(self, "Says" + name, value=said.get_att_string("Says"))

    def _alerts(self, alert_email, fn, log_group):
        """The topic that emails the owner, and two alarms on it. All inside the always-free allowances: 10 alarms,
        10 custom metrics, 1,000 SNS emails a month."""
        topic = sns.Topic(self, "Alerts", display_name="Hand-Down Drive site")
        # sns.Subscription, not subscriptions.EmailSubscription: that one puts the address in the resource's name, which
        # the public deploy log prints. AWS emails a link that has to be clicked once.
        sns.Subscription(self, "AlertsToOwner", topic=topic, protocol=sns.SubscriptionProtocol.EMAIL, endpoint=alert_email)
        # said out loud, because the policy SES needs takes the place of the topic's own default one
        topic.add_to_resource_policy(iam.PolicyStatement(
            principals=[iam.ServicePrincipal("cloudwatch.amazonaws.com")], actions=["sns:Publish"],
            resources=[topic.topic_arn], conditions={"StringEquals": {"AWS:SourceAccount": self.account}}))
        logs.MetricFilter(self, "TroubleInLog", log_group=log_group, metric_namespace="HandDownDrive",
                          metric_name="Trouble", metric_value="1", filter_pattern=logs.FilterPattern.any_term(*TROUBLE))
        name = cdk.Aws.STACK_NAME
        for cid, metric, threshold, text in (
            ("TroubleAlarm", cw.Metric(namespace="HandDownDrive", metric_name="Trouble", statistic="Sum",
                                       period=cdk.Duration.minutes(5)), 1,
             "The site hit an error, an email to a buyer or to who ships drives didn't go out, or AI tags reached a spending limit."),
            # a few at once: cloud tagging answers one 503 by itself whenever the AI service is busy
            ("ServerErrorAlarm", cw.Metric(namespace="AWS/Lambda", metric_name="Url5xxCount", statistic="Sum",
                                           dimensions_map={"FunctionName": fn.function_name},
                                           period=cdk.Duration.minutes(15)), 3,
             "The site's API failed 3 or more times in 15 minutes."),
        ):
            cw.Alarm(self, cid, metric=metric, threshold=threshold, evaluation_periods=1, alarm_name=f"{name}-{cid}",
                     comparison_operator=cw.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                     treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
                     alarm_description=f"{text} What to do: website/PRODUCTION.md, When something breaks.",
                     ).add_alarm_action(cw_actions.SnsAction(topic))
        return topic

    def _bounce_alerts(self, topic):
        """Bounced and complained-about emails go to the alerts topic: the sender address has no inbox to bounce to."""
        may_publish = topic.add_to_resource_policy(iam.PolicyStatement(
            principals=[iam.ServicePrincipal("ses.amazonaws.com")], actions=["sns:Publish"],
            resources=[topic.topic_arn], conditions={"StringEquals": {"AWS:SourceAccount": self.account}}))
        cs = ses.ConfigurationSet(self, "SiteMail")
        dest = ses.CfnConfigurationSetEventDestination(
            self, "Bounces", configuration_set_name=cs.configuration_set_name,
            event_destination=ses.CfnConfigurationSetEventDestination.EventDestinationProperty(
                enabled=True, matching_event_types=["bounce", "complaint", "reject"],
                sns_destination=ses.CfnConfigurationSetEventDestination.SnsDestinationProperty(topic_arn=topic.topic_arn)))
        dest.node.add_dependency(may_publish.policy_dependable)   # SES tries the topic when it's set up
        return cs

    def _mailbox(self, zone, domain, names, forward_to, bounces, alerts):
        """Mail to <name>@domain, sent on to the owner's own inbox (mailbox/forward.py). Copies are deleted after two weeks."""
        if forward_to.lower().endswith("@" + domain):
            raise ValueError("forwardTo has to be an inbox somewhere else, or the mail would go round in circles")
        code = lambda_.Code.from_asset(str(Path(__file__).resolve().parent / "mailbox"), exclude=["__pycache__", "*.pyc"])
        runs = {"runtime": lambda_.Runtime.PYTHON_3_13, "architecture": lambda_.Architecture.ARM_64, "code": code}
        kept = s3.Bucket(self, "Mail", block_public_access=s3.BlockPublicAccess.BLOCK_ALL, enforce_ssl=True,
                         encryption=s3.BucketEncryption.S3_MANAGED, removal_policy=cdk.RemovalPolicy.DESTROY,
                         auto_delete_objects=True, lifecycle_rules=[s3.LifecycleRule(expiration=cdk.Duration.days(14))])
        log = logs.LogGroup(self, "MailLogs", retention=logs.RetentionDays.ONE_MONTH, removal_policy=cdk.RemovalPolicy.DESTROY)
        forward = lambda_.Function(self, "MailForward", **runs, handler="forward.handler", memory_size=512, log_group=log,
                                   timeout=cdk.Duration.seconds(60),
                                   environment={"BUCKET": kept.bucket_name, "FORWARD_TO": forward_to})
        kept.grant_read(forward)
        sets = [self.format_arn(service="ses", resource="configuration-set",
                                resource_name=bounces.configuration_set_name)] if bounces else []
        forward.add_to_role_policy(iam.PolicyStatement(
            actions=["ses:SendEmail", "ses:SendRawEmail"],
            resources=[self.format_arn(service="ses", resource="identity", resource_name="*"), *sets]))
        if alerts:   # the same count the site's own trouble alarm watches
            logs.MetricFilter(self, "TroubleInMailLog", log_group=log, metric_namespace="HandDownDrive", metric_name="Trouble",
                              metric_value="1", filter_pattern=logs.FilterPattern.any_term(*TROUBLE))
        rules = ses.ReceiptRuleSet(self, "MailRules")
        rule = rules.add_rule("ToOwner", recipients=[f"{n}@{domain}" for n in names], scan_enabled=True, actions=[
            ses_actions.S3(bucket=kept), ses_actions.Lambda(function=forward)])
        turn_on = lambda_.Function(self, "MailTurnOn", **runs, handler="turn_on.handler", timeout=cdk.Duration.seconds(30))
        turn_on.add_to_role_policy(iam.PolicyStatement(
            actions=["ses:DescribeActiveReceiptRuleSet", "ses:SetActiveReceiptRuleSet"], resources=["*"]))
        active = cdk.CustomResource(self, "MailOn", service_token=cr.Provider(self, "MailOnProvider", on_event_handler=turn_on).service_token,
                                    properties={"RuleSet": rules.receipt_rule_set_name})
        active.node.add_dependency(rule)
        r53.MxRecord(self, "MailMx", zone=zone, values=[r53.MxRecordValue(
            priority=10, host_name=f"inbound-smtp.{self.region}.amazonaws.com")]).node.add_dependency(active)

    def _dmarc(self, zone, domain):
        """_dmarc TXT p=none (Gmail and Yahoo ask for one), only when the domain has none. A plain record set would stop
        the whole deploy if somebody had added one by hand; this leaves theirs alone."""
        cr.AwsCustomResource(
            self, "Dmarc", install_latest_aws_sdk=False,
            on_create=cr.AwsSdkCall(
                service="Route53", action="changeResourceRecordSets",
                parameters={"HostedZoneId": zone.hosted_zone_id, "ChangeBatch": {"Changes": [{
                    "Action": "CREATE", "ResourceRecordSet": {
                        "Name": f"_dmarc.{domain}", "Type": "TXT", "TTL": 3600,
                        "ResourceRecords": [{"Value": '"v=DMARC1; p=none"'}]}}]}},
                ignore_error_codes_matching="InvalidChangeBatch",   # there is one already
                physical_resource_id=cr.PhysicalResourceId.of(f"_dmarc.{domain}")),
            policy=cr.AwsCustomResourcePolicy.from_statements([iam.PolicyStatement(
                actions=["route53:ChangeResourceRecordSets"], resources=[zone.hosted_zone_arn])]))

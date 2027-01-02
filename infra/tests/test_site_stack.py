"""The CDK stack builds, and keeps the cheap, safe choices. Skipped when aws-cdk-lib isn't installed."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

cdk = pytest.importorskip("aws_cdk")
from aws_cdk.assertions import Match, Template  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from handdowndrive_infra.site_stack import HandDownDriveSiteStack  # noqa: E402


def make(**context):
    app = cdk.App(context={"ssmPrefix": "/handdowndrive", **context})
    return Template.from_stack(HandDownDriveSiteStack(app, "T", env=cdk.Environment(account="111111111111",
                                                                              region="us-east-2")))


def test_pay_per_use_only():
    t = make()
    t.has_resource_properties("AWS::DynamoDB::GlobalTable", {"BillingMode": "PAY_PER_REQUEST"})
    t.has_resource_properties("AWS::Lambda::Function", {
        "Runtime": "python3.13", "Architectures": ["arm64"], "Handler": "kinshelf_web.lambda_entry.handler",
        "Environment": {"Variables": Match.object_like({"KINSHELF_PAYMENTS": "stripe", "KINSHELF_STORE": "dynamodb",
                                                      "STRIPE_AUTOMATIC_TAX": "0"})}})
    t.has_resource_properties("AWS::Lambda::Url", {"AuthType": "NONE"})
    t.has_resource_properties("AWS::CloudFront::Distribution", {"DistributionConfig": Match.object_like(
        {"PriceClass": "PriceClass_100", "DefaultRootObject": "index.html"})})
    for kind in ("AWS::ApiGateway::RestApi", "AWS::ApiGatewayV2::Api", "AWS::EC2::NatGateway",
                 "AWS::ElasticLoadBalancingV2::LoadBalancer", "AWS::EC2::VPC", "AWS::SecretsManager::Secret"):
        t.resource_count_is(kind, 0)


def test_bucket_is_private_and_accounts_are_kept():
    t = make()
    t.has_resource_properties("AWS::S3::Bucket", {"PublicAccessBlockConfiguration": {
        "BlockPublicAcls": True, "BlockPublicPolicy": True, "IgnorePublicAcls": True, "RestrictPublicBuckets": True}})
    tables = t.find_resources("AWS::DynamoDB::GlobalTable").values()
    assert len(tables) == 2
    # who shared people with whom goes by itself (store.py: SHARES); orders and keys never have that date
    assert [t["Properties"].get("TimeToLiveSpecification") for t in tables].count({"AttributeName": "expires", "Enabled": True}) == 1
    for table in tables:
        replica = table["Properties"]["Replicas"][0]
        assert table["DeletionPolicy"] == "Retain" and replica["DeletionProtectionEnabled"] is True
        assert replica["PointInTimeRecoverySpecification"] == {"PointInTimeRecoveryEnabled": True}


def test_api_route_and_origin_secret():
    t = make()
    dist = list(t.find_resources("AWS::CloudFront::Distribution").values())[0]["Properties"]["DistributionConfig"]
    assert [b["PathPattern"] for b in dist["CacheBehaviors"]] == ["/api/*"]
    headers = [h for o in dist["Origins"] for h in o.get("OriginCustomHeaders", [])]
    assert [h["HeaderName"] for h in headers] == ["X-Origin-Secret"]


def test_local_test_pages_are_not_deployed():
    t = make()
    # the bucket deployment excludes the fake checkout and mailbox
    from handdowndrive_infra import site_stack
    assert "mock-checkout.html" in site_stack.LOCAL_ONLY_PAGES and "dev-inbox.html" in site_stack.LOCAL_ONLY_PAGES
    t.resource_count_is("Custom::CDKBucketDeployment", 1)


def test_only_the_numbers_address_opens_the_numbers_page():
    t = make(supportEmail="help@example.com", numbersEmail="me@example.com")
    t.has_resource_properties("AWS::Lambda::Function", {"Environment": {"Variables": Match.object_like({
        "KINSHELF_NUMBERS_EMAIL": "me@example.com"})}})


def test_stripe_settings_reach_the_function():
    t = make(stripeProducts={"personal": "prod_1", "family": "prod_2"}, stripeAutomaticTax=True, posthogKey="phc_abc")
    t.has_resource_properties("AWS::Lambda::Function", {"Environment": {"Variables": Match.object_like({
        "STRIPE_PRODUCTS": "personal=prod_1,family=prod_2", "STRIPE_AUTOMATIC_TAX": "1",
        "POSTHOG_KEY": "phc_abc", "POSTHOG_HOST": "https://us.i.posthog.com"})}})
    # secrets never go into the template: only SSM parameter names
    body = str(t.to_json())
    for secret in ("KINSHELF_LICENCE_KEY", "STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET", "KINSHELF_SESSION_KEY"):
        assert secret not in body
    outputs = t.find_outputs("StripeWebhookUrl")
    assert outputs


def test_optional_budget_and_domain():
    t = make()
    t.resource_count_is("AWS::Budgets::Budget", 0)
    t = make(alertEmail="alerts@example.com", mailDomain="example.com", domainName="www.example.com",
             certificateArn="arn:aws:acm:us-east-1:111111111111:certificate/abc")
    t.has_resource_properties("AWS::Budgets::Budget", {"Budget": Match.object_like({"TimeUnit": "MONTHLY"})})
    t.resource_count_is("AWS::SES::EmailIdentity", 1)
    t.has_resource_properties("AWS::CloudFront::Distribution", {"DistributionConfig": Match.object_like(
        {"Aliases": ["www.example.com"]})})


def test_domain_from_hosted_zone_makes_certificate_records_and_dkim():
    t = make(domainName="handdowndrive.com", hostedZoneId="Z0123456789ABCDEFGHIJ")
    # CloudFront only takes certificates from us-east-1, so none is made in the stack's own region
    t.resource_count_is("AWS::CertificateManager::Certificate", 0)
    t.has_resource_properties("AWS::CloudFormation::CustomResource", {
        "DomainName": "handdowndrive.com", "SubjectAlternativeNames": ["www.handdowndrive.com"],
        "Region": "us-east-1", "HostedZoneId": "Z0123456789ABCDEFGHIJ"})
    t.has_resource_properties("AWS::CloudFront::Distribution", {"DistributionConfig": Match.object_like(
        {"Aliases": ["handdowndrive.com", "www.handdowndrive.com"]})})
    t.resource_count_is("AWS::Route53::RecordSet", 4 + 3 + 2)   # A + AAAA for both names, 3 DKIM CNAMEs, MAIL FROM MX + SPF
    t.has_resource_properties("AWS::SES::EmailIdentity", {"EmailIdentity": "handdowndrive.com"})
    t.has_resource_properties("AWS::Lambda::Function", {"Environment": {"Variables": Match.object_like({
        "KINSHELF_MAIL_FROM": "Hand-Down Drive <hello@handdowndrive.com>",
        "KINSHELF_SITE_URL": "https://handdowndrive.com"})}})


def test_domain_alone_is_not_used_until_dns_is_ready():
    t = make(domainName="handdowndrive.com")
    t.resource_count_is("AWS::CertificateManager::Certificate", 0)
    t.resource_count_is("AWS::CloudFormation::CustomResource", 0)
    dist = list(t.find_resources("AWS::CloudFront::Distribution").values())[0]["Properties"]["DistributionConfig"]
    assert "Aliases" not in dist


def test_resources_are_tagged_with_the_new_name():
    t = make()
    fn = list(t.find_resources("AWS::Lambda::Function").values())
    assert any({"Key": "app", "Value": "handdowndrive"} in f["Properties"].get("Tags", []) for f in fn)
    assert "kinshelf" not in json.dumps(t.find_outputs("*")).lower()


def test_waitlist_table():
    t = make()
    t.resource_count_is("AWS::DynamoDB::GlobalTable", 2)
    t.has_resource("AWS::DynamoDB::GlobalTable", {
        "DeletionPolicy": "Retain",
        "Properties": Match.object_like({
            "BillingMode": "PAY_PER_REQUEST",
            "KeySchema": [{"AttributeName": "platform", "KeyType": "HASH"},
                          {"AttributeName": "email", "KeyType": "RANGE"}]})})
    t.has_resource_properties("AWS::Lambda::Function", {"Environment": {"Variables": Match.object_like({
        "KINSHELF_WAITLIST_TABLE": Match.any_value()})}})
    t.has_output("WaitlistTableName", {})


def test_the_numbers_page_may_only_scan_the_waitlist_for_named_columns():
    t = make()
    said = [s for p in t.find_resources("AWS::IAM::Policy").values() for s in p["Properties"]["PolicyDocument"]["Statement"]
            if s["Action"] == "dynamodb:Scan"]
    # every key of the table has to be here, or AWS refuses the read; test_website_numbers checks no email is asked for
    assert len(said) == 1 and said[0]["Condition"] == {
        "ForAllValues:StringEquals": {"dynamodb:Attributes": ["platform", "email", "joined_at", "wants", "ref"]},
        "StringEquals": {"dynamodb:Select": "SPECIFIC_ATTRIBUTES"}}
    assert "numbers" not in __import__("handdowndrive_infra.site_stack", fromlist=["x"]).sitemap("https://k.example")


def test_the_sitemap_lists_every_guide():
    from handdowndrive_infra.site_stack import WEBSITE, sitemap
    guides = [p.name for p in (WEBSITE / "site").glob("guide-*.html")]
    assert guides and all(f"<loc>https://k.example/{g[:-5]}</loc>" in sitemap("https://k.example") for g in guides)


def test_the_sitemap_lists_the_blog():
    from handdowndrive_infra.site_stack import WEBSITE, sitemap
    pages = [p.stem for p in (WEBSITE / "site").glob("blog*.html")]
    assert "blog" in pages and len(pages) > 1
    assert all(f"<loc>https://k.example/{p}</loc>" in sitemap("https://k.example") for p in pages)


def test_link_previews_get_the_full_address():
    from handdowndrive_infra.site_stack import page_with_site_url, sitemap
    html = '<head><meta property="og:image" content="/assets/og.png"></head>'
    out = page_with_site_url(html, "https://k.example")
    assert 'content="https://k.example/assets/og.png"' in out and 'rel="canonical" href="https://k.example/"' in out
    page = '<html lang="en"><head></head>'
    assert "on-sale" not in page_with_site_url(page, "https://k.example")   # waitlist only until sales open
    assert '<html lang="en" class="on-sale">' in page_with_site_url(page, "https://k.example", on_sale=True)
    assert 'rel="canonical" href="https://k.example/prices"' in page_with_site_url(page, "https://k.example", path="/prices")
    html = (Path(__file__).resolve().parents[2] / "website" / "site" / "download.html").read_text("utf-8")
    links = re.findall(r'<a [^>]*data-file="\w+"( href="https://[^"]+")?', page_with_site_url(html, "https://k.example", on_sale=True))
    assert len(links) == 4 and all(links)   # the download works before its script has run, and without it
    assert not any(re.findall(r'<a [^>]*data-file="\w+"( href="https://[^"]+")?', page_with_site_url(html, "https://k.example")))
    assert all(f"<loc>https://k.example/{p}</loc>" in sitemap("https://k.example") for p in ("prices", "phone-photos"))
    assert "<loc>https://k.example/privacy</loc>" in sitemap("https://k.example") and ".html" not in sitemap("https://k.example")
    # the pictures the pages point at are in the repo (they used to be git-ignored along with photos)
    assets = Path(__file__).resolve().parents[2] / "website" / "site" / "assets"
    assert (assets / "og.png").exists() and (assets / "apple-touch-icon.png").exists()
    html = (assets.parent / "index.html").read_text("utf-8")
    assert 'content="/assets/og.png"' in html   # the form page_with_site_url rewrites


def test_alert_email_can_come_from_a_github_variable(monkeypatch):
    monkeypatch.setenv("KINSHELF_ALERT_EMAIL", "me@example.com")
    make().resource_count_is("AWS::Budgets::Budget", 1)


def test_api_function_name_is_an_output():
    make().has_output("ApiFunctionName", {})


def test_the_site_may_ask_gemma_through_our_project_and_nothing_else():
    t = make()
    mine = {name: [st for st in p["Properties"]["PolicyDocument"]["Statement"] if "bedrock" in str(st) or "marketplace" in str(st)]
            for name, p in t.find_resources("AWS::IAM::Policy").items()}
    api = next(v for k, v in mine.items() if k.startswith("ApiServiceRole"))
    assert [st["Action"] for st in api] == ["bedrock-mantle:CreateInference"]   # it can't make projects or change what they keep
    assert {"Fn::GetAtt": ["AiProject", "ProjectId"]} in api[0]["Resource"]["Fn::Join"][1]
    setup = next(v for k, v in mine.items() if k.startswith("AiSetupServiceRole"))
    assert "bedrock-mantle:ListTagsForResource" in str(setup)   # without it AWS doesn't even list projects
    assert "marketplace" not in str(setup) and "AccountDataRetention" not in str(setup)
    t.resource_count_is("AWS::Events::Rule", 0)


def test_asked_at_anthropic_there_is_nothing_to_set_up():
    t = make(aiModel="claude-haiku-5-5")
    t.resource_count_is("Custom::AiProject", 0)
    assert "bedrock" not in str(t.find_resources("AWS::IAM::Policy"))


CLAUDE = "us.anthropic.claude-haiku-5-5"


def test_with_claude_the_site_may_ask_that_model_and_nothing_else_of_bedrock():
    t = make(aiModel=CLAUDE)
    t.resource_count_is("AWS::Events::Rule", 1)
    policies = t.find_resources("AWS::IAM::Policy")
    mine = {name: [st for st in p["Properties"]["PolicyDocument"]["Statement"] if "bedrock" in str(st) or "marketplace" in str(st)]
            for name, p in policies.items()}
    api = next(v for k, v in mine.items() if k.startswith("ApiServiceRole"))
    assert [st["Action"] for st in api] == ["bedrock:InvokeModel"]   # it can't make projects, change retention or sign up for models
    words = str(api[0]["Resource"])
    assert words.count("foundation-model/anthropic.claude-haiku-5-5") == 3 and "inference-profile/us.anthropic.claude-haiku-5-5" in words
    assert "foundation-model/*" not in words and all(r in words for r in ("us-east-1", "us-east-2", "us-west-2"))
    setup = next(v for k, v in mine.items() if k.startswith("AiSetupServiceRole"))
    assert any("aws-marketplace:Subscribe" in st["Action"] for st in setup)


def test_cloud_tagging_settings_and_time():
    t = make()
    t.has_resource_properties("AWS::Lambda::Function", {
        "Timeout": 70, "Environment": {"Variables": Match.object_like({
            "KINSHELF_AI_MODEL": "google.gemma-4-31b", "KINSHELF_AI_EFFORT": "low", "KINSHELF_AI_DAILY_USD": "5",
            "KINSHELF_AI_MONTHLY_USD": "25", "KINSHELF_AI_PROJECT": {"Fn::GetAtt": ["AiProject", "ProjectId"]}})}})
    dist = list(t.find_resources("AWS::CloudFront::Distribution").values())[0]["Properties"]["DistributionConfig"]
    api = [o for o in dist["Origins"] if o.get("CustomOriginConfig") and o.get("OriginCustomHeaders")][0]
    assert api["CustomOriginConfig"]["OriginReadTimeout"] == 60


def test_replies_go_to_the_support_address():
    make(supportEmail="help@example.com").has_resource_properties("AWS::Lambda::Function", {
        "Environment": {"Variables": Match.object_like({"KINSHELF_REPLY_TO": "help@example.com"})}})


OURS = {"domainName": "handdowndrive.com", "hostedZoneId": "Z0123456789ABCDEFGHIJ"}


def test_trouble_is_emailed_and_stays_in_the_free_allowances():
    t = make(alertEmail="alerts@example.com", **OURS)
    t.has_resource_properties("AWS::SNS::Subscription", {"Protocol": "email", "Endpoint": "alerts@example.com"})
    alarms = [a["Properties"] for a in t.find_resources("AWS::CloudWatch::Alarm").values()]
    assert {a["MetricName"] for a in alarms} == {"Trouble", "Url5xxCount"}   # 10 alarms and 10 custom metrics are free
    assert all(a["TreatMissingData"] == "notBreaching" and a["AlarmActions"] and a["Period"] >= 60 for a in alarms)
    pattern = list(t.find_resources("AWS::Logs::MetricFilter").values())[0]["Properties"]["FilterPattern"]
    for words in ("wasn't sent", "NOBODY WAS TOLD", "CHECKOUT FAILED", "Traceback"):
        assert f'?"{words}"' in pattern
    # both services may write to the topic (its own default policy is gone once SES gets one)
    policy = list(t.find_resources("AWS::SNS::TopicPolicy").values())[0]["Properties"]["PolicyDocument"]["Statement"]
    assert {p["Principal"]["Service"] for p in policy} == {"cloudwatch.amazonaws.com", "ses.amazonaws.com"}
    # the deploy log is public and prints resource names: the address may not be in one
    assert not any("example" in name.lower() for name in t.to_json()["Resources"])
    t.resource_count_is("AWS::WAFv2::WebACL", 0)


def test_the_words_the_alarm_looks_for_are_the_ones_the_site_logs():
    backend = Path(__file__).resolve().parents[2] / "website" / "backend" / "kinshelf_web"
    said = "".join(f.read_text("utf-8") for f in backend.glob("*.py"))
    assert "wasn't sent" in said and "NOBODY WAS TOLD" in said and "traceback.print_exc()" in said


def test_bounced_emails_reach_the_owner():
    t = make(alertEmail="alerts@example.com", **OURS)
    t.has_resource_properties("AWS::SES::EmailIdentity", {
        "ConfigurationSetAttributes": Match.any_value(), "MailFromAttributes": {"MailFromDomain": "bounce.handdowndrive.com"}})
    dest = list(t.find_resources("AWS::SES::ConfigurationSetEventDestination").values())[0]
    assert set(dest["Properties"]["EventDestination"]["MatchingEventTypes"]) >= {"bounce", "complaint"}
    assert any(d.startswith("AlertsPolicy") for d in dest["DependsOn"])   # SES tries the topic when it's set up
    # sending with a default configuration set needs its own permission, in place before the domain uses it
    identity = list(t.find_resources("AWS::SES::EmailIdentity").values())[0]
    grant = t.to_json()["Resources"][identity["DependsOn"][0]]["Properties"]["PolicyDocument"]["Statement"][0]
    assert grant["Action"] == ["ses:SendEmail", "ses:SendRawEmail"] and "configuration-set/" in json.dumps(grant["Resource"])


def test_no_alarms_without_an_alert_email():
    t = make(**OURS)
    for kind in ("AWS::SNS::Topic", "AWS::CloudWatch::Alarm", "AWS::Logs::MetricFilter", "AWS::SES::ConfigurationSet"):
        t.resource_count_is(kind, 0)


def test_dmarc_only_in_our_own_zone_and_never_over_another():
    def dmarc(t):
        return [r["Properties"]["Create"] for r in t.find_resources("Custom::AWS").values()]
    assert dmarc(make(mailDomain="example.com")) == []
    [call] = dmarc(make(**OURS))
    call = json.loads(call)
    change = call["parameters"]["ChangeBatch"]["Changes"][0]
    assert change["Action"] == "CREATE" and call["ignoreErrorCodesMatching"] == "InvalidChangeBatch"
    assert change["ResourceRecordSet"]["ResourceRecords"] == [{"Value": '"v=DMARC1; p=none"'}]


def test_the_api_gets_the_real_visitor_address():
    t = make()
    dist = list(t.find_resources("AWS::CloudFront::Distribution").values())[0]["Properties"]["DistributionConfig"]
    assert [f["EventType"] for f in dist["CacheBehaviors"][0]["FunctionAssociations"]] == ["viewer-request"]
    code = "".join(f["Properties"]["FunctionCode"] for f in t.find_resources("AWS::CloudFront::Function").values())
    assert "headers['x-viewer-ip'] = { value: event.viewer.ip }" in code


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
def test_page_addresses_go_without_html_and_old_links_still_work():
    from handdowndrive_infra.site_stack import address_js
    cases = [["/", {}], ["/contact", {}], ["/styles.css", {}], ["/assets/og.png", {}],
             ["/contact.html", {}], ["/index.html", {}], ["/thanks.html", {"session": {"value": "ord_1"}, "a": {"value": ""}}],
             ["/contact/", {}], ["/x.html", {"r": {"value": "1", "multiValue": [{"value": "1"}, {"value": "2"}]}}],
             ["//evil.example/a.html", {}], ["/\\\\evil.example/", {}],
             *(["/", {"ref": {"value": r}, "fbclid": {"value": "x"}}] for r in ("ad-full-2", "AD-BILL", "ad-story-2", "ad-fuller")), ["/prices", {"ref": {"value": "ad-full"}}]]
    js = address_js([]) + f"""console.log(JSON.stringify({json.dumps(cases)}.map(function (c) {{
      var r = handler({{ request: {{ uri: c[0], querystring: c[1] }} }});
      return r.statusCode ? r.statusCode + ' ' + r.headers.location.value : r.uri; }})))"""
    out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert out == ["/", "/contact.html", "/styles.css", "/assets/og.png",
                   "301 /contact", "301 /", "301 /thanks?session=ord_1&a", "301 /contact", "301 /x?r=1&r=2",
                   "301 /evil.example/a", "301 /evil.example",
                   "302 /phone-photos?ref=ad-full-2&fbclid=x", "302 /phone-photos?ref=AD-BILL&fbclid=x", "/", "/", "/prices.html"]   # never off to another site


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
def test_an_experiment_splits_an_ads_visitors_the_same_way_here_and_at_the_edge():
    import sys
    from handdowndrive_infra.site_stack import WEBSITE, address_js
    sys.path.insert(0, str(WEBSITE / "backend"))
    from kinshelf_web.experiments import send_to
    two = [{"id": 3, "page": "/", "refs": ["ad-story", "ad-names"], "running": True,
            "versions": [{"id": "a", "page": "/", "share": 34}, {"id": "b", "page": "/prices", "share": 33}, {"id": "c", "page": "/blog", "share": 33}]},
           {"id": 4, "page": "/", "refs": ["ad-tapes"], "running": False, "versions": [{"id": "a", "page": "/", "share": 50}, {"id": "b", "page": "/blog", "share": 50}]}]
    visits = [["/", r, f"10.{i % 7}.{i}.9", f"Mozilla/5.0 (Windows NT 10.0) Chrome/{100 + i % 9}"] for i in range(600) for r in ("ad-story-3",)]
    visits += [["/", "AD-NAMES", "2001:db8::1", "Mozilla/5.0"], ["/", "ad-story-3-x3b", "10.0.0.1", "M"], ["/", "ad-storyteller", "10.0.0.1", "M"], ["/", "ad-tapes", "10.0.0.1", "M"],
               ["/prices", "ad-story", "10.0.0.1", "M"], ["/", "ad-story", "10.0.0.1", "facebookexternalhit/1.1"], ["/", "ad-story-much-longer", "10.0.0.1", "M"], ["/", "ad-full", "10.0.0.1", "M"]]
    js = address_js(two) + f"""console.log(JSON.stringify({json.dumps(visits)}.map(function (v) {{
      var r = handler({{ viewer: {{ ip: v[2] }}, request: {{ uri: v[0], headers: {{ 'user-agent': {{ value: v[3] }} }}, querystring: {{ ref: {{ value: v[1] }}, fbclid: {{ value: 'x' }} }} }} }});
      return r.statusCode ? [r.statusCode, r.headers.location.value, (r.headers['cache-control'] || {{}}).value || ''] : null; }})))"""
    edge = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    here = [send_to(two, *v) for v in visits]
    assert edge[:-1] == [h and [302, f"{h[0]}?ref={h[1]}&fbclid=x", "no-store"] for h in here[:-1]]
    assert edge[-1] == [302, "/phone-photos?ref=ad-full&fbclid=x", ""] and here[-1] is None
    assert all(here[:601]) and not any(here[601:])
    counts = [sum(h[1].endswith("x3" + v) for h in here[:600]) for v in "abc"]
    assert sum(counts) == 600 and min(counts) > 160


def test_claude_on_bedrock_is_tried_again_every_hour():
    make(aiModel=CLAUDE).has_resource_properties("AWS::Events::Rule", {"ScheduleExpression": "rate(1 hour)", "Targets": [
        Match.object_like({"Input": '{"TryAgain":"us.anthropic.claude-haiku-5-5"}'})]})


def test_other_ais_are_compared_only_when_named():
    make().resource_count_is("Custom::AiCompare", 0)
    t = make(aiCompare="google.gemma-4-31b=8 us.amazon.nova-2-lite-v1:0")
    t.resource_count_is("Custom::AiCompare", 2)
    t.has_output("SaysGoogleGemma431bSteady", {})
    t.has_resource_properties("Custom::AiCompare", {"Model": "google.gemma-4-31b", "Times": "8"})
    words = str(next(p for k, p in t.find_resources("AWS::IAM::Policy").items() if k.startswith("AiCompareServiceRole")))
    assert "foundation-model/amazon.nova-2-lite-v1:0" in words and "foundation-model/*" not in words and "marketplace" not in words

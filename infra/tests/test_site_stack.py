"""The CDK stack builds, and keeps the cheap, safe choices. Skipped when aws-cdk-lib isn't installed."""
import json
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
    t.has_resource("AWS::DynamoDB::GlobalTable", {"DeletionPolicy": "Retain"})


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
    t.resource_count_is("AWS::Route53::RecordSet", 4 + 3)   # A + AAAA for both names, 3 DKIM CNAMEs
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


def test_the_numbers_page_can_count_the_waitlist_but_not_read_emails():
    t = make()
    said = [s for p in t.find_resources("AWS::IAM::Policy").values() for s in p["Properties"]["PolicyDocument"]["Statement"]
            if s["Action"] == "dynamodb:Scan"]
    assert len(said) == 1 and said[0]["Condition"] == {
        "ForAllValues:StringEquals": {"dynamodb:Attributes": ["platform", "joined_at", "wants", "ref"]},
        "StringEquals": {"dynamodb:Select": "SPECIFIC_ATTRIBUTES"}}
    assert "numbers" not in __import__("handdowndrive_infra.site_stack", fromlist=["x"]).sitemap("https://k.example")


def test_link_previews_get_the_full_address():
    from handdowndrive_infra.site_stack import page_with_site_url, sitemap
    html = '<head><meta property="og:image" content="/assets/og.png"></head>'
    out = page_with_site_url(html, "https://k.example")
    assert 'content="https://k.example/assets/og.png"' in out and 'rel="canonical" href="https://k.example/"' in out
    page = '<html lang="en"><head></head>'
    assert "on-sale" not in page_with_site_url(page, "https://k.example")   # waitlist only until sales open
    assert '<html lang="en" class="on-sale">' in page_with_site_url(page, "https://k.example", on_sale=True)
    assert "<loc>https://k.example/privacy.html</loc>" in sitemap("https://k.example")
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


def test_cloud_tagging_settings_and_time():
    t = make(aiModel="claude-sonnet-5-5")
    t.has_resource_properties("AWS::Lambda::Function", {
        "Timeout": 70, "Environment": {"Variables": Match.object_like({
            "KINSHELF_AI_MODEL": "claude-sonnet-5-5", "KINSHELF_AI_EFFORT": "low",
            "KINSHELF_AI_MONTHLY_REQUESTS": "3000"})}})
    assert "ANTHROPIC_API_KEY" not in str(t.to_json())   # the key stays in SSM (<prefix>/anthropic-api-key)
    dist = list(t.find_resources("AWS::CloudFront::Distribution").values())[0]["Properties"]["DistributionConfig"]
    api = [o for o in dist["Origins"] if o.get("CustomOriginConfig") and o.get("OriginCustomHeaders")][0]
    assert api["CustomOriginConfig"]["OriginReadTimeout"] == 60


def test_replies_go_to_the_support_address():
    make(supportEmail="help@example.com").has_resource_properties("AWS::Lambda::Function", {
        "Environment": {"Variables": Match.object_like({"KINSHELF_REPLY_TO": "help@example.com"})}})

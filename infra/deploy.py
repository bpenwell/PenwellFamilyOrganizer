#!/usr/bin/env python3
"""The few website setup steps that aren't the deploy itself, one command each. GitHub Actions deploys
(infra/DEPLOY-SETUP.md); these run in AWS CloudShell or on your computer, signed in to AWS.

    python3 infra/deploy.py setup     domain, sender, alert email and the business details the legal pages need
    python3 infra/deploy.py secrets   makes the session and licence signing keys, asks for the Stripe restricted key
    python3 infra/deploy.py stripe    after the first deploy: Stripe products + webhook, saves its signing secret,
                                      restarts the API. Run it again to switch Stripe from test mode to live.
    python3 infra/deploy.py check     what's still left before taking real orders; changes nothing
    python3 infra/deploy.py ai        Hand-Down Drive cloud (AI tags): does it answer, and what did it cost
    python3 infra/deploy.py ai off    stops it for everyone at once; `ai on` starts it again
    python3 infra/deploy.py ai key    saves our Anthropic key, for an aiModel at Anthropic
    python3 infra/deploy.py ai add ann@example.com 5000     gives a buyer's plan 5,000 more photos
    python3 infra/deploy.py numbers   a private link to your numbers page: visits, sign-ups, orders, what's left

Each step is safe to run again: it only does what isn't done yet (`stripe` asks before replacing anything).
Secrets go straight into SSM Parameter Store; the only one shown is the licence signing key, which you must
keep a copy of.
"""
import argparse
import getpass
import json
import os
import re
import secrets
import sys
import time
import urllib.request
from pathlib import Path

INFRA = Path(__file__).resolve().parent
ROOT = INFRA.parent
WEBSITE = ROOT / "website"
CDK_JSON = INFRA / "cdk.json"
SITE_STACK = "HandDownDriveSite"
LEGAL_PAGES = ("terms.html", "privacy.html", "refunds.html")
PLACEHOLDER_WEBHOOK = "whsec_pending"   # lets the first deploy start before Stripe knows the address

sys.path.insert(0, str(WEBSITE / "backend"))
sys.path.insert(0, str(WEBSITE))


# ---------------------------------------------------------------- settings and pages

def load_context(path=CDK_JSON):
    return json.loads(Path(path).read_text("utf-8"))["context"]


def save_context(updates, path=CDK_JSON):
    data = json.loads(Path(path).read_text("utf-8"))
    data["context"].update(updates)
    Path(path).write_text(json.dumps(data, indent=2) + "\n", "utf-8")


def prefix_of(ctx):
    return (ctx.get("ssmPrefix") or "/handdowndrive").rstrip("/")


def fill_legal(values, site=WEBSITE / "site"):
    """Swap the highlighted [Business legal name] / [State] / [support email] blanks for real values.
    Returns the pages it changed."""
    changed = []
    for page in LEGAL_PAGES:
        p = Path(site) / page
        text = new = p.read_text("utf-8")
        for label, value in values.items():
            if value:
                shown = f'<a href="mailto:{value}">{value}</a>' if label == "support email" else value
                new = new.replace(f'<span class="fill">[{label}]</span>', shown)
        if new != text:
            p.write_text(new, "utf-8")
            changed.append(page)
    return changed


def legal_blanks(site=WEBSITE / "site"):
    found = set()
    for page in LEGAL_PAGES:
        found |= set(re.findall(r'<span class="fill">\[([^\]]+)\]</span>', (Path(site) / page).read_text("utf-8")))
    return sorted(found)


# ---------------------------------------------------------------- AWS

def aws_session(required=True):
    try:
        import boto3
    except ImportError:
        if required:
            die("boto3 is missing: pip install boto3 (CloudShell has it)")
        return None
    s = boto3.Session(region_name=os.environ.get("AWS_REGION") or "us-east-2")
    try:
        s.account = s.client("sts").get_caller_identity()["Account"]
    except Exception as e:   # no credentials, expired sign-in, …
        if required:
            die(f"Not signed in to AWS ({type(e).__name__}). Use CloudShell, or `aws login` on your computer.")
        return None
    return s


def parameters(ssm, prefix, names):
    """{name: value} for the ones that exist (values decrypted only when asked for by `values`)."""
    resp = ssm.get_parameters(Names=[f"{prefix}/{n}" for n in names], WithDecryption=True)
    return {p["Name"].rsplit("/", 1)[1]: p["Value"] for p in resp.get("Parameters", [])}


def put_secret(ssm, prefix, name, value):
    ssm.put_parameter(Name=f"{prefix}/{name}", Value=value, Type="SecureString", Overwrite=True)


def stack_outputs(session, stack=SITE_STACK):
    try:
        st = session.client("cloudformation").describe_stacks(StackName=stack)["Stacks"][0]
    except Exception:
        return {}
    return {o["OutputKey"]: o["OutputValue"] for o in st.get("Outputs", [])}


def restart_api(session, function_name):
    """The API reads its secrets when it starts: a configuration change makes every running copy start fresh."""
    if function_name:
        session.client("lambda").update_function_configuration(
            FunctionName=function_name,
            Description=f"Hand-Down Drive website API (secrets changed {time.strftime('%Y-%m-%d %H:%M')})")


def find_zone(session, domain):
    """The public Route 53 hosted zone named exactly `domain`, as its id, or ''."""
    name = domain.rstrip(".") + "."
    for z in session.client("route53").list_hosted_zones_by_name(DNSName=name, MaxItems="1").get("HostedZones", []):
        if z["Name"] == name and not z.get("Config", {}).get("PrivateZone"):
            return z["Id"].rsplit("/", 1)[1]
    return ""


def ses_status(session, mail_domain):
    """(domain verified, out of the sandbox)"""
    sv2 = session.client("sesv2")
    try:
        prod = sv2.get_account().get("ProductionAccessEnabled", False)
    except Exception:
        prod = False
    try:
        ok = sv2.get_email_identity(EmailIdentity=mail_domain).get("VerifiedForSendingStatus", False)
    except Exception:
        ok = False
    return ok, prod


def site_answers(site_url):
    try:
        with urllib.request.urlopen(site_url + "/api/tiers", timeout=10) as r:
            return r.status == 200 and "tiers" in json.loads(r.read())
    except Exception:
        return False


# ---------------------------------------------------------------- helpers

def die(msg):
    print("\n✗ " + msg)
    sys.exit(1)


def ask(prompt, default=""):
    v = input(f"  {prompt}" + (f" [{default}]" if default else "") + ": ").strip()
    return v or default


def yes(prompt, default=True):
    v = input(f"  {prompt} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
    return default if not v else v.startswith("y")


# ---------------------------------------------------------------- commands

def cmd_setup(a):
    ctx = load_context()
    print("Website settings. Press Enter to keep the value in [brackets]. They're saved in the repo (the repo is\n"
          "public, and so are these: they appear on the site), so commit the files this changes.\n")
    domain = ask("Website address without https://", ctx.get("domainName", "")).lower()
    domain = domain.removeprefix("https://").removeprefix("http://").strip("/")
    updates = {"domainName": domain}
    if domain and not ctx.get("hostedZoneId") and not ctx.get("certificateArn"):
        s = aws_session(required=False)
        zone = find_zone(s, domain) if s else ""
        if zone:
            print(f"  Found its Route 53 hosted zone {zone}: certificate, DNS and email records are automatic.")
            updates["hostedZoneId"] = zone
        else:
            print("  No Route 53 hosted zone for it yet (or not signed in). Register the domain in Route 53, or\n"
                  "  make a hosted zone for it, then run setup again (DEPLOY-SETUP.md, After the first deploy).")
    save_context(updates)
    print("\n  Cost alerts: the address the $1/month budget alarm emails. It's personal, so it isn't saved in the\n"
          "  repo: add it on GitHub as the repository variable ALERT_EMAIL (Settings › Secrets and variables ›\n"
          "  Actions › Variables) and the next deploy turns the alarm on.")
    blanks = legal_blanks()
    if blanks:
        print("\n  The terms, privacy and refunds pages need a few details:")
        values = {b: ask(b) for b in blanks}
        for page in fill_legal(values):
            print(f"  Filled in website/site/{page}")
    print("\nSaved. Commit infra/cdk.json and website/site/*.html; merging to main deploys them.")


def key_mode(key):
    """'test' or 'live' for a Stripe key, '' when it's neither."""
    m = re.match(r"(?:rk|sk)_(test|live)_", key)
    return m.group(1) if m else ""


def ask_site_key(mode=""):
    """The Stripe key the website keeps. `mode`: only take a key of that mode ('test' or 'live')."""
    print("  The Stripe key the website keeps. Start in a sandbox: Stripe › account name (top left) › Sandboxes ›\n"
          "  open one › API keys › the secret key it comes with (sk_test_…) is fine. For real sales, outside the\n"
          "  sandbox: Create secret key, name it 'Hand-Down Drive website', custom permissions, Checkout Sessions:\n"
          "  Write and everything else None (rk_live_…).")
    key = getpass.getpass(f"  {mode or 'test or live'} key (nothing shows as you paste): ").strip()
    if not key_mode(key):
        die("That isn't a Stripe secret key (they start with rk_test_, sk_test_, rk_live_ or sk_live_).")
    if mode and key_mode(key) != mode:
        die(f"That is a {key_mode(key)} key; this needs a {mode} one. Nothing was changed.")
    print(f"  That's a {key_mode(key)} key"
          + (": the site will take real money once `stripe` has run." if key_mode(key) == "live" else "."))
    return key


def ensure_secrets(s, prefix):
    """Makes or asks for each missing secret. Returns the names it saved."""
    ssm = s.client("ssm")
    have = parameters(ssm, prefix, ["session-key", "licence-signing-key", "stripe-secret-key", "stripe-webhook-secret"])
    saved = []
    if "session-key" not in have:
        put_secret(ssm, prefix, "session-key", secrets.token_hex(32))
        saved.append("session-key")
        print("  Made the session key.")
    if "licence-signing-key" not in have:
        from kinshelf_web.licence import new_private_key, public_key_hex
        private = new_private_key()
        put_secret(ssm, prefix, "licence-signing-key", private)
        saved.append("licence-signing-key")
        print("  Made the licence signing key. Copy these two lines into your password manager NOW; this is the\n"
              "  only time they're shown. Without the private key no new licence keys can be made (sold keys keep\n"
              "  working). The public key goes into familyphotos/licensing.py so the app can check keys.\n\n"
              f"    private (secret): {private}\n    public (for the app): {public_key_hex(private)}\n")
    if "stripe-secret-key" not in have:
        put_secret(ssm, prefix, "stripe-secret-key", ask_site_key())
        saved.append("stripe-secret-key")
    if "stripe-webhook-secret" not in have:
        put_secret(ssm, prefix, "stripe-webhook-secret", PLACEHOLDER_WEBHOOK)
        saved.append("stripe-webhook-secret")
        print("  Put a placeholder webhook secret, so the first deploy starts (`stripe` replaces it).")
    if not saved:
        print("  All four secrets are already there.")
    return saved


def cmd_secrets(a):
    s = aws_session()
    prefix = prefix_of(load_context())
    print(f"AWS account {s.account}, {s.region_name}, secrets under {prefix}/")
    saved = ensure_secrets(s, prefix)
    if saved:
        restart_api(s, stack_outputs(s).get("ApiFunctionName"))


def wire_stripe(http, webhook_url):
    """Products + webhook. Returns the webhook signing secret (a new endpoint if needed, since Stripe shows
    an endpoint's secret only when it's made)."""
    import stripe_setup
    for pid, what in stripe_setup.ensure_products(http):
        print(f"  Product {pid}: {what}")
    ep, secret = stripe_setup.ensure_webhook(http, webhook_url)
    if not secret:
        ep, secret = stripe_setup.ensure_webhook(http, webhook_url, new_secret=True)
    print(f"  Webhook {ep} → {webhook_url}")
    return secret


def try_checkouts(site_key, site_url, ctx, http=None):
    """Opens a payment page for every plan and drive with the website's own key, exactly as the site will, and closes
    each again: nobody pays, nothing is charged. Finds a missing permission, product or tax setting before a buyer does."""
    from kinshelf_web.config import Settings
    from kinshelf_web.payments import PaymentError, StripePayments
    s = Settings(payments="stripe", stripe_secret_key=site_key,
                 stripe_automatic_tax=bool(ctx.get("stripeAutomaticTax")))
    s.stripe_products.update(ctx.get("stripeProducts") or {})
    pay = StripePayments(s, http=http)
    tiers, drives = s.tiers["tiers"], (s.tiers.get("drives") or {}).get("options", [])
    for tier, drive in [(t, None) for t in tiers] + [(t, d) for d in drives for t in tiers]:
        what = " + ".join(x["name"] for x in (drive, tier) if x)
        try:
            cs = pay.http("POST", "/checkout/sessions",
                          pay.session_params("setup-check", tier, "setup-check@example.com", site_url, drive=drive))
            pay.http("POST", f"/checkout/sessions/{cs['id']}/expire")
        except PaymentError as e:
            die(f"Stripe wouldn't open the payment page for {what}: {e}\n"
                "  The website still uses its old key. If Stripe names a missing permission, add it to the website's key\n"
                "  (Stripe › API keys › the key › Edit) and run this again.")
        print(f"  Payment page for {what}: opens")


def cmd_stripe(a):
    import stripe_setup
    s = aws_session()
    ctx = load_context()
    prefix = prefix_of(ctx)
    out = stack_outputs(s)
    if not out.get("StripeWebhookUrl"):
        die("The site isn't deployed yet: run the Website and infra action on GitHub first.")
    ssm = s.client("ssm")
    have = parameters(ssm, prefix, ["stripe-secret-key", "stripe-webhook-secret"])
    site_key = have.get("stripe-secret-key", "")
    if have.get("stripe-webhook-secret", PLACEHOLDER_WEBHOOK) != PLACEHOLDER_WEBHOOK:
        print("Stripe is already wired up. Running this again replaces the Stripe key and webhook, for example to\n"
              "switch from test mode to live.")
        if not yes("Replace them?", default=False):
            return 1
        site_key = ask_site_key()
    print("\nMaking the Stripe products and webhook. This needs a full-access key once (sk_test_… or sk_live_…).\n"
          "It's used for this minute only and never saved.")
    setup_key = stripe_setup.ask_secret_key()
    mode = key_mode(setup_key)
    if key_mode(site_key) != mode:   # products and webhooks of one mode don't exist in the other
        print(f"\n  The website's own key is a {key_mode(site_key) or 'missing'} one and this is a {mode} one: they must match.")
        site_key = ask_site_key(mode)
    http = stripe_setup.client(setup_key)
    stripe_setup.ensure_products(http)
    try_checkouts(site_key, out["StripeWebhookUrl"].split("/api/")[0], ctx)   # before anything the site uses changes
    secret = wire_stripe(http, out["StripeWebhookUrl"])
    if site_key != have.get("stripe-secret-key"):
        put_secret(ssm, prefix, "stripe-secret-key", site_key)
    put_secret(ssm, prefix, "stripe-webhook-secret", secret)
    restart_api(s, out.get("ApiFunctionName"))
    print("  Saved the webhook signing secret and restarted the API.")
    print("\n✓ Stripe is wired up, in " + ("LIVE mode: once sales open, the site takes real money." if mode == "live" else
          "test mode. The live site won't sell in test mode; run this again with live keys to open sales."))


def ai_words(store, site_answer=None):
    """Hand-Down Drive cloud in a few lines: on or off, whether the AI answers, and what it cost."""
    day = time.strftime("%Y-%m-%d", time.gmtime())
    lines = ["AI tags are " + ("OFF for everyone" if store.counters("AICLOUD", "SWITCH").get("off") else "on")]
    if site_answer is not None:
        lines.append("The AI answers" if site_answer.get("works") else f"The AI does not answer: {site_answer.get('why') or 'not tried yet'}")
    for name, sk in (("Today", day), ("This month", day[:7])):
        row = store.counters("AICLOUD", sk)
        lines.append(f"{name}: {row.get('photos', 0):,} photos, ${row.get('micros', 0) / 1e6:.2f}")
    return lines


def save_ai_key(ssm, prefix, key):
    """Our Anthropic key, for an `aiModel` that is asked there and not on Bedrock (kinshelf_web/anthropic_api.py). The site finds it within a minute."""
    key = "".join((key or "").split())
    if not key.startswith("sk-ant-"):
        die("That isn't an Anthropic API key (they start with sk-ant-). Nothing was changed.")
    put_secret(ssm, prefix, "anthropic-api-key", key)


def ai_do(store, what, email="", photos=0):
    """`on`, `off`, or `add`: more photos for the plan somebody bought."""
    if what in ("on", "off"):
        store.put_counters("AICLOUD", "SWITCH", {"off": what == "off"})
    elif what == "add":
        email = email.strip().lower()
        if not photos or not store.get_user(email):
            die("Say who bought the key and how many photos: python3 infra/deploy.py ai add ann@example.com 5000")
        print(f"{email} has {store.count('AIUSE#' + email, 'TOTAL', extra=photos)['extra']:,} photos more than the plan comes with.")


def cmd_ai(a):
    from kinshelf_web.store import DynamoStore
    s = aws_session()
    out = stack_outputs(s)
    if not out.get("TableName"):
        die("The site isn't set up yet: run `python3 infra/deploy.py check` to see what's left.")
    os.environ.setdefault("AWS_DEFAULT_REGION", s.region_name)
    store = DynamoStore(out["TableName"])
    if a.rest[:1] == ["key"]:
        prefix = prefix_of(load_context())
        save_ai_key(s.client("ssm"), prefix, getpass.getpass("  Anthropic API key (nothing shows as you paste): "))
        print(f"  Saved {prefix}/anthropic-api-key. It is only used when aiModel in infra/cdk.json is a model at Anthropic (claude-haiku-5-5).")
    elif a.rest:
        ai_do(store, a.rest[0], *(a.rest[1:2] or [""]), photos=int(a.rest[2]) if len(a.rest) > 2 else 0)
    try:
        req = urllib.request.Request(out["SiteUrlOut"] + "/api/tag/check", headers={"User-Agent": "HandDownDrive-check"})
        with urllib.request.urlopen(req, timeout=70) as r:
            answer = json.loads(r.read())
    except (OSError, ValueError) as e:
        answer = {"why": f"the site didn't say ({e})"}
    print("\n".join(ai_words(store, answer)))


def cmd_numbers(a):
    from kinshelf_web.numbers import make_link
    s = aws_session()
    key = parameters(s.client("ssm"), prefix_of(load_context()), ["session-key"]).get("session-key", "")
    site = stack_outputs(s).get("SiteUrlOut", "")
    if not key or not site:
        die("The site isn't set up yet: run `python3 infra/deploy.py check` to see what's left.")
    print("Open this within an hour, on the device you want to see the numbers on. It stays signed in there for 30 days,\nand \"Your link to this page\" there doesn't run out.\n"
          f"Don't share it: anyone who opens it sees your sales.\n\n  {make_link(key, site)}")


def cmd_check(a):
    from preflight import problems
    todo = problems()
    ctx = load_context()
    s = aws_session(required=False)
    if not s:
        todo.append("sign in to AWS (CloudShell, or `aws login`) to check the account too")
    else:
        prefix = prefix_of(ctx)
        print(f"AWS account {s.account}, region {s.region_name}")
        try:
            have = parameters(s.client("ssm"), prefix, ["session-key", "licence-signing-key",
                                                        "stripe-secret-key", "stripe-webhook-secret"])
            for n in ("session-key", "licence-signing-key", "stripe-secret-key"):
                if n not in have:
                    todo.append(f"secret {prefix}/{n}: python3 infra/deploy.py secrets")
            if have.get("stripe-webhook-secret", PLACEHOLDER_WEBHOOK) == PLACEHOLDER_WEBHOOK:
                todo.append("Stripe webhook: python3 infra/deploy.py stripe (after the first deploy)")
            if have.get("stripe-secret-key", "").startswith(("rk_test_", "sk_test_")):
                todo.append("Stripe is in test mode: python3 infra/deploy.py stripe with live keys to take real money")
        except Exception as e:
            todo.append(f"couldn't read SSM: {e}")
        mail = ctx.get("mailDomain") or (ctx.get("domainName") if ctx.get("hostedZoneId") else "")
        if mail:
            ok, prod = ses_status(s, mail)
            if not ok:
                todo.append(f"SES: {mail} isn't verified yet (its DNS records; automatic with Route 53, give it an hour)")
            if not prod:
                todo.append("SES: request production access, or key emails only reach verified addresses")
        out = stack_outputs(s)
        if not out:
            todo.append("deploy: GitHub › Actions › Website and infra › Run workflow")
        else:
            site = out.get("SiteUrlOut", "")
            print(f"Site: {site}")
            if not site_answers(site):
                todo.append(f"{site}/api/tiers doesn't answer (CloudWatch › Log groups › the ApiLogs group says why)")
    for t in todo:
        print("TODO", t)
    print("Ready to take orders" if not todo else f"{len(todo)} thing(s) left")
    return 1 if todo else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("command", choices=["setup", "secrets", "stripe", "check", "ai", "numbers"])
    ap.add_argument("rest", nargs="*", help="only for ai: on, off, or add <email> <photos>")
    a = ap.parse_args(argv)
    return {"setup": cmd_setup, "secrets": cmd_secrets, "stripe": cmd_stripe, "check": cmd_check,
            "ai": cmd_ai, "numbers": cmd_numbers}[a.command](a)


if __name__ == "__main__":
    sys.exit(main() or 0)

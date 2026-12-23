"""Set up Stripe for the website: the two products and the webhook. Safe to run again.

    python website/stripe_setup.py --webhook-url https://yourdomain/api/stripe/webhook

Asks for a Stripe secret key (sk_test_… or sk_live_…; it is used for this run only and never saved). It
  * makes the products kinshelf_personal and kinshelf_family if they're missing (tax code Downloadable
    Software, personal use; a default price at the list price, for Stripe's reports only: checkout charges
    what backend/tiers.json says),
  * adds the webhook endpoint with the five events the site handles, and prints its signing secret
    (whsec_…), which goes into SSM as <prefix>/stripe-webhook-secret. Stripe shows that secret only when the
    endpoint is made; if the endpoint is already there, its events are brought up to date and the secret is
    left as it is (`--new-secret` makes a fresh endpoint instead).

`python infra/deploy.py` runs this for you after the first deploy. It only ever talks to api.stripe.com.
"""
import argparse
import getpass
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))

from kinshelf_web.config import DEFAULT_PRODUCTS, load_tiers  # noqa: E402
from kinshelf_web.payments import DRIVE_TAX_CODE, STRIPE_API, STRIPE_VERSION, TAX_CODE, form_encode  # noqa: E402

WEBHOOK_EVENTS = ["checkout.session.completed", "checkout.session.async_payment_succeeded",
                  "charge.refunded", "charge.dispute.created", "charge.dispute.closed"]


class StripeError(Exception):
    pass


def client(secret_key):
    """http(method, path, params) -> dict, for one Stripe key."""
    def http(method, path, params=None):
        body = urllib.parse.urlencode(form_encode(params or {})).encode() if method == "POST" else None
        url = STRIPE_API + path + ("?" + urllib.parse.urlencode(form_encode(params)) if params and method == "GET" else "")
        req = urllib.request.Request(url, data=body, method=method, headers={
            "Authorization": f"Bearer {secret_key}", "Stripe-Version": STRIPE_VERSION})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                err = json.loads(e.read())["error"]
            except Exception:
                err = {"message": f"HTTP {e.code}"}
            if e.code == 404:
                return {"error": err, "missing": True}
            raise StripeError(err.get("message", f"HTTP {e.code}")) from None
    return http


def ensure_products(http, tiers=None, products=None):
    """Make each plan's product if it's missing. Returns [(product id, 'made' | 'already there')]."""
    tiers = tiers or load_tiers()
    products = products or DEFAULT_PRODUCTS
    out = []
    items = [(t, TAX_CODE, f"Hand-Down Drive {t['name']} licence key, one-time payment") for t in tiers["tiers"]]
    items += [(d, DRIVE_TAX_CODE, f"{d['capacity']} portable drive with Hand-Down Drive on it, shipped")
              for d in (tiers.get("drives") or {}).get("options", [])]
    for t, tax_code, description in items:
        pid = products.get(t["id"])
        if not pid:
            continue
        if not http("GET", f"/products/{pid}").get("missing"):
            out.append((pid, "already there"))
            continue
        http("POST", "/products", {
            "id": pid, "name": f"Hand-Down Drive {t['name']}", "tax_code": tax_code,
            "description": description,
            "default_price_data": {"currency": tiers.get("currency", "usd"),
                                   "unit_amount": int(t.get("list_price_cents", t["price_cents"]))}})
        out.append((pid, "made"))
    return out


def ensure_webhook(http, url, new_secret=False):
    """Returns (endpoint id, signing secret or '' when the endpoint was already there)."""
    found = [e for e in http("GET", "/webhook_endpoints", {"limit": 100}).get("data", []) if e.get("url") == url]
    if found and not new_secret:
        ep = found[0]
        if sorted(ep.get("enabled_events", [])) != sorted(WEBHOOK_EVENTS) or ep.get("status") != "enabled":
            http("POST", f"/webhook_endpoints/{ep['id']}", {"enabled_events": WEBHOOK_EVENTS, "disabled": False})
        return ep["id"], ""
    for ep in found:   # --new-secret: replace, since Stripe never shows an old endpoint's secret again
        http("DELETE", f"/webhook_endpoints/{ep['id']}")
    ep = http("POST", "/webhook_endpoints", {
        "url": url, "enabled_events": WEBHOOK_EVENTS, "api_version": STRIPE_VERSION,
        "description": "Hand-Down Drive website: fulfil paid orders, revoke refunded keys"})
    return ep["id"], ep.get("secret", "")


def ask_secret_key(mode_hint=""):
    print("Stripe full-access secret key: in a sandbox, API keys > the secret key it comes with; for real sales,\n"
          "API keys > Create secret key > Full access (delete it in Stripe afterwards)"
          + (f" ({mode_hint})" if mode_hint else "") + ". Used for this run only, never saved.")
    key = getpass.getpass("  sk_…: ").strip()
    if not key.startswith("sk_"):
        raise SystemExit("That isn't a Stripe secret key (they start with sk_test_ or sk_live_).")
    return key


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--webhook-url", help="https://…/api/stripe/webhook (the StripeWebhookUrl deploy output)")
    ap.add_argument("--new-secret", action="store_true", help="replace the endpoint to get a new signing secret")
    a = ap.parse_args(argv)
    http = client(ask_secret_key())
    for pid, what in ensure_products(http):
        print(f"Product {pid}: {what}")
    if a.webhook_url:
        ep, secret = ensure_webhook(http, a.webhook_url, a.new_secret)
        print(f"Webhook {ep} at {a.webhook_url}")
        if secret:
            print(f"Signing secret (goes into SSM as …/stripe-webhook-secret): {secret}")
        else:
            print("The endpoint was already there, so its secret is unchanged (--new-secret for a fresh one).")


if __name__ == "__main__":
    main()

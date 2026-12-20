"""Checkout: Stripe Checkout in production (one-time payment), a fake card page locally.

Stripe is called over plain HTTPS (no SDK), and webhooks are checked with Stripe's
documented HMAC-SHA256 signature scheme.
"""
import hashlib
import hmac
import json
import secrets
import time
import urllib.parse
import urllib.request


class MockPayments:
    name = "mock"

    def create_checkout(self, tier, email, currency, success_url, cancel_url):
        sid = "mock_" + secrets.token_urlsafe(18)
        return sid, "/mock-checkout.html?session=" + urllib.parse.quote(sid)


class StripePayments:
    name = "stripe"
    API = "https://api.stripe.com/v1"

    def __init__(self, secret_key, webhook_secret):
        self.key, self.webhook_secret = secret_key, webhook_secret

    def _post(self, path, fields):
        req = urllib.request.Request(self.API + path, data=urllib.parse.urlencode(fields).encode(),
                                     headers={"Authorization": f"Bearer {self.key}"})
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.loads(r.read())

    def create_checkout(self, tier, email, currency, success_url, cancel_url):
        s = self._post("/checkout/sessions", {
            "mode": "payment",
            "customer_email": email,
            "line_items[0][quantity]": 1,
            "line_items[0][price_data][currency]": currency,
            "line_items[0][price_data][unit_amount]": tier["price_cents"],
            "line_items[0][price_data][product_data][name]": f"Kinshelf – {tier['name']}",
            "metadata[tier]": tier["id"],
            "metadata[email]": email,
            "allow_promotion_codes": "true",
            "success_url": success_url + "?session={CHECKOUT_SESSION_ID}",
            "cancel_url": cancel_url,
        })
        return s["id"], s["url"]

    def read_webhook(self, payload, sig_header, tolerance=300, now=None):
        """Return the event dict if the Stripe-Signature header is valid, else None."""
        return verify_stripe_signature(payload, sig_header, self.webhook_secret, tolerance, now)


def verify_stripe_signature(payload, sig_header, secret, tolerance=300, now=None):
    if not secret or not sig_header:
        return None
    parts = {}
    for item in sig_header.split(","):
        k, _, v = item.strip().partition("=")
        parts.setdefault(k, []).append(v)
    try:
        ts = int(parts["t"][0])
    except (KeyError, ValueError):
        return None
    if abs((now or time.time()) - ts) > tolerance:
        return None
    signed = f"{ts}.".encode() + payload
    want = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(want, v) for v in parts.get("v1", [])):
        return None
    return json.loads(payload)


def make_payments(settings):
    if settings.payments == "stripe":
        return StripePayments(settings.stripe_secret_key, settings.stripe_webhook_secret)
    return MockPayments()

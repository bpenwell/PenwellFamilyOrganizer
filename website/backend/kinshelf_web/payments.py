"""Checkout: Stripe in production (hosted Checkout page, one-time payment), a pretend card page locally.

The backend makes a Stripe Checkout Session and sends the buyer to its URL; Stripe's signed webhook
(`checkout.session.completed`) says when the order is paid. The amount comes from tiers.json (inline
`price_data` on the plan's Stripe product), so prices still live in one file. Stripe is called over plain
HTTPS (no SDK: Lambda has only the standard library and boto3).
"""
import hashlib
import hmac
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

STRIPE_API = "https://api.stripe.com/v1"
STRIPE_VERSION = "2025-03-31.basil"   # pinned so a Stripe default change can't alter the webhook shape
# Stripe tax code "Downloadable Software - personal use" (checked in Stripe's tax code list, Dec 2026)
TAX_CODE = "txcd_10202000"


class PaymentError(Exception):
    pass


class MockPayments:
    name = "mock"

    def checkout(self, order_id, tier, email, site_url):
        return {"url": "/mock-checkout.html?session=" + urllib.parse.quote(order_id)}


def form_encode(data, prefix=""):
    """Stripe's form encoding: nested dicts and lists as a[b][0][c]=v."""
    out = []
    items = data.items() if isinstance(data, dict) else enumerate(data)
    for k, v in items:
        key = f"{prefix}[{k}]" if prefix else str(k)
        if isinstance(v, (dict, list)):
            out.extend(form_encode(v, key))
        elif isinstance(v, bool):
            out.append((key, "true" if v else "false"))
        elif v is not None:
            out.append((key, str(v)))
    return out


class StripePayments:
    name = "stripe"

    def __init__(self, settings, http=None):
        self.s = settings
        self.http = http or self._http

    def _http(self, method, path, params=None, idempotency_key=None):
        body = urllib.parse.urlencode(form_encode(params or {})).encode() if method == "POST" else None
        headers = {"Authorization": f"Bearer {self.s.stripe_secret_key}", "Stripe-Version": STRIPE_VERSION}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        req = urllib.request.Request(STRIPE_API + path, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read())["error"]["message"]
            except Exception:
                msg = f"HTTP {e.code}"
            raise PaymentError(msg) from None
        except (urllib.error.URLError, TimeoutError) as e:
            raise PaymentError(str(e)) from None

    def session_params(self, order_id, tier, email, site_url):
        product = self.s.stripe_products.get(tier["id"])
        if not product or not self.s.stripe_secret_key:
            raise ValueError("This plan isn't on sale yet")
        currency = self.s.tiers.get("currency", "usd")
        price = {"currency": currency, "product": product, "unit_amount": int(tier["price_cents"])}
        p = {
            "mode": "payment",
            "line_items": [{"price_data": price, "quantity": 1}],
            "customer_email": email,
            "client_reference_id": order_id,
            "metadata": {"order": order_id, "tier": tier["id"]},
            "payment_intent_data": {"metadata": {"order": order_id, "tier": tier["id"]},
                                    "description": f"Hand-Down Drive {tier['name']}",
                                    # card statements read "HANDDOWN* DRIVE" (account short descriptor HANDDOWN)
                                    "statement_descriptor_suffix": "DRIVE"},
            "success_url": f"{site_url}/thanks.html?session={urllib.parse.quote(order_id)}",
            "cancel_url": f"{site_url}/#pricing",
            "submit_type": "pay",
            "allow_promotion_codes": self.s.stripe_promo_codes,
            "custom_text": {"submit": {"message": (
                f"Your licence key arrives by email right after paying. By paying you agree to the terms "
                f"({site_url}/terms.html) and the refund policy ({site_url}/refunds.html).")}},
        }
        if self.s.stripe_automatic_tax:
            price["tax_behavior"] = "exclusive"
            p["automatic_tax"] = {"enabled": True}
            p["billing_address_collection"] = "required"
        return p

    def checkout(self, order_id, tier, email, site_url):
        params = self.session_params(order_id, tier, email, site_url)
        try:
            cs = self.http("POST", "/checkout/sessions", params, idempotency_key=order_id)
        except PaymentError as e:
            raise ValueError("The payment page couldn't open. Please try again in a minute.") from e
        return {"url": cs["url"], "stripe_session": cs["id"]}


def verify_stripe_signature(payload, header, secret, tolerance=300, now=None):
    """The event dict if the Stripe-Signature header (t=...,v1=...) is valid, else None.
    Signed text is t + '.' + the raw body, HMAC-SHA256 with the endpoint's signing secret (whsec_...)."""
    if not secret or not header:
        return None
    parts = {}
    for item in header.split(","):
        k, _, v = item.strip().partition("=")
        parts.setdefault(k, []).append(v)
    try:
        ts = int(parts["t"][0])
    except (KeyError, ValueError):
        return None
    if abs((now or time.time()) - ts) > tolerance:
        return None
    want = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(want, v) for v in parts.get("v1", [])):
        return None
    try:
        return json.loads(payload)
    except ValueError:
        return None


def sign_stripe(payload, secret, now=None):
    """The header Stripe would send (tests and the local fake checkout)."""
    ts = int(now or time.time())
    return f"t={ts},v1=" + hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()


def new_order_id():
    return "ord_" + secrets.token_urlsafe(15)


def make_payments(settings):
    if settings.payments == "stripe":
        return StripePayments(settings)
    return MockPayments()

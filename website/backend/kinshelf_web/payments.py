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

from .config import SELLER

STRIPE_API = "https://api.stripe.com/v1"
STRIPE_VERSION = "2025-03-31.basil"   # pinned so a Stripe default change can't alter the webhook shape
# Stripe tax code "Downloadable Software - personal use" (checked in Stripe's tax code list, Dec 2026)
TAX_CODE = "txcd_10202000"
# Stripe tax code "General - Tangible Goods", for the drives we ship
DRIVE_TAX_CODE = "txcd_99999999"


SHOP_ICON = "https://handdowndrive.com/assets/icon-512.png"   # Stripe fetches it, so the live address also in tests
CHECKOUT_OPEN = 2 * 3600   # seconds a payment page stays open


class PaymentError(Exception):
    pass


class PaymentRefused(PaymentError):
    """Stripe answered, and said no."""


class MockPayments:
    name = "mock"

    def checkout(self, order_id, tier, email, site_url, drive=None, owner=False, gift=False, upgrade=None):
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
            raise PaymentRefused(msg) from None
        except (urllib.error.URLError, TimeoutError) as e:
            raise PaymentError(str(e)) from None

    def session_params(self, order_id, tier, email, site_url, drive=None, gift=False, upgrade=None):
        """A key (tier), a drive we ship, or both: one line each, the key's line less the bundle discount. `upgrade` {from, name, cents}:
        a key they have moves up to `tier`, on the same Stripe product, for only that much."""
        if not self.s.stripe_secret_key or not (tier or drive):
            raise ValueError("This plan isn't on sale yet")
        currency = self.s.tiers.get("currency", "usd")
        shop = self.s.tiers.get("drives") or {}
        prices, lines = [], []
        if drive:
            product = self.s.stripe_products.get(drive["id"])
            if not product:
                raise ValueError("This drive isn't on sale yet")
            prices.append({"currency": currency, "product": product, "unit_amount": int(drive["price_cents"])})
        if tier:
            product = self.s.stripe_products.get(tier["id"])
            if not product:
                raise ValueError("This plan isn't on sale yet")
            off = int(shop.get("bundle_discount_cents", 0)) if drive else 0
            prices.append({"currency": currency, "product": product, "unit_amount": int(upgrade["cents"]) if upgrade else int(tier["price_cents"]) - off})
        lines = [{"price_data": pr, "quantity": 1} for pr in prices]
        meta = {"order": order_id, "tier": tier["id"] if tier else "", "drive": drive["id"] if drive else "",
                **({"gift": "yes"} if gift else {})}
        what = " + ".join(x for x in (drive and drive["name"], tier and tier["name"]) if x) + (" (gift)" if gift else "")
        if upgrade:
            meta["upgrade"] = upgrade["from"]
            what = f"{upgrade['name']} to {tier['name']}"
        p = {
            "mode": "payment",
            "line_items": lines,
            "customer_email": email or None,   # none: the payment page asks for it
            "client_reference_id": order_id,
            "metadata": meta,
            "payment_intent_data": {"metadata": meta,
                                    "description": f"Hand-Down Drive {what}",
                                    # card statements read "HANDDOWN* DRIVE" (account short descriptor HANDDOWN)
                                    "statement_descriptor_suffix": "DRIVE"},
            "success_url": f"{site_url}/thanks?session={urllib.parse.quote(order_id)}",
            "cancel_url": f"{site_url}/account" if upgrade else f"{site_url}/prices#{'drives' if drive else 'pricing'}",
            "submit_type": "pay",
            # the top of the payment page: our name and look, whatever the Stripe account itself is called
            "branding_settings": {"display_name": "Hand-Down Drive", "font_family": "roboto_slab", "border_style": "rectangular",
                                  "button_color": "#b0451c", "background_color": "#fffaf0",
                                  "icon": {"type": "url", "url": SHOP_ICON}},
            # an old open tab can't pay for a drive that has sold out since (Stripe's own limit is 24 hours)
            "expires_at": int(time.time()) + CHECKOUT_OPEN,
            "allow_promotion_codes": self.s.stripe_promo_codes and not upgrade,   # a code is for a first key; this is already the difference
            "custom_text": {"submit": {"message": (
                ((f"This moves your {upgrade['name']} key to {tier['name']}. Your key keeps working, and we email you right after paying. " if upgrade else
                  "We email a gift card to the address you give here, for you to print. Nothing is sent to anyone else. The 30 days for a refund start today. " if gift else
                  "Your key will be registered to the email address you check out with. You'll get an email once it's registered, right after you pay. ") + "You're buying a licence to use Hand-Down Drive, "
                 "not ownership of the software. " if tier else "")
                + "For buyers in the United States only. "
                + ("Your drive ships within about a week, and we email you when it does. " if drive else "")
                # Stripe shows Markdown links here (docs.stripe.com/payments/checkout/custom-components, "Customize text and policies")
                + f"Sold by {SELLER}. By paying you agree to the [terms]({site_url}/terms) and the [refund policy]({site_url}/refunds).")}},
        }
        if drive:
            p["shipping_address_collection"] = {"allowed_countries": list(shop.get("ship_to") or ["US"])}
            p["phone_number_collection"] = {"enabled": True}   # for the carrier
            cents = int(shop.get("shipping_cents", 0))
            p["shipping_options"] = [{"shipping_rate_data": {
                "type": "fixed_amount", "fixed_amount": {"amount": cents, "currency": currency},
                "display_name": "Free shipping" if not cents else "Shipping",
                # about a week before it leaves (tiers.json "ships_in"), then the carrier: refunds.html says the same
                "delivery_estimate": {"minimum": {"unit": "business_day", "value": 7},
                                      "maximum": {"unit": "business_day", "value": 12}}}}]
        if not drive:   # a key ships nowhere: the billing address says which state's sales tax applies. With Stripe Tax on, "auto" asks for
            p["billing_address_collection"] = "auto" if self.s.stripe_automatic_tax else "required"   # only what the tax needs: fewer boxes to fill in
        if self.s.stripe_automatic_tax:
            for pr in prices:
                pr["tax_behavior"] = "exclusive"
            p["automatic_tax"] = {"enabled": True}
        return p

    def checkout(self, order_id, tier, email, site_url, drive=None, owner=False, gift=False, upgrade=None):
        params = self.session_params(order_id, tier, email, site_url, drive=drive, gift=gift, upgrade=upgrade)
        if owner:
            params["cancel_url"] = f"{site_url}/numbers"
            params.pop("automatic_tax", None)   # nothing is sold; Stripe refuses the page where Stripe Tax isn't set up (test mode)
            if self.s.stripe_live:   # the owner pays nothing; in test mode a test card pays the full price, as a buyer would
                for line in params["line_items"]:
                    line["price_data"]["unit_amount"] = 0
        try:
            cs = self.http("POST", "/checkout/sessions", params, idempotency_key=order_id)
        except PaymentRefused as e:   # looks must never cost a sale: once more, plain
            print(f"Stripe refused the payment page, trying it without our branding: {e}")
            params.pop("branding_settings")
            cs = self.http("POST", "/checkout/sessions", params, idempotency_key=order_id + "-plain")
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

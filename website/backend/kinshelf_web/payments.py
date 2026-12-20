"""Checkout: Paddle in production (one-time payment, Paddle is the merchant of record and handles sales
tax and VAT), a pretend card page locally.

Paddle checkout opens in the page itself (Paddle.js overlay, see site.js); the backend only tells the
page which price to open and checks the signed `transaction.completed` webhook afterwards. Paddle is
called over plain HTTPS (no SDK).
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

    def checkout(self, order_id, tier, email, success_url):
        return {"url": "/mock-checkout.html?session=" + urllib.parse.quote(order_id)}


class PaddlePayments:
    name = "paddle"

    def __init__(self, settings):
        self.s = settings

    def checkout(self, order_id, tier, email, success_url):
        price = self.s.paddle_prices.get(tier["id"])
        if not price or not self.s.paddle_client_token:
            raise ValueError("This plan isn't on sale yet")
        return {"paddle": {"token": self.s.paddle_client_token, "environment": self.s.paddle_env,
                           "priceId": price, "email": email, "order": order_id,
                           "successUrl": success_url + "?session=" + urllib.parse.quote(order_id)}}

    def customer_email(self, customer_id):
        """The buyer's email as typed in Paddle checkout (needs the API key), or None."""
        if not self.s.paddle_api_key or not customer_id:
            return None
        host = "https://api.paddle.com" if self.s.paddle_env == "production" else "https://sandbox-api.paddle.com"
        req = urllib.request.Request(f"{host}/customers/{urllib.parse.quote(customer_id)}",
                                     headers={"Authorization": f"Bearer {self.s.paddle_api_key}"})
        try:
            with urllib.request.urlopen(req, timeout=6) as r:
                return json.loads(r.read())["data"]["email"]
        except Exception:  # the email typed on our page is still there
            return None


def verify_paddle_signature(payload, header, secret, tolerance=300, now=None):
    """The event dict if the Paddle-Signature header (ts=...;h1=...) is valid, else None.
    Signed text is ts + ':' + the raw body, HMAC-SHA256 with the notification's secret."""
    if not secret or not header:
        return None
    parts = {}
    for item in header.split(";"):
        k, _, v = item.strip().partition("=")
        parts.setdefault(k, []).append(v)
    try:
        ts = int(parts["ts"][0])
    except (KeyError, ValueError):
        return None
    if abs((now or time.time()) - ts) > tolerance:
        return None
    want = hmac.new(secret.encode(), f"{ts}:".encode() + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(want, v) for v in parts.get("h1", [])):
        return None
    try:
        return json.loads(payload)
    except ValueError:
        return None


def sign_paddle(payload, secret, now=None):
    """The header Paddle would send (tests and the local fake checkout)."""
    ts = int(now or time.time())
    return f"ts={ts};h1=" + hmac.new(secret.encode(), f"{ts}:".encode() + payload, hashlib.sha256).hexdigest()


def new_order_id():
    return "ord_" + secrets.token_urlsafe(15)


def make_payments(settings):
    if settings.payments == "paddle":
        return PaddlePayments(settings)
    return MockPayments()

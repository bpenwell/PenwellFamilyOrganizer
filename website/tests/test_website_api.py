"""Kinshelf website backend: buying, signing in, invites, Stripe webhooks, the Lambda entry."""
import hashlib
import hmac
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from kinshelf_web import auth, lambda_entry  # noqa: E402
from kinshelf_web.app import App, Request  # noqa: E402
from kinshelf_web.config import Settings, from_env, load_tiers  # noqa: E402
from kinshelf_web.mailer import Outbox  # noqa: E402
from kinshelf_web.payments import verify_stripe_signature  # noqa: E402
from kinshelf_web.store import FileStore  # noqa: E402

auth.ITERATIONS = 1000  # keep the tests quick


@pytest.fixture
def app():
    return App(Settings())


def call(app, method, path, body=None, token=None, query=None, headers=None):
    h = dict(headers or {})
    if token:
        h["Authorization"] = "Bearer " + token
    raw = body if isinstance(body, bytes) else (json.dumps(body).encode() if body is not None else b"")
    status, _, out = app.handle(Request(method, path, query or {}, h, raw))
    return status, json.loads(out)


def temp_from(mail, to):
    msg = [m for m in mail.sent if m["to"] == to and "Temporary password: " in m["text"]][-1]
    return msg["text"].split("Temporary password: ")[1].split()[0]


def buy(app, email="owner@example.com", tier="family"):
    st, d = call(app, "POST", "/api/checkout", {"tier": tier, "email": email})
    assert st == 200 and d["url"].startswith("/mock-checkout.html")
    st, d2 = call(app, "POST", "/api/mock/complete", {"session": d["session"]})
    assert st == 200
    return d["session"]


def sign_in(app, email, pw):
    st, d = call(app, "POST", "/api/login", {"email": email, "password": pw})
    assert st == 200, d
    return d


def owner_ready(app, email="owner@example.com", tier="family"):
    buy(app, email, tier)
    d = sign_in(app, email, temp_from(app.mail, email))
    assert d["must_change"]
    st, d = call(app, "POST", "/api/password", {"new_password": "a long new password"}, d["token"])
    assert st == 200
    return d["token"]


def test_tiers_are_configurable_and_served(app):
    st, d = call(app, "GET", "/api/tiers")
    assert st == 200 and d["payments"] == "mock"
    by = {t["id"]: t for t in d["tiers"]}
    assert by["solo"]["seats"] == 1 and by["family"]["invites"] == 5 and by["clan"]["invites"] == 10
    assert [t["price_cents"] for t in d["tiers"]] == [t["price_cents"] for t in load_tiers()["tiers"]]


def test_tiers_file_can_be_swapped(tmp_path, monkeypatch):
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"currency": "usd", "tiers": [{"id": "x", "name": "X", "price_cents": 1500, "invites": 3}]}))
    monkeypatch.setenv("KINSHELF_TIERS_FILE", str(f))
    st, d = call(App(Settings()), "GET", "/api/tiers")
    assert d["tiers"][0]["seats"] == 4 and d["tiers"][0]["price_cents"] == 1500


def test_checkout_rejects_bad_input(app):
    assert call(app, "POST", "/api/checkout", {"tier": "nope", "email": "a@b.co"})[0] == 400
    assert call(app, "POST", "/api/checkout", {"tier": "solo", "email": "not an email"})[0] == 400
    assert call(app, "POST", "/api/checkout", b"{bad")[0] == 400


def test_purchase_creates_account_once(app):
    sid = buy(app)
    assert call(app, "GET", "/api/checkout/status", query={"session": sid})[1]["status"] == "fulfilled"
    assert len(app.mail.sent) == 1 and "Temporary password" in app.mail.sent[0]["text"]
    # paying the same order again (a repeated webhook) does nothing
    call(app, "POST", "/api/mock/complete", {"session": sid})
    assert len(app.mail.sent) == 1


def test_first_sign_in_must_choose_password(app):
    buy(app)
    temp = temp_from(app.mail, "owner@example.com")
    d = sign_in(app, "Owner@Example.com ", temp)
    assert d["must_change"] and d["account"]["plan"]["tier"] == "family"
    # can't invite before choosing a password
    assert call(app, "POST", "/api/invites", {"email": "kid@example.com"}, d["token"])[0] == 403
    assert call(app, "POST", "/api/password", {"new_password": "short"}, d["token"])[0] == 400
    st, d2 = call(app, "POST", "/api/password", {"new_password": "a long new password"}, d["token"])
    assert st == 200 and not d2["account"]["must_change"]
    # the old token stops working once the password changes
    assert call(app, "GET", "/api/account", token=d["token"])[0] == 401
    assert call(app, "GET", "/api/account", token=d2["token"])[0] == 200
    assert call(app, "POST", "/api/login", {"email": "owner@example.com", "password": temp})[0] == 401
    sign_in(app, "owner@example.com", "a long new password")


def test_changing_password_later_needs_current(app):
    tok = owner_ready(app)
    assert call(app, "POST", "/api/password", {"new_password": "another long one"}, tok)[0] == 403
    st, _ = call(app, "POST", "/api/password", {"new_password": "another long one",
                                                "current_password": "a long new password"}, tok)
    assert st == 200


def test_invites_up_to_the_plan_limit(app):
    tok = owner_ready(app)
    for i in range(5):
        st, d = call(app, "POST", "/api/invites", {"email": f"kid{i}@example.com"}, tok)
        assert st == 200
    assert len(d["members"]) == 5 and not any(m["joined"] for m in d["members"])
    st, d = call(app, "POST", "/api/invites", {"email": "kid9@example.com"}, tok)
    assert st == 409 and "Every invite" in d["error"]
    assert call(app, "POST", "/api/invites", {"email": "kid0@example.com"}, tok)[0] == 409
    # the invited person signs in with the emailed temporary password and joins
    m = sign_in(app, "kid0@example.com", temp_from(app.mail, "kid0@example.com"))
    assert m["must_change"] and m["account"]["role"] == "member"
    st, m2 = call(app, "POST", "/api/password", {"new_password": "kids own password"}, m["token"])
    assert m2["account"]["plan"]["owner"] == "owner@example.com"
    # members can't invite
    assert call(app, "POST", "/api/invites", {"email": "x@example.com"}, m2["token"])[0] == 403
    acct = call(app, "GET", "/api/account", token=tok)[1]
    assert [x["joined"] for x in acct["members"]][0] is True
    # take an invite back: the seat frees up and that person can't sign in
    st, d = call(app, "POST", "/api/invites/remove", {"email": "kid0@example.com"}, tok)
    assert st == 200 and len(d["members"]) == 4
    assert call(app, "POST", "/api/login", {"email": "kid0@example.com", "password": "kids own password"})[0] == 401
    assert call(app, "GET", "/api/account", token=m2["token"])[0] == 401
    assert call(app, "POST", "/api/invites", {"email": "kid9@example.com"}, tok)[0] == 200


def test_solo_plan_has_no_invites(app):
    tok = owner_ready(app, tier="solo")
    st, d = call(app, "POST", "/api/invites", {"email": "kid@example.com"}, tok)
    assert st == 409


def test_cannot_invite_someone_with_an_account(app):
    tok = owner_ready(app)
    owner_ready(app, "other@example.com", "solo")
    assert call(app, "POST", "/api/invites", {"email": "other@example.com"}, tok)[0] == 409


def test_buying_again_upgrades(app):
    tok = owner_ready(app, tier="solo")
    buy(app, tier="clan")
    acct = call(app, "GET", "/api/account", token=tok)[1]
    assert acct["invites_allowed"] == 10 and acct["plan"]["tier"] == "clan"
    assert app.mail.sent[-1]["subject"] == "Your Kinshelf purchase was added"


def test_member_who_buys_becomes_owner(app):
    tok = owner_ready(app)
    call(app, "POST", "/api/invites", {"email": "kid@example.com"}, tok)
    buy(app, "kid@example.com", "solo")
    assert call(app, "GET", "/api/account", token=tok)[1]["members"] == []
    m = sign_in(app, "kid@example.com", temp_from(app.mail, "kid@example.com"))
    assert m["account"]["role"] == "owner"


def test_forgot_password(app, monkeypatch):
    tok = owner_ready(app)
    n = len(app.mail.sent)
    assert call(app, "POST", "/api/password/forgot", {"email": "nobody@example.com"})[0] == 200
    assert call(app, "POST", "/api/password/forgot", {"email": "junk"})[0] == 200
    assert len(app.mail.sent) == n
    call(app, "POST", "/api/password/forgot", {"email": "owner@example.com"})
    call(app, "POST", "/api/password/forgot", {"email": "owner@example.com"})  # throttled
    assert len(app.mail.sent) == n + 1
    temp = temp_from(app.mail, "owner@example.com")
    # the old password still works, and signing in with it cancels the reset
    sign_in(app, "owner@example.com", "a long new password")
    assert call(app, "POST", "/api/login", {"email": "owner@example.com", "password": temp})[0] == 401
    u = app.store.get_user("owner@example.com")
    u["reset_sent"] = 0
    app.store.put_user(u)
    call(app, "POST", "/api/password/forgot", {"email": "owner@example.com"})
    d = sign_in(app, "owner@example.com", temp_from(app.mail, "owner@example.com"))
    assert d["must_change"]
    assert call(app, "POST", "/api/login", {"email": "owner@example.com", "password": "a long new password"})[0] == 401


def test_lockout_after_many_wrong_passwords(app):
    owner_ready(app)
    for _ in range(10):
        assert call(app, "POST", "/api/login", {"email": "owner@example.com", "password": "nope"})[0] == 401
    st, d = call(app, "POST", "/api/login", {"email": "owner@example.com", "password": "a long new password"})
    assert st == 429


def test_tokens_are_signed():
    t = auth.make_token("k" * 40, "a@b.co", 3)
    assert auth.read_token("k" * 40, t) == ("a@b.co", 3)
    assert auth.read_token("x" * 40, t) is None
    assert auth.read_token("k" * 40, t[:-2] + "AA") is None
    assert auth.read_token("k" * 40, auth.make_token("k" * 40, "a@b.co", 3, now=time.time() - 60 * 86400)) is None
    assert auth.read_token("k" * 40, "garbage") is None


def test_temp_passwords_are_readable():
    p = auth.temp_password()
    assert len(p) == 14 and not set(p) & set("01ilo")


def test_dev_routes_are_off_with_stripe():
    app = App(Settings(payments="stripe", session_key="s" * 40, stripe_webhook_secret="whsec_test"))
    assert call(app, "POST", "/api/mock/complete", {"session": "x"})[0] == 404
    assert call(app, "GET", "/api/dev/outbox")[0] == 404


def _signed(payload, secret, ts=None):
    ts = ts or int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def test_stripe_webhook_fulfils_paid_orders():
    secret = "whsec_test"
    app = App(Settings(payments="stripe", session_key="s" * 40, stripe_webhook_secret=secret))
    app.store.put_order({"id": "cs_1", "status": "pending", "tier": "family", "email": "o@example.com"})
    payload = json.dumps({"type": "checkout.session.completed",
                          "data": {"object": {"id": "cs_1", "payment_status": "paid"}}}).encode()
    assert call(app, "POST", "/api/stripe/webhook", payload, headers={"Stripe-Signature": "t=1,v1=bad"})[0] == 400
    st, _ = call(app, "POST", "/api/stripe/webhook", payload, headers={"Stripe-Signature": _signed(payload, secret)})
    assert st == 200 and app.store.get_user("o@example.com")["tier"] == "family"
    call(app, "POST", "/api/stripe/webhook", payload, headers={"Stripe-Signature": _signed(payload, secret)})
    assert len(app.mail.sent) == 1


def test_stripe_signature_rules():
    p = b'{"a":1}'
    assert verify_stripe_signature(p, _signed(p, "s"), "s") == {"a": 1}
    assert verify_stripe_signature(p, _signed(p, "s", ts=int(time.time()) - 1000), "s") is None
    assert verify_stripe_signature(p, _signed(p, "other"), "s") is None
    assert verify_stripe_signature(p, "", "s") is None


def test_origin_secret_blocks_direct_calls():
    app = App(Settings(origin_secret="cf-secret"))
    assert call(app, "GET", "/api/tiers")[0] == 403
    assert call(app, "GET", "/api/tiers", headers={"X-Origin-Secret": "cf-secret"})[0] == 200


def test_real_settings_need_a_real_key():
    with pytest.raises(RuntimeError):
        from_env({"KINSHELF_PAYMENTS": "stripe"})
    assert from_env({}).payments == "mock"


def test_file_store_keeps_accounts(tmp_path):
    s = Settings(store="file", store_path=str(tmp_path / "s.json"))
    a = App(s, mailer=Outbox())
    owner_ready(a)
    b = App(s)
    sign_in(b, "owner@example.com", "a long new password")


def test_lambda_entry(monkeypatch):
    monkeypatch.setattr(lambda_entry, "_app", App(Settings()))
    out = lambda_entry.handler({"rawPath": "/api/tiers", "requestContext": {"http": {"method": "GET"}},
                                "headers": {}}, None)
    assert out["statusCode"] == 200 and json.loads(out["body"])["tiers"]
    out = lambda_entry.handler({"rawPath": "/api/checkout", "requestContext": {"http": {"method": "POST"}},
                                "headers": {}, "isBase64Encoded": True,
                                "body": "eyJ0aWVyIjoic29sbyIsImVtYWlsIjoiYUBiLmNvIn0="}, None)
    assert out["statusCode"] == 200

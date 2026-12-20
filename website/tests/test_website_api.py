"""Kinshelf website backend: buying, licence keys, the keys page, family invites, Paddle webhooks, Lambda."""
import base64
import json
import re
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from kinshelf_web import auth, lambda_entry, licence  # noqa: E402
from kinshelf_web.app import App, Request  # noqa: E402
from kinshelf_web.config import Settings, from_env, load_tiers, parse_prices  # noqa: E402
from kinshelf_web.mailer import Outbox  # noqa: E402
from kinshelf_web.payments import sign_paddle, verify_paddle_signature  # noqa: E402

KEY = "11" * 32   # a fixed test signing key


@pytest.fixture
def app():
    return App(Settings(licence_key=KEY))


def call(app, method, path, body=None, token=None, query=None, headers=None):
    h = dict(headers or {})
    if token:
        h["Authorization"] = "Bearer " + token
    raw = body if isinstance(body, bytes) else (json.dumps(body).encode() if body is not None else b"")
    status, _, out = app.handle(Request(method, path, query or {}, h, raw))
    return status, json.loads(out)


def last_mail(app, to):
    return [m for m in app.mail.sent if m["to"] == to][-1]


def key_from(app, to):
    return re.search(r"(KS1\.\S+)", last_mail(app, to)["text"]).group(1)


def link_from(app, to):
    return re.search(r"#link=(\S+)", last_mail(app, to)["text"]).group(1)


def buy(app, email="owner@example.com", tier="family"):
    st, d = call(app, "POST", "/api/checkout", {"tier": tier, "email": email})
    assert st == 200 and d["url"].startswith("/mock-checkout.html")
    assert call(app, "POST", "/api/mock/complete", {"session": d["session"]})[0] == 200
    return d["session"]


def session(app, email):
    st, d = call(app, "POST", "/api/session", {"link": link_from(app, email)})
    assert st == 200, d
    return d["token"], d["account"]


def test_tiers_are_configurable_and_served(app):
    st, d = call(app, "GET", "/api/tiers")
    assert st == 200 and d["payments"] == "mock" and d["presale"] is True
    by = {t["id"]: t for t in d["tiers"]}
    assert set(by) == {"personal", "family"}
    assert by["personal"]["seats"] == 1 and by["family"]["seats"] == 5
    assert by["personal"]["list_price_cents"] == 4900 and by["family"]["list_price_cents"] == 8900
    assert [t["price_cents"] for t in d["tiers"]] == [t["price_cents"] for t in load_tiers()["tiers"]]
    assert d["viewer"]["download_url"].startswith("https://")


def test_tiers_file_can_be_swapped(tmp_path, monkeypatch):
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"currency": "usd", "tiers": [{"id": "x", "name": "X", "price_cents": 1500, "invites": 3}]}))
    monkeypatch.setenv("KINSHELF_TIERS_FILE", str(f))
    st, d = call(App(Settings()), "GET", "/api/tiers")
    assert d["tiers"][0]["seats"] == 4 and d["tiers"][0]["list_price_cents"] == 1500


def test_checkout_rejects_bad_input(app):
    assert call(app, "POST", "/api/checkout", {"tier": "nope", "email": "a@b.co"})[0] == 400
    assert call(app, "POST", "/api/checkout", {"tier": "personal", "email": "not an email"})[0] == 400
    assert call(app, "POST", "/api/checkout", b"{bad")[0] == 400


def test_purchase_emails_a_key_once(app):
    sid = buy(app)
    assert call(app, "GET", "/api/checkout/status", query={"session": sid})[1]["status"] == "fulfilled"
    assert len(app.mail.sent) == 1
    mail = app.mail.sent[0]
    assert mail["subject"] == "Your Kinshelf Family key" and "temporary password" not in mail["text"].lower()
    claims = licence.read_key(licence.public_key_hex(KEY), key_from(app, "owner@example.com"))
    assert claims["tier"] == "family" and claims["email"] == "owner@example.com" and claims["role"] == "owner"
    # paying the same order again (a repeated webhook) does nothing
    call(app, "POST", "/api/mock/complete", {"session": sid})
    assert len(app.mail.sent) == 1


def test_keys_page_opens_from_the_emailed_link(app):
    buy(app)
    tok, acct = session(app, "owner@example.com")
    assert acct["plan"]["tier"] == "family" and acct["invites_allowed"] == 4
    assert acct["keys"][0]["key"] == key_from(app, "owner@example.com")
    assert call(app, "GET", "/api/account", token=tok)[0] == 200
    # a session can't stand in for a link, and junk is refused
    assert call(app, "POST", "/api/session", {"link": tok})[0] == 401
    assert call(app, "POST", "/api/session", {"link": "junk"})[0] == 401
    assert call(app, "GET", "/api/account", token="junk")[0] == 401
    # sign out everywhere ends every link and session sent so far
    old_link = link_from(app, "owner@example.com")
    assert call(app, "POST", "/api/signout", {}, tok)[0] == 200
    assert call(app, "GET", "/api/account", token=tok)[0] == 401
    assert call(app, "POST", "/api/session", {"link": old_link})[0] == 401


def test_link_email_is_throttled_and_says_nothing(app):
    buy(app)
    n = len(app.mail.sent)
    assert call(app, "POST", "/api/link", {"email": "nobody@example.com"})[0] == 200
    assert call(app, "POST", "/api/link", {"email": "junk"})[0] == 200
    assert len(app.mail.sent) == n
    call(app, "POST", "/api/link", {"email": "Owner@Example.com "})
    call(app, "POST", "/api/link", {"email": "owner@example.com"})  # throttled
    assert len(app.mail.sent) == n + 1 and last_mail(app, "owner@example.com")["subject"] == "Your Kinshelf keys"
    session(app, "owner@example.com")


def test_invites_up_to_the_plan_limit(app):
    buy(app)
    tok, _ = session(app, "owner@example.com")
    for i in range(4):
        st, d = call(app, "POST", "/api/invites", {"email": f"kid{i}@example.com"}, tok)
        assert st == 200, d
    assert len(d["members"]) == 4
    st, d = call(app, "POST", "/api/invites", {"email": "kid9@example.com"}, tok)
    assert st == 409 and "Every key" in d["error"]
    assert call(app, "POST", "/api/invites", {"email": "kid0@example.com"}, tok)[0] == 409
    # the family member gets their own key and can open their own keys page
    claims = licence.read_key(licence.public_key_hex(KEY), key_from(app, "kid0@example.com"))
    assert claims["role"] == "family" and claims["by"] == "owner@example.com" and claims["tier"] == "family"
    mtok, macct = session(app, "kid0@example.com")
    assert macct["role"] == "member" and macct["plan"]["owner"] == "owner@example.com"
    assert call(app, "POST", "/api/invites", {"email": "x@example.com"}, mtok)[0] == 403
    # resend is throttled
    assert call(app, "POST", "/api/invites/resend", {"email": "kid1@example.com"}, tok)[0] == 429
    # take a key back: it is revoked, the seat frees up and that person's page closes
    kid_key = key_from(app, "kid0@example.com")
    st, d = call(app, "POST", "/api/invites/remove", {"email": "kid0@example.com"}, tok)
    assert st == 200 and len(d["members"]) == 3
    assert call(app, "GET", "/api/account", token=mtok)[0] == 401
    st, chk = call(app, "POST", "/api/licences/check", {"key": kid_key})
    assert chk["valid"] and chk["revoked"]
    assert claims["id"] in call(app, "GET", "/api/licences/revoked")[1]["revoked"]
    assert call(app, "POST", "/api/invites", {"email": "kid9@example.com"}, tok)[0] == 200
    # the owner's own key is untouched
    assert not call(app, "POST", "/api/licences/check", {"key": key_from(app, "owner@example.com")})[1]["revoked"]


def test_personal_plan_has_no_invites(app):
    buy(app, tier="personal")
    tok, acct = session(app, "owner@example.com")
    assert acct["invites_allowed"] == 0
    assert call(app, "POST", "/api/invites", {"email": "kid@example.com"}, tok)[0] == 409


def test_cannot_invite_someone_with_their_own_key(app):
    buy(app)
    buy(app, "other@example.com", "personal")
    tok, _ = session(app, "owner@example.com")
    assert call(app, "POST", "/api/invites", {"email": "other@example.com"}, tok)[0] == 409


def test_buying_again_upgrades_and_adds_a_key(app):
    buy(app, tier="personal")
    buy(app, tier="family")
    assert last_mail(app, "owner@example.com")["subject"] == "Your Kinshelf Family key"
    tok, acct = session(app, "owner@example.com")
    assert acct["invites_allowed"] == 4 and acct["plan"]["tier"] == "family" and len(acct["keys"]) == 2
    buy(app, tier="personal")   # a smaller plan later doesn't take invites away
    assert call(app, "GET", "/api/account", token=tok)[1]["invites_allowed"] == 4


def test_member_who_buys_becomes_owner(app):
    buy(app)
    tok, _ = session(app, "owner@example.com")
    call(app, "POST", "/api/invites", {"email": "kid@example.com"}, tok)
    family_key = key_from(app, "kid@example.com")
    buy(app, "kid@example.com", "personal")
    assert call(app, "GET", "/api/account", token=tok)[1]["members"] == []
    _, acct = session(app, "kid@example.com")
    assert acct["role"] == "owner" and acct["plan"]["tier"] == "personal"
    assert call(app, "POST", "/api/licences/check", {"key": family_key})[1]["revoked"]


def test_licence_keys_check_offline():
    pub = licence.public_key_hex(KEY)
    k = licence.make_key(KEY, {"id": "abc", "tier": "family"})
    assert licence.read_key(pub, k)["tier"] == "family"
    assert licence.read_key(pub, k[:20] + "\n  " + k[20:]) is not None          # pasted from an email
    prefix, payload, sig = k.split(".")
    forged = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    forged["tier"] = "lifetime-everything"
    fp = base64.urlsafe_b64encode(json.dumps(forged).encode()).rstrip(b"=").decode()
    assert licence.read_key(pub, f"{prefix}.{fp}.{sig}") is None
    assert licence.read_key(licence.public_key_hex("22" * 32), k) is None
    for junk in ("", "KS1", "KS1.a.b", "KS2." + k[4:], None):
        assert licence.read_key(pub, junk) is None


def test_public_key_route(app):
    d = call(app, "GET", "/api/licences/public-key")[1]
    assert d["public_key"] == licence.public_key_hex(KEY) and d["algorithm"] == "ed25519"
    assert call(app, "POST", "/api/licences/check", {"key": "nope"})[1] == {"valid": False}


def test_tokens_are_signed():
    t = auth.make_token("k" * 40, "a@b.co", 3)
    assert auth.read_token("k" * 40, t) == ("a@b.co", 3)
    assert auth.read_token("k" * 40, t, kind="link") is None
    assert auth.read_token("x" * 40, t) is None
    assert auth.read_token("k" * 40, t[:-2] + "AA") is None
    old = auth.make_token("k" * 40, "a@b.co", 3, kind="link", now=time.time() - 8 * 86400)
    assert auth.read_token("k" * 40, old, kind="link") is None
    assert auth.read_token("k" * 40, "garbage") is None


# ---- Paddle ----
PRICES = {"personal": "pri_personal", "family": "pri_family"}


def paddle_app(**kw):
    return App(Settings(payments="paddle", session_key="s" * 40, licence_key=KEY, paddle_webhook_secret="pdl_ntf",
                        paddle_client_token="test_tok", paddle_prices=PRICES, **kw))


def completed(order, price="pri_family", txn="txn_1", event="transaction.completed"):
    return json.dumps({"event_id": "evt_1", "event_type": event, "data": {
        "id": txn, "status": "completed", "customer_id": "ctm_1", "custom_data": {"order": order} if order else None,
        "items": [{"price": {"id": price}, "quantity": 1}]}}).encode()


def test_paddle_checkout_gives_the_page_what_paddle_js_needs():
    app = paddle_app()
    st, d = call(app, "POST", "/api/checkout", {"tier": "family", "email": "o@example.com"})
    assert st == 200
    p = d["paddle"]
    assert p["priceId"] == "pri_family" and p["token"] == "test_tok" and p["environment"] == "sandbox"
    assert p["order"] == d["session"] and p["successUrl"].endswith("/thanks.html?session=" + d["session"])
    # a plan without a Paddle price isn't sold
    app.s.paddle_prices = {"family": "pri_family"}
    assert call(app, "POST", "/api/checkout", {"tier": "personal", "email": "o@example.com"})[0] == 400


def test_paddle_webhook_fulfils_paid_orders():
    app = paddle_app()
    oid = call(app, "POST", "/api/checkout", {"tier": "family", "email": "o@example.com"})[1]["session"]
    payload = completed(oid)
    assert call(app, "POST", "/api/paddle/webhook", payload, headers={"Paddle-Signature": "ts=1;h1=bad"})[0] == 401
    st, _ = call(app, "POST", "/api/paddle/webhook", payload,
                 headers={"Paddle-Signature": sign_paddle(payload, "pdl_ntf")})
    assert st == 200 and app.store.get_user("o@example.com")["tier"] == "family"
    assert app.mail.sent[0]["subject"] == "Your Kinshelf Family key"
    # Paddle retries: nothing happens twice
    call(app, "POST", "/api/paddle/webhook", payload, headers={"Paddle-Signature": sign_paddle(payload, "pdl_ntf")})
    assert len(app.mail.sent) == 1


def test_paddle_webhook_trusts_the_payment_over_the_page():
    app = paddle_app()
    oid = call(app, "POST", "/api/checkout", {"tier": "family", "email": "typo@example.com"})[1]["session"]
    app.pay.customer_email = lambda cid: "Real@Example.com"     # what the buyer typed in Paddle checkout
    payload = completed(oid, price="pri_personal")
    call(app, "POST", "/api/paddle/webhook", payload, headers={"Paddle-Signature": sign_paddle(payload, "pdl_ntf")})
    assert app.store.get_user("real@example.com")["tier"] == "personal"
    assert app.store.get_user("typo@example.com") is None


def test_paddle_webhook_ignores_other_events_and_products():
    app = paddle_app()
    for payload in (completed("x", event="transaction.created"), completed("x", price="pri_other"),
                    completed(None)):   # no order and no API key: no email to send the key to
        st, d = call(app, "POST", "/api/paddle/webhook", payload,
                     headers={"Paddle-Signature": sign_paddle(payload, "pdl_ntf")})
        assert st == 200
    assert app.mail.sent == []
    # a payment link sale (no order on our side) works when the buyer's email can be read from Paddle
    app.pay.customer_email = lambda cid: "link@example.com"
    payload = completed(None, txn="txn_9")
    call(app, "POST", "/api/paddle/webhook", payload, headers={"Paddle-Signature": sign_paddle(payload, "pdl_ntf")})
    assert app.store.get_user("link@example.com")["tier"] == "family"


def test_paddle_signature_rules():
    p = b'{"a":1}'
    assert verify_paddle_signature(p, sign_paddle(p, "s"), "s") == {"a": 1}
    assert verify_paddle_signature(p, sign_paddle(p, "s", now=time.time() - 1000), "s") is None
    assert verify_paddle_signature(p, sign_paddle(p, "other"), "s") is None
    assert verify_paddle_signature(p + b" ", sign_paddle(p, "s"), "s") is None   # the raw body is what's signed
    assert verify_paddle_signature(p, "", "s") is None
    assert verify_paddle_signature(p, "ts=x;h1=y", "s") is None


def test_dev_routes_are_off_with_paddle():
    app = paddle_app()
    assert call(app, "POST", "/api/mock/complete", {"session": "x"})[0] == 404
    assert call(app, "GET", "/api/dev/outbox")[0] == 404
    assert call(App(Settings(licence_key=KEY)), "POST", "/api/paddle/webhook", b"{}")[0] == 404


def test_origin_secret_blocks_direct_calls():
    app = App(Settings(origin_secret="cf-secret"))
    assert call(app, "GET", "/api/tiers")[0] == 403
    assert call(app, "GET", "/api/tiers", headers={"X-Origin-Secret": "cf-secret"})[0] == 200


def test_real_settings_need_real_keys():
    with pytest.raises(RuntimeError):
        from_env({"KINSHELF_PAYMENTS": "paddle"})
    with pytest.raises(RuntimeError, match="licence"):
        from_env({"KINSHELF_PAYMENTS": "paddle", "KINSHELF_SESSION_KEY": "s" * 40})
    s = from_env({"KINSHELF_PAYMENTS": "paddle", "KINSHELF_SESSION_KEY": "s" * 40, "KINSHELF_LICENCE_KEY": KEY,
                  "PADDLE_PRICES": "personal=pri_a, family=pri_b"})
    assert s.paddle_prices == {"personal": "pri_a", "family": "pri_b"}
    assert from_env({}).payments == "mock"
    assert parse_prices("") == {} and parse_prices("x") == {}


def test_file_store_keeps_keys_and_revocations(tmp_path):
    s = Settings(store="file", store_path=str(tmp_path / "s.json"), licence_key=KEY)
    a = App(s, mailer=Outbox())
    buy(a)
    tok, _ = session(a, "owner@example.com")
    call(a, "POST", "/api/invites", {"email": "kid@example.com"}, tok)
    call(a, "POST", "/api/invites/remove", {"email": "kid@example.com"}, tok)
    b = App(s)
    assert len(b.store.get_user("owner@example.com")["licences"]) == 1
    assert len(b.store.revoked()) == 1


def test_lambda_entry(monkeypatch):
    monkeypatch.setattr(lambda_entry, "_app", App(Settings(licence_key=KEY)))
    out = lambda_entry.handler({"rawPath": "/api/tiers", "requestContext": {"http": {"method": "GET"}},
                                "headers": {}}, None)
    assert out["statusCode"] == 200 and json.loads(out["body"])["tiers"]
    body = base64.b64encode(json.dumps({"tier": "personal", "email": "a@b.co"}).encode()).decode()
    out = lambda_entry.handler({"rawPath": "/api/checkout", "requestContext": {"http": {"method": "POST"}},
                                "headers": {}, "isBase64Encoded": True, "body": body}, None)
    assert out["statusCode"] == 200


# ---- analytics ----
from kinshelf_web.analytics import Analytics, Recorder  # noqa: E402


def test_analytics_off_without_a_key(app):
    assert call(app, "GET", "/api/config") == (200, {})
    assert not app.analytics.on
    buy(app)
    assert app.analytics.sent == []


def test_config_hands_the_public_key_to_the_pages():
    a = App(Settings(licence_key=KEY, posthog_key="phc_abc"))
    assert call(a, "GET", "/api/config")[1] == {"posthog": {"key": "phc_abc", "host": "https://us.i.posthog.com"}}
    env = from_env({"POSTHOG_KEY": "phc_x", "POSTHOG_HOST": "https://eu.i.posthog.com/"})
    assert App(env, analytics=None).analytics.browser_config()["posthog"]["host"] == "https://eu.i.posthog.com"


def test_server_events_carry_no_email_or_key():
    rec = Recorder()
    a = App(Settings(licence_key=KEY), analytics=rec)
    sid = buy(a, tier="family")
    tok, _ = session(a, "owner@example.com")
    call(a, "POST", "/api/invites", {"email": "kid@example.com"}, tok)
    call(a, "POST", "/api/mock/complete", {"session": sid})   # fulfilling twice counts once
    names = [e["event"] for e in rec.sent]
    assert names == ["order_fulfilled", "family_key_sent"]
    sale = rec.sent[0]
    assert sale["distinct_id"] == sid
    assert sale["properties"]["tier"] == "family" and sale["properties"]["revenue"] == 69
    assert sale["properties"]["currency"] == "USD" and sale["properties"]["$process_person_profile"] is False
    blob = json.dumps(rec.sent)
    assert "example.com" not in blob and "KS1." not in blob
    # the thank-you page gets the amount for its purchase event, and still no full email
    st, o = call(a, "GET", "/api/checkout/status", query={"session": sid})
    assert o["amount"] == 6900 and o["currency"] == "usd" and "owner@" not in o["email"]


def test_a_failed_send_never_breaks_a_sale(monkeypatch):
    a = App(Settings(licence_key=KEY), analytics=Analytics("phc_x", "http://127.0.0.1:9"))
    buy(a)
    assert a.analytics.sent and last_mail(a, "owner@example.com")

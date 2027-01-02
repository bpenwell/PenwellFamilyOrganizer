"""Hand-Down Drive website backend: buying, licence keys, the keys page, family invites, Stripe checkout and webhooks, Lambda."""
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
from kinshelf_web.config import SELLER, Settings, from_env, load_tiers, parse_prices  # noqa: E402
from kinshelf_web.mailer import Outbox  # noqa: E402
from kinshelf_web.payments import sign_stripe, verify_stripe_signature  # noqa: E402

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
    assert st == 200 and d["payments"] == "mock" and d["presale"] is False
    by = {t["id"]: t for t in d["tiers"]}
    assert set(by) == {"personal", "family"}
    assert by["personal"]["seats"] == 1 and by["family"]["seats"] == 5
    assert by["personal"]["list_price_cents"] == 3900 and by["family"]["list_price_cents"] == 6900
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
    assert mail["subject"] == "Your Hand-Down Drive Family key" and "temporary password" not in mail["text"].lower()
    assert "Don't delete from your phone until the photos open on two drives." in mail["text"]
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
    assert call(app, "POST", "/api/link", {"email": "junk"}) == (200, {"ok": True}) and len(app.mail.sent) == n
    call(app, "POST", "/api/link", {"email": "Owner@Example.com "})
    call(app, "POST", "/api/link", {"email": "owner@example.com"})  # throttled
    assert len(app.mail.sent) == n + 1 and last_mail(app, "owner@example.com")["subject"] == "Your Hand-Down Drive keys"
    session(app, "owner@example.com")
    # an address we don't know gets the same answer, and a link that makes a free account (test_website_accounts.py)
    assert call(app, "POST", "/api/link", {"email": "nobody@example.com"}) == (200, {"ok": True})
    assert last_mail(app, "nobody@example.com")["subject"] == "Your free Hand-Down Drive account"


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


def ask_unlock(app, email="owner@example.com", mine=None):
    st, d = call(app, "POST", "/api/unlock/ask", {"email": email, **({"mine": mine} if mine else {})})
    assert st == 200, d
    return d, lambda: call(app, "POST", "/api/unlock/check", {"email": email, "ask": d["ask"]})[1]


def asked_at(app):
    return app.store.get_user("owner@example.com")["unlock"]["at"]


def test_the_buyer_unlocks_with_an_email(app):
    buy(app)
    own = key_from(app, "owner@example.com")
    d, check = ask_unlock(app)
    m = last_mail(app, "owner@example.com")
    assert m["subject"] == "Unlock Hand-Down Drive?" and d["ask"] not in m["text"] and own not in m["text"]
    assert check() == {"state": "waiting"}   # knowing the email, or opening the page, is not enough
    tok, acct = session(app, "owner@example.com")
    at = asked_at(app)
    assert acct["asking"] == {"at": at, "ago": acct["asking"]["ago"], "who": "owner@example.com", "seat": True} and check() == {"state": "waiting"}
    assert call(app, "POST", "/api/unlock/answer", {"yes": True, "at": asked_at(app)})[0] == 401
    assert call(app, "POST", "/api/unlock/answer", {"yes": True, "at": at - 60}, tok)[0] == 409   # a newer request
    st, acct = call(app, "POST", "/api/unlock/answer", {"yes": True, "at": asked_at(app)}, tok)
    assert st == 200 and "asking" not in acct and check() == {"state": "yes", "key": own}
    # someone else's guess at the secret gets nothing
    assert call(app, "POST", "/api/unlock/check", {"email": "owner@example.com", "ask": "guess"})[1] == {"state": "waiting"}


def test_a_relative_unlocks_with_the_buyers_email(app, monkeypatch):
    monkeypatch.setattr("kinshelf_web.app.UNLOCK_GAP", 0)
    buy(app)
    d, check = ask_unlock(app, mine="kid@example.com")
    assert "kid@example.com" in last_mail(app, "owner@example.com")["text"]
    tok, _ = session(app, "owner@example.com")
    st, acct = call(app, "POST", "/api/unlock/answer", {"yes": True, "at": asked_at(app)}, tok)
    assert st == 200 and [m["email"] for m in acct["members"]] == ["kid@example.com"]
    key = check()["key"]
    claims = licence.read_key(licence.public_key_hex(KEY), key)
    assert claims["email"] == "kid@example.com" and claims["by"] == "owner@example.com" and key == key_from(app, "kid@example.com")
    # their next drive asks again but takes no second seat; a key taken back is never handed out
    d, check = ask_unlock(app, mine="kid@example.com")
    assert len(call(app, "POST", "/api/unlock/answer", {"yes": True, "at": asked_at(app)}, tok)[1]["members"]) == 1
    assert check()["key"] == key
    call(app, "POST", "/api/invites/remove", {"email": "kid@example.com"}, tok)
    assert check() == {"state": "no"}


def test_a_key_covers_so_many_computers(app, monkeypatch):
    monkeypatch.setattr("kinshelf_web.app.UNLOCK_GAP", 0)
    buy(app)
    key, pc = key_from(app, "owner@example.com"), [f"{n:032x}" for n in range(9)]
    use = lambda n, k=key: call(app, "POST", "/api/licences/use", {"key": k, "computer": pc[n]})  # noqa: E731
    assert [use(n)[1]["ok"] for n in (0, 1, 1, 0, 2)] == [True, True, True, True, False]
    assert use(0, "KS1.x.y")[0] == 400 and call(app, "POST", "/api/licences/use", {"key": key, "computer": "my laptop"})[0] == 400
    by_hand = licence.make_key(KEY, {"id": "nobody", "tier": "family", "email": "x@example.com", "role": "owner", "by": "",
                                     "issued": "2026-12-20", "pcs": 2, "v": 1})
    assert use(3, by_hand)[1] == {"ok": True}
    # approving a third one needs a place, and changes nothing until one is picked
    tok, _ = session(app, "owner@example.com")

    def ask(n):
        assert call(app, "POST", "/api/unlock/ask", {"email": "owner@example.com", "computer": pc[n]})[0] == 200
        return call(app, "GET", "/api/account", token=tok)[1]["asking"].get("full")

    def yes(**kw):
        return call(app, "POST", "/api/unlock/answer", {"yes": True, "at": asked_at(app), **kw}, tok)
    assert [c["id"] for c in ask(2)] == pc[:2] and ask(1) is None and ask(2)
    assert yes()[0] == 409 and yes(replace=pc[7])[0] == 409
    st, acct = yes(replace=pc[0])
    assert st == 200 and [c["id"] for c in acct["keys"][0]["computers"]] == [pc[1], pc[2]] and use(0)[1] == {"ok": False}
    # three moves a year, from either place
    lid = acct["keys"][0]["id"]
    off = lambda n: call(app, "POST", "/api/computers/remove", {"key": lid, "computer": pc[n]}, tok)  # noqa: E731
    assert off(1)[0] == 200 and use(3)[1]["ok"] and off(1)[0] == 409 and off(2)[0] == 200 and use(4)[1]["ok"]
    st, out = off(3)
    assert st == 409 and "3 times in a year" in out["error"]
    assert ask(5) and yes(replace=pc[3])[0] == 409
    row = app.store.get_seats(lid)
    app.store.put_seats(lid, {**row, "swaps": [t - 366 * 86400 for t in row["swaps"]]})
    assert off(3)[0] == 200
    assert call(app, "POST", "/api/computers/remove", {"key": "other", "computer": pc[4]}, tok)[0] == 409
    assert not app.store.put_seats(lid, row)   # written since it was read
    # an app from before computers were counted still unlocks
    d, check = ask_unlock(app)
    assert yes()[0] == 200 and check()["key"] == key


def test_unlock_refused_run_out_or_unknown(app, monkeypatch):
    buy(app, tier="personal")
    n = len(app.mail.sent)
    # the same answer for an email nobody bought with, and no email sent
    d, check = ask_unlock(app, "stranger@example.com")
    assert set(d) == {"ask", "code", "wait"} and check() == {"state": "waiting"} and len(app.mail.sent) == n
    assert call(app, "POST", "/api/unlock/ask", {"email": "stranger@example.com"})[0] == 429
    d, check = ask_unlock(app, mine="kid@example.com")
    assert call(app, "POST", "/api/unlock/ask", {"email": "owner@example.com"})[0] == 429   # nobody can flood the buyer
    tok, _ = session(app, "owner@example.com")
    st, out = call(app, "POST", "/api/unlock/answer", {"yes": True, "at": asked_at(app)}, tok)
    assert st == 409 and "one person" in out["error"] and check() == {"state": "waiting"}
    assert call(app, "POST", "/api/unlock/answer", {"yes": False, "at": asked_at(app)}, tok)[0] == 200 and check() == {"state": "no"}
    monkeypatch.setattr("kinshelf_web.app.UNLOCK_GAP", 0)
    d, check = ask_unlock(app)
    monkeypatch.setattr("kinshelf_web.app.UNLOCK_WAIT", 0)
    assert call(app, "POST", "/api/unlock/answer", {"yes": True, "at": asked_at(app)}, tok)[0] == 409
    assert check() == {"state": "waiting"}
    assert call(app, "POST", "/api/unlock/ask", {"email": "x@gmial.com"})[0] == 400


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
    assert last_mail(app, "owner@example.com")["subject"] == "Your Hand-Down Drive Family key"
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
    flip = "B" if t[-10] == "A" else "A"   # always another letter: now and then a signature really ended in what was put there
    assert auth.read_token("k" * 40, t[:-10] + flip + t[-9:]) is None
    old = auth.make_token("k" * 40, "a@b.co", 3, kind="link", now=time.time() - 8 * 86400)
    assert auth.read_token("k" * 40, old, kind="link") is None
    assert auth.read_token("k" * 40, "garbage") is None


# ---- Stripe ----
WHSEC = "whsec_test"


class FakeStripe:
    """Stands in for api.stripe.com: records calls, answers like Stripe."""

    def __init__(self):
        self.calls = []

    def __call__(self, method, path, params=None, idempotency_key=None):
        self.calls.append((method, path, params, idempotency_key))
        return {"id": "cs_test_1", "url": "https://checkout.stripe.com/c/pay/cs_test_1"}


def stripe_app(**kw):
    from kinshelf_web.payments import StripePayments
    s = Settings(payments="stripe", mail="ses", session_key="s" * 40, licence_key=KEY,
                 stripe_secret_key="sk_test_x", stripe_webhook_secret=WHSEC, **kw)
    a = App(s, mailer=Outbox(), payments=StripePayments(s, http=FakeStripe()))
    return a


def event(kind, obj, livemode=False):
    return json.dumps({"id": "evt_1", "type": kind, "livemode": livemode, "data": {"object": obj}}).encode()


def paid(order, email="o@example.com", pi="pi_1", status="paid", tier="family", cs="cs_test_1"):
    return {"id": cs, "object": "checkout.session", "mode": "payment", "payment_status": status,
            "client_reference_id": order, "metadata": {"order": order or "", "tier": tier},
            "customer_details": {"email": email}, "payment_intent": pi, "amount_total": 6900, "currency": "usd"}


def post_event(app, payload, secret=WHSEC):
    return call(app, "POST", "/api/stripe/webhook", payload, headers={"Stripe-Signature": sign_stripe(payload, secret)})


def start(app, tier="family", email="o@example.com"):
    st, d = call(app, "POST", "/api/checkout", {"tier": tier, "email": email})
    assert st == 200, d
    return d["session"]


def test_stripe_checkout_session_is_built_from_tiers_json():
    app = stripe_app()
    st, d = call(app, "POST", "/api/checkout", {"tier": "family", "email": "O@Example.com"})
    assert st == 200 and d["url"].startswith("https://checkout.stripe.com/")
    method, path, p, idem = app.pay.http.calls[0]
    assert (method, path, idem) == ("POST", "/checkout/sessions", d["session"])
    family = next(t for t in app.s.tiers["tiers"] if t["id"] == "family")
    assert p["line_items"] == [{"price_data": {"currency": "usd", "product": "kinshelf_family",
                                               "unit_amount": family["price_cents"]}, "quantity": 1}]
    assert p["mode"] == "payment" and p["customer_email"] == "o@example.com"
    assert p["client_reference_id"] == d["session"] and p["metadata"]["order"] == d["session"]
    assert p["success_url"].endswith("/thanks?session=" + d["session"])
    assert "automatic_tax" not in p
    assert app.store.get_order(d["session"])["stripe_session"] == "cs_test_1"


def test_the_payment_page_carries_our_name_and_opens_even_if_stripe_refuses_the_look():
    from kinshelf_web.payments import PaymentRefused, form_encode
    app = stripe_app()
    start(app)
    p = app.pay.http.calls[0][2]
    enc = dict(form_encode(p))
    assert enc["branding_settings[display_name]"] == "Hand-Down Drive"
    icon = enc["branding_settings[icon][url]"]
    assert (Path(__file__).resolve().parents[1] / "site" / icon.split("handdowndrive.com/")[1]).is_file()

    app, stripe = stripe_app(), FakeStripe()

    def picky(method, path, params=None, idempotency_key=None):
        if "branding_settings" in params:
            raise PaymentRefused("Received unknown parameter: branding_settings")
        return stripe(method, path, params, idempotency_key)
    app.pay.http = picky
    order = start(app)
    assert stripe.calls[0][3] == order + "-plain" and stripe.calls[0][2]["client_reference_id"] == order


def test_stripe_tax_and_form_encoding():
    from kinshelf_web.payments import form_encode
    app = stripe_app(stripe_automatic_tax=True)
    start(app)
    p = app.pay.http.calls[0][2]
    assert p["automatic_tax"] == {"enabled": True}
    assert p["line_items"][0]["price_data"]["tax_behavior"] == "exclusive"
    enc = dict(form_encode(p))
    assert enc["line_items[0][price_data][product]"] == "kinshelf_family"
    assert enc["automatic_tax[enabled]"] == "true"
    assert enc["payment_intent_data[metadata][order]"] == p["metadata"]["order"]


def test_stripe_checkout_errors_are_friendly():
    from kinshelf_web.payments import PaymentError
    app = stripe_app()

    def down(*a, **k):
        raise PaymentError("boom")
    app.pay.http = down
    st, d = call(app, "POST", "/api/checkout", {"tier": "family", "email": "o@example.com"})
    assert st == 502 and "couldn't open" in d["error"]
    app.s.stripe_products = {"family": "kinshelf_family"}     # a plan with no Stripe product isn't sold
    assert call(app, "POST", "/api/checkout", {"tier": "personal", "email": "o@example.com"})[0] == 400


def test_stripe_webhook_fulfils_paid_orders_once():
    app = stripe_app()
    oid = start(app)
    payload = event("checkout.session.completed", paid(oid))
    assert call(app, "POST", "/api/stripe/webhook", payload, headers={"Stripe-Signature": "t=1,v1=bad"})[0] == 400
    assert post_event(app, payload)[0] == 200
    user = app.store.get_user("o@example.com")
    assert user["tier"] == "family" and user["licences"][0]["order"] == oid
    assert app.mail.sent[0]["subject"] == "Your Hand-Down Drive Family key"
    assert app.store.get_order(oid)["payment_intent"] == "pi_1"
    post_event(app, payload)       # Stripe retries: nothing happens twice
    assert len(app.mail.sent) == 1
    assert call(app, "GET", "/api/checkout/status", query={"session": oid})[1]["status"] == "fulfilled"


def test_stripe_webhook_waits_for_async_payments_and_trusts_stripe_email():
    app = stripe_app()
    oid = start(app, email="typo@example.com")
    post_event(app, event("checkout.session.completed", paid(oid, email="Real@Example.com", status="unpaid")))
    assert app.mail.sent == []
    post_event(app, event("checkout.session.async_payment_succeeded", paid(oid, email="Real@Example.com")))
    assert app.store.get_user("real@example.com")["tier"] == "family"
    assert app.store.get_user("typo@example.com") is None


def test_stripe_webhook_ignores_other_events_modes_and_strangers():
    app = stripe_app()
    for payload in (event("payment_intent.created", {}), event("checkout.session.completed", paid("x"), livemode=True),
                    event("checkout.session.completed", paid(None, tier="other"))):
        assert post_event(app, payload)[0] == 200
    assert app.mail.sent == []
    # a payment link sale (no order on our side) with the plan in its metadata still gets a key
    post_event(app, event("checkout.session.completed", paid(None, email="link@example.com", tier="personal",
                                                             cs="cs_live_9", pi="pi_9")))
    assert app.store.get_user("link@example.com")["tier"] == "personal"


def refund(pi="pi_1", amount=6900, refunded=6900):
    return event("charge.refunded", {"id": "ch_1", "object": "charge", "payment_intent": pi, "amount": amount,
                                     "amount_refunded": refunded, "refunded": refunded >= amount})


def test_full_refund_revokes_the_key_and_family_keys():
    app = stripe_app()
    oid = start(app)
    post_event(app, event("checkout.session.completed", paid(oid)))
    tok, _ = session(app, "o@example.com")
    call(app, "POST", "/api/invites", {"email": "kid@example.com"}, tok)
    post_event(app, refund(refunded=1000))          # partial: nothing changes
    assert app.store.revoked() == []
    post_event(app, refund())
    owner = app.store.get_user("o@example.com")
    assert owner["licences"][0]["revoked"] and owner["tier"] is None and owner["members"] == []
    assert app.store.get_user("kid@example.com") is None
    assert len(app.store.revoked()) == 2
    assert app.store.get_order(oid)["status"] == "refunded"
    assert last_mail(app, "o@example.com")["subject"] == "Your Hand-Down Drive Family refund"
    n = len(app.mail.sent)
    post_event(app, refund())                       # sent again: nothing twice
    assert len(app.mail.sent) == n
    st, d = call(app, "POST", "/api/licences/check", {"key": owner["licences"][0]["key"]})
    assert d["revoked"] is True


def test_refunding_one_of_two_orders_keeps_the_other_key():
    app = stripe_app()
    a = start(app, tier="personal")
    post_event(app, event("checkout.session.completed", paid(a, pi="pi_a", tier="personal", cs="cs_a")))
    b = start(app, tier="family")
    post_event(app, event("checkout.session.completed", paid(b, pi="pi_b", cs="cs_b")))
    post_event(app, refund(pi="pi_b"))
    owner = app.store.get_user("o@example.com")
    assert [lic.get("revoked", False) for lic in owner["licences"]] == [False, True]
    assert owner["tier"] == "personal" and owner["invites_allowed"] == 0


def test_lost_dispute_revokes_but_open_one_does_not():
    app = stripe_app()
    oid = start(app)
    post_event(app, event("checkout.session.completed", paid(oid)))
    post_event(app, event("charge.dispute.closed", {"payment_intent": "pi_1", "status": "won"}))
    assert app.store.revoked() == []
    post_event(app, event("charge.dispute.closed", {"payment_intent": "pi_1", "status": "lost"}))
    assert len(app.store.revoked()) == 1 and app.store.get_order(oid)["status"] == "dispute_lost"


def test_stripe_signature_rules():
    p = b'{"a":1}'
    assert verify_stripe_signature(p, sign_stripe(p, "s"), "s") == {"a": 1}
    assert verify_stripe_signature(p, sign_stripe(p, "s", now=time.time() - 1000), "s") is None
    assert verify_stripe_signature(p, sign_stripe(p, "other"), "s") is None
    assert verify_stripe_signature(p + b" ", sign_stripe(p, "s"), "s") is None   # the raw body is what's signed
    assert verify_stripe_signature(p, "", "s") is None
    assert verify_stripe_signature(p, "t=x,v1=y", "s") is None
    # Stripe may send several v1 signatures while a secret is being rolled
    hdr = sign_stripe(p, "new")
    assert verify_stripe_signature(p, hdr + ",v1=" + "0" * 64, "new") == {"a": 1}


def test_mock_refund_for_local_testing(app):
    oid = buy(app)
    assert call(app, "POST", "/api/mock/refund", {"session": oid})[0] == 200
    assert app.store.get_user("owner@example.com")["licences"][0]["revoked"]
    assert call(app, "POST", "/api/mock/refund", {"session": oid})[0] == 404


def test_dev_routes_are_off_in_production():
    app = stripe_app()
    assert call(app, "POST", "/api/mock/complete", {"session": "x"})[0] == 404
    assert call(app, "POST", "/api/mock/refund", {"session": "x"})[0] == 404
    assert call(app, "GET", "/api/dev/outbox")[0] == 404
    assert call(App(Settings(licence_key=KEY)), "POST", "/api/stripe/webhook", b"{}")[0] == 404


def test_origin_secret_blocks_direct_calls():
    app = App(Settings(origin_secret="cf-secret"))
    assert call(app, "GET", "/api/tiers")[0] == 403
    assert call(app, "GET", "/api/tiers", headers={"X-Origin-Secret": "cf-secret"})[0] == 200


def test_real_settings_need_real_keys():
    base = {"KINSHELF_PAYMENTS": "stripe", "KINSHELF_SESSION_KEY": "s" * 40}
    with pytest.raises(RuntimeError):
        from_env({"KINSHELF_PAYMENTS": "stripe"})
    with pytest.raises(RuntimeError, match="licence"):
        from_env(base)
    with pytest.raises(RuntimeError, match="secret key"):
        from_env({**base, "KINSHELF_LICENCE_KEY": KEY})
    with pytest.raises(RuntimeError, match="webhook"):
        from_env({**base, "KINSHELF_LICENCE_KEY": KEY, "STRIPE_SECRET_KEY": "sk_live_x"})
    s = from_env({**base, "KINSHELF_LICENCE_KEY": KEY, "STRIPE_SECRET_KEY": "sk_live_x",
                  "STRIPE_WEBHOOK_SECRET": "whsec_x", "STRIPE_AUTOMATIC_TAX": "1"})
    assert s.stripe_products == {"personal": "kinshelf_personal", "family": "kinshelf_family",
                                 "drive-2tb": "handdown_drive_2tb"}
    assert s.stripe_live and s.stripe_automatic_tax and not s.stripe_promo_codes and not s.dev
    s = from_env({**base, "KINSHELF_LICENCE_KEY": KEY, "STRIPE_SECRET_KEY": "sk_test_x",
                  "STRIPE_WEBHOOK_SECRET": "whsec_x", "STRIPE_PRODUCTS": "personal=prod_a, family=prod_b"})
    assert s.stripe_products["personal"] == "prod_a" and s.stripe_products["family"] == "prod_b" and not s.stripe_live
    assert s.stripe_products["drive-2tb"] == "handdown_drive_2tb"  # not named: the default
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


# ---- drives we set up and ship (tiers.json "drives") ----
def test_drives_are_served_from_tiers_json(app):
    st, d = call(app, "GET", "/api/tiers")
    assert st == 200 and [o["id"] for o in d["drives"]["options"]] == ["drive-2tb"] and d["drives"]["needs_key"] is True
    assert d["drives"]["ship_to"] and d["drives"]["options"][0]["price_cents"] > 0


def test_a_drive_is_only_sold_with_a_key_and_costs_what_the_site_says(app):
    st, d = call(app, "POST", "/api/checkout", {"drive": "drive-2tb", "email": "o@example.com"})
    assert st == 400 and "comes with a key" in d["error"]
    for tier, cents in (("personal", 20900), ("family", 23900)):
        st, d = call(app, "POST", "/api/checkout", {"drive": "drive-2tb", "tier": tier, "email": "o@example.com"})
        assert st == 200 and app.store.get_order(d["session"])["amount"] == cents


def test_a_drive_on_its_own_ships_and_makes_no_key():   # not sold today (needs_key), and still works if it is again
    app = App(Settings(licence_key=KEY, orders_email="ship@example.com"))
    app.s.tiers["drives"]["needs_key"] = False
    st, d = call(app, "POST", "/api/checkout", {"drive": "drive-2tb", "email": "gift@example.com"})
    assert st == 200, d
    order = app.store.get_order(d["session"])
    drive = app.s.tiers["drives"]["options"][0]
    assert order["tier"] is None and order["drive"] == "drive-2tb" and order["amount"] == drive["price_cents"]
    assert call(app, "POST", "/api/mock/complete", {"session": d["session"]})[0] == 200
    assert app.store.get_order(d["session"])["ship_status"] == "to_set_up"
    mail = last_mail(app, "gift@example.com")
    assert "being set up" in mail["subject"] and "KS1." not in mail["text"] and "then Copy drive, and" in mail["text"]
    assert "Don't delete from your phone until the photos open on two drives." in mail["text"]
    assert "Drive order to ship" in last_mail(app, "ship@example.com")["subject"]
    assert app.store.get_user("gift@example.com") is None  # no key, no keys page
    assert call(app, "GET", "/api/checkout/status", query={"session": d["session"]})[1]["drive"] == "drive-2tb"


def test_drive_with_a_key_gets_both_and_the_bundle_price(app):
    st, d = call(app, "POST", "/api/checkout", {"drive": "drive-2tb", "tier": "family", "email": "o@example.com"})
    assert st == 200
    family = next(t for t in app.s.tiers["tiers"] if t["id"] == "family")
    drive = app.s.tiers["drives"]["options"][0]
    off = app.s.tiers["drives"]["bundle_discount_cents"]
    assert app.store.get_order(d["session"])["amount"] == family["price_cents"] + drive["price_cents"] - off
    call(app, "POST", "/api/mock/complete", {"session": d["session"]})
    subjects = [m["subject"] for m in app.mail.sent if m["to"] == "o@example.com"]
    assert any("key" in s for s in subjects) and any("being set up" in s for s in subjects)
    assert key_from(app, "o@example.com") if "key" in subjects[-1] else True


def test_checkout_needs_a_plan_or_a_drive(app):
    assert call(app, "POST", "/api/checkout", {"email": "o@example.com"})[0] == 400
    assert call(app, "POST", "/api/checkout", {"drive": "drive-99tb", "email": "o@example.com"})[0] == 400


def test_stripe_drive_checkout_collects_a_shipping_address():
    app = stripe_app(stripe_automatic_tax=True)
    st, d = call(app, "POST", "/api/checkout", {"drive": "drive-2tb", "tier": "personal", "email": "o@example.com"})
    assert st == 200, d
    p = app.pay.http.calls[0][2]
    personal = next(t for t in app.s.tiers["tiers"] if t["id"] == "personal")
    off = app.s.tiers["drives"]["bundle_discount_cents"]
    assert [li["price_data"]["product"] for li in p["line_items"]] == ["handdown_drive_2tb", "kinshelf_personal"]
    assert p["line_items"][1]["price_data"]["unit_amount"] == personal["price_cents"] - off
    assert p["shipping_address_collection"] == {"allowed_countries": ["US"]}
    assert p["shipping_options"][0]["shipping_rate_data"]["fixed_amount"]["amount"] == 0
    assert p["metadata"]["drive"] == "drive-2tb" and "billing_address_collection" not in p


def test_stripe_paid_drive_order_keeps_the_address():
    app = stripe_app(orders_email="ship@example.com")
    app.s.tiers["drives"]["needs_key"] = False
    st, d = call(app, "POST", "/api/checkout", {"drive": "drive-2tb", "email": "o@example.com"})
    cs = paid(d["session"], tier="")
    cs["metadata"]["drive"] = "drive-2tb"
    cs["collected_information"] = {"shipping_details": {"name": "Pat Example", "address": {
        "line1": "1 Main St", "city": "Springfield", "state": "IL", "postal_code": "62701", "country": "US"}}}
    assert post_event(app, event("checkout.session.completed", cs))[0] == 200
    o = app.store.get_order(d["session"])
    assert o["status"] == "fulfilled" and o["ship_to"]["address"]["city"] == "Springfield"
    assert "1 Main St" in last_mail(app, "ship@example.com")["text"]
    # refunded: nothing to revoke, the buyer hears about it
    assert post_event(app, refund(amount=20900, refunded=20900))[0] == 200
    assert app.store.get_order(d["session"])["status"] == "refunded"
    assert "refund" in last_mail(app, "o@example.com")["subject"]


def test_ses_mail_carries_a_reply_address(monkeypatch):
    import types
    from kinshelf_web import mailer
    sent = []
    fake = types.SimpleNamespace(client=lambda name: types.SimpleNamespace(send_email=lambda **kw: sent.append(kw)))
    monkeypatch.setitem(sys.modules, "boto3", fake)
    mailer.Ses("Shop <hello@example.com>", "help@example.com").send("a@example.com", "Hi", "text")
    mailer.Ses("Shop <hello@example.com>").send("a@example.com", "Hi", "text")
    assert sent[0]["ReplyToAddresses"] == ["help@example.com"] and "ReplyToAddresses" not in sent[1]
    mailer.Ses("Shop <hello@example.com>").send("a@example.com", "Hi", "text", "<p>text</p>")
    bodies = [m["Content"]["Simple"]["Body"] for m in sent]
    assert "Html" not in bodies[0] and bodies[2]["Html"]["Data"] == "<p>text</p>" and bodies[2]["Text"]["Data"] == "text"


# ---- emails that can't be sent, refunds before and after shipping, junk input ----
class FlakyMail(Outbox):
    """An email service that refuses some mail (Amazon SES before production access, or an outage)."""

    def __init__(self, broken=lambda to: True):
        super().__init__()
        self.broken = broken

    def send(self, to, subject, text, html=None, **kw):
        if self.broken(to):
            raise RuntimeError("MessageRejected")
        super().send(to, subject, text, html, **kw)


def test_a_key_email_that_fails_is_sent_when_stripe_tries_again():
    app = stripe_app()
    app.mail = FlakyMail()
    oid = start(app)
    evt = event("checkout.session.completed", paid(oid))
    assert post_event(app, evt)[0] == 500          # Stripe sends the event again later
    assert app.mail.sent == [] and call(app, "GET", "/api/checkout/status", query={"session": oid})[1]["emailed"] is False
    app.mail.broken = lambda to: False
    assert post_event(app, evt)[0] == 200
    assert post_event(app, evt)[0] == 200          # and once it's out, never twice
    assert len(app.mail.sent) == 1 and key_from(app, "o@example.com")
    assert len(app.store.get_user("o@example.com")["licences"]) == 1
    assert call(app, "GET", "/api/checkout/status", query={"session": oid})[1]["emailed"] is True


def test_a_failed_save_leaves_the_order_to_try_again():
    app = stripe_app()
    oid = start(app)
    evt = event("checkout.session.completed", paid(oid))
    put, app.store.put_user = app.store.put_user, lambda user: 1 / 0
    assert post_event(app, evt)[0] == 500
    app.store.put_user = put
    assert post_event(app, evt)[0] == 200 and key_from(app, "o@example.com")


def test_one_broken_address_doesnt_hold_back_the_other_emails():
    app = stripe_app(orders_email="ship@example.com")
    app.mail = FlakyMail(lambda to: to == "ship@example.com")
    st, d = call(app, "POST", "/api/checkout", {"drive": "drive-2tb", "tier": "personal", "email": "o@example.com"})
    evt = event("checkout.session.completed", paid(d["session"], tier="personal"))
    assert post_event(app, evt)[0] == 500 and [m["to"] for m in app.mail.sent] == ["o@example.com"] * 2
    app.mail.broken = lambda to: False
    assert post_event(app, evt)[0] == 200 and [m["to"] for m in app.mail.sent][2:] == ["ship@example.com"]


def test_an_order_refunded_before_its_key_was_made_never_gets_one():
    app = stripe_app()
    oid = start(app)
    evt = event("checkout.session.completed", paid(oid))
    put, app.store.put_user = app.store.put_user, lambda user: 1 / 0
    post_event(app, evt)
    app.store.put_user = put
    post_event(app, refund())
    assert app.store.get_order(oid)["status"] == "refunded" and "refund" in last_mail(app, "o@example.com")["subject"]
    post_event(app, evt)
    assert app.store.get_user("o@example.com") is None


def test_a_refunded_drive_is_not_shipped():
    app = App(Settings(licence_key=KEY, orders_email="ship@example.com"))
    st, d = call(app, "POST", "/api/checkout", {"drive": "drive-2tb", "tier": "family", "email": "o@example.com"})
    call(app, "POST", "/api/mock/complete", {"session": d["session"]})
    call(app, "POST", "/api/mock/refund", {"session": d["session"]})
    assert app.store.get_order(d["session"])["ship_status"] == "cancelled"
    assert last_mail(app, "ship@example.com")["subject"].startswith("DON'T SHIP")
    text = last_mail(app, "o@example.com")["text"]
    assert "2 TB drive" in text and "we wipe every drive that comes back" in text


def test_a_refunded_buyer_can_join_a_family(app):
    oid = buy(app, "sis@example.com", "family")
    call(app, "POST", "/api/mock/refund", {"session": oid})
    buy(app)
    tok, _ = session(app, "owner@example.com")
    st, d = call(app, "POST", "/api/invites", {"email": "sis@example.com"}, tok)
    assert st == 200, d
    _, acct = session(app, "sis@example.com")
    assert acct["role"] == "member" and [bool(k["revoked"]) for k in acct["keys"]] == [True, False]


def test_failed_link_and_family_emails_can_be_sent_again_at_once(app):
    buy(app)
    tok, _ = session(app, "owner@example.com")
    good, app.mail = app.mail, FlakyMail()
    assert call(app, "POST", "/api/link", {"email": "owner@example.com"})[0] == 500
    st, d = call(app, "POST", "/api/invites", {"email": "kid@example.com"}, tok)
    assert st == 503 and "Send again" in d["error"]
    app.mail = good
    assert call(app, "POST", "/api/invites/resend", {"email": "kid@example.com"}, tok)[0] == 200
    assert key_from(app, "kid@example.com")
    call(app, "POST", "/api/link", {"email": "owner@example.com"})
    assert last_mail(app, "owner@example.com")["subject"] == "Your Hand-Down Drive keys"


def test_junk_input_gets_an_answer(app):
    for bad in (5, ["x"], {"a": 1}, None):
        # no email at all is fine: the payment page asks for it
        assert call(app, "POST", "/api/checkout", {"tier": "personal", "email": bad})[0] == (200 if bad is None else 400)
        assert call(app, "POST", "/api/link", {"email": bad})[0] == 200


@pytest.mark.parametrize("presale", [True, False])
def test_key_emails_name_the_real_screens_and_match_the_sale(presale):
    s = Settings(licence_key=KEY, support_email="help@example.com")
    s.tiers["presale"] = presale
    app = App(s)
    buy(app)
    tok, _ = session(app, "owner@example.com")
    call(app, "POST", "/api/invites", {"email": "kid@example.com"}, tok)
    web = Path(__file__).resolve().parents[2] / "familyphotos" / "web"
    screens = (web / "app.js").read_text("utf-8") + (web / "licence.js").read_text("utf-8")
    for to in ("owner@example.com", "kid@example.com"):
        text = last_mail(app, to)["text"]
        for name in ("Unlock everything", "Paste the key instead", "Save key"):
            assert name in text and name in screens
        assert f"{s.site_url}/download\n" in text   # the page has the app for each computer
        assert presale or ("Run anyway" in text and "Open Anyway" in text)
        assert ("pre-order" in text) is presale
    assert "refund" in last_mail(app, "owner@example.com")["text"] and "help@example.com" in last_mail(app, "owner@example.com")["text"]
    assert "refund" not in last_mail(app, "kid@example.com")["text"]   # they didn't pay


@pytest.mark.parametrize("presale", [True, False])
def test_the_key_emails_say_the_same_as_html(presale):
    import html
    s = Settings(licence_key=KEY, support_email="help@example.com", site_url="https://shop.example")
    s.tiers["presale"] = presale
    app = App(s)
    buy(app)
    tok, _ = session(app, "owner@example.com")
    call(app, "POST", "/api/invites", {"email": "kid@example.com"}, tok)
    owner = next(m for m in app.mail.sent if m["to"] == "owner@example.com" and "KS1." in m["text"])
    kid = last_mail(app, "kid@example.com")
    screen = (Path(__file__).resolve().parents[2] / "familyphotos" / "web" / "licence.js").read_text("utf-8")
    account = (Path(__file__).resolve().parents[1] / "site" / "account.js").read_text("utf-8")
    assert "'Email me a link'" in screen and "Copy my key" in account
    assert "'Paste the key instead'" in screen and "'Save key'" in screen   # what the email tells people to click
    for m in (owner, kid):
        words = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"(?s)<style>.*?</style>", "", m["html"])))
        links = [html.unescape(u) for u in re.findall(r'href="([^"]+)"', m["html"])]
        assert "KS1." in m["text"] and "KS1." not in m["html"]   # the key is behind "Get my key"
        assert m["to"] in words and any("/account#link=" in u for u in links) and "Get my key" in words
        for url in re.findall(r"https?://\S+", m["text"]):
            assert url in links
        for said in ("Unlock everything", "Email me a link", "Open the new one from us", "Paste the key instead", "Save key", "2 of your computers", "7 days", "two drives", SELLER):
            assert said in words
        assert ("pre-order" in words) is presale and ("Run anyway" in words) is not presale and ("Open Anyway" in words) is not presale
        pictures = re.findall(r'<img src="https://shop\.example/(assets/[^"]+)"', m["html"])
        assert len(pictures) == (1 if presale else 3) == m["html"].count("<img")
        assert all((Path(__file__).resolve().parents[1] / "site" / f).is_file() for f in pictures)
        assert len(m["html"]) < 100_000   # Gmail cuts off anything over 102 KB
    assert "refund" in owner["html"] and "mailto:help@example.com" in owner["html"] and "Share it with family" in owner["html"]
    assert "refund" not in kid["html"] and "owner@example.com bought" in kid["html"]


def test_names_in_an_html_email_cant_add_markup():
    from kinshelf_web import emails
    page = emails.invite(Settings(), '"<img src=x>"@example.com', "KS1.a.b", "link")[2]
    assert "<img src=x>" not in page and "&lt;img src=x&gt;" in page


def test_replies_go_to_a_real_mailbox(monkeypatch):
    from kinshelf_web import config, mailer
    monkeypatch.setattr(config, "_ssm_secrets", lambda prefix: {"support-email": "help@example.com"})
    s = from_env({"KINSHELF_SSM_PREFIX": "/x"})
    assert s.support_email == s.orders_email == "help@example.com"   # drive orders are never sent to nobody
    sent = []
    ses = mailer.Ses.__new__(mailer.Ses)
    ses.sender, ses.reply_to = "Hand-Down Drive <hello@example.com>", s.support_email
    ses.client = type("C", (), {"send_email": lambda self, **kw: sent.append(kw)})()
    ses.send("a@example.com", "s", "t")
    assert sent[0]["ReplyToAddresses"] == ["help@example.com"]


def test_404_page_works_at_any_depth_and_search_engines_can_read_prices():
    site = Path(__file__).resolve().parents[1] / "site"
    refs = re.findall(r'(?:href|src)="([^"]+)"', (site / "404.html").read_text("utf-8"))
    assert refs and all(r.startswith(("/", "#", "mailto:")) for r in refs)
    assert "Allow: /api/tiers" in (site / "robots.txt").read_text("utf-8")


# ---- may sales open ----
def deployed(key, **kw):
    s = Settings(payments="stripe", mail="ses", session_key="s" * 40, licence_key=KEY, stripe_secret_key=key,
                 stripe_webhook_secret=WHSEC, origin_secret="cf", support_email="help@example.com",
                 orders_email="help@example.com", **kw)
    return App(s, mailer=Outbox())


@pytest.mark.parametrize("key, mode", [("rk_test_a", "test"), ("rk_live_a", "live")])
def test_the_live_site_never_sells_in_test_mode(key, mode):
    app, h = deployed(key), {"X-Origin-Secret": "cf"}
    assert app.s.tiers["sales_open"] is True
    live = mode == "live"
    assert call(app, "GET", "/api/tiers", headers=h)[1]["sales_open"] is live
    st, d = call(app, "GET", "/api/ready", headers=h)
    assert st == 200 and d["payments"] == mode and d["sales_open"] is live and d["orders_mailbox"] is True
    assert key not in json.dumps(d) and KEY not in json.dumps(d) and "help@" not in json.dumps(d)
    if not live:
        assert call(app, "POST", "/api/checkout", {"tier": "personal", "email": "a@example.com"}, headers=h)[0] == 403


def test_ses_says_whether_it_reaches_everyone():
    from kinshelf_web import mailer
    asked = []

    class Client:
        answer = {"ProductionAccessEnabled": False}

        def get_account(self):
            asked.append(1)
            if self.answer is None:
                raise RuntimeError("no permission")
            return self.answer
    for answer, want in (({"ProductionAccessEnabled": False}, False), ({"ProductionAccessEnabled": True}, True), (None, None)):
        ses = mailer.Ses.__new__(mailer.Ses)
        ses.client, ses._access = Client(), (0, None)
        ses.client.answer = answer
        asked.clear()
        assert ses.reaches_everyone() is want and ses.reaches_everyone() is want
        assert len(asked) == 1   # a public address must not make a call to AWS each time


def test_open_sales_check(monkeypatch, capsys, tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import open_sales_check as check
    good = {"payments": "live", "email_everyone": True, "orders_mailbox": True, "sales_tax": False}
    assert check.problems(good) == []
    assert "test mode" in check.problems({**good, "payments": "test"})[0]
    assert "verified addresses" in check.problems({**good, "email_everyone": False})[0]
    assert check.problems({**good, "email_everyone": None}) == []
    assert "older version" in check.problems({})[0]
    (tmp_path / "website" / "backend").mkdir(parents=True)
    (tmp_path / "infra").mkdir()
    (tmp_path / "infra" / "cdk.json").write_text('{"context": {"domainName": "k.example"}}')
    tiers = tmp_path / "website" / "backend" / "tiers.json"
    monkeypatch.setattr(check, "HERE", tmp_path / "website")
    answers = []
    monkeypatch.setattr(check, "fetch", lambda site: answers.pop(0))
    tiers.write_text('{"sales_open": false}')
    assert check.main(["--if-open"]) == 0                      # closed: the live site isn't even asked
    tiers.write_text('{"sales_open": true}')
    answers[:] = [{**good, "payments": "test"}, good, None, None]
    assert check.main(["--if-open"]) == 1
    assert check.main(["--if-open"]) == 0
    assert check.main(["--if-open"]) == 0 and check.main([]) == 1   # no answer: a broken site stays fixable


def test_the_seller_is_the_company_everywhere_a_buyer_reads_it():
    from kinshelf_web import emails
    contact = (Path(__file__).resolve().parents[1] / "site" / "contact.html").read_text("utf-8")
    assert SELLER in contact and SELLER in emails._refund_line(Settings())
    p = stripe_app().pay.session_params("o", load_tiers()["tiers"][0], "a@example.com", "https://k.example")
    assert SELLER in p["custom_text"]["submit"]["message"]
    assert p["custom_text"]["submit"]["message"].startswith("Your key will be registered to the email address you check out with.")
    assert "[terms](https://k.example/terms) and the [refund policy](https://k.example/refunds)" in p["custom_text"]["submit"]["message"]


def test_legal_pages_cover_drives_and_say_who_sells():
    site = Path(__file__).resolve().parents[1] / "site"
    pages = {n: re.sub(r"\s+", " ", (site / f"{n}.html").read_text("utf-8")) for n in ("refunds", "terms", "privacy")}
    for text in pages.values():
        assert re.search(re.escape(SELLER) + r"(, [^,]+)?, 7733 25th Ave NE, Seattle, WA 98115", text) and 'class="fill"' not in text
        body = re.sub(r"<[^>]+>", " ", text[text.index("<article"):text.index("</article>")])
        assert not re.search(r"\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}", body)            # no phone number
    # what the page promises is what the shop and the emails say
    shop = load_tiers()["drives"]
    assert shop["ships_in"].replace("Ships", "ships") in pages["refunds"] and shop["ship_to"] == ["US"]
    assert "Shipping is free" in pages["refunds"] and shop["shipping_cents"] == 0
    for anchor in ("shipping", "returns"):
        assert f'id="{anchor}"' in pages["refunds"] and f"refunds#{anchor}" in pages["terms"]


# ---- orders that go wrong halfway ----
def drive_order(app, tier="family", pi="pi_1"):
    st, d = call(app, "POST", "/api/checkout", {"tier": tier, "drive": "drive-2tb", "email": "o@example.com"})
    assert st == 200, d
    done = event("checkout.session.completed", paid(d["session"], pi=pi, tier=tier or ""))
    return d["session"], done


def subjects(app):
    return [m["subject"] for m in app.mail.sent]


def test_a_missing_key_is_never_ticked_off():
    app = stripe_app(orders_email="ship@example.com")
    oid = start(app)
    real = app.store.get_user
    grants = []

    def stale(email):   # what a database copy that is a moment behind answers, once the key was saved
        grants.append(1)
        return real(email) if len(grants) == 1 else None
    app.store.get_user = stale
    done = event("checkout.session.completed", paid(oid))
    assert post_event(app, done)[0] == 500 and not app.mail.sent
    app.store.get_user = real
    assert post_event(app, done)[0] == 200 and subjects(app) == ["Your Hand-Down Drive Family key"]


def test_a_refund_whose_email_fails_still_stops_the_key_and_the_drive():
    app = stripe_app(orders_email="ship@example.com")
    oid, done = drive_order(app)
    post_event(app, done)
    lid = app.store.get_user("o@example.com")["licences"][0]["id"]
    good, app.mail = app.mail, FlakyMail()
    assert post_event(app, refund())[0] == 500
    assert app.store.revoked() == [lid] and app.store.get_order(oid)["ship_status"] == "cancelled"
    app.mail = good
    good.sent.clear()
    for _ in range(2):   # Stripe tries again; then once more
        assert post_event(app, refund())[0] == 200
    assert len(good.sent) == 2 and any(x.startswith("DON'T SHIP") for x in subjects(app))


def test_a_refund_that_arrives_before_the_payment_news():
    app = stripe_app(orders_email="ship@example.com")
    oid, done = drive_order(app)
    early = json.loads(refund())
    early["data"]["object"]["metadata"] = {"order": oid}
    assert post_event(app, json.dumps(early).encode())[0] == 200
    post_event(app, done)
    assert app.store.get_order(oid)["status"] == "refunded" and app.store.get_user("o@example.com") is None
    assert not any("key" in x or x.startswith("Drive order") for x in subjects(app))


def test_an_order_cut_off_before_its_key_is_finished_later():
    app = stripe_app()
    oid = start(app)
    app.store.claim_order(oid)   # the server stopped right here
    done = event("checkout.session.completed", paid(oid))
    assert post_event(app, done)[0] == 500   # maybe still being worked on
    o = app.store.get_order(oid)
    app.store.put_order({**o, "claimed_at": o["claimed_at"] - 600})
    assert post_event(app, done)[0] == 200 and len(app.mail.sent) == 1
    post_event(app, done)
    assert len(app.store.get_user("o@example.com")["licences"]) == 1 and len(app.mail.sent) == 1


def test_a_sold_out_drive_cant_be_bought_but_can_be_refunded():
    app = stripe_app(orders_email="ship@example.com")
    oid, done = drive_order(app)
    post_event(app, done)
    app.s.tiers["drives"]["options"][0]["sold_out"] = True
    st, d = call(app, "POST", "/api/checkout", {"drive": "drive-2tb", "email": "b@example.com"})
    assert st == 409 and "sold out" in d["error"]
    assert call(app, "GET", "/api/tiers")[1]["drives"]["options"][0]["sold_out"] is True
    assert post_event(app, refund())[0] == 200 and app.store.get_order(oid)["status"] == "refunded"


def test_obvious_email_slips_are_asked_about(app):
    for typed, meant in (("ann@gmial.com", "ann@gmail.com"), ("ann@gmail.con", "ann@gmail.com"), ("a@family.con", "a@family.com")):
        st, d = call(app, "POST", "/api/checkout", {"tier": "family", "email": typed})
        assert st == 400 and f"Did you mean {meant}?" in d["error"]
    assert call(app, "POST", "/api/checkout", {"tier": "family", "email": "ann@family.co"})[0] == 200


def test_family_seats_follow_the_keys_that_still_work():
    app = stripe_app()
    fam = start(app)
    post_event(app, event("checkout.session.completed", paid(fam)))
    post_event(app, event("checkout.session.completed", paid(start(app, "personal"), pi="pi_2", tier="personal", cs="cs_2")))
    tok, _ = session(app, "o@example.com")
    assert call(app, "POST", "/api/invites", {"email": "kid@example.com"}, tok)[0] == 200
    kid = app.store.get_user("kid@example.com")["licences"][0]["id"]
    post_event(app, refund())
    o = app.store.get_user("o@example.com")
    assert o["tier"] == "personal" and o["invites_allowed"] == 0 and o["members"] == []
    assert kid in app.store.revoked() and app.store.get_user("kid@example.com") is None
    for n in (3, 4):   # Family bought twice: twice the keys
        post_event(app, event("checkout.session.completed", paid(start(app), pi=f"pi_{n}", cs=f"cs_{n}")))
    assert app.store.get_user("o@example.com")["invites_allowed"] == 8


def test_a_disputed_drive_is_held_once():
    app = stripe_app(orders_email="ship@example.com")
    _, done = drive_order(app)
    post_event(app, done)
    for _ in range(2):
        post_event(app, event("charge.dispute.created", {"payment_intent": "pi_1", "status": "needs_response"}))
    assert sum(x.startswith("HOLD") for x in subjects(app)) == 1 and app.store.revoked() == []


def test_giving_and_taking_back_keys_cant_send_endless_mail(app):
    buy(app)
    tok, _ = session(app, "owner@example.com")
    codes = []
    for _ in range(25):
        codes.append(call(app, "POST", "/api/invites", {"email": "kid@example.com"}, tok)[0])
        call(app, "POST", "/api/invites/remove", {"email": "kid@example.com"}, tok)
    assert codes == [200] * 20 + [429] * 5


def test_checkout_page_for_a_key_asks_for_the_billing_address():
    app = stripe_app()
    start(app)
    p = app.pay.http.calls[0][2]
    assert p["billing_address_collection"] == "required" and "licence" in p["custom_text"]["submit"]["message"]
    assert "United States only" in p["custom_text"]["submit"]["message"]
    assert 1800 < p["expires_at"] - time.time() < 86400
    app.s.tiers["drives"]["needs_key"] = False
    drive_order(app, tier=None)
    p = app.pay.http.calls[1][2]
    assert "billing_address_collection" not in p and "licence" not in p["custom_text"]["submit"]["message"]


def test_ship_by_skips_weekends():
    from kinshelf_web.emails import ship_by
    assert ship_by(1798128000) == "Thursday, December 31"   # paid Thursday December 24, 2026


def test_a_refund_of_the_second_payment_says_the_other_key_still_works(app):
    """Someone who paid twice by accident and got one payment back."""
    buy(app)
    tok, _ = session(app, "owner@example.com")
    call(app, "POST", "/api/invites", {"email": "kid@example.com"}, tok)
    twice = buy(app)
    call(app, "POST", "/api/mock/refund", {"session": twice})
    text = last_mail(app, "owner@example.com")["text"]
    assert "another key that does" in text and "/account#link=" in text and "still give 4 family keys" in text
    assert "neither do the family keys" not in text and app.store.get_user("kid@example.com")["licences"][0].get("revoked") is None


def test_the_keys_page_after_a_full_refund_names_no_plan(app):
    oid = buy(app)
    tok, _ = session(app, "owner@example.com")
    call(app, "POST", "/api/mock/refund", {"session": oid})
    _, acct = call(app, "GET", "/api/account", token=tok)
    assert "plan" not in acct and all(k["revoked"] for k in acct["keys"])   # it said "Hand-Down Drive null"


def test_a_slip_in_a_relatives_email_is_asked_about(app):
    buy(app)
    tok, _ = session(app, "owner@example.com")
    st, d = call(app, "POST", "/api/invites", {"email": "kid@gmial.com"}, tok)
    assert st == 400 and "Did you mean kid@gmail.com?" in d["error"] and app.store.get_user("kid@gmial.com") is None


def test_our_own_notes_about_prices_stay_off_the_site(app):
    assert "note" in app.s.tiers["drives"] and "note" not in call(app, "GET", "/api/tiers")[1]["drives"]


def test_a_relative_is_told_that_people_were_shared_and_nothing_more(app, monkeypatch):
    buy(app)
    tok, _ = session(app, "owner@example.com")
    for who in ("mia@example.com", "dad@example.com"):
        assert call(app, "POST", "/api/invites", {"email": who}, tok)[0] == 200
    mia, dad, owner = (key_from(app, f"{n}@example.com") for n in ("mia", "dad", "owner"))
    share = lambda key=mia, to="dad@example.com", **kw: call(app, "POST", "/api/shares", {"key": key, "to": to, "from": "Mia\n ", "people": 12, **kw})  # noqa: E731
    waiting = lambda key: call(app, "POST", "/api/shares/waiting", {"key": key})[1]["shares"]  # noqa: E731
    answer = lambda key, i, **kw: call(app, "POST", "/api/shares/answer", {"key": key, "id": i, **kw})  # noqa: E731
    assert share(names=["Sam"])[0] == 200 and share(people=14)[0] == 200   # one member to another, without the buyer
    (row,) = waiting(dad)   # the later one replaces the first
    assert set(row) == {"id", "email", "from", "people", "at"} and row["people"] == 14 and row["from"] == "Mia" and row["email"] == "mia@example.com"
    assert "Sam" not in json.dumps(app.store.shares) and waiting(mia) == waiting(owner) == []
    # only a working key, only the same family, only numbers
    assert share(key="KS1.x.y")[0] == 400 and share(to="stranger@example.com")[0] == 400 and share(to="mia@example.com")[0] == 400
    assert share(people="many")[0] == 400 and share(people=True)[0] == 400 and share(**{"from": 5})[0] == 400
    assert call(app, "POST", "/api/shares/waiting", {})[0] == 400
    # accepting takes the email their own key went to; it is gone afterwards
    assert answer(dad, row["id"], yes=True, email="mia@example.com")[0] == 400 and answer(mia, row["id"])[0] == 200 and waiting(dad)
    assert answer(dad, row["id"], yes=True, email=" Dad@Example.com ")[0] == 200 and waiting(dad) == [] and app.store.shares == {}
    assert share(key=owner)[0] == 200 and answer(dad, waiting(dad)[0]["id"], yes=False)[0] == 200 and app.store.shares == {}
    # nobody answers: it goes by itself
    share()
    real = time.time
    assert app.store.shares["dad@example.com"]["expires"] == pytest.approx(real() + 30 * 86400, abs=5)
    monkeypatch.setattr(time, "time", lambda: real() + 31 * 86400)
    assert waiting(dad) == [] and app.store.shares == {}
    monkeypatch.undo()
    # a key taken back takes it along
    share()
    call(app, "POST", "/api/invites/remove", {"email": "dad@example.com"}, tok)
    assert app.store.shares == {} and call(app, "POST", "/api/shares/waiting", {"key": dad})[0] == 400


def test_shares_in_dynamodb_are_written_once_and_expire():
    pytest.importorskip("botocore")
    from kinshelf_web.store import DynamoStore
    calls = []

    class Table:
        def get_item(self, **kw): return {}
        def put_item(self, **kw): calls.append(("put", kw))
        def delete_item(self, **kw): calls.append(("delete", kw))
    s = DynamoStore.__new__(DynamoStore)
    s.table = Table()
    assert s.get_shares("a@example.com") == {"v": 0, "rows": []}
    assert s.put_shares("a@example.com", {"v": 0, "rows": [{"id": "x"}]}, 99) and s.put_shares("a@example.com", {"v": 1, "rows": []}, 99)
    assert calls[0][1]["Item"]["expires"] == 99 and calls[0][1]["Item"]["v"] == 1 and "v = :v" in calls[0][1]["ConditionExpression"]
    assert calls[1][0] == "delete" and calls[1][1]["Key"]["pk"] == "SHARES#a@example.com"


def shared_file(size=200):
    return b'{"app": "hand-down-drive-people", "v": 1, "salt": "c2FsdA", "nonce": "bm9uY2U"}\n' + b"\x01" * size


def family(app):
    buy(app)
    tok, _ = session(app, "owner@example.com")
    for who in ("mia@example.com", "dad@example.com"):
        assert call(app, "POST", "/api/invites", {"email": who}, tok)[0] == 200
    return tok, *(key_from(app, f"{n}@example.com") for n in ("owner", "mia", "dad"))


def send_shared(app, sender, to, raw=None, **kw):
    body = {"key": sender, "to": to, "from": "Ann\n ", "people": 3, "file": base64.b64encode(raw or shared_file()).decode(), **kw}
    return call(app, "POST", "/api/shares/send", body)


def test_a_shared_file_is_emailed_to_the_family_plan_and_not_kept(app, monkeypatch):
    tok, owner, mia, dad = family(app)
    who = lambda key: call(app, "POST", "/api/shares/relatives", {"key": key})  # noqa: E731
    assert who(owner)[1]["emails"] == ["mia@example.com", "dad@example.com"]
    assert who(mia)[1]["emails"] == ["owner@example.com"]   # the other relatives' addresses aren't theirs to see
    assert who("KS1.x.y")[0] == 400
    before = len(app.mail.sent)
    st, d = send_shared(app, owner, ["mia@example.com", " Dad@example.com", "dad@example.com"])
    assert st == 200 and d == {"sent": ["mia@example.com", "dad@example.com"], "failed": []}
    mails = app.mail.sent[before:]
    assert [m["to"] for m in mails] == ["mia@example.com", "dad@example.com"]   # one each, once
    assert all(m["attached"] == "Shared people.hdpeople" and m["bytes"] == len(shared_file()) and m["reply_to"] == "owner@example.com" for m in mails)
    assert mails[0]["subject"] == "Ann shared family names with you" and "3 people" in mails[0]["text"] and "by phone or text" in mails[0]["text"]
    assert call(app, "POST", "/api/shares/waiting", {"key": dad})[1]["shares"][0]["from"] == "Ann"   # their app says so too
    assert "c2FsdA" not in json.dumps([app.store.shares, app.store.users, app.store._counters, app.store._once])
    st, d = send_shared(app, owner, ["mia@example.com"])   # pressed twice
    assert st == 200 and not d["sent"] and "a moment ago" in d["failed"][0]["why"] and len(app.mail.sent) == before + 2
    assert not any("share" in k for k in app.store._once)   # those stay for good; who was written to doesn't
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 121)
    assert send_shared(app, owner, ["mia@example.com"])[1]["sent"] == ["mia@example.com"]


def test_sharing_by_email_reaches_nobody_outside_the_family_and_carries_nothing_else(app):
    from kinshelf_web import app as mod
    tok, owner, mia, dad = family(app)
    before = len(app.mail.sent)
    for to in (["stranger@example.com"], ["mia@example.com", "stranger@example.com"], ["owner@example.com"], [], "mia@example.com", [5], None):
        assert send_shared(app, owner, to)[0] == 400
    good = ["mia@example.com"]
    head = b'{"app": "hand-down-drive-people", "v": 1, "salt": "c2FsdA", "nonce": "bm9uY2U"'
    for raw in (b"MZ a program", b"{}\nx", b"[]\nx", head + b"}\n", head + b', "note": "buy pills"}\nx', b"\n", shared_file(mod.SHARE_FILE)):
        assert send_shared(app, owner, good, raw)[0] == 400
    for bad in ({"file": "not base64!"}, {"file": None}, {"people": "3"}, {"people": 0}, {"from": 5}, {"key": "KS1.x.y"}):
        assert send_shared(app, owner, good, **bad)[0] == 400
    assert len(app.mail.sent) == before and app.store.shares == {}
    assert call(app, "POST", "/api/invites/remove", {"email": "mia@example.com"}, tok)[0] == 200
    assert send_shared(app, mia, ["owner@example.com"])[0] == 400 and send_shared(app, owner, good)[0] == 400   # key taken back


def test_shared_file_emails_have_a_daily_limit_and_a_failed_one_can_be_tried_again(app, monkeypatch):
    from kinshelf_web import app as mod
    tok, owner, mia, dad = family(app)
    monkeypatch.setattr(mod, "SHARE_GAP", 1e-6)
    monkeypatch.setattr(mod, "SHARES_A_DAY", 3)
    app.mail = FlakyMail(lambda to: to.startswith("mia"))
    st, d = send_shared(app, owner, ["mia@example.com", "dad@example.com"])
    assert st == 200 and d["sent"] == ["dad@example.com"] and "didn't go out" in d["failed"][0]["why"] and set(app.store.shares) == {"dad@example.com"}
    app.mail.broken = lambda to: False
    assert send_shared(app, owner, ["mia@example.com"])[1]["sent"] == ["mia@example.com"]
    st, d = send_shared(app, owner, ["dad@example.com"])
    assert not d["sent"] and "tomorrow" in d["failed"][0]["why"]


def test_an_email_with_a_file_goes_to_ses_whole():
    from email import message_from_bytes, policy

    from kinshelf_web.mailer import Ses
    calls = []
    ses = Ses.__new__(Ses)
    ses.client = type("C", (), {"send_email": lambda self, **kw: calls.append(kw)})()
    ses.sender, ses.reply_to = "Hand-Down Drive <keys@example.com>", "help@example.com"
    ses.send("dad@example.com", "Zoë shared", "Hello Zoë", attach=("Shared people.hdpeople", bytes(range(256))), reply_to="ann@example.com")
    m = message_from_bytes(calls[0]["Content"]["Raw"]["Data"], policy=policy.default)
    (file,) = m.iter_attachments()
    assert m["Subject"] == "Zoë shared" and m["Reply-To"] == "ann@example.com" and "Hello Zoë" in m.get_body().get_content()
    assert file.get_filename() == "Shared people.hdpeople" and file.get_content() == bytes(range(256))


def test_the_site_knows_the_files_the_app_makes():
    from kinshelf_web import app as mod
    text = (Path(__file__).resolve().parents[2] / "familyphotos" / "sharefile.py").read_text("utf-8")
    assert f'APP = "{mod.SHARE_APP}"' in text and mod.SHARE_NAME.endswith(re.search(r'ENDING = "(.+?)"', text).group(1))

"""Moving a Personal key to Family for the difference (upgrades.py): never a moment without a key, and the right plan after a
refund of either payment, whatever order the news arrives in."""
import itertools
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from kinshelf_web import auth, licence  # noqa: E402
from kinshelf_web.app import App, Request  # noqa: E402
from kinshelf_web.config import Settings  # noqa: E402
from kinshelf_web.mailer import Outbox  # noqa: E402
from kinshelf_web.numbers import make_session  # noqa: E402
from kinshelf_web.payments import StripePayments, sign_stripe  # noqa: E402

ANN, KID, OWNER, SECRET = "ann@example.com", "kid@example.com", "owner@example.com", "whsec_test"


class Shop:
    """The real App with a pretend Stripe: `pay` and `refund` play its messages."""

    def __init__(self, **kw):
        s = Settings(payments="stripe", mail="ses", session_key="s" * 40, licence_key="11" * 32, stripe_secret_key="sk_live_x",
                     stripe_webhook_secret=SECRET, orders_email=OWNER, **kw)
        self.asked = []
        self.app = App(s, mailer=Outbox(), payments=StripePayments(s, http=self.stripe))
        self.store = self.app.store

    def stripe(self, method, path, params=None, idempotency_key=None):
        self.asked.append(params)
        return {"id": f"cs_{len(self.asked)}", "url": f"https://checkout.stripe.com/{len(self.asked)}"}

    def call(self, method, path, body=None, email=None, headers=None):
        h = dict(headers or {})
        if email:
            h["Authorization"] = "Bearer " + auth.make_token(self.app.s.session_key, email, 1)
        raw = body if isinstance(body, bytes) else json.dumps(body or {}).encode()
        st, _, out = self.app.handle(Request(method, path, {}, h, raw))
        return st, json.loads(out)

    def event(self, kind, obj):
        raw = json.dumps({"id": "evt", "type": kind, "livemode": True, "data": {"object": obj}}).encode()
        st, out = self.call("POST", "/api/stripe/webhook", raw, headers={"Stripe-Signature": sign_stripe(raw, SECRET)})
        assert st == 200, out

    def open(self, tier="personal"):
        st, out = self.call("POST", "/api/checkout", {"tier": tier, "email": ANN})
        assert st == 200, out
        return out["session"]

    def upgrade(self):
        st, out = self.call("POST", "/api/upgrade", email=ANN)
        assert st == 200, out
        return out["session"]

    def pay(self, oid, email=ANN):
        o = self.store.get_order(oid)
        self.event("checkout.session.completed", {
            "id": "cs_" + oid, "mode": "payment", "payment_status": "paid", "client_reference_id": oid, "metadata": {"order": oid, "tier": o["tier"]},
            "customer_details": {"email": email}, "payment_intent": "pi_" + oid, "amount_total": o["amount"], "currency": "usd"})
        return oid

    def refund(self, oid):
        cents = self.store.get_order(oid)["amount"]
        self.event("charge.refunded", {"payment_intent": "pi_" + oid, "amount": cents, "amount_refunded": cents, "refunded": True, "metadata": {"order": oid}})

    def user(self):
        return self.store.get_user(ANN)

    def works(self, key):
        out = self.call("POST", "/api/licences/check", {"key": key})[1]
        return out["valid"] and not out["revoked"]

    def plan(self):
        u = self.user()
        return u["tier"], u["invites_allowed"]

    def mails(self, to=ANN):
        return [m for m in self.app.mail.sent if m["to"] == to]


@pytest.fixture
def shop():
    return Shop()


def test_the_keys_page_offers_family_for_the_difference(shop):
    shop.pay(shop.open())
    assert shop.call("GET", "/api/account", email=ANN)[1]["upgrade"] == {"name": "Family", "price_cents": 3000, "keys": 4}
    oid = shop.upgrade()
    p = shop.asked[-1]
    line = p["line_items"][0]["price_data"]
    assert (line["product"], line["unit_amount"], len(p["line_items"])) == ("kinshelf_family", 3000, 1)   # no new product, no new price
    assert p["customer_email"] == ANN and p["cancel_url"].endswith("/account") and p["allow_promotion_codes"] is False
    assert "moves your Personal key to Family" in p["custom_text"]["submit"]["message"]
    assert shop.store.get_order(oid)["amount"] == 3000


def test_the_offer_follows_the_prices(shop):
    shop.pay(shop.open())
    family = next(t for t in shop.app.s.tiers["tiers"] if t["id"] == "family")
    family["usual_cents"] = 4900
    assert shop.call("GET", "/api/account", email=ANN)[1]["upgrade"]["price_cents"] == 1000
    family["usual_cents"] = 3900   # nothing to pay: nothing to sell
    assert "upgrade" not in shop.call("GET", "/api/account", email=ANN)[1]
    assert shop.call("POST", "/api/upgrade", email=ANN)[0] == 409


def deal(shop, on=True):
    shop.app.s.tiers["deal"] = {"tier": "family", "name": "Launch price", "price_cents": 3900, "last_day": "January 10",
                                "ends": "2999-01-01T00:00:00Z" if on else "2020-01-01T00:00:00Z"}


def test_the_move_is_free_while_both_cost_the_same(shop):
    shop.pay(shop.open())
    old = shop.user()["licences"][0]
    deal(shop)
    assert shop.call("GET", "/api/account", email=ANN)[1]["upgrade"] == {
        "name": "Family", "price_cents": 0, "keys": 4, "from": "Personal", "last_day": "January 10"}
    asked = len(shop.asked)
    st, out = shop.call("POST", "/api/upgrade", {"price_cents": 0}, email=ANN)
    assert st == 200 and out["moved"] and len(shop.asked) == asked   # Stripe never hears of it
    new, = shop.user()["licences"]
    assert shop.plan() == ("family", 4) and new["id"] == old["id"] and shop.works(old["key"]) and shop.works(new["key"])
    text = shop.mails()[-1]["text"]
    assert "This move was free" in text and "$" not in text
    assert shop.call("POST", "/api/upgrade", {"price_cents": 0}, email=ANN)[0] == 409   # pressed again
    deal(shop, on=False)
    assert shop.plan() == ("family", 4) and shop.call("POST", "/api/invites", {"email": KID}, email=ANN)[0] == 200   # theirs to keep
    shop.app.numbers._cache = None
    s = shop.call("GET", "/api/numbers", headers={"Authorization": "Bearer " + make_session(shop.app.s.session_key)})[1]["sales"]
    fresh = Shop()
    fresh.pay(fresh.open())
    f = fresh.call("GET", "/api/numbers", headers={"Authorization": "Bearer " + make_session(fresh.app.s.session_key)})[1]["sales"]
    assert (s["orders"], s["upgrades"], s["revenue"], s["left"]) == (1, 1, 3900, f["left"])   # no money, and no fee either


def test_a_page_left_open_over_the_end_of_the_deal_never_surprises(shop):
    shop.pay(shop.open())
    st, out = shop.call("POST", "/api/upgrade", {"price_cents": 0}, email=ANN)
    assert st == 409 and "price has changed" in out["error"] and shop.plan() == ("personal", 0)
    deal(shop)
    assert shop.call("POST", "/api/upgrade", {"price_cents": 3000}, email=ANN)[0] == 409
    deal(shop, on=False)
    assert shop.call("POST", "/api/upgrade", {"price_cents": 3000}, email=ANN)[1]["url"].startswith("https://checkout.stripe.com/")


def test_a_refund_after_a_free_move_owes_nothing_more(shop):
    first = shop.pay(shop.open())
    deal(shop)
    shop.call("POST", "/api/upgrade", {}, email=ANN)
    shop.call("POST", "/api/invites", {"email": KID}, email=ANN)
    kid = shop.store.get_user(KID)["licences"][0]["key"]
    shop.refund(first)
    assert shop.plan() == (None, 0) and not shop.works(shop.user()["licences"][0]["key"]) and not shop.works(kid)
    assert "You also paid" not in shop.mails()[-1]["text"] and shop.mails(OWNER) == []


def test_a_free_move_pressed_twice_at_once_promises_no_refund(shop):
    shop.pay(shop.open())
    deal(shop)
    out = shop.call("POST", "/api/upgrade", {}, email=ANN)[1]
    again = {**shop.store.get_order(out["session"]), "id": "ord_again", "status": "pending"}
    for k in ("emails_left", "claimed_at", "paid_at"):
        again.pop(k, None)
    n = len(shop.mails())
    shop.store.put_order(again)
    shop.app.fulfill("ord_again")
    assert shop.plan() == ("family", 4) and len(shop.mails()) == n and shop.mails(OWNER) == []
    assert shop.user()["licences"][0]["upgrades"] == [out["session"]]


def test_a_free_move_stands_when_its_email_cant_be_sent(shop, monkeypatch):
    shop.pay(shop.open())
    deal(shop)

    def broken(*a, **kw):
        raise OSError("no mail")
    monkeypatch.setattr(shop.app.mail, "send", broken)
    st, out = shop.call("POST", "/api/upgrade", {}, email=ANN)
    assert st == 200 and out["moved"] and shop.plan() == ("family", 4)
    assert shop.store.get_order(out["session"])["emails_left"] == ["upgraded"]   # orders.py resend


def test_who_gets_no_offer(shop):
    assert shop.call("POST", "/api/upgrade")[0] == 401
    shop.pay(shop.open("family"))
    shop.call("POST", "/api/invites", {"email": KID}, email=ANN)
    for email in (ANN, KID):   # Family already; a relative's key
        assert "upgrade" not in shop.call("GET", "/api/account", email=email)[1]
        assert shop.call("POST", "/api/upgrade", email=email)[0] == 409
    shop = Shop()
    shop.pay(shop.open())
    shop.app.s.tiers["sales_open"] = False
    assert "upgrade" not in shop.call("GET", "/api/account", email=ANN)[1] and shop.call("POST", "/api/upgrade", email=ANN)[0] == 403


def test_the_old_key_never_stops(shop):
    shop.pay(shop.open())
    old = shop.user()["licences"][0]
    assert shop.app._use(old, "a" * 32)
    oid = shop.upgrade()
    assert shop.works(old["key"]) and shop.plan() == ("personal", 0)   # still paying
    shop.pay(oid, email="another@example.com")   # it belongs to the key it was started from
    shop.pay(oid)   # Stripe says it twice
    new, = shop.user()["licences"]
    assert new["id"] == old["id"] and shop.works(old["key"]) and shop.works(new["key"]) and shop.store.revoked() == []
    was, now = (licence.read_key(shop.app.public_key, k["key"]) for k in (old, new))
    assert now == {**was, "tier": "family"}
    assert [c["id"] for c in shop.store.get_seats(new["id"])["computers"]] == ["a" * 32]
    assert shop.plan() == ("family", 4) and "upgrade" not in shop.call("GET", "/api/account", email=ANN)[1]
    mail = shop.mails()[-1]
    assert [m["subject"] for m in shop.mails()].count("You now have Hand-Down Drive Family") == 1
    assert "4 keys to give" in mail["text"] and "$30 back" in mail["text"] and "/account#link=" in mail["text"]
    assert shop.call("POST", "/api/invites", {"email": KID}, email=ANN)[0] == 200
    assert shop.store.get_user("another@example.com") is None


def test_a_key_with_more_computers_keeps_them(shop):
    shop.app.give_key(ANN, "personal", 7)
    shop.pay(shop.upgrade())
    assert shop.app._pcs(shop.user()["licences"][0]["key"]) == 7


# every order of: the first payment (always first), the upgrade paid, a refund of either
EVENTS = [e for n in (1, 2, 3) for e in itertools.permutations(("paid", "back_first", "back_upgrade"), n)]


@pytest.mark.parametrize("events", EVENTS, ids="-".join)
def test_refunds_end_in_the_right_plan(shop, events):
    first = shop.pay(shop.open())
    key = shop.user()["licences"][0]["key"]
    up = shop.upgrade()
    for e in events:
        {"paid": lambda: shop.pay(up), "back_first": lambda: shop.refund(first), "back_upgrade": lambda: shop.refund(up)}[e]()
        {"paid": lambda: shop.pay(up), "back_first": lambda: shop.refund(first), "back_upgrade": lambda: shop.refund(up)}[e]()   # and again
    first_stands, up_stands = "back_first" not in events, "paid" in events and "back_upgrade" not in events
    want = (None, 0) if not first_stands else ("family", 4) if up_stands else ("personal", 0)
    assert shop.plan() == want and shop.works(key) is first_stands
    if first_stands:
        assert licence.read_key(shop.app.public_key, shop.user()["licences"][0]["key"])["tier"] == want[0]
    # money kept for nothing: the owner is told once, unless the upgrade went back before
    due = [m for m in shop.mails(OWNER) if m["subject"].startswith("REFUND NEEDED")]
    stranded = "paid" in events and not first_stands and not (
        "back_upgrade" in events and events.index("back_upgrade") < max(events.index("paid"), events.index("back_first")))
    assert len(due) == stranded and all("pi_" + up in m["text"] and "$30" in m["text"] for m in due)


def test_an_upgrade_refund_stops_the_family_keys_and_says_so(shop):
    shop.pay(shop.open())
    up = shop.pay(shop.upgrade())
    shop.call("POST", "/api/invites", {"email": KID}, email=ANN)
    kid = shop.store.get_user(KID)["licences"][0]["key"]
    shop.refund(up)
    assert not shop.works(kid) and shop.user()["members"] == []
    text = shop.mails()[-1]["text"]
    assert "back on Personal" in text and "Your own key keeps working" in text
    assert shop.call("GET", "/api/account", email=ANN)[1]["upgrade"]["price_cents"] == 3000   # and may change their mind
    shop.pay(shop.upgrade())
    assert shop.plan() == ("family", 4)


def test_a_refund_of_the_first_payment_mentions_the_second(shop):
    first = shop.pay(shop.open())
    shop.pay(shop.upgrade())
    shop.refund(first)
    assert "You also paid $30" in shop.mails()[-1]["text"]


@pytest.mark.parametrize("which", [0, 1])
def test_paid_twice_keeps_family_whichever_goes_back(shop, which):
    shop.pay(shop.open())
    ups = [shop.upgrade(), shop.upgrade()]   # two open pages
    for u in ups:
        shop.pay(u)
    assert shop.plan() == ("family", 4)
    assert "sending back your $30" in shop.mails()[-1]["subject"] and "REFUND NEEDED" in shop.mails(OWNER)[-1]["subject"]
    shop.refund(ups[which])
    assert shop.plan() == ("family", 4) and "You still have Family" in shop.mails()[-1]["text"]
    shop.refund(ups[1 - which])
    assert shop.plan() == ("personal", 0)


def test_an_upgrade_moves_to_their_other_personal_key(shop):
    first = shop.pay(shop.open())
    up = shop.pay(shop.upgrade())
    shop.pay(shop.open())
    shop.refund(first)
    assert shop.plan() == ("family", 4) and shop.mails(OWNER) == []
    shop.refund(up)
    assert shop.plan() == ("personal", 0)


def test_a_lost_dispute_counts_like_a_refund(shop):
    shop.pay(shop.open())
    up = shop.pay(shop.upgrade())
    shop.event("charge.dispute.closed", {"payment_intent": "pi_" + up, "status": "lost"})
    assert shop.plan() == ("personal", 0)


def test_the_numbers_page_counts_one_customer(shop):
    st, out = shop.call("POST", "/api/checkout", {"tier": "personal", "email": ANN, "ref": "ask-leo"})
    shop.pay(out["session"])
    up = shop.pay(shop.upgrade())

    def numbers():
        shop.app.numbers._cache = None
        return shop.call("GET", "/api/numbers", headers={"Authorization": "Bearer " + make_session(shop.app.s.session_key)})[1]
    d = numbers()
    s = d["sales"]
    assert (s["orders"], s["upgrades"], s["with_key"], s["revenue"]) == (1, 1, 1, 6900)
    assert d["totals"]["orders"] == 1 and d["totals"]["checkouts"] == 1
    assert [(r["ref"], r["orders"], r["revenue"]) for r in d["refs"]] == [("ask-leo", 1, 6900)]
    assert {k["name"]: k["sold"] for k in d["kinds"] if k["sold"]} == {"Personal key": 1, "Personal to Family": 1}
    shop.refund(up)
    s = numbers()["sales"]
    assert (s["orders"], s["refunded"], s["upgrades"], s["upgrades_back"], s["revenue"]) == (1, 0, 0, 1, 3900)


def test_the_owners_tool_knows_upgrades(shop, monkeypatch, capsys):
    import orders
    monkeypatch.setattr("builtins.input", lambda prompt="": "yes")
    monkeypatch.setattr(orders, "open_app", lambda a: shop.app)
    monkeypatch.setattr(orders, "open_store", lambda a: shop.store)
    shop.pay(shop.open())
    up = shop.pay(shop.upgrade())
    orders.main(["list"])
    assert "personal to family" in capsys.readouterr().out
    orders.main(["resend", up])
    assert shop.mails()[-1]["subject"] == "You now have Hand-Down Drive Family"
    orders.main(["change-email", ANN, "new@example.com"])
    shop.refund(up)   # what it paid for is found at the new address
    u = shop.store.get_user("new@example.com")
    live = [x for x in u["licences"] if not x.get("revoked")]
    assert (u["tier"], u["invites_allowed"], [x["tier"] for x in live]) == ("personal", 0, ["personal"])
    assert re.match(r"KS1\.", live[0]["key"])


def test_an_opened_gift_can_move_up_and_its_refund_reaches_the_right_people(shop):
    """The buyer paid for the gift, the person who opened it for the move to Family."""
    jo = "jo@example.com"
    gift = shop.pay(shop.call("POST", "/api/checkout", {"tier": "personal", "email": ANN, "gift": True})[1]["session"])
    assert shop.call("POST", "/api/upgrade", email=ANN)[0] in (401, 409)   # the buyer has no key of their own
    code = shop.store.get_order(gift)["gift_code"]
    assert shop.call("POST", "/api/gift/open", {"code": code, "email": jo})[0] == 200
    st, out = shop.call("POST", "/api/upgrade", email=jo)
    assert st == 200
    up = shop.pay(out["session"], email=jo)
    u = shop.store.get_user(jo)
    assert (u["tier"], u["invites_allowed"]) == ("family", 4)
    shop.refund(gift)
    u = shop.store.get_user(jo)
    assert (u["tier"], u["invites_allowed"]) == (None, 0) and not shop.works(u["licences"][0]["key"])
    assert "$30" not in shop.mails()[-1]["text"]
    assert "You paid $30" in shop.mails(jo)[-1]["text"]
    due = shop.mails(OWNER)[-1]["text"]
    assert jo in due and ANN not in due and "pi_" + up in due

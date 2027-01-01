"""A key as a gift: the buyer gets a card with a code, and only whoever types that code gets a key."""
import re

import pytest
from test_website_api import KEY, call, key_from, last_mail, link_from, stripe_app

from kinshelf_web import licence
from kinshelf_web.app import App
from kinshelf_web.config import Settings
from kinshelf_web.store import MemoryStore

ANN, JO = "ann@example.com", "jo@example.com"


@pytest.fixture
def app():
    return App(Settings(licence_key=KEY, orders_email="ship@example.com", support_email="help@example.com"))


def give(app, tier="personal", email=ANN, **more):
    st, d = call(app, "POST", "/api/checkout", {"tier": tier, "email": email, "gift": True, **more})
    assert st == 200, d
    assert call(app, "POST", "/api/mock/complete", {"session": d["session"]})[0] == 200
    return d["session"]


def code_from(app, to=ANN):
    return re.search(r"/gift-card#code=(\S+)", last_mail(app, to)["text"])[1]


def open_gift(app, code, email=JO):
    return call(app, "POST", "/api/gift/open", {"code": code, "email": email})


def test_only_the_buyer_hears_of_it_until_the_card_is_used(app):
    sid = give(app)
    assert [m["to"] for m in app.mail.sent] == [ANN]
    mail = app.mail.sent[0]
    assert "KS1." not in mail["text"] and "gift card" in mail["subject"]
    for words in ("Nothing was sent to anyone else", "30 days from the day you paid", "Windows 10 or 11, macOS 15 or newer, or 64-bit Linux"):
        assert words in " ".join(mail["text"].split())
    assert app.store.get_user(ANN) is None and app.store.get_user(JO) is None   # no key yet, for anybody
    st, d = call(app, "GET", "/api/checkout/status", query={"session": sid})
    assert d["gift"] is True and code_from(app) not in str(d)
    call(app, "POST", "/api/mock/complete", {"session": sid})
    assert len(app.mail.sent) == 1


def test_the_code_makes_one_key_for_whoever_opens_it(app):
    give(app, "family")
    code = code_from(app)
    st, d = call(app, "POST", "/api/gift", {"code": code})
    assert st == 200 and d["state"] == "ready" and d["keys"] == 5 and d["plan"] == "Family"
    typed = f" {d['code'].lower()} "   # as read off the card
    assert open_gift(app, typed)[0] == 200
    claims = licence.read_key(licence.public_key_hex(KEY), key_from(app, JO))
    assert (claims["email"], claims["tier"], claims["role"]) == (JO, "family", "owner")
    mail = last_mail(app, JO)
    assert "It was a gift" in mail["text"] and "refund" not in mail["text"] + mail["html"] and ANN not in mail["text"]
    acct = call(app, "POST", "/api/session", {"link": link_from(app, JO)})[1]["account"]
    assert acct["invites_allowed"] == 4
    # again: no second key and no second email, and nobody else can use it
    sent = len(app.mail.sent)
    assert open_gift(app, code)[0] == 200
    st, d = open_gift(app, code, "eve@example.com")
    assert st == 409 and JO not in d["error"]
    assert len(app.mail.sent) == sent and len(app.store.get_user(JO)["licences"]) == 1 and app.store.get_user("eve@example.com") is None
    assert call(app, "POST", "/api/gift", {"code": code})[1]["state"] == "opened"


def test_a_wrong_code_or_email_uses_nothing_up(app):
    give(app)
    code = code_from(app)
    for bad in ("", "nope", None, 5, "A" * 12, code[:-1]):
        st, d = open_gift(app, bad)
        assert st == 409 and "We don't know that code" in d["error"]   # a 404 would lose its words on the live site
    assert open_gift(app, code, "jo@gmial.com")[0] == 400
    assert call(app, "POST", "/api/gift", {"code": code})[1]["state"] == "ready"


def test_a_gift_that_adds_nothing_is_kept_for_someone_else(app):
    give(app)
    first = code_from(app)
    assert open_gift(app, first)[0] == 200
    give(app)
    second = code_from(app)
    st, d = open_gift(app, second)
    assert st == 409 and "The card still works" in d["error"]
    assert open_gift(app, second, "sam@example.com")[0] == 200
    give(app, "family")   # a bigger plan does add something
    assert open_gift(app, code_from(app))[0] == 200
    assert app.store.get_user(JO)["invites_allowed"] == 4


@pytest.mark.parametrize("opened", [False, True])
def test_a_refund_stops_the_gift_and_tells_only_the_buyer(app, opened):
    sid = give(app, "family")
    code = code_from(app)
    if opened:
        assert open_gift(app, code)[0] == 200
    before = len(app.mail.sent)
    assert call(app, "POST", "/api/mock/refund", {"session": sid})[0] == 200
    assert [m["to"] for m in app.mail.sent[before:]] == [ANN]
    assert "The gift from that order no longer works" in last_mail(app, ANN)["text"]
    assert open_gift(app, code)[0] == 409
    assert call(app, "POST", "/api/gift", {"code": code})[1]["state"] == "stopped"
    assert len(app.store.revoked()) == opened


def test_a_refund_leaves_the_buyers_own_key_alone(app):
    call(app, "POST", "/api/mock/complete", {"session": call(app, "POST", "/api/checkout", {"tier": "personal", "email": ANN})[1]["session"]})
    sid = give(app)
    assert len(app.store.get_user(ANN)["licences"]) == 1
    call(app, "POST", "/api/mock/refund", {"session": sid})
    assert app.store.revoked() == [] and app.store.get_user(ANN)["tier"] == "personal"


def test_an_email_that_didnt_go_out_can_be_asked_for_again(app, monkeypatch):
    give(app)
    code, send = code_from(app), app.mail.send
    monkeypatch.setattr(app.mail, "send", lambda *a, **k: 1 / 0)
    assert open_gift(app, code)[0] == 503
    monkeypatch.setattr(app.mail, "send", send)
    assert open_gift(app, code)[0] == 429   # pressed twice
    app.store._once.clear()
    assert open_gift(app, code)[0] == 200
    assert key_from(app, JO) and len(app.store.get_user(JO)["licences"]) == 1


def test_two_people_at_the_same_moment():
    st = MemoryStore()
    st.put_order({"id": "gift_X", "status": "link", "order": "o"})
    assert st.claim_gift("X", JO) and st.claim_gift("X", JO) and not st.claim_gift("X", ANN) and not st.claim_gift("Y", JO)


def test_a_drive_with_a_gift(app):
    give(app, "personal", drive="drive-2tb")
    drive = next(m for m in app.mail.sent if "being set up" in m["subject"])
    assert drive["to"] == ANN and "gift card" in drive["text"]
    assert "a gift" in last_mail(app, "ship@example.com")["text"]
    assert "the 30 days start the day it arrives" in last_mail(app, ANN)["text"]


def test_gifts_need_a_key_and_the_word_true(app):
    st, d = call(app, "POST", "/api/checkout", {"tier": "personal", "email": ANN, "gift": "no"})
    assert st == 200 and "gift" not in app.store.get_order(d["session"])


def test_stripe_says_what_a_gift_buyer_gets():
    app = stripe_app()
    assert call(app, "POST", "/api/checkout", {"tier": "personal", "email": ANN, "gift": True})[0] == 200
    p = app.pay.http.calls[0][2]
    assert p["metadata"]["gift"] == "yes" and "(gift)" in p["payment_intent_data"]["description"]
    words = p["custom_text"]["submit"]["message"]
    assert "gift card" in words and "product key arrives" not in words and len(words) <= 1200


def test_codes_can_be_guessed_at_only_so_often(app):
    head = {"x-viewer-ip": "9.9.9.9"}
    codes = [call(app, "POST", "/api/gift", {"code": "A" * 12}, headers=head)[0] for _ in range(31)]
    assert codes[0] == 409 and codes[-1] == 429


def test_the_pages_say_what_a_gift_needs_and_when_the_30_days_start():
    from test_website_pages import text
    for page in ("prices.html", "gift.html", "gift-card.html"):
        assert "Windows 10 or 11, macOS 15 or newer, or 64-bit Linux" in text(page), page
    for page in ("prices.html", "gift-card.html", "refunds.html"):
        assert re.search(r"30 days (also |for a refund )?start (when|the day) you pay|30 days of the day you paid", text(page)), page
    assert "noindex" in text("gift-card.html") and "noindex" in text("gift.html")


def test_dynamodb_gives_a_code_to_one_person():
    pytest.importorskip("botocore")
    from botocore.exceptions import ClientError

    from kinshelf_web.store import DynamoStore
    calls = []

    class Table:
        def update_item(self, **kw):
            calls.append(kw)
            if len(calls) > 1:
                raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
    s = DynamoStore.__new__(DynamoStore)
    s.table = Table()
    assert s.claim_gift("X", JO) and not s.claim_gift("X", ANN)
    assert calls[0]["Key"] == {"pk": "ORDER#gift_X", "sk": "ORDER"} and "attribute_not_exists(#t) OR #t = :t" in calls[0]["ConditionExpression"]

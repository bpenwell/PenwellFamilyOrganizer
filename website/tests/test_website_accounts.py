"""Free accounts: signing in to the app by email, on the website, and what happens to them around keys."""
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from kinshelf_web import accounts, waitlist  # noqa: E402
from kinshelf_web.app import App, Request  # noqa: E402
from kinshelf_web.config import Settings  # noqa: E402

KEY = "11" * 32


@pytest.fixture
def app():
    return App(Settings(licence_key=KEY))


def call(app, path, body=None, token="", ip="203.0.113.1", agent="HandDownDrive"):
    st, _, out = app.handle(Request("GET" if body is None else "POST", path, {}, {"Authorization": "Bearer " + token, "x-viewer-ip": ip, "User-Agent": agent},
                                    b"" if body is None else json.dumps(body).encode()))
    return st, json.loads(out)


def ask(app, email="ann@example.com", tips=True, **more):
    st, d = call(app, "/api/signin/ask", {"email": email, "tips": tips, "system": "windows", "version": "3.0.0", **more})
    assert st == 200, d
    return d["ask"], re.search(r"/signin#t=(\S+)", app.mail.sent[-1]["text"]).group(1)


def sign_in(app, email="ann@example.com", tips=True, **more):
    secret, token = ask(app, email, tips, **more)
    assert call(app, "/api/signin/answer", {"token": token, "yes": True})[1]["state"] == "yes"
    return call(app, "/api/signin/check", {"ask": secret})[1]


def buy(app, email, tier="personal"):
    sid = call(app, "/api/checkout", {"tier": tier, "email": email})[1]["session"]
    assert call(app, "/api/mock/complete", {"session": sid})[0] == 200
    return sid


def web(app, email):
    """Open the newest link that went to this address."""
    link = re.search(r"#link=(\S+)", next(m for m in reversed(app.mail.sent) if m["to"] == email)["text"]).group(1)
    st, d = call(app, "/api/session", {"link": link})
    assert st == 200, d
    return d["token"], d["account"]


def test_signing_in_makes_a_free_account_once_the_button_is_pressed(app):
    assert call(app, "/api/signin") == (200, {"open": True})
    secret, token = ask(app)
    mail = app.mail.sent[-1]
    assert mail["to"] == "ann@example.com" and mail["subject"] == "Sign in to Hand-Down Drive" and secret not in mail["text"]
    assert call(app, "/api/signin/check", {"ask": secret})[1]["state"] == "waiting"
    assert call(app, "/api/signin/look", {"token": token})[1] == {"email": "ann@example.com", "state": "waiting", "ago": 0}
    assert not app.store.get_user("ann@example.com") and not app.store.waitlist()   # opening the link isn't enough
    assert call(app, "/api/signin/answer", {"token": token, "yes": True})[1]["state"] == "yes"
    assert call(app, "/api/signin/check", {"ask": secret})[1] == {"state": "yes", "email": "ann@example.com"}
    assert app.store.get_user("ann@example.com")["role"] == "free"
    [row] = app.store.waitlist("account")
    assert row["tips"] is True and row["consent"] == waitlist.ACCOUNT_CONSENT and row["system"] == "windows" and row["version"] == "3.0.0"
    # a later answer about tips counts, and there's still one account
    sign_in(app, tips=False)
    [row] = app.store.waitlist("account")
    assert row["tips"] is False and row["consent"] == ""


def test_no_wrong_links_and_made_up_ones_sign_nobody_in(app, monkeypatch):
    secret, token = ask(app)
    assert call(app, "/api/signin/answer", {"token": token, "yes": False})[1]["state"] == "no"
    assert call(app, "/api/signin/answer", {"token": token, "yes": True})[1]["state"] == "no"   # the first answer stands
    assert call(app, "/api/signin/check", {"ask": secret})[1]["state"] == "no" and not app.store.get_user("ann@example.com")
    assert call(app, "/api/signin/check", {"ask": "made up"})[1] == {"state": "over"}
    for bad in ("", "a.b", token[:-3], app._link(app._new_user("ann@example.com", "free"))):
        assert call(app, "/api/signin/answer", {"token": bad, "yes": True})[0] == 401
    assert call(app, "/api/session", {"link": token})[0] == 401   # and it's no keys-page link
    secret, token = ask(app)
    monkeypatch.setattr(accounts, "WAIT", -1)
    assert call(app, "/api/signin/answer", {"token": token, "yes": True})[0] == 401
    assert call(app, "/api/signin/check", {"ask": secret})[1] == {"state": "over"}
    assert call(app, "/api/signin/ask", {"email": "x@gmial.com"})[0] == 400


def test_the_key_of_the_address_comes_along(app):
    buy(app, "ann@example.com", "family")
    got = sign_in(app)
    assert got["key"] == app.store.get_user("ann@example.com")["licences"][0]["key"]
    assert app.store.get_user("ann@example.com")["role"] == "owner"   # still the buyer


def test_limits_on_emails_never_shut_people_out(app, monkeypatch):
    for _ in range(accounts.MAILS_EACH):
        ask(app)
    n = len(app.mail.sent)
    assert call(app, "/api/signin/ask", {"email": "ann@example.com"})[0] == 429
    call(app, "/api/link", {"email": "ann@example.com"})
    assert len(app.mail.sent) == n
    monkeypatch.setattr(accounts, "MAILS_ALL", 3)
    assert call(app, "/api/signin/ask", {"email": "bob@example.com"})[0] == 503
    assert call(app, "/api/signin")[1] == {"open": False}   # the app lets everybody in
    monkeypatch.setattr(accounts, "MAILS_ALL", 2000)
    app.s.tiers["sign_in"] = False
    assert call(app, "/api/signin")[1] == {"open": False}


def test_a_free_account_on_the_website(app):
    assert call(app, "/api/link", {"email": "ann@example.com"}) == (200, {"ok": True})
    assert not app.store.get_user("ann@example.com")
    tok, acct = web(app, "ann@example.com")
    assert acct["role"] == "free" and acct["keys"] == [] and "plan" not in acct
    assert call(app, "/api/account", token=tok)[1]["email"] == "ann@example.com"
    assert app.store.waitlist("account")[0]["tips"] is False   # nobody asked them
    assert call(app, "/api/invites", {"email": "kid@example.com"}, tok)[0] == 403
    web(app, "ann@example.com")   # the same link works again
    assert call(app, "/api/signout", {}, tok)[0] == 200 and call(app, "/api/account", token=tok)[0] == 401


def test_buying_with_a_free_account(app):
    sign_in(app)
    sid = buy(app, "ann@example.com", "family")
    assert app.mail.sent[-1]["text"].startswith("Thank you for buying")   # a first purchase, not "was added"
    tok, acct = web(app, "ann@example.com")
    assert acct["role"] == "owner" and acct["plan"]["tier"] == "family" and acct["invites_allowed"] == 4
    assert call(app, "/api/mock/refund", {"session": sid})[0] == 200
    assert sign_in(app) == {"state": "yes", "email": "ann@example.com"}


def test_a_given_key_and_a_family_key_on_a_free_account(app):
    sign_in(app, "kid@example.com")
    sign_in(app, "pal@example.com")
    assert app.give_key("pal@example.com", "personal")
    assert app.store.get_user("pal@example.com")["role"] == "owner"
    buy(app, "ann@example.com", "family")
    tok, _ = web(app, "ann@example.com")
    for kid in ("kid@example.com", "new@example.com"):
        assert call(app, "/api/invites", {"email": kid}, tok)[0] == 200
    assert "key" in sign_in(app, "kid@example.com") and app.store.get_user("kid@example.com")["role"] == "member"
    for kid in ("kid@example.com", "new@example.com"):
        assert call(app, "/api/invites/remove", {"email": kid}, tok)[0] == 200
    assert app.store.get_user("kid@example.com")["role"] == "free" and not app.store.get_user("new@example.com")
    assert "key" not in sign_in(app, "kid@example.com")


def test_accounts_are_counted_without_an_address_and_ours_are_not(app):
    from kinshelf_web.numbers import make_session
    sign_in(app)
    secret, token = ask(app, "me@example.com")
    call(app, "/api/signin/answer", {"token": token, "yes": True}, agent="HandDownDrive-check")
    st, d = call(app, "/api/numbers", token=make_session(app.s.session_key))
    assert st == 200 and d["accounts"] == {"readable": True, "total": 1} and d["totals"]["accounts"] == 1 and d["waitlist"]["total"] == 0
    assert "@" not in json.dumps({k: v for k, v in d.items() if k != "download_url"})


def test_the_box_says_the_same_in_the_app():
    words = (Path(__file__).resolve().parents[2] / "familyphotos" / "web" / "account.js").read_text("utf-8")
    assert f"'{waitlist.ACCOUNT_CONSENT}'" in words

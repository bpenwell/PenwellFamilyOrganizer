"""website/orders.py: the owner's tool for orders, played against the real App with a file store and a pretend mailbox."""
import datetime as dt
import json
import re
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "backend"))
sys.path.insert(0, str(HERE))

import orders  # noqa: E402
from kinshelf_web import licence  # noqa: E402
from kinshelf_web.app import App, Request  # noqa: E402
from kinshelf_web.config import Settings  # noqa: E402
from kinshelf_web.store import DynamoStore, FileStore  # noqa: E402

KEY = "11" * 32
ANN, NEW, KID = "ann@example.com", "ann.new@example.com", "kid@example.com"


@pytest.fixture
def shop(tmp_path, monkeypatch):
    """The tool pointed at a small shop; answers yes unless told otherwise."""
    class Shop:
        answer = "yes"
        asked = 0

        def __init__(self):
            self.path = tmp_path / "shop" / "store.json"
            self.app = App(Settings(licence_key=KEY, store="file", store_path=str(self.path), support_email="help@example.com"))
            self.app.s.tiers["drives"]["needs_key"] = False   # the tool has to handle a drive on its own too
            self.store = self.app.store

        def post(self, path, body):
            st, _, out = self.app.handle(Request("POST", path, {}, {}, json.dumps(body).encode()))
            assert st == 200, out
            return json.loads(out)

        def buy(self, email=ANN, **what):
            oid = self.post("/api/checkout", {"email": email, **what})["session"]
            self.post("/api/mock/complete", {"session": oid})
            return oid

        def invite(self, owner, email):
            """As on the keys page."""
            from kinshelf_web import auth
            token = auth.make_token(self.app.s.session_key, owner, 1)
            st, _, out = self.app.handle(Request("POST", "/api/invites", {}, {"Authorization": "Bearer " + token},
                                                 json.dumps({"email": email}).encode()))
            assert st == 200, out

        def run(self, *args):
            return orders.main(list(args))

        def mail(self):
            return self.app.mail.sent

    s = Shop()

    def answer(prompt=""):
        s.asked += 1
        return s.answer
    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(orders, "open_app", lambda a: s.app)
    monkeypatch.setattr(orders, "open_store", lambda a: s.store)
    return s


def live(user):
    return [lic for lic in user["licences"] if not lic.get("revoked")]


def test_looking_changes_nothing_and_never_shows_a_key(shop, capsys):
    oid = shop.buy(tier="family", drive="drive-2tb")
    shop.store.put_order({"id": "pi_pi_123", "status": "link", "order": oid})
    before, sent = shop.path.read_text("utf-8"), len(shop.mail())
    key = live(shop.store.get_user(ANN))[0]
    for args in (["list"], ["to-ship"], ["find", "Ann@Example.com"], ["find", oid], ["find", "pi_123"], ["find", key["id"]]):
        assert shop.run(*args) == 0
        out = capsys.readouterr().out
        assert "KS1." not in out and ANN in out, args
    assert shop.path.read_text("utf-8") == before and len(shop.mail()) == sent and shop.asked == 0
    assert shop.run("find", "nobody@example.com") == 1


def test_list_leaves_out_unpaid_checkouts_and_says_what_was_not_sent(shop, capsys):
    shop.post("/api/checkout", {"email": "x@example.com", "tier": "personal"})
    oid = shop.buy(tier="personal")
    shop.store.put_order({**shop.store.get_order(oid), "emails_left": ["key"]})
    shop.run("list")
    out = capsys.readouterr().out
    assert "x@example.com" not in out and "EMAIL NOT SENT: key" in out and "1 checkouts nobody paid" in out
    shop.run("list", "--all")
    assert "x@example.com" in capsys.readouterr().out


@pytest.mark.parametrize("answer", ["", "no", "y"])
def test_nothing_happens_without_a_yes(shop, answer, capsys):
    oid = shop.buy(tier="family", drive="drive-2tb")
    before, sent = shop.path.read_text("utf-8"), len(shop.mail())
    key = live(shop.store.get_user(ANN))[0]["id"]
    shop.answer = answer
    for args in (["resend", ANN], ["resend", oid], ["change-email", ANN, NEW], ["revoke-key", key],
                 ["shipped", oid, "usps", "9400111899223"], ["delay", oid, "2099-01-31"]):
        assert shop.run(*args) == 0, args
    assert shop.asked == 6
    assert shop.path.read_text("utf-8") == before and len(shop.mail()) == sent
    assert not re.search(r"KS1\.[A-Za-z0-9_-]{10}", capsys.readouterr().out)


def test_resend(shop):
    oid = shop.buy(tier="personal")
    key = live(shop.store.get_user(ANN))[0]["key"]
    n = len(shop.mail())
    assert shop.run("resend", "ANN@example.com") == 0 and shop.run("resend", oid) == 0
    assert len(shop.mail()) == n + 2 and all(m["to"] == ANN and key in m["text"] for m in shop.mail()[n:])
    assert shop.run("resend", "nobody@example.com") == 1
    shop.app.take_back_order(shop.store.get_order(oid), "refunded")
    assert shop.run("resend", oid) == 1 and shop.run("resend", ANN) == 1


def test_resend_finishes_what_never_went_out(shop):
    oid = shop.buy(drive="drive-2tb")
    shop.store.put_order({**shop.store.get_order(oid), "emails_left": ["ship"]})
    n = len(shop.mail())
    shop.app.s.orders_email = "packer@example.com"
    assert shop.run("resend", oid) == 0
    assert sorted(m["to"] for m in shop.mail()[n:]) == [ANN, "packer@example.com"]
    assert shop.store.get_order(oid)["emails_left"] == []


def test_change_email_reissues_the_key_and_keeps_the_family(shop):
    oid = shop.buy(tier="family")
    shop.invite(ANN, KID)
    old = live(shop.store.get_user(ANN))[0]
    kid_key = live(shop.store.get_user(KID))[0]
    assert shop.run("change-email", ANN, "Ann.New@example.com ") == 0
    assert shop.store.get_user(ANN) is None
    user = shop.store.get_user(NEW)
    [new] = live(user)
    claims = licence.read_key(licence.public_key_hex(KEY), new["key"])
    assert claims["email"] == NEW and claims["tier"] == "family" and claims["id"] != old["id"]
    assert shop.store.revoked() == [old["id"]] and user["members"] == [KID] and "moved_from" not in user
    kid = shop.store.get_user(KID)
    assert kid["owner"] == NEW and live(kid)[0]["key"] == kid_key["key"]   # nothing for the family to do
    assert shop.mail()[-1]["to"] == NEW and new["key"] in shop.mail()[-1]["text"]
    # and a refund afterwards still finds everything
    shop.app.take_back_order(shop.store.get_order(oid), "refunded")
    assert set(shop.store.revoked()) == {old["id"], new["id"], kid_key["id"]} and shop.mail()[-1]["to"] == NEW


def test_change_email_of_a_family_member_and_of_a_drive_buyer(shop):
    shop.buy(tier="family")
    shop.invite(ANN, KID)
    assert shop.run("change-email", KID, "kid2@example.com") == 0
    assert shop.store.get_user(ANN)["members"] == ["kid2@example.com"]
    assert live(shop.store.get_user("kid2@example.com"))[0]["by"] == ANN
    oid = shop.buy("bob@example.com", drive="drive-2tb")
    assert shop.run("change-email", "bob@example.com", "bobby@example.com") == 0
    assert shop.store.get_order(oid)["email"] == "bobby@example.com" and shop.mail()[-1]["to"] == "bobby@example.com"


def test_change_email_never_mixes_two_people(shop, capsys):
    shop.buy(tier="personal")
    shop.buy(NEW, tier="personal")
    before = shop.path.read_text("utf-8")
    assert shop.run("change-email", ANN, NEW) == 1 and "already has" in capsys.readouterr().out
    assert shop.run("change-email", "nobody@example.com", "x@example.com") == 1
    assert shop.run("change-email", ANN, "not an address") == 1
    assert shop.path.read_text("utf-8") == before and shop.asked == 0


def test_change_email_can_be_run_again_after_a_stop(shop, monkeypatch):
    shop.buy(tier="family")
    shop.invite(ANN, KID)

    def lost(*a):
        raise OSError("connection lost")
    with monkeypatch.context() as m:
        m.setattr(shop.store, "delete_user", lost)
        assert shop.run("change-email", ANN, NEW) == 1
    assert shop.store.get_user(ANN) and shop.store.get_user(NEW)
    first = live(shop.store.get_user(NEW))[0]["id"]
    assert shop.run("change-email", ANN, NEW) == 0
    assert shop.store.get_user(ANN) is None and [k["id"] for k in live(shop.store.get_user(NEW))] == [first]
    assert shop.store.get_user(KID)["owner"] == NEW


def test_an_email_that_fails_says_so_and_can_be_sent_again(shop, monkeypatch, capsys):
    shop.buy(tier="personal")

    def refuse(*a):
        raise RuntimeError("MessageRejected")
    with monkeypatch.context() as m:
        m.setattr(shop.app.mail, "send", refuse)
        assert shop.run("change-email", ANN, NEW) == 1
    assert "wasn't sent" in capsys.readouterr().out and live(shop.store.get_user(NEW))
    assert shop.run("resend", NEW) == 0 and shop.mail()[-1]["to"] == NEW


def test_revoke_key(shop, capsys):
    shop.buy(tier="family")
    shop.invite(ANN, KID)
    mine, theirs = live(shop.store.get_user(ANN))[0], live(shop.store.get_user(KID))[0]
    assert shop.run("revoke-key", theirs["id"]) == 0
    assert shop.store.revoked() == [theirs["id"]] and shop.store.get_user(ANN)["members"] == []
    shop.invite(ANN, KID)   # the seat is free again
    again = live(shop.store.get_user(KID))[0]
    assert shop.run("revoke-key", mine["key"]) == 0   # the whole key works too
    assert set(shop.store.revoked()) == {theirs["id"], mine["id"], again["id"]}
    user = shop.store.get_user(ANN)
    assert user["tier"] is None and user["members"] == [] and not live(user)
    assert shop.run("revoke-key", mine["id"]) == 1 and shop.run("revoke-key", "KS1.x.y") == 1
    # signed by hand: not in the records, but it can be stopped
    assert shop.run("revoke-key", "abcdefghjk") == 0 and "abcdefghjk" in shop.store.revoked()


def test_revoking_one_of_two_plans_keeps_the_other(shop):
    small, big = shop.buy(tier="personal"), shop.buy(tier="family")
    ids = {lic["order"]: lic["id"] for lic in shop.store.get_user(ANN)["licences"]}
    assert shop.run("revoke-key", ids[big]) == 0
    user = shop.store.get_user(ANN)
    assert user["tier"] == "personal" and user["invites_allowed"] == 0 and live(user)[0]["order"] == small


def test_shipped_emails_the_buyer_once_it_is_saved(shop, capsys):
    oid = shop.buy(drive="drive-2tb")
    assert shop.run("shipped", oid, "U.S.P.S.", "9400 1118 9922 3", "--serial", "NA8X") == 0
    o = shop.store.get_order(oid)
    assert (o["ship_status"], o["carrier"], o["tracking"], o["drive_serial"]) == ("shipped", "USPS", "9400111899223", "NA8X")
    mail = shop.mail()[-1]
    assert mail["to"] == ANN and "tLabels=9400111899223" in mail["text"]
    shop.run("to-ship")
    assert "Nothing to ship" in capsys.readouterr().out
    # refunded later: nobody is told not to ship what has left
    n = len(shop.mail())
    shop.app.take_back_order(shop.store.get_order(oid), "refunded")
    assert not any("DON'T SHIP" in m["subject"] for m in shop.mail()[n:])


def test_a_disputed_drive_says_not_to_send_it(shop, capsys):
    oid = shop.buy(drive="drive-2tb")
    order = shop.store.get_order(oid)
    order["held"] = True
    shop.store.put_order(order)
    shop.run("to-ship")
    out = capsys.readouterr().out
    assert "On hold" in out and "DON'T SEND IT YET" in out and "eave by" not in out
    shop.run("shipped", oid, "ups", "1Z999AA10123456784")
    assert "the buyer disputes this payment" in capsys.readouterr().out


def test_a_refunded_order_or_a_key_is_never_shipped(shop, capsys):
    oid, key = shop.buy(drive="drive-2tb"), shop.buy("b@example.com", tier="personal")
    shop.app.take_back_order(shop.store.get_order(oid), "refunded")
    n = len(shop.mail())
    assert shop.run("shipped", oid, "ups", "1Z999AA10123456784") == 1 and "DON'T SHIP" in capsys.readouterr().out
    assert shop.run("shipped", key, "ups", "1Z999AA10123456784") == 1
    assert shop.run("delay", oid, "2099-01-31") == 1 and shop.run("shipped", "ord_nope", "ups", "123456") == 1
    assert len(shop.mail()) == n and shop.asked == 0


def test_delay_notices_follow_the_rule(shop):
    oid = shop.buy(drive="drive-2tb")
    order = shop.store.get_order(oid)
    first = orders.promised_day(order)
    today = dt.date.fromisoformat(orders.day(order["created_at"]))
    orders.delay(shop.app, oid, str(first + dt.timedelta(days=10)), today=today)
    text = shop.mail()[-1]["text"]
    assert "we take that as a yes" in text and "CANCEL" in text and "7 working days" in text   # up to 30 days, first time
    orders.delay(shop.app, oid, str(first + dt.timedelta(days=15)), today=today)
    text = shop.mail()[-1]["text"]   # the second time silence means no, by the date promised last
    assert "reply WAIT" in text and orders.long_day(first + dt.timedelta(days=10)) in text and "take that as a yes" not in text
    o = shop.store.get_order(oid)
    assert o["ship_by"] == str(first + dt.timedelta(days=15)) and [d["must_answer"] for d in o["delays"]] == [False, True]
    with pytest.raises(orders.Stop):
        orders.delay(shop.app, oid, str(first), today=today)   # earlier than already promised
    # a first notice for more than 30 days needs an answer too
    other = shop.buy("b@example.com", drive="drive-2tb")
    orders.delay(shop.app, other, str(first + dt.timedelta(days=45)), today=today)
    assert "reply WAIT" in shop.mail()[-1]["text"] and orders.long_day(first + dt.timedelta(days=30)) in shop.mail()[-1]["text"]


def test_promised_day_skips_weekends():
    friday = int(dt.datetime(2027, 1, 8, 12, tzinfo=dt.timezone.utc).timestamp())
    assert orders.promised_day({"created_at": friday}) == dt.date(2027, 1, 15)


def test_backup_is_private_and_opens_again(shop, tmp_path, capsys):
    shop.buy(tier="family")
    shop.invite(ANN, KID)
    shop.store.join_waitlist({"platform": "mac", "email": "m@example.com", "joined_at": 1})
    out = tmp_path / "private" / "backup.json"
    out.parent.mkdir()
    assert shop.run("backup", str(out)) == 0
    again = FileStore(out)
    assert again.get_user(ANN) == shop.store.get_user(ANN) and len(again.waitlist()) == 1 and again.orders == shop.store.orders
    if sys.platform != "win32":
        assert out.stat().st_mode & 0o777 == 0o600
    assert shop.run("backup", str(out)) == 1   # never over another one
    inside = HERE / "backup.json"
    assert shop.run("backup", str(inside)) == 1 and not inside.exists() and "public" in capsys.readouterr().out


def test_reading_every_page_of_the_real_tables():
    from decimal import Decimal

    class Table:
        def __init__(self, rows):
            self.rows = rows

        def scan(self, **kw):   # one row a page
            i = kw.get("ExclusiveStartKey", 0)
            return {"Items": self.rows[i:i + 1], **({"LastEvaluatedKey": i + 1} if i + 1 < len(self.rows) else {})}

    s = DynamoStore.__new__(DynamoStore)
    s.table = Table([{"pk": "USER#a@example.com", "sk": "ACCOUNT", "email": "a@example.com", "role": "owner", "licences": []},
                     {"pk": "ORDER#ord_1", "sk": "ORDER", "id": "ord_1", "status": "fulfilled", "amount": Decimal(3900)},
                     {"pk": "LICENCES", "sk": "REVOKED", "ids": {"b", "a"}},
                     {"pk": "AIUSE#k", "sk": "TOTAL", "photos": Decimal(3)},
                     {"pk": "STATS", "sk": "2027-01-01", "visit": Decimal(2)}])
    s.waitlist_table = Table([{"platform": "mac", "email": "m@example.com", "joined_at": Decimal(5)}])
    data = json.loads(json.dumps(orders.snapshot(s)))
    assert data["orders"]["ord_1"]["amount"] == 3900 and data["revoked"] == ["a", "b"] and data["counters"] == {"AIUSE#k TOTAL": {"photos": 3}}
    assert data["other"] == [{"pk": "STATS", "sk": "2027-01-01", "visit": 2}] and data["waitlist"][0]["joined_at"] == 5


def test_errors_never_show_settings(shop, monkeypatch, capsys):
    def broken(a):
        raise RuntimeError("The licence signing key (64 hex characters) is missing")
    monkeypatch.setattr(orders, "open_app", broken)
    assert shop.run("resend", ANN) == 1
    out = capsys.readouterr()
    assert "Traceback" not in out.out + out.err and KEY not in out.out + out.err


def test_the_local_site_works_from_the_command_line(tmp_path, monkeypatch, capsys):
    import dev_server
    monkeypatch.setattr(orders, "HERE", tmp_path)
    monkeypatch.setattr(dev_server, "LOCAL", tmp_path / ".local")
    app = orders.open_app(orders.argparse.Namespace(local=True))
    app.store.put_order({"id": "ord_1", "status": "pending", "tier": "personal", "drive": None, "email": ANN,
                         "amount": 3900, "created_at": 1})
    app.fulfill("ord_1")
    capsys.readouterr()
    assert orders.main(["--local", "list"]) == 0 and "ord_1" in capsys.readouterr().out
    assert orders.main(["find", ANN, "--local"]) == 0 and "ord_1" in capsys.readouterr().out
    monkeypatch.setattr("builtins.input", lambda p="": "yes")
    assert orders.main(["resend", ANN, "--local"]) == 0
    assert len(list((tmp_path / ".local" / "outbox").glob("*.json"))) == 2


# ---- gifts

def test_a_gift_is_found_sent_again_and_moved(shop, capsys):
    oid = shop.buy(tier="personal", gift=True)
    code = shop.store.get_order(oid)["gift_code"]
    shop.run("--local", "find", code)
    assert "not opened yet" in capsys.readouterr().out
    sent = len(shop.mail())
    shop.run("--local", "resend", oid)
    assert len(shop.mail()) == sent + 1 and code in shop.mail()[-1]["text"]
    shop.run("--local", "change-email", ANN, NEW)   # the buyer, before it's opened: the card goes along
    assert shop.mail()[-1]["to"] == NEW and code in shop.mail()[-1]["text"]
    shop.post("/api/gift/open", {"code": code, "email": KID})
    capsys.readouterr()
    shop.run("--local", "find", KID)
    out = capsys.readouterr().out
    assert oid in out and f"opened by {KID}" in out
    sent = len(shop.mail())
    shop.run("--local", "resend", oid)
    assert len(shop.mail()) == sent and f"resend {KID}" in capsys.readouterr().out
    shop.run("--local", "resend", KID)
    assert "It was a gift" in shop.mail()[-1]["text"]
    shop.run("--local", "change-email", KID, "kid2@example.com")   # a refund still finds the key
    shop.post("/api/mock/refund", {"session": oid})
    assert all(lic["revoked"] for lic in shop.store.get_user("kid2@example.com")["licences"])

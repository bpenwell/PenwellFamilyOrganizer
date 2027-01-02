"""Platform waitlists: joining, validation, the honeypot and rate limit, the stores, and the CSV export."""
import csv
import io
import json
import re
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "backend"))
sys.path.insert(0, str(HERE))

from kinshelf_web import waitlist  # noqa: E402
from kinshelf_web.app import App, Request  # noqa: E402
from kinshelf_web.config import Settings, from_env  # noqa: E402
from kinshelf_web.store import FileStore  # noqa: E402


@pytest.fixture
def app():
    return App(Settings(licence_key="11" * 32))


def join(app, ip="1.2.3.4", **body):
    body = {"platform": "android", "email": "ann@example.com", "consent": True, **body}
    st, _, out = app.handle(Request("POST", "/api/waitlist", {}, {"X-Forwarded-For": f"{ip}, 10.0.0.1"},
                                    json.dumps(body).encode()))
    return st, json.loads(out)


@pytest.fixture
def closed():
    """The site before launch: waitlist only."""
    a = App(Settings(licence_key="11" * 32))
    a.s.tiers["sales_open"] = False
    return a


def test_computers_have_a_list_only_until_sales_open(app, closed):
    def ids(a):
        st, _, out = a.handle(Request("GET", "/api/waitlist"))
        assert st == 200
        return [p["id"] for p in json.loads(out)["platforms"]]
    assert ids(app) == ["ios", "android"]
    assert ids(closed) == ["windows", "ios", "android"]


@pytest.mark.parametrize("value", [False, None, "true", 1, "missing"])
def test_nothing_can_be_bought_before_launch(closed, value):
    if value == "missing":
        del closed.s.tiers["sales_open"]
    else:
        closed.s.tiers["sales_open"] = value

    def boom(*a, **kw):
        raise AssertionError("the payment page must not open before launch")
    closed.pay.checkout = boom
    for body in ({"tier": "personal", "email": "a@example.com"}, {"drive": "drive-2tb", "email": "a@example.com"}, {}):
        st, _, out = closed.handle(Request("POST", "/api/checkout", {}, {}, json.dumps(body).encode()))
        assert st == 403 and "waitlist" in json.loads(out)["error"]
    assert closed.store.orders == {}
    assert json.loads(closed.handle(Request("GET", "/api/tiers"))[2])["sales_open"] is False


def test_launch_list_remembers_what_people_wanted(closed):
    assert join(closed, platform="windows", wants=["family", "drive-2tb", "junk", 7])[0] == 200
    assert join(closed, platform="windows", wants=["viewer"])[0] == 200   # again, from another button
    assert join(closed, platform="windows", wants="family", email="b@example.com")[0] == 200
    a, b = sorted(closed.store.waitlist("windows"), key=lambda r: r["email"])
    assert a["wants"] == ["drive-2tb", "family", "viewer"] and "wants" not in b
    assert closed.mail.sent == []


def test_the_box_asks_only_for_lists_that_exist_and_shows_the_stored_consent():
    page = (HERE / "site" / "prices.html").read_text("utf-8")
    devices = re.findall(r'name="device" value="(\w+)"', page)
    assert sorted(devices) == sorted([waitlist.LAUNCH, *waitlist.COMING, "unsure"])   # waitlist.js puts "unsure" on the launch list
    assert f'id="wait-consent">{waitlist.CONSENT}</p>' in page


def test_join_once_per_platform(app):
    assert join(app) == (200, {"ok": True, "platform": "android", "name": "Android"})
    assert join(app, email=" Ann@Example.com ")[0] == 200   # same person again: same answer, no second row
    assert join(app, platform="ios")[0] == 200
    rows = app.store.waitlist()
    assert sorted((r["platform"], r["email"]) for r in rows) == [("android", "ann@example.com"), ("ios", "ann@example.com")]
    assert rows[0]["consent"] == waitlist.CONSENT and rows[0]["joined_at"] > 0
    assert [r["platform"] for r in app.store.waitlist("ios")] == ["ios"]
    assert app.mail.sent == []   # joining never emails anyone


@pytest.mark.parametrize("body, why", [
    ({"platform": "windows"}, "Select"), ({"platform": "mac"}, "Select"), ({"platform": "linux"}, "Select"), ({"platform": "../x"}, "Select"),
    ({"email": "not-an-email"}, "email"), ({"consent": False}, "Tick"), ({"consent": "yes"}, "Tick"),
])
def test_bad_requests_are_refused(app, body, why):
    st, out = join(app, **body)
    assert st == 400 and why in out["error"]
    assert app.store.waitlist() == []


def test_honeypot_is_quietly_ignored(app):
    assert join(app, website="http://spam.example")[0] == 200
    assert app.store.waitlist() == []


def test_rate_limit_per_address(app):
    for i in range(waitlist.IP_LIMIT):
        assert join(app, email=f"p{i}@example.com")[0] == 200
    assert join(app, email="late@example.com")[0] == 429
    assert join(app, ip="5.6.7.8", email="other@example.com")[0] == 200   # someone else isn't affected


def test_rate_limit_window_passes():
    rl = waitlist.RateLimit(limit=2, window=60)
    assert rl.allow("a", 0) and rl.allow("a", 1) and not rl.allow("a", 2)
    assert rl.allow("a", 62)


def test_file_store_keeps_the_list(tmp_path):
    s = FileStore(tmp_path / "store.json")
    assert s.join_waitlist({"platform": "mac", "email": "a@example.com", "joined_at": 5})
    assert not s.join_waitlist({"platform": "mac", "email": "a@example.com", "joined_at": 6})
    assert FileStore(tmp_path / "store.json").waitlist() == [{"platform": "mac", "email": "a@example.com", "joined_at": 5}]


def test_waitlist_table_setting():
    assert from_env({"KINSHELF_WAITLIST_TABLE": "W"}).waitlist_table == "W"


def test_export_csv(tmp_path, monkeypatch, capsys):
    import waitlist_export

    s = FileStore(tmp_path / ".local" / "store.json")
    s.join_waitlist({"platform": "ios", "email": "b@example.com", "joined_at": 86400, "consent": "ok", "wants": ["family", "viewer"]})
    s.join_waitlist({"platform": "linux", "email": "a@example.com", "joined_at": 0, "consent": "ok"})
    monkeypatch.setattr(waitlist_export, "HERE", tmp_path)
    out = tmp_path / "all.csv"
    waitlist_export.main(["--local", "-o", str(out)])
    rows = list(csv.reader(io.StringIO(out.read_text("utf-8"))))
    assert rows == [["platform", "email", "joined", "consent", "wants", "ref", "system"],
                    ["Linux", "a@example.com", "1970-01-01 00:00", "ok", "", "", ""],
                    ["iPhone and iPad", "b@example.com", "1970-01-02 00:00", "ok", "family + viewer", "", ""]]
    assert "2 on the waitlist" in capsys.readouterr().err
    waitlist_export.main(["--local", "--platform", "ios"])
    assert "b@example.com" in capsys.readouterr().out


def test_dynamo_store_pages_through_the_table():
    botocore = pytest.importorskip("botocore.exceptions")
    from kinshelf_web.store import DynamoStore

    class Table:
        def __init__(self):
            self.items = {}

        def update_item(self, Key, UpdateExpression, ExpressionAttributeValues):
            assert UpdateExpression == "ADD wants :w"
            item = self.items[(Key["platform"], Key["email"])]
            item["wants"] = item.get("wants", set()) | ExpressionAttributeValues[":w"]

        def put_item(self, Item, ConditionExpression):
            k = (Item["platform"], Item["email"])
            if k in self.items:
                raise botocore.ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem")
            self.items[k] = Item

        def scan(self, **kw):   # one item per page, to walk LastEvaluatedKey
            rows = sorted(self.items.values(), key=lambda i: (i["platform"], i["email"]))
            start = kw.get("ExclusiveStartKey", 0)
            page = {"Items": rows[start:start + 1]}
            if start + 1 < len(rows):
                page["LastEvaluatedKey"] = start + 1
            return page

    s = DynamoStore.__new__(DynamoStore)
    s.waitlist_table = Table()
    assert s.join_waitlist({"platform": "mac", "email": "a@example.com", "joined_at": 2})
    assert not s.join_waitlist({"platform": "mac", "email": "a@example.com", "joined_at": 3})
    assert s.join_waitlist({"platform": "linux", "email": "b@example.com", "joined_at": 1})
    assert [r["email"] for r in s.waitlist()] == ["b@example.com", "a@example.com"]
    # what they wanted is a string set there (never an empty one) and a list everywhere else
    assert "wants" not in s.waitlist()[0]
    assert not s.join_waitlist({"platform": "mac", "email": "a@example.com", "joined_at": 4, "wants": ["personal"]})
    assert not s.join_waitlist({"platform": "mac", "email": "a@example.com", "joined_at": 5, "wants": ["family"]})
    assert s.waitlist()[1]["wants"] == ["family", "personal"] and s.waitlist()[1]["joined_at"] == 2


def test_export_has_the_link_name_and_no_formulas():
    import waitlist_export
    out = io.StringIO()
    waitlist_export.write_csv([{"platform": "mac", "email": "=HYPERLINK(1)@example.com", "ref": "facebook"},
                               {"platform": "mac", "email": "ann@example.com", "ref": "+cmd"}], out)
    rows = list(csv.DictReader(io.StringIO(out.getvalue())))
    assert rows[0]["email"] == "'=HYPERLINK(1)@example.com" and rows[0]["ref"] == "facebook"
    assert rows[1]["email"] == "ann@example.com" and rows[1]["ref"] == "'+cmd"


def test_an_obvious_email_slip_is_asked_about(app):
    st, d = join(app, email="ann@gmial.com")
    assert st == 400 and "Did you mean ann@gmail.com?" in d["error"] and app.store.waitlist() == []


def tips(app, **body):
    return join(app, **{"platform": "tips", **body})


def test_the_tips_box_is_off_until_the_switch_says_so(app):
    assert json.loads((HERE / "backend" / "tiers.json").read_text("utf-8"))["tips_emails"] is False
    assert json.loads(app.handle(Request("GET", "/api/tiers"))[2])["tips_emails"] is False
    assert tips(app)[0] == 403 and app.store.waitlist() == []


def test_tips_are_saved_with_a_yes_and_never_counted_as_waiting(app):
    app.s.tiers["tips_emails"] = True
    assert json.loads(app.handle(Request("GET", "/api/tiers"))[2])["tips_emails"] is True
    assert tips(app, consent=False)[0] == 400 and tips(app, email="nope")[0] == 400
    assert tips(app) == tips(app) == (200, {"ok": True})   # the same answer the second time
    [row] = app.store.waitlist("tips")
    assert row["email"] == "ann@example.com" and row["consent"] == waitlist.TIPS_CONSENT
    assert app.mail.sent == [] and waitlist.TIPS not in waitlist.open_lists(app.s)
    page = (HERE / "site" / "download.html").read_text("utf-8")
    assert f'id="tips-consent">{waitlist.TIPS_CONSENT}</p>' in page and 'class="panel hidden" id="tips"' in page


def ask_link(app, ip="9.9.9.9", **body):
    st, _, out = app.handle(Request("POST", "/api/download-link", {}, {"x-viewer-ip": ip}, json.dumps({"email": "ann@example.com", **body}).encode()))
    return st, json.loads(out)


def test_a_phone_is_emailed_the_download_link_and_nothing_else(app):
    app.s.tiers["sales_open"] = True
    assert ask_link(app, website="bot") == (200, {"ok": True}) and app.mail.sent == []
    assert ask_link(app, email="nope")[0] == 400 and ask_link(app, ref="ad-names") == (200, {"ok": True})
    (mail,), (row,) = app.mail.sent, app.store.waitlist()
    assert "/download?ref=ad-names#start" in mail["text"] and row["platform"] == waitlist.LINK and row["consent"] == waitlist.LINK_CONSENT
    assert waitlist.LINK_CONSENT in (HERE / "site" / "topc.js").read_text("utf-8") and waitlist.LINK not in waitlist.open_lists(app.s)


def test_the_download_link_cannot_be_used_to_flood_anybody(app, monkeypatch):
    app.s.tiers["sales_open"] = True
    got = [ask_link(app, ip=f"9.9.9.{n}")[0] for n in range(waitlist.LINKS_EACH + 1)]
    assert got == [200] * waitlist.LINKS_EACH + [429] and len(app.mail.sent) == waitlist.LINKS_EACH
    monkeypatch.setattr(waitlist, "LINKS_ALL", waitlist.LINKS_EACH)
    assert ask_link(app, email="bo@example.com", ip="8.8.8.8")[0] == 429 and len(app.mail.sent) == waitlist.LINKS_EACH


def test_a_download_link_that_did_not_go_out_says_so(app, monkeypatch):
    app.s.tiers["sales_open"] = True
    monkeypatch.setattr(app.mail, "send", lambda *a, **k: 1 / 0)
    st, d = ask_link(app)
    assert st == 502 and "didn't go out" in d["error"] and app.store.waitlist() == []

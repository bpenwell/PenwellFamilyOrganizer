"""Platform waitlists: joining, validation, the honeypot and rate limit, the stores, and the CSV export."""
import csv
import io
import json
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
    body = {"platform": "linux", "email": "ann@example.com", "consent": True, **body}
    st, _, out = app.handle(Request("POST", "/api/waitlist", {}, {"X-Forwarded-For": f"{ip}, 10.0.0.1"},
                                    json.dumps(body).encode()))
    return st, json.loads(out)


def test_lists_platforms_without_windows(app):
    st, _, out = app.handle(Request("GET", "/api/waitlist"))
    ids = [p["id"] for p in json.loads(out)["platforms"]]
    assert st == 200 and ids == ["mac", "linux", "ios", "android"]


def test_join_once_per_platform(app):
    assert join(app) == (200, {"ok": True, "platform": "linux", "name": "Linux"})
    assert join(app, email=" Ann@Example.com ")[0] == 200   # same person again: same answer, no second row
    assert join(app, platform="ios")[0] == 200
    rows = app.store.waitlist()
    assert sorted((r["platform"], r["email"]) for r in rows) == [("ios", "ann@example.com"), ("linux", "ann@example.com")]
    assert rows[0]["consent"] == waitlist.CONSENT and rows[0]["joined_at"] > 0
    assert [r["platform"] for r in app.store.waitlist("ios")] == ["ios"]
    assert app.mail.sent == []   # joining never emails anyone


@pytest.mark.parametrize("body, why", [
    ({"platform": "windows"}, "Pick"), ({"platform": "../x"}, "Pick"),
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
    s.join_waitlist({"platform": "ios", "email": "b@example.com", "joined_at": 86400, "consent": "ok"})
    s.join_waitlist({"platform": "linux", "email": "a@example.com", "joined_at": 0, "consent": "ok"})
    monkeypatch.setattr(waitlist_export, "HERE", tmp_path)
    out = tmp_path / "all.csv"
    waitlist_export.main(["--local", "-o", str(out)])
    rows = list(csv.reader(io.StringIO(out.read_text("utf-8"))))
    assert rows == [["platform", "email", "joined", "consent"],
                    ["Linux", "a@example.com", "1970-01-01 00:00", "ok"],
                    ["iPhone and iPad", "b@example.com", "1970-01-02 00:00", "ok"]]
    assert "2 on the waitlist" in capsys.readouterr().err
    waitlist_export.main(["--local", "--platform", "ios"])
    assert "b@example.com" in capsys.readouterr().out


def test_dynamo_store_pages_through_the_table():
    botocore = pytest.importorskip("botocore.exceptions")
    from kinshelf_web.store import DynamoStore

    class Table:
        def __init__(self):
            self.items = {}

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

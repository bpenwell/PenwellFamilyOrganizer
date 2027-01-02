"""Experiments: an ad's visitors split between versions of a page, and each version counted apart (backend experiments.py)."""
import json
import re
import sys
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "backend"))

import dev_server  # noqa: E402
from kinshelf_web import experiments, numbers  # noqa: E402
from kinshelf_web.app import App, Request  # noqa: E402
from kinshelf_web.config import Settings  # noqa: E402

PC = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/126"
PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile"
ONE = {"id": 1, "name": "Two pages", "started": "2026-01-01", "running": True, "issue": 5, "page": "/", "refs": ["ad-story"], "enough": 4, "stop": 8,
       "versions": [{"id": "a", "name": "Home page", "page": "/", "share": 50}, {"id": "b", "name": "Prices page", "page": "/prices", "share": 50}]}


def test_the_experiments_that_are_set_up_can_be_run_read_and_cleaned_up():
    seen = set()
    for e in experiments.load():
        assert e["id"] not in seen and not seen.add(e["id"])
        assert type(e["issue"]) is int and e["issue"] > 0, "open the issue that cleans it up first"
        assert time.strptime(e["started"], "%Y-%m-%d") and type(e["running"]) is bool and e["name"]
        assert 1 < len(e["versions"]) <= 4 and sum(v["share"] for v in e["versions"]) == 100
        assert [v["id"] for v in e["versions"]] == list("abcd")[:len(e["versions"])] and e["versions"][0]["page"] == e["page"]   # the first is the page as it is
        assert 50 <= e["enough"] < e["stop"]
        for name in e["refs"]:
            assert re.fullmatch(r"ad-[a-z0-9-]+", name) and len(name) <= 15
        for v in e["versions"]:
            page = (HERE / "site" / f"{v['page'].strip('/') or 'index'}.html").read_text("utf-8")
            assert experiments.page_name(v["page"]) in numbers.PAGES and "analytics.js" in page
            assert v["page"] == e["page"] or 'name="robots" content="noindex"' in page


def test_the_same_visitor_always_gets_the_same_page():
    first = experiments.send_to([ONE], "/", "ad-story-3", "10.0.0.1", PC)
    assert first[1] in ("ad-story-3-x1a", "ad-story-3-x1b") and all(experiments.send_to([ONE], "/", "ad-story-3", "10.0.0.1", PC) == first for _ in range(5))
    assert experiments.send_to([{**ONE, "running": False}], "/", "ad-story-3", "10.0.0.1", PC) is None


def test_the_dev_server_sends_them_on_too(monkeypatch):
    monkeypatch.setattr(dev_server, "RUNNING", [{**ONE, "versions": [{**ONE["versions"][0], "share": 0}, {**ONE["versions"][1], "share": 100}]}])
    srv = ThreadingHTTPServer(("127.0.0.1", 0), dev_server.make_handler(App(Settings())))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        assert urllib.request.urlopen(urllib.request.Request(base + "/?ref=ad-story-3&fbclid=x%2By", headers={"User-Agent": PC})).url == base + "/prices?ref=ad-story-3-x1b&fbclid=x%2By"
    finally:
        srv.shutdown()


def visit(app, version, agent, *steps):
    n = visit.n = getattr(visit, "n", 0) + 1

    def hit(body):
        app.handle(Request("POST", "/api/hit", {}, {"user-agent": agent, "x-viewer-ip": f"10.1.{n // 250}.{n % 250}"}, json.dumps({"ref": f"ad-story-3-x1{version}", **body}).encode()))
    hit({"event": "visit"})
    for s in steps:
        hit({"page": {"a": "home", "b": "prices"}[version], "steps": [s]} if s == "t10" else {"event": s})


def read(app):
    status, _, body = app.handle(Request("GET", "/api/numbers", {"days": "7"}, {"authorization": "Bearer " + numbers.make_reader(app.s.session_key)}, b""))
    assert status == 200
    return json.loads(body)["experiments"]


def test_a_helpers_code_reads_each_version_side_by_side(monkeypatch):
    monkeypatch.setattr(numbers, "EXPERIMENTS", [ONE])
    app = App(Settings())
    for _ in range(3):
        visit(app, "a", PC)
    visit(app, "a", PC, "t10", "download")
    visit(app, "b", PC, "t10", "download", "pricing")
    visit(app, "b", PHONE, "t10", "sent", "download")
    app.store.put_order({"id": "ord_1", "tier": "personal", "amount": 3900, "status": "fulfilled", "email": "a@b.co", "live": True, "created_at": int(time.time()), "paid_at": int(time.time()), "ref": "ad-story-3-x1b"})
    app.store.put_order({"id": "ord_2", "tier": "personal", "amount": 3900, "status": "pending", "email": "a@b.co", "live": True, "created_at": int(time.time()), "ref": "ad-story-3-x1a"})
    e, = read(app)
    a, b = e["versions"]
    assert [a[k] for k in ("visits", "computer", "phone", "stayed", "downloads_computer", "checkouts", "orders")] == [4, 4, 0, 1, 1, 1, 0]
    assert [b[k] for k in ("visits", "computer", "phone", "stayed", "stayed_computer", "downloads", "downloads_computer", "sent", "pricing", "checkouts", "orders", "revenue")] == [2, 1, 1, 2, 1, 2, 1, 1, 1, 1, 1, 3900]
    assert a["rate"] == 0.25 and a["low"] < 0.25 < a["high"] and a["chance"] is None and 0.5 < b["chance"] < 1
    assert b["links"] == [{"link": "ad-story-3", **{k: b[k] for k in experiments.COUNTS}}]
    assert (e["verdict"], e["to_go"], e["winner"]) == ("waiting", 3, None)


@pytest.mark.parametrize("a,b,verdict,winner", [((1, 110), (19, 110), "won", "b"), ((19, 110), (1, 110), "today_won", "a"), ((6, 110), (8, 110), "close", None),
                                                ((10, 220), (13, 220), "no_winner", None), ((0, 109), (40, 200), "waiting", None)])
def test_the_rule_is_the_one_set_before_it_started(a, b, verdict, winner):
    e = {**ONE, "enough": 110, "stop": 220}
    stats = {"2026-02-01": {k: n for v, (x, n_) in (("a", a), ("b", b)) for k, n in ((f"ref:ad-story-3-x1{v}", n_), (f"ref:ad-story-3-x1{v}:on-windows", n_), (f"ref:ad-story-3-x1{v}:download-pc", x))},
             "2025-12-31": {"ref:ad-story-3-x1b": 900, "ref:ad-story-3-x1b:on-windows": 900}}   # before it started
    r, = experiments.results([e], {"stats": stats, "pages": {}, "orders": []}, numbers.day_of)
    assert (r["verdict"], r["winner"]) == (verdict, winner) and r["uneven"] is (verdict == "waiting")


def test_the_chance_that_a_page_is_better():
    assert abs(experiments.chance_better(5, 100, 5, 100) - .5) < 1e-9
    assert experiments.chance_better(5, 100, 17, 100) > .99 and abs(experiments.chance_better(3, 50, 9, 60) + experiments.chance_better(9, 60, 3, 50) - 1) < 1e-9

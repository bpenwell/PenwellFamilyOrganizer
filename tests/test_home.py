"""The search home's "On this day" strip: /api/onthisday and the strip in the browser."""
import json
import os
import threading

import pytest

from familyphotos import drives, server as srv_mod
from familyphotos.catalog import Library

from .test_app import env, lib, scan  # noqa: F401  (fixtures and helper)


def _set_dates(lib, dates):
    c = lib.conn()
    ids = [r[0] for r in c.execute("SELECT id FROM photos WHERE status!='missing' AND thumb IS NOT NULL ORDER BY id LIMIT ?", (len(dates),))]
    for pid, (d, src) in zip(ids, dates):
        c.execute("UPDATE photos SET taken_at=?, date_source=? WHERE id=?", (d, src, pid))
    c.commit()
    return ids


def test_on_this_day_groups_years(lib):  # noqa: F811
    # move every photo far away from the test date first so only ours match
    c = lib.conn()
    c.execute("UPDATE photos SET taken_at='1990-01-01T12:00:00'")
    c.commit()
    ids = _set_dates(lib, [
        ("2014-07-04T10:00:00", "exif"),
        ("2018-07-04T09:00:00", "exif"),
        ("2018-07-04T18:30:00", "exif"),
        ("2016-07-04T08:00:00", "folder"),  # approximate: skipped
        ("2019-07-06T08:00:00", "exif"),  # 2 days off: only with the wider window
        ("2026-07-04T08:00:00", "exif"),  # this year: not "years ago"
    ])
    r = srv_mod.on_this_day(lib, {"md": ["07-04"], "y": ["2026"]})
    assert r["window"] == 0
    assert [g["year"] for g in r["groups"]] == [2018, 2014]
    assert [i["id"] for i in r["groups"][0]["items"]] == [ids[1], ids[2]]
    item = r["groups"][1]["items"][0]
    assert {"id", "thumb", "filename", "taken_at", "kind", "date_source"} <= set(item)
    # nothing on the exact day: three days either side
    r = srv_mod.on_this_day(lib, {"md": ["07-08"], "y": ["2026"]})
    assert r["window"] == 3 and [g["year"] for g in r["groups"]] == [2019]
    assert srv_mod.on_this_day(lib, {"md": ["03-15"], "y": ["2026"]})["groups"] == []
    with pytest.raises(srv_mod.ApiError):
        srv_mod.on_this_day(lib, {"md": ["13-40"]})


def test_on_this_day_over_http(env):  # noqa: F811
    from .test_app import call

    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    _set_dates(lib, [("2011-02-28T10:00:00", "exif")])
    srv_mod.STATE.__init__()
    srv_mod.open_library(d["volume_id"])
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        st, body, _ = call(base, "/api/onthisday?md=02-28&y=2026")
        assert st == 200
        groups = json.loads(body)["groups"]
        assert any(g["year"] == 2011 for g in groups)
        assert call(base, "/api/onthisday?md=xx")[0] == 400
    finally:
        srv.shutdown()
        srv.server_close()
        for job in (srv_mod.STATE.warmer, srv_mod.STATE.posters, srv_mod.STATE.looks):
            if job:
                job.stop.set()


if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api as playwright
else:
    playwright = None


def test_home_strip_renders(env, monkeypatch):  # noqa: F811
    pw = playwright or pytest.importorskip("playwright.sync_api")
    import datetime

    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    today = datetime.date.today()
    _set_dates(lib, [(f"{today.year - 3}-{today:%m-%d}T10:00:00", "exif")])
    srv_mod.STATE.__init__()
    srv_mod.open_library(d["volume_id"])
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with pw.sync_playwright() as p:
            exe = next((x for x in ("/usr/bin/google-chrome", "/opt/pw-browsers/chromium") if os.path.exists(x)), None)
            try:
                browser = p.chromium.launch(executable_path=exe) if exe and exe.endswith("chrome") else p.chromium.launch()
            except Exception as e:
                if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                    raise
                pytest.skip(f"no browser: {e}")
            pg = browser.new_page()
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(f"http://127.0.0.1:{srv.server_address[1]}/")
            pg.wait_for_selector(".hero-input")
            pg.wait_for_selector(".hero-strip .home-tile")
            assert "On this day" in pg.inner_text(".hero-strip")
            assert "3 years ago" in pg.inner_text(".hero-strip")
            pg.click(".hero-strip .home-tile")
            pg.wait_for_selector(".viewer")
            assert errors == []
            browser.close()
    finally:
        srv.shutdown()
        srv.server_close()
        for job in (srv_mod.STATE.warmer, srv_mod.STATE.posters, srv_mod.STATE.looks):
            if job:
                job.stop.set()

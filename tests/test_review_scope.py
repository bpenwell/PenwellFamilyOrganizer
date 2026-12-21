"""Review page: Keep / Remove on a card act only on the photos the card shows, never on the ones not
shown yet; deciding for every photo is a separate, counted step, and a batch can be undone."""
import os

import pytest

from familyphotos import claude_tags, drives
from familyphotos.catalog import Library

from .test_app import env, scan  # noqa: F401  (fixture and helper)


@pytest.fixture()
def lib(env):  # noqa: F811
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    return lib


def _status(c, tag_id):
    return dict(c.execute("SELECT photo_id, status FROM photo_tags WHERE tag_id=?", (tag_id,)).fetchall())


def test_batch_acts_only_on_shown_photos_and_can_be_undone(lib):
    c = lib.conn()
    pids = [r[0] for r in c.execute("SELECT id FROM photos WHERE status NOT IN ('missing','archived') ORDER BY id")]
    assert len(pids) >= 4
    for pid in pids:
        lib.set_tag(pid, "Things", "picnic", "claude", 0.6, "review")
    c.commit()
    # the card shows only the first 2 of them
    g = next(x for x in claude_tags.review_groups(lib, per_group=2)["groups"] if x["name"] == "picnic")
    assert g["count"] == len(pids) and len(g["items"]) == 2
    shown = [i["photo_id"] for i in g["items"]]
    before = claude_tags.review_count(c)
    assert claude_tags.review_decide(lib, [{"tag_id": g["tag_id"], "accept": True, "photo_ids": shown}]) == 2
    st = _status(c, g["tag_id"])
    assert all(st[p] == "ok" for p in shown)
    assert all(st[p] == "review" for p in pids if p not in shown)  # the rest are untouched
    assert claude_tags.review_count(c) == before - 2
    # the next photos for that card come from the same group, asked for by tag
    nxt = claude_tags.review_groups(lib, per_group=2, tag_id=g["tag_id"])["groups"]
    assert len(nxt) == 1 and nxt[0]["count"] == len(pids) - 2
    assert not set(shown) & {i["photo_id"] for i in nxt[0]["items"]}
    # Undo puts the batch back to check, as it was
    assert claude_tags.put_back_many(lib, g["tag_id"], shown)["remaining"] == before
    assert all(v == "review" for v in _status(c, g["tag_id"]).values())


def test_batch_never_changes_a_tag_already_decided(lib):
    c = lib.conn()
    a, b = [r[0] for r in c.execute("SELECT id FROM photos WHERE status NOT IN ('missing','archived') ORDER BY id LIMIT 2")]
    for pid in (a, b):
        lib.set_tag(pid, "Things", "kite", "claude", 0.6, "review")
    c.commit()
    tag_id = c.execute("SELECT id FROM tags WHERE name='kite'").fetchone()[0]
    claude_tags.review_decide(lib, [{"photo_id": a, "tag_id": tag_id, "accept": False}])
    # a stale page still lists a: the batch skips it
    assert claude_tags.review_decide(lib, [{"tag_id": tag_id, "accept": True, "photo_ids": [a, b]}]) == 1
    assert _status(c, tag_id) == {a: "rejected", b: "ok"}
    # Undo after a single Keep puts it back to check, not kept
    claude_tags.put_back(lib, a, tag_id)
    claude_tags.review_decide(lib, [{"photo_id": a, "tag_id": tag_id, "accept": True}])
    assert claude_tags.put_back(lib, a, tag_id)["status"] == "review"


def test_deciding_for_all_still_covers_every_waiting_photo(lib):
    c = lib.conn()
    pids = [r[0] for r in c.execute("SELECT id FROM photos WHERE status NOT IN ('missing','archived') ORDER BY id")]
    for pid in pids:
        lib.set_tag(pid, "Things", "sled", "claude", 0.6, "review")
    c.commit()
    tag_id = c.execute("SELECT id FROM tags WHERE name='sled'").fetchone()[0]
    assert claude_tags.review_decide(lib, [{"tag_id": tag_id, "accept": False, "all": True}]) == len(pids)
    claude_tags.put_back_many(lib, tag_id, pids)
    assert all(v == "review" for v in _status(c, tag_id).values())


# ---------------------------------------------------------------- in the browser
if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api as playwright
else:
    playwright = pytest.importorskip("playwright.sync_api")


def test_card_buttons_say_and_do_only_what_is_shown(lib, monkeypatch):
    import functools
    import threading

    from familyphotos import server as srv_mod

    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    monkeypatch.setattr(claude_tags, "review_groups", functools.partial(claude_tags.review_groups, per_group=2))
    c = lib.conn()
    pids = [r[0] for r in c.execute("SELECT id FROM photos WHERE status NOT IN ('missing','archived') ORDER BY id")]
    for pid in pids:
        lib.set_tag(pid, "Things", "picnic", "claude", 0.6, "review")
    c.commit()
    tag_id = c.execute("SELECT id FROM tags WHERE name='picnic'").fetchone()[0]
    srv_mod.STATE.__init__()
    srv_mod.open_library(drives.list_drives()[0]["volume_id"])
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with playwright.sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except Exception as e:
                if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                    raise
                pytest.skip(f"no browser: {e}")
            pg = browser.new_page(viewport={"width": 1280, "height": 800})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(f"http://127.0.0.1:{srv.server_address[1]}/#/review")
            card = pg.locator(".rv-group", has_text="picnic").first
            card.locator(".rv-tile").first.wait_for()
            assert f"Showing 2 of {len(pids)} photos" in card.inner_text()
            keep = card.locator(".rv-head button.rv-yes")
            assert keep.inner_text() == "✓ Keep on these 2"
            assert f"Decide for all {len(pids)} photos" in card.inner_text()
            keep.click()
            # only the 2 shown changed; the card brings in the next ones
            pg.wait_for_function(f"document.querySelector('.rv-group') && document.body.innerText.includes('of {len(pids) - 2} photos')")
            st = _status(c, tag_id)
            assert sorted(st.values()).count("ok") == 2
            # Undo puts both back
            pg.locator(".toast-act").click()
            pg.wait_for_function(f"document.body.innerText.includes('Showing 2 of {len(pids)} photos')")
            assert all(v == "review" for v in _status(c, tag_id).values())
            # deciding for every photo asks first and names the number
            pg.locator(".rv-group", has_text="picnic").first.locator("button", has_text="Decide for all").click()
            pg.locator(".modal").wait_for()
            assert f"waiting on {len(pids)} photos in all" in pg.locator(".modal").inner_text()
            pg.locator(".modal button", has_text="Cancel").click()
            assert all(v == "review" for v in _status(c, tag_id).values())
            assert not errors
            browser.close()
    finally:
        srv.shutdown()
        srv.server_close()
        for job in (srv_mod.STATE.warmer, srv_mod.STATE.posters, srv_mod.STATE.looks):
            if job:
                job.stop.set()

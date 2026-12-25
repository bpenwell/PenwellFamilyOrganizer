"""Review page: rename a suggestion for every photo it's waiting on or only the picked ones, undo it, and
decide for a picked part of a card. Family-set tags elsewhere are never touched."""
import os

import pytest

from familyphotos import claude_tags, drives, licensing
from familyphotos.catalog import Library

from .test_app import env, scan  # noqa: F401  (fixture and helper)


@pytest.fixture()
def lib(env):  # noqa: F811
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    return lib


def _pids(c):
    return [r[0] for r in c.execute("SELECT id FROM photos WHERE status NOT IN ('missing','archived') ORDER BY id")]


def _row(c, pid, grp, name):
    return c.execute("SELECT pt.source, pt.status FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
                     " WHERE pt.photo_id=? AND t.grp=? AND t.name=?", (pid, grp, name)).fetchone()


def test_rename_all_waiting_and_undo(lib):
    c = lib.conn()
    pids = _pids(c)
    assert len(pids) >= 4
    for pid in pids[:-1]:
        lib.set_tag(pid, "Places", "Beach", "claude", 0.6, "review")
    # the family already said the last photo is a Beach: theirs, and not waiting
    lib.set_tag(pids[-1], "Places", "Beach", "user", 1.0, "ok")
    # one photo the family already decided is not a Beach either: stays decided
    claude_tags.review_decide(lib, [{"photo_id": pids[0], "tag_id": lib.tag_id("Places", "Beach"), "accept": False}])
    c.commit()
    tag_id = lib.tag_id("Places", "Beach")
    before = claude_tags.review_count(c)
    r = claude_tags.rename_suggestion(lib, tag_id, "places", "USA/California/Lake Tahoe", all=True)
    assert r["renamed"] == len(pids) - 2 and r["grp"] == "Places" and r["name"] == "USA/California/Lake Tahoe"
    assert r["remaining"] == before - (len(pids) - 2)
    for pid in pids[1:-1]:
        assert tuple(_row(c, pid, "Places", "USA/California/Lake Tahoe")) == ("user", "ok")
        assert tuple(_row(c, pid, "Places", "Beach")) == ("user", "rejected")
    assert _row(c, pids[0], "Places", "USA/California/Lake Tahoe") is None
    assert tuple(_row(c, pids[-1], "Places", "Beach")) == ("user", "ok")  # never touched
    assert _row(c, pids[-1], "Places", "USA/California/Lake Tahoe") is None
    # undo: back to check, and the new name (made only by the rename) is gone again
    u = claude_tags.rename_undo(lib, r["run"])
    assert u["restored"] == len(pids) - 2 and u["remaining"] == before
    for pid in pids[1:-1]:
        assert tuple(_row(c, pid, "Places", "Beach")) == ("claude", "review")
    assert c.execute("SELECT COUNT(*) FROM tags WHERE name='USA/California/Lake Tahoe'").fetchone()[0] == 0
    assert tuple(_row(c, pids[-1], "Places", "Beach")) == ("user", "ok")


def test_rename_only_picked_into_existing_tag_and_group(lib):
    c = lib.conn()
    pids = _pids(c)
    for pid in pids:
        lib.set_tag(pid, "Things", "party", "claude", 0.6, "review")
    # an existing tag in another group: one photo already has it from the family, one has it as a suggestion
    lib.set_tag(pids[1], "Occasions", "Birthday", "user", 1.0, "ok")
    lib.set_tag(pids[2], "Occasions", "Birthday", "claude", 0.5, "review")
    c.commit()
    tag_id = lib.tag_id("Things", "party")
    picked = pids[:3]
    r = claude_tags.rename_suggestion(lib, tag_id, "Occasions", "birthday", photo_ids=picked + [999999])
    assert r["renamed"] == 3 and r["name"] == "Birthday"  # reuses the existing spelling
    for pid in picked:
        assert tuple(_row(c, pid, "Occasions", "Birthday")) == ("user", "ok")
    for pid in pids[3:]:  # not picked: still waiting as it was
        assert tuple(_row(c, pid, "Things", "party")) == ("claude", "review")
    # a stale page asking again changes nothing: they are no longer waiting
    assert claude_tags.rename_suggestion(lib, tag_id, "Occasions", "Birthday", photo_ids=picked)["renamed"] == 0
    claude_tags.rename_undo(lib, r["run"])
    assert tuple(_row(c, pids[1], "Occasions", "Birthday")) == ("user", "ok")  # the family's own, as before
    assert tuple(_row(c, pids[2], "Occasions", "Birthday")) == ("claude", "review")  # back to a suggestion
    assert _row(c, pids[0], "Occasions", "Birthday") is None
    assert all(tuple(_row(c, pid, "Things", "party")) == ("claude", "review") for pid in pids)
    assert c.execute("SELECT COUNT(*) FROM tags WHERE grp='Occasions' AND name='Birthday'").fetchone()[0] == 1


def test_rename_says_what_is_wrong(lib):
    c = lib.conn()
    pid = _pids(c)[0]
    lib.set_tag(pid, "Things", "kite", "claude", 0.6, "review")
    c.commit()
    tid = lib.tag_id("Things", "kite")
    for grp, name, ids, every in (("Nope", "x", [pid], False), ("Things", " ", [pid], False),
                                  ("Things", "Kite", [pid], False), ("Things", "y", [], False)):
        with pytest.raises(ValueError):
            claude_tags.rename_suggestion(lib, tid, grp, name, photo_ids=ids, all=every)


def test_keep_and_remove_a_picked_part_of_a_card(lib):
    c = lib.conn()
    pids = _pids(c)
    for pid in pids:
        lib.set_tag(pid, "Things", "dog", "claude", 0.6, "review")
    c.commit()
    tid = lib.tag_id("Things", "dog")
    bad, rest = pids[:2], pids[2:]
    assert claude_tags.review_decide(lib, [{"tag_id": tid, "accept": False, "photo_ids": bad}]) == 2
    assert claude_tags.review_decide(lib, [{"tag_id": tid, "accept": True, "photo_ids": rest}]) == len(rest)
    st = dict(c.execute("SELECT photo_id, status FROM photo_tags WHERE tag_id=?", (tid,)).fetchall())
    assert all(st[p] == "rejected" for p in bad) and all(st[p] == "ok" for p in rest)
    claude_tags.put_back_many(lib, tid, bad)
    st = dict(c.execute("SELECT photo_id, status FROM photo_tags WHERE tag_id=?", (tid,)).fetchall())
    assert all(st[p] == "review" for p in bad) and all(st[p] == "ok" for p in rest)


def test_rename_is_locked_for_the_free_viewer(tmp_path, monkeypatch):
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "appdata"))
    monkeypatch.delenv("KINSHELF_LICENCE_OVERRIDE", raising=False)
    monkeypatch.setattr(licensing, "PUBLIC_KEY_HEX", "")
    for p in ("/api/review/rename", "/api/review/rename/undo"):
        assert p not in licensing.FREE_POSTS
    licensing.set_override("off")
    assert not licensing.allowed("/api/review/rename")
    assert not licensing.allowed("/api/review/rename/undo")
    licensing.set_override("auto")
    assert licensing.allowed("/api/review/rename")


# ---------------------------------------------------------------- in the browser
if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api as playwright
else:
    playwright = pytest.importorskip("playwright.sync_api")


def test_ui_select_remove_then_keep_the_rest_and_rename(lib, monkeypatch):
    import threading

    from familyphotos import server as srv_mod

    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    c = lib.conn()
    pids = _pids(c)
    assert len(pids) >= 5
    for pid in pids:
        lib.set_tag(pid, "Things", "dog", "claude", 0.6, "review")
    for pid in pids[:2]:
        lib.set_tag(pid, "Places", "Beach", "claude", 0.6, "review")
    c.commit()
    dog = lib.tag_id("Things", "dog")
    srv_mod.STATE.__init__()
    srv_mod.open_library(drives.list_drives()[0]["volume_id"])
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def st(tid):
        return dict(c.execute("SELECT photo_id, status FROM photo_tags WHERE tag_id=?", (tid,)).fetchall())

    try:
        with playwright.sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except Exception as e:
                if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                    raise
                pytest.skip(f"no browser: {e}")
            pg = browser.new_page(viewport={"width": 1280, "height": 900})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(f"http://127.0.0.1:{srv.server_address[1]}/#/review")
            card = pg.locator(".rv-group", has_text="dog").first
            card.locator(".rv-tile").first.wait_for()
            assert pg.locator("h2", has_text="Check AI suggestions").count() == 1
            n = card.locator(".rv-tile").count()
            assert n == len(pids)
            boxes = card.locator(".rv-pick input")
            # tick the first, Shift-click the third: a run of three
            boxes.nth(0).click()
            boxes.nth(2).click(modifiers=["Shift"])
            assert f"3 of {n} picked" in card.locator(".rv-selbar").inner_text()
            # the others instead, and back
            card.locator(".rv-selbar button", has_text="Pick the others instead").click()
            assert f"{n - 3} of {n} picked" in card.locator(".rv-selbar").inner_text()
            card.locator(".rv-selbar button", has_text="Pick the others instead").click()
            card.locator(".rv-selbar button", has_text="Remove picked").click()
            rest = card.locator(".rv-selbar button.rv-rest")
            rest.wait_for()
            assert rest.inner_text() == f"✓ Keep on the other {n - 3} here"
            s = st(dog)
            assert sorted(s.values()).count("rejected") == 3 and sorted(s.values()).count("review") == n - 3
            removed = [pid for pid, v in s.items() if v == "rejected"]
            rest.click()
            pg.wait_for_function("() => ![...document.querySelectorAll('.rv-group')].some(g => g.innerText.includes('dog'))")
            s = st(dog)
            assert all(s[p] == "rejected" for p in removed)
            assert sorted(s.values()).count("ok") == n - 3
            # Undo the keep: the rest are back to check
            pg.locator(".toast-act").click()
            pg.wait_for_function("() => [...document.querySelectorAll('.rv-group')].some(g => g.innerText.includes('dog'))")
            s = st(dog)
            assert sorted(s.values()).count("review") == n - 3 and sorted(s.values()).count("rejected") == 3
            # Rename one photo's "Beach" to Lake Tahoe, keeping it in Places
            beach = pg.locator(".rv-group", has_text="Beach").first
            beach.locator(".rv-pick input").first.click()
            beach.locator(".rv-selbar button", has_text="Rename for the 1 picked").click()
            pg.locator(".modal").wait_for()
            pg.locator(".modal input[type=text]").fill("USA/California/Lake Tahoe")
            pg.locator(".modal button.primary", has_text="Rename").click()
            pg.locator(".modal").wait_for(state="detached")
            pg.wait_for_function("() => document.querySelector('#toast').innerText.includes('Renamed to')")
            tahoe = lib.tag_id("Places", "USA/California/Lake Tahoe", create=False)
            assert tahoe and list(st(tahoe).values()) == ["ok"]
            assert sorted(st(lib.tag_id("Places", "Beach")).values()) == ["rejected", "review"]
            assert not errors
            browser.close()
    finally:
        srv.shutdown()
        srv.server_close()
        for job in (srv_mod.STATE.warmer, srv_mod.STATE.posters, srv_mod.STATE.looks):
            if job:
                job.stop.set()

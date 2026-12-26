"""Is there somebody in the photo? What the filters of Duplicates and Blurry go by (bestshot.py, docs/people-in-photos.md)."""
import io

import pytest
from PIL import Image

from familyphotos import bestshot, dupes, faces

from .test_app import env, lib  # noqa: F401  (fixtures)
from .test_ui_dupes_all import page  # noqa: F401  (fixture)
from .test_ui_manage import page as manage_page  # noqa: F401  (fixture)

needs_model = pytest.mark.skipif(not bestshot.can_see_people(), reason="models not downloaded")


def said(c, pid, body, face=0.0, v=bestshot.HINT_VERSION):
    c.execute("INSERT OR REPLACE INTO people_hint(photo_id, faces, body, face, v) VALUES (?,0,?,?,?)", (pid, body, face, v))


def found(c, pid, score, status="ok", source=None):
    c.execute("INSERT INTO faces(photo_id, x, y, w, h, score, status, person_source) VALUES (?,.1,.1,.2,.2,?,?,?)", (pid, score, status, source))


@pytest.fixture()
def one(lib, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bestshot, "can_see_people", lambda: True)
    c = lib.conn()
    bestshot.ensure_schema(c)
    faces.ensure_schema(c)
    pid = c.execute("SELECT id FROM photos WHERE kind='photo' AND id NOT IN (SELECT photo_id FROM photo_tags)").fetchone()[0]
    return c, pid, lambda: bestshot.people_levels(c, [pid])[pid]


@pytest.mark.parametrize("body,face,score,level", [
    (0.26, 0.72, None, bestshot.NO),      # the ship: a rusty spot looked a bit like a face, and nothing like a person
    (0.10, 0.0, None, bestshot.NO),
    (0.70, 0.0, None, bestshot.YES),      # somebody from behind: no face at all
    (0.35, 0.0, None, bestshot.MAYBE),
    (0.10, 0.85, None, bestshot.MAYBE),   # a face on its side
    (0.05, 0.0, 0.84, bestshot.MAYBE),    # the face finder on its own, and not that sure
    (0.25, 0.0, 0.84, bestshot.YES),      # ...backed by the person model
    (0.05, 0.0, 0.95, bestshot.YES),
    (None, None, None, bestshot.MAYBE),   # its picture couldn't be read
])
def test_what_was_seen_makes_a_yes_a_maybe_or_a_no(one, body, face, score, level):
    c, pid, now = one
    said(c, pid, body, face)
    if score:
        found(c, pid, score)
    assert now() == level


def test_what_the_family_said_comes_first(one, lib):  # noqa: F811
    c, pid, now = one
    said(c, pid, 0.0)
    found(c, pid, 0.99, status="ignored")  # "not a face"
    assert now() == bestshot.NO
    lib.set_tag(pid, "People", "Robin Test", "user", 1.0, "ok", "")
    assert now() == bestshot.YES


def test_a_photo_nobody_looked_at_is_not_called_empty(one, monkeypatch):
    c, pid, now = one
    assert now() == bestshot.NOT_YET
    said(c, pid, 0.0, v=1)  # looked at by an older version, with the old rules
    assert now() == bestshot.NOT_YET
    monkeypatch.setattr(bestshot, "can_see_people", lambda: False)  # nobody will ever look
    assert now() == bestshot.NO


def test_a_catalog_from_before_gets_the_new_columns(lib):  # noqa: F811
    c = lib.conn()
    c.execute("DROP TABLE IF EXISTS people_hint")
    c.execute("CREATE TABLE people_hint (photo_id INTEGER PRIMARY KEY, faces INTEGER, checked_at TEXT)")
    c.execute("INSERT INTO people_hint VALUES (1, 1, '')")
    bestshot.ensure_schema(c)
    assert tuple(c.execute("SELECT faces, body, v FROM people_hint").fetchone()) == (1, None, None)


def test_only_sets_that_are_surely_without_people_are_ticked(lib, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bestshot, "can_see_people", lambda: True)
    g = dupes.find_groups(lib, include_similar=False)["groups"][0]
    ids = [i["id"] for i in g["items"]]
    c = lib.conn()
    for body, want in ((0.9, (True, "", False)), (0.4, (False, "maybe", False)), (0.1, (False, "", True))):
        for i in ids:
            said(c, i, 0.1)
        said(c, ids[-1], body)  # one photo of the set is enough
        c.commit()
        g = next(g for g in dupes.find_groups(lib, include_similar=False)["groups"] if g["items"][0]["id"] in ids)
        assert (g["people"], g["maybe"], g["safe"]) == want


@needs_model
def test_every_duplicate_is_looked_at_once(lib):  # noqa: F811
    r = bestshot.Rater(lib).start()
    r.thread.join(120)
    assert r.state == "done" and not r.status()["people"]["working"] and r.people["done"] == r.people["total"] > 0
    ids = [i["id"] for g in dupes.find_groups(lib)["groups"] for i in g["items"]]
    assert bestshot.NOT_YET not in bestshot.people_levels(lib.conn(), ids).values()
    again = bestshot.Rater(lib).start()
    again.thread.join(120)
    assert again.people["total"] == 0


@needs_model
def test_a_picture_of_nothing_has_nobody_in_it():
    buf = io.BytesIO()
    Image.linear_gradient("L").resize((512, 340)).convert("RGB").save(buf, "JPEG")
    r = bestshot.Looker().look(buf.getvalue())
    assert r["body"] < bestshot.BODY_MAYBE and r["face"] == 0
    assert bestshot.Looker().look(b"not a picture") is None


def test_maybe_people_has_a_place_of_its_own_on_the_page(page):  # noqa: F811
    from familyphotos import server

    server.STATE.bestshot.thread.join(60)
    c = server.STATE.lib.conn()
    bestshot.ensure_schema(c)
    sets = [[i["id"] for i in g["items"]] for g in page.evaluate("DUP.data.groups.filter((g) => g.tier === DUP.tier && !g.people)")]
    named = page.evaluate("DUP.data.groups.filter((g) => g.tier === DUP.tier && g.people).length")  # by a name on the photo
    for k, ids in enumerate(sets):
        for i in ids:
            said(c, i, (0.9, 0.4, 0.1)[min(k, 2)])
    c.commit()
    page.evaluate("loadDuplicates().then(DUP.reload)")
    page.wait_for_selector(".dup .badge:text-is('Maybe people')")
    n = {}
    for show in ("people", "maybe", "nopeople"):
        page.select_option(".tier-side select", show)
        page.wait_for_function(f"DUP.show === '{show}' && document.querySelector('.tier-side select').value === '{show}'")
        n[show] = page.locator(".dup").count()
    assert n == {"people": 1 + named, "maybe": 1, "nopeople": len(sets) - 2}
    page.select_option(".tier-side select", "maybe")
    page.wait_for_selector(".dup-tile:has-text('Maybe a person')")
    assert not page.errors

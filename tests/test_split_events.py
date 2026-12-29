"""Events that hold photos from different times: what the panel is told, splitting, Undo, and Keep together."""
import pytest

from familyphotos import splitevents

from .test_app import env, lib  # noqa: F401  (fixtures)


@pytest.fixture()
def mixed(lib):  # noqa: F811
    """The lake event with a photo of another year in it, named by the AI."""
    c = lib.conn()
    lake = c.execute("SELECT event_id FROM photos WHERE path='Pictures/2005 Lake Trip/DSC0001.jpg'").fetchone()[0]
    odd = c.execute("SELECT id FROM photos WHERE path='Pictures/Phone Backup/IMG_20090704_153012.jpg'").fetchone()[0]
    c.execute("UPDATE photos SET event_id=? WHERE id=?", (lake, odd))
    c.execute("UPDATE events SET name='2005 Lake Trip', status='tagged' WHERE id=?", (lake,))
    c.commit()
    for (pid,) in c.execute("SELECT id FROM photos WHERE event_id=?", (lake,)).fetchall():
        lib.set_tag(pid, "Events", "2005 Lake Trip", "claude", 0.6, "review")
    c.commit()
    return lib, lake, odd


def _state(lib):  # noqa: F811
    c = lib.conn()
    return ([tuple(r) for r in c.execute("SELECT id, event_id FROM photos ORDER BY id")],
            [tuple(r) for r in c.execute("SELECT photo_id, tag_id, source, confidence, status FROM photo_tags ORDER BY 1, 2")],
            [r[0] for r in c.execute("SELECT id FROM events ORDER BY id")])


def _names(lib, pid):  # noqa: F811
    return {t["name"] for t in lib.photo_tags(pid)}


def test_look_shows_the_parts_and_changes_nothing(mixed):
    lib, lake, odd = mixed  # noqa: F811
    before = _state(lib)
    e = next(e for e in splitevents.look(lib)["events"] if e["id"] == lake)
    assert _state(lib) == before
    assert e["name"] == "2005 Lake Trip" and [p["stays"] for p in e["parts"]] == [True] + [False] * (len(e["parts"]) - 1)
    new = next(p for p in e["parts"] if p["start"].startswith("2009"))
    assert new["count"] == 1 and not new["guess"] and [t["id"] for t in new["thumbs"]] == [odd]


def test_split_and_undo_bring_everything_back(mixed):
    lib, lake, odd = mixed  # noqa: F811
    before = _state(lib)
    r = splitevents.split(lib, [lake])
    assert r["events_split"] == 1 and "2005 Lake Trip" not in _names(lib, odd)
    assert splitevents.undo(lib, r["run"]) == {"events": 1, "left": 0}
    assert _state(lib) == before
    assert splitevents.undo(lib, r["run"]) is None  # only once


def test_undo_leaves_an_event_named_since(mixed):
    lib, lake, odd = mixed  # noqa: F811
    r = splitevents.split(lib, [lake])
    c = lib.conn()
    new = c.execute("SELECT event_id FROM photos WHERE id=?", (odd,)).fetchone()[0]
    c.execute("UPDATE events SET name='Fourth of July', status='confirmed' WHERE id=?", (new,))
    c.commit()
    assert splitevents.undo(lib, r["run"])["left"] == 1
    assert c.execute("SELECT event_id FROM photos WHERE id=?", (odd,)).fetchone()[0] == new
    assert "2005 Lake Trip" not in _names(lib, odd)


def test_kept_together_and_events_with_a_story_are_not_offered(mixed):
    lib, lake, odd = mixed  # noqa: F811
    ids = lambda: [e["id"] for e in splitevents.look(lib)["events"]]  # noqa: E731
    assert lake in ids()
    splitevents.keep_together(lib, lake)
    assert lake not in ids()
    assert splitevents.split(lib, [lake])["events_split"] == 0
    splitevents.keep_together(lib, lake, False)
    assert lake in ids()
    lib.save_story("event", str(lake), "We stayed for a week.")
    assert lake not in ids()

"""Editing one photo from quick look and the viewer: moving it to another event (or a new one), renaming a
tag on just that photo, and the Review page's quick look panel that adds a tag and a story."""
import os

import pytest

from familyphotos import claude_tags, drives, scanner
from familyphotos.catalog import Library

from .test_app import env, scan  # noqa: F401  (fixture and helper)


@pytest.fixture()
def lib(env):  # noqa: F811
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    return lib


def _two_events(lib):
    c = lib.conn()
    evs = [r[0] for r in c.execute(
        "SELECT event_id FROM photos WHERE status NOT IN ('missing','archived') AND event_id IS NOT NULL"
        " GROUP BY event_id HAVING COUNT(*) >= 2 ORDER BY event_id")]
    if len(evs) < 2:
        evs = [r[0] for r in c.execute("SELECT id FROM events WHERE photo_count > 0 ORDER BY id")]
    assert len(evs) >= 2
    a, b = evs[:2]
    members = lambda e: [r[0] for r in c.execute(  # noqa: E731
        "SELECT id FROM photos WHERE event_id=? AND status NOT IN ('missing','archived') ORDER BY id", (e,))]
    return a, b, members


def _tags(c, pid):
    return {(r["grp"], r["name"]): (r["source"], r["status"]) for r in c.execute(
        "SELECT t.grp, t.name, pt.source, pt.status FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.photo_id=?", (pid,))}


def test_move_photo_to_another_event_is_confirmed_and_ai_leaves_it(lib):
    c = lib.conn()
    a, b, members = _two_events(lib)
    # the AI named both events; event A's name/place/setting went on every one of its photos
    claude_tags.import_batch(lib, {"events": [
        {"event_id": a, "name": "Beach Day", "name_confidence": 0.95, "place": "Testland/Shore", "place_confidence": 0.95,
         "general_place": "beach"},
        {"event_id": b, "name": "Garden Party", "name_confidence": 0.95},
    ]})
    pid = members(a)[0]
    lib.set_tag(pid, "Things", "kite", "claude", 0.95, "ok")  # the AI's own tag for what's in the photo
    lib.set_tag(pid, "People", "Test Person", "user")
    c.commit()
    assert _tags(c, pid)[("Events", "Beach Day")] == ("claude", "ok")
    count_a, count_b = len(members(a)), len(members(b))

    r = scanner.move_to_event(lib, [pid], b)
    assert r["moved"] == 1 and r["event_id"] == b
    assert c.execute("SELECT event_id FROM photos WHERE id=?", (pid,)).fetchone()[0] == b
    ev = c.execute("SELECT * FROM events WHERE id=?", (b,)).fetchone()
    assert ev["status"] == "confirmed" and ev["source"] == "user" and ev["photo_count"] == count_b + 1
    assert c.execute("SELECT photo_count FROM events WHERE id=?", (a,)).fetchone()[0] == count_a - 1
    t = _tags(c, pid)
    assert t[("Events", "Garden Party")] == ("user", "ok")
    assert t.get(("Events", "Beach Day"), ("-", "gone"))[1] in ("gone", "rejected")  # the old event's name is off
    if count_a > 1:
        assert ("Setting", "beach") not in t  # the AI's event-wide guesses for the old event are gone
    assert t[("Things", "kite")] == ("claude", "ok")  # per-photo tags stay
    assert t[("People", "Test Person")] == ("user", "ok")

    # a later AI run can't rename the confirmed event, nor bring back the old event's tags on this photo
    claude_tags.import_batch(lib, {"events": [
        {"event_id": b, "name": "Something Else", "name_confidence": 0.99},
        {"event_id": a, "name": "Beach Day", "name_confidence": 0.99, "place": "Testland/Shore", "place_confidence": 0.99},
    ]})
    c.commit()
    assert c.execute("SELECT name, status FROM events WHERE id=?", (b,)).fetchone()[:] == ("Garden Party", "confirmed")
    assert c.execute("SELECT event_id FROM photos WHERE id=?", (pid,)).fetchone()[0] == b
    t = _tags(c, pid)
    assert t.get(("Events", "Beach Day"), ("-", "gone"))[1] in ("gone", "rejected")
    assert ("Places", "Testland/Shore") not in t or t[("Places", "Testland/Shore")][1] == "rejected"
    assert ("Events", "Something Else") not in t


def test_move_photos_to_a_new_event(lib):
    c = lib.conn()
    a, _, members = _two_events(lib)
    pids = members(a)[:2]
    r = scanner.move_to_event(lib, pids, None, "Family Picnic", "Testland/Park/")
    ev = c.execute("SELECT * FROM events WHERE id=?", (r["event_id"],)).fetchone()
    assert (ev["name"], ev["place"], ev["status"], ev["photo_count"]) == ("Family Picnic", "Testland/Park", "confirmed", len(pids))
    for pid in pids:
        assert _tags(c, pid)[("Events", "Family Picnic")] == ("user", "ok")
    with pytest.raises(scanner.CantMove):
        scanner.move_to_event(lib, pids, None, "", "")


def test_move_endpoint_and_capitals_only_rename(lib):
    import json
    import threading

    from .test_app import call

    from familyphotos import server as srv_mod

    a, b, members = _two_events(lib)
    pid = members(a)[0]
    srv_mod.STATE.__init__()
    srv_mod.open_library(drives.list_drives()[0]["volume_id"])
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        st, body, _ = call(base, "/api/events/move", {"ids": [pid], "event_id": b})
        assert st == 200 and json.loads(body)["moved"] == 1
        c = lib.conn()
        assert c.execute("SELECT event_id FROM photos WHERE id=?", (pid,)).fetchone()[0] == b
        # rename on one photo = add the new + remove the old; a change in capitals only keeps the tag
        lib.set_tag(pid, "Things", "kite", "claude", 0.9, "ok")
        c.commit()
        tid = c.execute("SELECT id FROM tags WHERE name='kite'").fetchone()[0]
        assert call(base, "/api/tags", {"ids": [pid], "add": [{"group": "Things", "name": "Kite"}], "remove": [tid]})[0] == 200
        assert _tags(c, pid)[("Things", "kite")] == ("user", "ok")
        assert call(base, "/api/tags", {"ids": [pid], "add": [{"group": "Activities", "name": "flying a kite"}], "remove": [tid]})[0] == 200
        # a new event needs a name or a place: a plain message, nothing changes
        assert call(base, "/api/events/move", {"ids": [pid], "new": {"name": " "}})[0] == 400
        t = _tags(c, pid)
        assert t[("Activities", "flying a kite")] == ("user", "ok") and t[("Things", "kite")] == ("user", "rejected")
    finally:
        srv.shutdown()
        srv.server_close()
        for job in (srv_mod.STATE.warmer, srv_mod.STATE.posters, srv_mod.STATE.looks):
            if job:
                job.stop.set()


def test_moving_out_of_a_confirmed_event_turns_down_its_name(lib):
    from familyphotos import server as srv_mod

    c = lib.conn()
    a, b, members = _two_events(lib)
    srv_mod.STATE.__init__()
    srv_mod.STATE.lib = lib
    srv_mod.update_event({"id": a, "name": "Family Reunion", "place": ""})  # named by the family
    pid = members(a)[0]
    assert _tags(c, pid)[("Events", "Family Reunion")] == ("user", "ok")
    scanner.move_to_event(lib, [pid], b)
    assert _tags(c, pid)[("Events", "Family Reunion")] == ("user", "rejected")
    others = [x for x in members(a)]
    assert all(_tags(c, x)[("Events", "Family Reunion")] == ("user", "ok") for x in others)

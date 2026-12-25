"""Occasions became Events: nothing the family or the AI said gets lost, wherever the old kind still comes from."""
import json

import pytest

from familyphotos import claude_tags, merge, metadata, search, tagkinds
from familyphotos.catalog import Library

from .test_app import env, lib  # noqa: F401


def _old(lib, name, grp="Occasions"):  # noqa: F811
    """A tag as an older version of the app wrote it."""
    return lib.conn().execute("INSERT INTO tags(grp, name) VALUES (?,?)", (grp, name)).lastrowid


def _put(c, pid, tid, source="claude", conf=0.9, status="ok"):
    c.execute("INSERT INTO photo_tags(photo_id, tag_id, source, confidence, status) VALUES (?,?,?,?,?)", (pid, tid, source, conf, status))


def _pids(c, n=6):
    pids = [r[0] for r in c.execute("SELECT id FROM photos WHERE status='ok' ORDER BY id LIMIT ?", (n,))]
    assert len(pids) == n
    return pids


def _reopen(lib):  # noqa: F811
    lib.conn().commit()
    lib.close()
    return lib.conn()


def _on(c, pid, name):
    return [tuple(r) for r in c.execute("SELECT t.grp, pt.source, pt.status FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id"
                                        " WHERE pt.photo_id=? AND t.name=? COLLATE NOCASE", (pid, name))]


def test_an_old_catalog_is_carried_over_when_it_opens(lib):  # noqa: F811
    c = lib.conn()
    p = _pids(c)
    easter = _old(lib, "Easter")
    _put(c, p[0], easter, "user")
    _put(c, p[1], easter, "claude", 0.5, "review")
    old = _old(lib, "birthday")
    new = lib.tag_id("Events", "Birthday")
    _put(c, p[0], old, "user"), _put(c, p[0], new, "claude", 0.6, "review")             # by hand wins
    _put(c, p[1], old, "claude", 0.95), _put(c, p[1], new, "user", 1, "rejected")        # also a "not this"
    _put(c, p[2], old, "claude", 0.9), _put(c, p[2], new, "claude", 0.5, "review")       # sure wins
    _put(c, p[3], old, "user", 1, "rejected"), _put(c, p[3], new, "user")                # both by hand: it stays
    _put(c, p[4], old, "claude", 0.6, "review")                                          # only the old one
    swim = lib.tag_id("Activities", "swimming")
    _put(c, p[5], swim, "user")
    c = _reopen(lib)
    assert c.execute("SELECT COUNT(*) FROM tags WHERE grp='Occasions'").fetchone()[0] == 0
    assert tuple(c.execute("SELECT id, grp FROM tags WHERE name='Easter'").fetchone()) == (easter, "Events")
    assert _on(c, p[0], "Easter") == [("Events", "user", "ok")] and _on(c, p[1], "Easter") == [("Events", "claude", "review")]
    assert [_on(c, x, "birthday") for x in p[:5]] == [
        [("Events", "user", "ok")], [("Events", "user", "rejected")], [("Events", "claude", "ok")], [("Events", "user", "ok")],
        [("Events", "claude", "review")]]
    assert _on(c, p[5], "swimming") == [("Activities", "user", "ok")]
    assert tagkinds.fold_old_kinds(c) == 0
    # an older version of the app on the same drive adds one again
    _put(c, p[5], _old(lib, "Halloween"), "user")
    assert _on(_reopen(lib), p[5], "Halloween") == [("Events", "user", "ok")]


def test_undo_and_put_back_follow_the_tag(lib):  # noqa: F811
    from familyphotos import dupes

    c = lib.conn()
    p = _pids(c)
    old, new = _old(lib, "Christmas"), lib.tag_id("Events", "christmas")
    thing = lib.tag_id("Things", "tree")
    c.commit()
    _put(c, p[0], old, "claude", 0.6, "review")
    claude_tags.remove_tag(lib, p[0], old)
    _put(c, p[1], thing, "claude", 0.6, "review")
    c.commit()
    claude_tags.ensure_rename_schema(c)
    c.execute("INSERT INTO tag_rename_undo VALUES (1,?,?,'claude','review',0.6,NULL,?,0,NULL,NULL,NULL,NULL,0,'')", (p[1], thing, old))
    c.execute("UPDATE photo_tags SET status='rejected', source='user' WHERE photo_id=? AND tag_id=?", (p[1], thing))
    _put(c, p[1], old, "user")
    merge.ensure_schema(c)
    c.execute("INSERT INTO merge_undo(run, photo_id, op, data) VALUES ('r', ?, 'tag', ?)", (p[2], json.dumps({"tag": old, "before": None})))
    dupes.ensure_schema(c)
    c.execute("INSERT INTO deleted_files(photo_id, tags_json) VALUES (1, ?)", (json.dumps([
        {"tag_id": old, "source": "user", "confidence": 1, "status": "ok"}, {"tag_id": new, "source": "claude", "confidence": 0.5, "status": "review"},
        {"tag_id": thing, "source": "claude", "confidence": 1, "status": "ok"}]),))
    for word in ("ok", "rejected"):
        c.execute("INSERT INTO merge_differs(run, photo_id, kind, what, data, label) VALUES ('r',?,'tag',?,?,'x')", (
            p[3], f"occasions/christmas/{word}", json.dumps({"grp": "Occasions", "name": "Christmas", "status": word})))
    c = _reopen(lib)
    claude_tags.put_back(lib, p[0], new)
    assert _on(c, p[0], "Christmas") == [("Events", "claude", "review")]
    claude_tags.rename_undo(lib, 1)
    assert _on(c, p[1], "Christmas") == [] and _on(c, p[1], "tree") == [("Things", "claude", "review")]
    assert json.loads(c.execute("SELECT data FROM merge_undo").fetchone()[0]) == {"tag": new, "before": None}
    tags = json.loads(c.execute("SELECT tags_json FROM deleted_files").fetchone()[0])
    assert {(t["tag_id"], t["source"]) for t in tags} == {(new, "user"), (thing, "claude")}
    rows = c.execute("SELECT what, data FROM merge_differs ORDER BY id").fetchall()
    assert [r["what"] for r in rows] == ["events/christmas/ok", "events/christmas/rejected"]
    assert all(json.loads(r["data"])["grp"] == "Events" for r in rows)


def test_a_failure_halfway_changes_nothing(lib, monkeypatch):  # noqa: F811
    c = lib.conn()
    p = _pids(c)
    _put(c, p[0], _old(lib, "Easter"), "user")
    lib.tag_id("Events", "Birthday")
    _put(c, p[0], _old(lib, "Birthday"), "user")
    real = tagkinds._join
    monkeypatch.setattr(tagkinds, "_join", lambda *a: (real(*a), int("x")))
    c = _reopen(lib)  # the library opens all the same
    assert _on(c, p[0], "Birthday") == [("Occasions", "user", "ok")] and _on(c, p[0], "Easter") == [("Occasions", "user", "ok")]
    monkeypatch.setattr(tagkinds, "_join", real)
    assert _on(_reopen(lib), p[0], "Birthday") == [("Events", "user", "ok")]


def test_old_tag_files_come_in_as_events(lib):  # noqa: F811
    c = lib.conn()
    ev = c.execute("SELECT id FROM events WHERE photo_count > 1 LIMIT 1").fetchone()[0]
    a, b = c.execute("SELECT id, path FROM photos WHERE event_id=? AND status='ok' LIMIT 2", (ev,)).fetchall()
    lib.set_tag(b["id"], "Events", "sledding", "user", status="rejected")
    claude_tags.import_batch(lib, {"events": [{"event_id": ev, "name": "Christmas", "name_confidence": 0.9,
                                               "occasions": [{"name": "christmas", "confidence": 0.6}, "sledding", {"name": "party", "confidence": 0.5}]}],
                                   "photos": [{"path": a["path"], "tags": [{"group": "Occasions", "name": "birthday", "confidence": 0.9},
                                                                           {"group": "Events", "name": "Birthday", "confidence": 0.5},
                                                                           {"group": "Activities", "name": "dancing", "confidence": 0.9}]}]})
    assert _on(c, a["id"], "Christmas") == [("Events", "claude", "ok")]  # the unsure one doesn't send it back to be checked
    assert _on(c, a["id"], "birthday") == [("Events", "claude", "ok")] and _on(c, a["id"], "dancing") == [("Activities", "claude", "ok")]
    assert _on(c, a["id"], "party") == [("Events", "claude", "review")]
    assert _on(c, b["id"], "sledding") == [("Events", "user", "rejected")]
    assert c.execute("SELECT COUNT(*) FROM tags WHERE grp='Occasions'").fetchone()[0] == 0
    groups = claude_tags.review_groups(lib, "Occasions")  # an address or page from before
    assert "party" in {g["name"] for g in groups["groups"]} and set(groups["by_group"]) <= set(tagkinds.KINDS)
    chip = search.parse_query(lib, "party")[0]
    assert (chip["type"], chip["group"]) == ("tag", "event")


def test_photo_files_with_the_old_kind():
    xmp = ('<x xmlns:lr="l"><lr:hierarchicalSubject><rdf:Bag><rdf:li>Occasions|Birthday</rdf:li><rdf:li>Activities|Swimming</rdf:li>'
           '</rdf:Bag></lr:hierarchicalSubject></x>')
    assert set(metadata.parse_xmp_tags(xmp)) == {("Events", "Birthday"), ("Activities", "Swimming")}


def test_another_drive_that_still_has_occasions(lib, tmp_path):  # noqa: F811
    """What is read from another drive is a copy of its catalog, carried over like any other; the drive itself stays as it is."""
    import sqlite3

    c = lib.conn()
    pid = _pids(c)[0]
    _put(c, pid, _old(lib, "Easter"), "user")
    c.commit()
    src = merge.Source(lib.drive_root, lib.lib_dir)
    try:
        assert _on(src.lib.conn(), pid, "Easter") == [("Events", "user", "ok")]
    finally:
        src.close()
    raw = sqlite3.connect(lib.db_path)
    assert raw.execute("SELECT grp FROM tags WHERE name='Easter'").fetchone()[0] == "Occasions"
    raw.close()


@pytest.mark.parametrize("grp", ["Occasions", "Events"])
def test_every_way_in_uses_the_new_kind(lib, grp):  # noqa: F811
    pid = _pids(lib.conn())[0]
    lib.set_tag(pid, grp, "Prom", "user")
    assert _on(lib.conn(), pid, "Prom") == [("Events", "user", "ok")]
    assert isinstance(lib, Library) and "Occasions" not in claude_tags.GROUPS

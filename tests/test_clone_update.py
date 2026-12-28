"""Copy drive, for a copy made earlier: only what's new goes onto it, and what they did there stays."""
import json
import os
import shutil

from PIL import Image

from familyphotos import clone, clone_update, copycheck, drives, jobs, labels, licensing, lineage, people, scanner, transcribe
from familyphotos.catalog import Library

from .test_app import call, env, lib, scan  # noqa: F401
from .test_clone import _a_photo, _damage, _files, _run, _two_drives
from .test_manage import base  # noqa: F401

THEN = "2020-01-01T00:00:00"   # when the copy was made; everything on it is older
OLD = "2019-06-01T00:00:00"


def _photo(root, rel, color):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    im = Image.effect_noise((320, 240), 60).convert("RGB")
    im.paste(color, (0, 0, 160, 240))
    im.save(p, "JPEG")


def _age(lib):  # noqa: F811
    c = lib.conn()
    c.execute("UPDATE photos SET added_at=?", (OLD,))
    c.execute("UPDATE photo_tags SET updated_at=?", (OLD,))
    c.execute("UPDATE stories SET created_at=?, updated_at=?", (OLD, OLD))
    c.commit()


def _made(lib, gift):  # noqa: F811
    """A finished copy, made a while ago."""
    _age(lib)
    st = _run(lib, gift)
    assert st.result["finished"], st.result
    m = os.path.join(gift, drives.LIB_DIR, "library.json")
    info = json.load(open(m))
    info["cloned_at"] = THEN
    json.dump(info, open(m, "w"))
    return _open(gift)


def _open(gift):
    return Library(gift, os.path.join(gift, drives.LIB_DIR))


def _update(lib, gift):  # noqa: F811
    t = next(x for x in clone.targets(lib) if x["root"] == os.path.abspath(gift))
    assert t["update"] and not t["cant"], t
    u = clone_update.Updater(lib, t).start()
    u.thread.join(60)
    return u


def _id(lib, rel):  # noqa: F811
    r = lib.conn().execute("SELECT id FROM photos WHERE path=?", (rel,)).fetchone()
    return r and r[0]


def _tags(lib, rel):  # noqa: F811
    return {f"{t['grp']}/{t['name']}": t["status"] for t in lib.photo_tags(_id(lib, rel))}


def _bytes(root):
    return {p: open(os.path.join(root, p), "rb").read() for p in _files(root) if not p.startswith(drives.LIB_DIR)}


def test_new_photos_go_with_their_names_and_nothing_else_changes(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _made(lib, gift).close()
    before = _bytes(gift)
    rel = "Pictures/2024 Picnic/IMG_9.jpg"
    _photo(env, rel, "green")
    _photo(env, "loose.jpg", "blue")  # at the top of the drive: only it is read there, not the whole drive
    with open(os.path.join(env, "Pictures/2024 Picnic/IMG_9.xmp"), "w") as f:
        f.write("<edits/>")
    scan(lib)
    pid = _id(lib, rel)
    lib.set_tag(pid, "People", "Robin", "user")
    lib.conn().execute("UPDATE people SET birth_date='1950-02-03', relation='Aunt' WHERE name='Robin'")
    lib.conn().execute("UPDATE photos SET priority=1, taken_at='1999-05-05T12:00:00', date_source='user' WHERE id=?", (pid,))
    lib.conn().execute("UPDATE events SET name='The picnic', status='confirmed' WHERE id=(SELECT event_id FROM photos WHERE id=?)", (pid,))
    lib.conn().commit()
    lib.save_story("photo", rel, "Robin brought the pie.")
    mine = _bytes(env)
    assert clone_update.whats_new(lib, gift).summary()["files"] == 2
    st = _update(lib, gift)
    assert st.ctl.state == "done" and st.result["finished"], st.result
    assert st.result["copied"] == st.result["checked"] == 3 and "up to date" in st.ctl.status()["detail"]
    after = _bytes(gift)
    assert {p: after[p] for p in before} == before
    assert set(after) - set(before) == {rel, "loose.jpg", "Pictures/2024 Picnic/IMG_9.xmp"}
    assert _bytes(env) == mine
    copy = _open(gift)
    c = copy.conn()
    assert not c.execute("SELECT 1 FROM photos WHERE status='missing'").fetchone()
    assert _tags(copy, rel)["People/Robin"] == "ok"
    p = c.execute("SELECT * FROM photos WHERE path=?", (rel,)).fetchone()
    assert (p["priority"], p["taken_at"], p["date_source"]) == (1, "1999-05-05T12:00:00", "user")
    assert os.path.exists(os.path.join(copy.lib_dir, p["thumb"]))
    assert c.execute("SELECT name FROM events WHERE id=?", (p["event_id"],)).fetchone()[0] == "The picnic"
    r = c.execute("SELECT * FROM people WHERE name='Robin'").fetchone()
    assert (r["birth_date"], r["relation"]) == ("1950-02-03", "Aunt")
    assert [s["body"] for s in copy.stories("photo", rel)] == ["Robin brought the pie."]
    copy.close()
    assert not os.path.exists(os.path.join(gift, drives.LIB_DIR, clone.WROTE))
    # and again: nothing left to do
    assert clone_update.whats_new(lib, gift).summary()["files"] == 0
    st = _update(lib, gift)
    assert st.result["finished"] and st.result["copied"] == 0 and st.result["names"] == 0, st.result


def test_what_changed_here_goes_and_what_they_changed_stays(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    rels = sorted(r[0] for r in lib.conn().execute("SELECT path FROM photos WHERE folder='Pictures/2005 Lake Trip'"))
    a, b = rels[0], rels[1]
    for rel in (a, b):
        for name in ("Alx", "Sam", "Kim"):
            lib.set_tag(_id(lib, rel), "People", name, "user")
    lib.save_story("photo", a, "First version")
    lib.save_story("photo", b, "Taken off there")
    copy = _made(lib, gift)
    # on the copy: Kim comes off, Pat goes on, one story goes and one is new
    c = copy.conn()
    c.execute("UPDATE photo_tags SET status='rejected', source='user' WHERE photo_id=? AND tag_id=?",
              (_id(copy, a), copy.tag_id("People", "Kim")))  # as older versions did it: without saying when
    copy.set_tag(_id(copy, a), "People", "Pat", "user")
    c.commit()
    copy.delete_story(copy.stories("photo", b)[0]["id"])
    copy.save_story("photo", b, "Grandpa's words")
    copy.close()
    # here: a name put right, one taken off, one added, a story finished
    people.merge(lib, "Alx", "Alex")
    lib.conn().execute("UPDATE photo_tags SET status='rejected', source='user', updated_at='2021-01-01T00:00:00'"
                       " WHERE photo_id=? AND tag_id=?", (_id(lib, a), lib.tag_id("People", "Sam")))
    lib.set_tag(_id(lib, b), "Things", "canoe", "user")
    lib.conn().commit()
    s = lib.stories("photo", a)[0]
    lib.save_story("photo", a, "Second version", story_id=s["id"])
    st = _update(lib, gift)
    assert st.result["finished"] and st.result["copied"] == 0 and st.result["names"] > 0, st.result
    copy = _open(gift)
    ta, tb = _tags(copy, a), _tags(copy, b)
    assert ta["People/Alex"] == tb["People/Alex"] == "ok" and "People/Alx" not in {**ta, **tb}
    assert ta["People/Sam"] == "rejected" and tb["People/Sam"] == "ok"
    assert ta["People/Kim"] == "rejected" and ta["People/Pat"] == "ok" and tb["Things/canoe"] == "ok"
    assert "Alx" not in {p["name"] for p in copy.people()}
    assert [s["body"] for s in copy.stories("photo", a)] == ["Second version"]
    assert [s["body"] for s in copy.stories("photo", b)] == ["Grandpa's words"]
    copy.close()


def test_what_they_put_away_or_moved_does_not_come_back(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    rels = sorted(r[0] for r in lib.conn().execute("SELECT path FROM photos WHERE folder='Pictures/2005 Lake Trip'"))
    copy = _made(lib, gift)
    gone, moved = rels[0], rels[1]
    c = copy.conn()
    lineage.record(copy, _id(copy, gone), "deleted")
    c.execute("DELETE FROM photos WHERE path=?", (gone,))
    os.remove(os.path.join(gift, gone))
    os.makedirs(os.path.join(gift, "Ours"))
    os.replace(os.path.join(gift, moved), os.path.join(gift, "Ours", "lake.jpg"))
    c.execute("UPDATE photos SET path='Ours/lake.jpg', folder='Ours', filename='lake.jpg' WHERE path=?", (moved,))
    c.commit()
    copy.close()
    lib.conn().execute("UPDATE photos SET added_at='2022-01-01' WHERE path=?", (gone,))  # even if it came in again here
    lib.set_tag(_id(lib, moved), "Things", "canoe", "user")
    lib.conn().commit()
    st = _update(lib, gift)
    assert st.result["finished"] and st.result["copied"] == 0, st.result
    assert gone not in _files(gift) and moved not in _files(gift)
    copy = _open(gift)
    assert _tags(copy, "Ours/lake.jpg")["Things/canoe"] == "ok"
    copy.close()


def test_archived_here_when_the_copy_was_made_is_counted_not_added(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    rel = "Pictures/Maine/IMG_1001.jpg"
    lib.conn().execute("UPDATE photos SET status='archived' WHERE path=?", (rel,))
    lib.conn().commit()
    _made(lib, gift).close()
    lib.conn().execute("UPDATE photos SET status='ok' WHERE path=?", (rel,))
    lib.conn().commit()
    n = clone_update.whats_new(lib, gift).summary()
    assert (n["files"], n["older"]) == (0, 1)


def test_their_file_in_the_way_is_left_and_said(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _made(lib, gift).close()
    rel = "Pictures/New/IMG_1.jpg"
    _photo(env, rel, "green")
    _photo(gift, rel, "red")
    theirs = open(os.path.join(gift, rel), "rb").read()
    scan(lib)
    st = _update(lib, gift)
    assert st.result["missing"] == 1 and not st.result["finished"]
    assert open(os.path.join(gift, rel), "rb").read() == theirs
    assert "updated_at" not in json.load(open(os.path.join(gift, drives.LIB_DIR, "library.json")))


def test_a_stopped_or_incomplete_update_finishes_the_next_time(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _made(lib, gift).close()
    one, two = "Pictures/New/IMG_1.jpg", "Pictures/New/IMG_2.jpg"
    _photo(env, one, "green")
    _photo(env, two, "red")
    scan(lib)
    for rel in (one, two):
        lib.set_tag(_id(lib, rel), "People", "Robin", "user", 1.0)
    lib.conn().execute("UPDATE photo_tags SET updated_at=? WHERE tag_id=?", (OLD, lib.tag_id("People", "Robin")))
    lib.conn().commit()
    with monkeypatch.context() as m:  # stopped after the photos were read in, before their names came over
        m.setattr(clone_update, "carry", lambda *a: (_ for _ in ()).throw(jobs.Stopped()))
        st = _update(lib, gift)
        assert st.ctl.state == "stopped" and one in _files(gift)
    with monkeypatch.context() as m:
        real = clone_update._Carry._stories
        m.setattr(clone_update._Carry, "_stories", lambda self: (real(self), 1 / 0))
        st = _update(lib, gift)
        assert st.ctl.state == "failed"
        copy = _open(gift)
        assert "People/Robin" not in _tags(copy, one)  # all of it or nothing
        copy.close()
    st = _update(lib, gift)
    assert st.result["finished"] and st.result["copied"] == 0, st.result
    copy = _open(gift)
    assert _tags(copy, one)["People/Robin"] == _tags(copy, two)["People/Robin"] == "ok"
    copy.close()


def test_a_bad_copy_is_left_out_and_tried_again(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _made(lib, gift).close()
    rel = "Pictures/New/IMG_1.jpg"
    _photo(env, rel, "green")
    scan(lib)
    with monkeypatch.context() as m:
        _damage(m, rel, 99)
        st = _update(lib, gift)
    assert st.result["missing"] == 1 and rel not in _files(gift) and "missing" in st.ctl.status()["detail"]
    st = _update(lib, gift)
    assert st.result["finished"] and st.result["copied"] == 1, st.result


def test_a_photo_cropped_here_since_stays_as_it_was_there(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _made(lib, gift).close()
    rel = _a_photo(env)
    before = open(os.path.join(gift, rel), "rb").read()
    _photo(env, rel, "red")
    scan(lib)
    assert clone_update.whats_new(lib, gift).summary()["files"] == 0
    st = _update(lib, gift)
    assert st.result["finished"] and open(os.path.join(gift, rel), "rb").read() == before


def test_live_photo_clip_goes_along(lib, env, tmp_path, monkeypatch):  # noqa: F811
    from .test_phones import _mov

    gift = _two_drives(env, tmp_path, monkeypatch)
    _made(lib, gift).close()
    _photo(env, "Pictures/New/IMG_7.jpg", "green")
    _mov(os.path.join(env, "Pictures/New/IMG_7.MOV"))
    scan(lib)
    assert lib.conn().execute("SELECT live FROM photos WHERE path='Pictures/New/IMG_7.jpg'").fetchone()[0] == 1
    st = _update(lib, gift)
    assert st.result["finished"] and st.result["copied"] == 2, st.result
    copy = _open(gift)
    assert [tuple(r) for r in copy.conn().execute("SELECT path, live FROM photos WHERE folder='Pictures/New'")] == [
        ("Pictures/New/IMG_7.jpg", 1)]
    copy.close()


def test_a_library_started_again_is_not_poured_over_the_copy(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _made(lib, gift).close()
    lib.conn().execute("UPDATE photos SET added_at='2023-01-01T00:00:00'")
    lib.conn().commit()
    st = _update(lib, gift)
    assert st.ctl.state == "failed" and "started again" in st.result["errors"][0]["error"]


def test_no_room(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _made(lib, gift).close()
    _photo(env, "Pictures/New/IMG_1.jpg", "green")
    scan(lib)
    monkeypatch.setattr(clone, "HEADROOM", 10 ** 18)
    st = _update(lib, gift)
    assert st.ctl.state == "failed" and "free" in st.result["errors"][0]["error"]
    assert "Pictures/New/IMG_1.jpg" not in _files(gift)


def test_api(base, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import server

    assert "/api/clone/start" in licensing.FREE_POSTS
    gift = _two_drives(env, tmp_path, monkeypatch)
    lib = server.STATE.lib  # noqa: F811
    _made(lib, gift).close()
    _photo(env, "Pictures/New/IMG_1.jpg", "green")
    scan(lib)
    t = json.loads(call(base, "/api/clone")[1])["targets"][0]
    assert t["update"]["made"] == THEN
    st, raw, _ = call(base, f"/api/clone/news?volume_id={t['volume_id']}")
    assert st == 200 and json.loads(raw)["files"] == 1, raw
    assert call(base, "/api/clone/news?volume_id=nope")[0] == 404
    st, raw, _ = call(base, "/api/clone/start", {"volume_id": t["volume_id"], "confirm": True})
    assert st == 200, raw
    server.STATE.cloning.thread.join(60)
    j = json.loads(call(base, "/api/clone")[1])["job"]
    assert j["state"] == "done" and j["update"] and j["finished"], j
    shutil.rmtree(gift)  # nothing keeps the drive busy


def test_dates_and_event_names_follow_unless_changed_there(lib, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import datefix

    gift = _two_drives(env, tmp_path, monkeypatch)
    rels = sorted(r[0] for r in lib.conn().execute("SELECT path FROM photos WHERE folder='Pictures/2005 Lake Trip'"))
    a, b = rels[0], rels[-1]  # two events

    def name(lb, rel, text):
        c = lb.conn()
        eid = c.execute("SELECT event_id FROM photos WHERE path=?", (rel,)).fetchone()[0]
        c.execute("UPDATE events SET name=?, status='confirmed' WHERE id=?", (text, eid))
        for r in c.execute("SELECT id FROM photos WHERE event_id=?", (eid,)).fetchall():
            lb.set_tag(r[0], "Events", text, "user")
        c.commit()

    def date(lb, rel, when):
        c = lb.conn()
        datefix.ensure_schema(c)
        c.execute("UPDATE photos SET taken_at=?, date_source='user' WHERE path=?", (when, rel))
        c.execute("INSERT OR REPLACE INTO date_fixes(photo_id, taken_at, fixed_at) VALUES (?,?,'2024-01-01T00:00:00')", (_id(lb, rel), when))
        c.commit()

    def event(lb, rel):
        return lb.conn().execute("SELECT e.name FROM events e JOIN photos p ON p.event_id=e.id WHERE p.path=?", (rel,)).fetchone()[0]

    name(lib, a, "Lake")
    name(lib, b, "Lake")
    copy = _made(lib, gift)
    name(copy, b, "Their name")
    date(copy, b, "2005-07-10T09:00:00")
    copy.close()
    for rel in (a, b):
        name(lib, rel, "Lake Tahoe")
        date(lib, rel, "2004-07-04T12:00:00")
    st = _update(lib, gift)
    assert st.result["finished"], st.result
    copy = _open(gift)
    assert event(copy, a) == "Lake Tahoe" and event(copy, b) == "Their name"
    dates = dict(tuple(r) for r in copy.conn().execute("SELECT path, taken_at FROM photos"))
    assert (dates[a], dates[b]) == ("2004-07-04T12:00:00", "2005-07-10T09:00:00")
    copy.close()


def test_private_here_and_left_out_there_both_hold(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    there = _made(lib, gift)
    scanner.pick_folders(there, [], ["Boat"])  # they left this one out of their library
    there.meta_set(labels.KEY, json.dumps({"Clinic": "work"}))
    there.close()
    for rel in ("Boat/a.jpg", "Clinic/b.jpg", "Diary/c.jpg", "Picnic/d.jpg"):
        _photo(env, rel, "green")
    scan(lib)
    lib.meta_set(labels.KEY, json.dumps({"Diary": "private"}))  # labelled, and its photos still listed until the next scan
    n = clone_update.whats_new(lib, gift).summary()
    assert (n["files"], n["older"]) == (1, 2)
    assert _update(lib, gift).result["finished"]
    assert os.path.exists(os.path.join(gift, "Picnic", "d.jpg"))
    assert not any(os.path.exists(os.path.join(gift, x)) for x in ("Boat", "Clinic", "Diary"))


def test_nothing_is_said_about_a_photo_that_became_private_here(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _made(lib, gift).close()
    rel = next(p for p in (r[0] for r in lib.conn().execute("SELECT path FROM photos ORDER BY path")) if "/" in p)
    lib.set_tag(_id(lib, rel), "Keywords", "surgery", "user")
    lib.conn().commit()
    lib.meta_set(labels.KEY, json.dumps({rel.split("/")[0]: "private"}))
    assert _update(lib, gift).result["finished"]
    there = _open(gift)
    assert "Keywords/surgery" not in _tags(there, rel)
    there.close()


def test_a_folder_that_joined_here_since_joins_there_for_the_new_photos_only(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    there = _made(lib, gift)
    tops = sorted({r[0].split("/")[0] for r in there.conn().execute("SELECT path FROM photos") if "/" in r[0]})
    scanner.pick_folders(there, tops, [])  # only the folders of that day
    there.close()
    _photo(gift, "Farm/theirs.jpg", "red")  # their own, never put in the library
    _photo(env, "Farm/ours.jpg", "green")
    scan(lib)
    assert _update(lib, gift).result["finished"]
    there = _open(gift)
    scan(there)  # their next look for new photos keeps it listed, and theirs out
    live = {r[0] for r in there.conn().execute("SELECT path FROM photos WHERE status NOT IN ('missing','archived')")}
    there.close()
    assert "Farm/ours.jpg" in live and "Farm/theirs.jpg" not in live


def test_the_new_photos_count_as_on_a_second_copy_like_the_first_ones(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _made(lib, gift).close()
    first = copycheck.covered(lib)
    _photo(env, "Picnic/d.jpg", "green")
    scan(lib)
    new = _id(lib, "Picnic/d.jpg")
    assert first and new not in copycheck.covered(lib)
    assert _update(lib, gift).result["finished"]
    assert copycheck.covered(lib) == first | {new}


def test_finish_the_update_without_a_file_that_cant_be_read(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _made(lib, gift).close()
    _photo(env, "Picnic/d.jpg", "green")
    _photo(env, "Picnic/e.jpg", "red")
    scan(lib)
    real = clone.Cloner._copy

    def copy(self, src, dst, done, rel, report=True):
        if rel.endswith("e.jpg"):
            raise OSError(5, "Input/output error")
        return real(self, src, dst, done, rel, report)
    monkeypatch.setattr(clone.Cloner, "_copy", copy)
    u = _update(lib, gift)
    assert u.result["missing"] == 1 and not u.result["finished"]
    assert clone_update.whats_new(lib, gift).summary()["files"] == 1
    st = u.finish_without()
    assert st["finished"] and "up to date" in st["detail"]
    assert clone_update.whats_new(lib, gift).summary()["files"] == 0


def test_speech_to_text_made_here_since_goes_to_the_copy(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _made(lib, gift).close()
    c = lib.conn()
    transcribe.ensure_schema(c)
    one, two = [r[0] for r in c.execute("SELECT id FROM photos WHERE status='ok' AND content_key IS NOT NULL ORDER BY id LIMIT 2")]
    for pid, state in ((one, "done"), (two, "partial")):
        c.execute("INSERT INTO transcript_segments VALUES (?, 0, 900, 'happy birthday')", (pid,))
        c.execute("INSERT INTO transcript_progress(photo_id, done_ms, state) VALUES (?, 900, ?)", (pid, state))
    c.commit()
    assert _update(lib, gift).result["names"] == 1
    copy = _open(gift)
    path = c.execute("SELECT path FROM photos WHERE id=?", (one,)).fetchone()[0]
    assert [tuple(r) for r in copy.conn().execute("SELECT p.path, s.text FROM transcript_segments s JOIN photos p ON p.id=s.photo_id")] == [(path, "happy birthday")]
    assert os.listdir(os.path.join(copy.lib_dir, "transcripts"))
    copy.close()
    assert _update(lib, gift).result["names"] == 0


def test_an_update_doesnt_name_who_is_only_in_photos_that_stay(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _made(lib, gift).close()
    rel = "Diary/IMG_77.jpg"
    _photo(env, rel, "green")
    scan(lib)
    lib.set_tag(_id(lib, rel), "People", "Zoe Quill", "user")
    lib.set_tag(_id(lib, rel), "Places", "Town/Quill house", "user")
    lib.conn().commit()
    labels.set_label(lib, "Diary", "private")
    for target, key in (("person", "Zoe Quill"), ("place", "Quill house")):
        lib.save_story(target, key, "Between us.")
    assert _update(lib, gift).result["finished"]
    copy = _open(gift)
    assert not copy.conn().execute("SELECT 1 FROM stories WHERE body='Between us.'").fetchone()
    assert not copy.conn().execute("SELECT 1 FROM people WHERE name='Zoe Quill'").fetchone()
    copy.close()


def test_what_they_did_there_stays_through_every_later_update(lib, env, tmp_path, monkeypatch):  # noqa: F811
    """Not only through the next one: a tag they added went away with the second update."""
    gift = _two_drives(env, tmp_path, monkeypatch)
    c = lib.conn()
    a, b = [r[0] for r in c.execute("SELECT path FROM photos WHERE kind='photo' AND status='ok' ORDER BY id LIMIT 2")]
    lib.set_tag(_id(lib, a), "Keywords", "Porch", "user", 1.0, "ok")
    c.execute("INSERT INTO stories(target, target_key, body, created_at) VALUES ('photo', ?, 'ours', ?)", (b, OLD))
    c.commit()
    copy = _made(lib, gift)
    copy.set_tag(_id(copy, a), "Keywords", "Theirs", "user", 1.0, "ok")
    copy.conn().execute("UPDATE stories SET body='as they tell it', updated_at='2021-01-01T00:00:00'")
    copy.conn().execute("UPDATE photo_tags SET updated_at='2021-01-01T00:00:00' WHERE tag_id=?", (copy.tag_id("Keywords", "Theirs"),))
    copy.conn().commit()
    copy.close()

    def update(month):  # as if it was made in the middle of that month
        c.commit()
        assert _update(lib, gift).result["finished"]
        m = os.path.join(gift, drives.LIB_DIR, "library.json")
        info = json.load(open(m))
        json.dump({**info, "updated_at": f"2022-0{month}-15T00:00:00"}, open(m, "w"))

    def tag(name, month):
        lib.set_tag(_id(lib, a), "Keywords", name, "user", 1.0, "ok")
        c.execute("UPDATE photo_tags SET updated_at=? WHERE tag_id=?", (f"2022-0{month}-01T00:00:00", lib.tag_id("Keywords", name)))

    for month, new in enumerate(("One", "Two", "Three"), 1):  # something changes here each time, the story too
        tag(new, month)
        c.execute("UPDATE stories SET body=?, updated_at=?", (f"ours {new}", f"2022-0{month}-01T00:00:00"))
        update(month)
        copy = _open(gift)
        assert {"Keywords/Theirs", "Keywords/Porch", f"Keywords/{new}"} <= set(_tags(copy, a)), new
        assert copy.conn().execute("SELECT body FROM stories").fetchone()[0] == "as they tell it"
        copy.close()
    # a tag that came with an update and is renamed here since is renamed there, too
    c.execute("DELETE FROM photo_tags WHERE tag_id=?", (lib.tag_id("Keywords", "One"),))
    c.execute("DELETE FROM tags WHERE name='One'")
    tag("First", 4)
    update(4)
    copy = _open(gift)
    got = set(_tags(copy, a))
    copy.close()
    assert "Keywords/One" not in got and {"Keywords/First", "Keywords/Theirs"} <= got

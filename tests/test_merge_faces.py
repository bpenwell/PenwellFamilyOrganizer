"""Names and tags: what one drive knows about its photos, added to another family member's drive."""
import os
import random
import shutil
import sqlite3
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from familyphotos import archive, claude_tags, datefix, dupes, faces, licensing, lineage, merge, people
from familyphotos.catalog import Library, now

from . import sample_drive
from .test_app import scan
from .test_faces import CAST, FakeEngine, face_ids, run_faces


def files(root):
    return {os.path.join(d, f): (os.stat(os.path.join(d, f)).st_mtime_ns, open(os.path.join(d, f), "rb").read())
            for d, _, fs in os.walk(root) for f in fs}


class Elsewhere(FakeEngine):
    """The same people, found on a drive that keeps its photos in other folders."""

    def analyze(self, img, hint=""):
        return super().analyze(img, hint.replace("Dads stuff/", "Pictures/"))


def library(root, name, engine=None):
    lib = Library.create(root, os.path.join(root, "_PhotoLibrary"), name, name, "drive")
    scan(lib)
    if engine:
        run_faces(lib, engine)
    return lib


@pytest.fixture()
def two(tmp_path, monkeypatch):
    """Mia's drive, with everyone named, and Dad's: the same photos in other folders, scanned, faces found, nobody named."""
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "computer"))
    a = sample_drive.build(str(tmp_path / "mia"))
    b = str(tmp_path / "dad")
    shutil.copytree(os.path.join(a, "Pictures"), os.path.join(b, "Dads stuff"))
    mia, dad = library(a, "Mia", FakeEngine()), library(b, "Dad", Elsewhere())
    for x in (mia, dad):  # nobody is known from the files themselves in these tests
        x.conn().execute("DELETE FROM tags WHERE grp='People'")
        x.conn().execute("DELETE FROM people")
        x.conn().execute("UPDATE faces SET person=NULL, person_source=NULL")
        x.conn().commit()
    name(mia, "DSC0002.jpg", 0, "Alex")
    name(mia, "IMG_20090704_153012.jpg", 0, "Sam")
    return mia, dad


def path_of(lib, filename):
    return lib.conn().execute("SELECT path FROM photos WHERE filename=? ORDER BY id", (filename,)).fetchone()[0]


def pid(lib, filename):
    return lib.conn().execute("SELECT id FROM photos WHERE filename=? ORDER BY id", (filename,)).fetchone()[0]


def name(lib, filename, slot, who):
    faces.name_faces(lib, [face_ids(lib, path_of(lib, filename), slot)], who)


def tagged(lib, who):
    return sorted(r[0] for r in lib.conn().execute("SELECT p.filename FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id JOIN photos p ON p.id=pt.photo_id"
                                                   " WHERE t.grp='People' AND t.name=? AND pt.status='ok'", (who,)))


def state(lib):
    """Everything the library knows, without row numbers and times."""
    q = lambda sql: sorted(repr(tuple(r)) for r in lib.conn().execute(sql))  # noqa: E731
    return {
        "tags": q("SELECT p.path, t.grp, t.name, pt.source, pt.status, pt.note FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id JOIN photos p ON p.id=pt.photo_id"),
        "names": q("SELECT grp, name FROM tags"), "people": q("SELECT * FROM people"), "links": q("SELECT * FROM person_links"),
        "faces": q("SELECT p.path, round(f.x,3), f.person, f.person_source, f.rejected, f.status, f.unknown FROM faces f JOIN photos p ON p.id=f.photo_id"),
        "scans": q("SELECT p.path, s.quick_hash, s.faces FROM face_scans s JOIN photos p ON p.id=s.photo_id"),
        "photos": q("SELECT path, taken_at, date_source, event_id, status, priority FROM photos"),
        "events": q("SELECT id, name, place, status, source, start_at, end_at FROM events"),
        "stories": q("SELECT target, target_key, body FROM stories"),
        "speech": q("SELECT p.path, s.start_ms, s.text FROM transcript_segments s JOIN photos p ON p.id=s.photo_id"),
        "fixes": q("SELECT photo_id, taken_at FROM date_fixes") if lib.conn().execute("SELECT 1 FROM sqlite_master WHERE name='date_fixes'").fetchone() else [],
    }


def through_a_copy(mia, dad, answers=None, stop_after=None):
    """The way the app does it: the other drive read through a copy, as a job."""
    look = merge.Look(dad, {"volume_id": "mia", "root": mia.drive_root, "library": mia.lib_dir, "label": "Mia's drive"}).start()
    merge.wait(look)
    assert look.state == "ready", look.error
    job = merge.Merger(dad, look, answers)
    if stop_after is not None:
        real, n = job.ctl.checkpoint, [0]

        def checkpoint():
            n[0] += 1
            if n[0] > stop_after:
                job.stop.set()
            return real()
        job.ctl.checkpoint = checkpoint
    job.start()
    merge.wait(job)
    assert not job.error, job.error
    return look, job


def test_names_and_faces_arrive_and_stay(two):
    mia, dad = two
    look, job = through_a_copy(mia, dad)
    assert job.status()["state"] == "done" and job.result["faces"] >= 2
    for who in ("Alex", "Sam"):
        assert tagged(dad, who) == tagged(mia, who) != []
    faces.match_all(dad)  # the face check that used to take the names off again
    assert tagged(dad, "Sam") == tagged(mia, "Sam")
    # and they're used here: a face only Dad's drive has is recognized from Mia's naming
    assert dad.conn().execute("SELECT COUNT(*) FROM faces WHERE person='Alex' AND person_source='user'").fetchone()[0]


def test_nothing_on_the_other_drive_changes(two, tmp_path):
    mia, dad = two
    mia.close()
    # The drive as it is when it's plugged in: a copy nothing here ever had open. Mia's own library was open in this
    # process, and its last connections may close (and tidy up their files) at any later moment.
    root = str(tmp_path / "plugged in")
    shutil.copytree(mia.drive_root, root)
    plugged = SimpleNamespace(drive_root=root, lib_dir=os.path.join(root, os.path.relpath(mia.lib_dir, mia.drive_root)))
    before = files(root)
    photos = {p: v for p, v in files(dad.drive_root).items() if "_PhotoLibrary" not in p}
    _, job = through_a_copy(plugged, dad)
    assert job.result["faces"] >= 2
    assert files(root) == before
    assert {p: v for p, v in files(dad.drive_root).items() if "_PhotoLibrary" not in p} == photos
    assert not os.path.isdir(merge._work_dir()) or not os.listdir(merge._work_dir())  # no copy of the names stays on the computer


def test_a_drive_not_checked_for_faces_gets_them_without_looking_again(two, tmp_path):
    mia, _ = two
    root = str(tmp_path / "sister")
    shutil.copytree(os.path.join(mia.drive_root, "Pictures"), os.path.join(root, "Old PC"))
    sis = library(root, "Sister")
    through_a_copy(mia, sis, {"Alex": {"as": "same"}})  # one photo there already says Alex in its own file
    assert tagged(sis, "Sam") == tagged(mia, "Sam")
    f = sis.conn().execute("SELECT id FROM faces WHERE person='Sam'").fetchone()[0]
    assert faces.crop_store(sis).get(str(f))  # the little pictures came along
    job, engine = run_faces(sis)
    assert engine.calls == 0 and tagged(sis, "Sam") == tagged(mia, "Sam")


def test_photos_only_here_get_the_names_that_were_brought_in(two, monkeypatch):
    """Photos added before and after the names came: their faces are found here and matched with what the other drive knew."""
    from PIL import Image

    from .test_faces import CAST

    mia, dad = two
    monkeypatch.setitem(CAST, "Pictures/Only here/one.jpg", ["sam"])
    monkeypatch.setitem(CAST, "Pictures/Only here/two.jpg", ["alex", "sam"])
    here = os.path.join(dad.drive_root, "Dads stuff", "Only here")
    os.makedirs(here)
    Image.effect_noise((640, 480), 80).convert("RGB").save(os.path.join(here, "one.jpg"))
    scan(dad)
    run_faces(dad, Elsewhere())  # found, and nobody to call them yet
    through_a_copy(mia, dad)
    assert "one.jpg" in tagged(dad, "Sam")
    Image.effect_noise((640, 480), 60).convert("RGB").save(os.path.join(here, "two.jpg"))
    scan(dad)
    _, engine = run_faces(dad, Elsewhere())
    assert engine.calls == 1  # only the new photo is looked at
    assert "two.jpg" in tagged(dad, "Sam") and "two.jpg" in tagged(dad, "Alex")


def test_what_was_set_here_wins(two):
    mia, dad = two
    p = pid(mia, "DSC0003.jpg")
    q = pid(dad, "DSC0003.jpg")
    mia.set_tag(p, "Places", "USA/Maine", "user")
    mia.set_tag(p, "Things", "canoe", "user")
    mia.conn().execute("UPDATE photos SET taken_at='1990-01-01T00:00:00', date_source='user' WHERE id=?", (p,))
    mia.conn().commit()
    dad.set_tag(q, "Things", "canoe", "user", status="rejected")
    dad.conn().execute("UPDATE photos SET taken_at='1985-05-05T00:00:00', date_source='user' WHERE id=?", (q,))
    dad.conn().commit()
    # Dad says the face Mia calls Sam is Robert, and that another one isn't Alex
    name(dad, "IMG_20090704_153012.jpg", 0, "Robert")
    not_alex = face_ids(dad, path_of(dad, "DSC0002.jpg"), 0)
    faces.not_person(dad, [not_alex], "Alex")
    _, job = through_a_copy(mia, dad, {"Sam": {"as": "new"}})
    c = dad.conn()
    assert c.execute("SELECT taken_at FROM photos WHERE id=?", (q,)).fetchone()[0].startswith("1985")
    tags = {(t["name"], t["status"]) for t in dad.photo_tags(q)}
    assert ("canoe", "rejected") in tags and ("USA/Maine", "ok") in tags
    assert c.execute("SELECT person FROM faces WHERE id=?", (face_ids(dad, path_of(dad, "IMG_20090704_153012.jpg"), 0),)).fetchone()[0] == "Robert"
    assert c.execute("SELECT person FROM faces WHERE id=?", (not_alex,)).fetchone()[0] != "Alex"
    assert job.result["kept"] >= 3

    # each one can be looked at, and settled either way
    d = merge.differences(dad)
    by = {(e["kind"], e["theirs"]): e for e in d["items"]}
    face, date, tag, no = by["face", "Sam"], by["date", "1990-01-01T00:00:00"], by["tag", "canoe"], by["face", "Alex"]
    assert (face["mine"], date["mine"][:4], tag["mine"], no["mine"]) == ("Robert", "1985", "Not canoe", "Not Alex")
    assert d["total"] == job.result["kept"] and {e["from"] for e in d["items"]} == {"Mia's drive"}
    assert merge.settle_difference(dad, [face["id"], no["id"]], False) == []
    assert "IMG_20090704_153012.jpg" in tagged(dad, "Robert")
    assert merge.settle_difference(dad, [date["id"], tag["id"]], True) == [q]
    assert c.execute("SELECT taken_at, date_source FROM photos WHERE id=?", (q,)).fetchone()[:] == ("1990-01-01T00:00:00", "user")
    assert c.execute("SELECT 1 FROM date_fixes WHERE photo_id=?", (q,)).fetchone()
    assert ("canoe", "ok") in {(t["name"], t["status"]) for t in dad.photo_tags(q)}
    assert merge.differences(dad)["total"] == d["total"] - 4
    through_a_copy(mia, dad)  # bringing it in again doesn't ask the same again
    assert merge.differences(dad)["total"] == d["total"] - 4


def test_their_name_for_a_face_is_taken_and_undo_leaves_it(two):
    mia, dad = two
    name(dad, "IMG_20090704_153012.jpg", 0, "Robert")
    _, job = through_a_copy(mia, dad, {"Sam": {"as": "new"}})
    e = next(e for e in merge.differences(dad)["items"] if e["mine"] == "Robert")
    merge.settle_difference(dad, [e["id"]], True)
    f = "SELECT person, person_source FROM faces WHERE id=?"
    assert dad.conn().execute(f, (e["face"],)).fetchone()[:] == ("Sam", "user")
    merge.undo(dad, job.run)
    assert dad.conn().execute(f, (e["face"],)).fetchone()[:] == ("Sam", "user")  # picked by hand: theirs now
    assert not merge.differences(dad)["total"]


def test_a_difference_goes_with_its_photo_and_with_its_run(two):
    mia, dad = two
    name(dad, "IMG_20090704_153012.jpg", 0, "Robert")
    _, job = through_a_copy(mia, dad, {"Sam": {"as": "new"}})
    c = dad.conn()
    assert c.execute("SELECT COUNT(*) FROM merge_differs").fetchone()[0]
    merge.undo(dad, job.run)
    assert not c.execute("SELECT COUNT(*) FROM merge_differs").fetchone()[0]
    through_a_copy(mia, dad, {"Sam": {"as": "new"}})
    c.execute("DELETE FROM photos WHERE id=?", (pid(dad, "IMG_20090704_153012.jpg"),))
    c.commit()
    assert not c.execute("SELECT COUNT(*) FROM merge_differs").fetchone()[0]


def plan_of(mia, dad):
    from familyphotos import lineage, transcribe

    for fn in (lineage.ensure_schema, transcribe.ensure_schema):
        fn(mia.conn())
    pairs, _ = merge.match_photos(mia.conn(), dad.conn())
    return {e["name"]: e for e in merge.people_plan(mia, dad, pairs)}


def test_the_same_name_is_not_enough(two):
    """Mia's "Dad" is not Dad's "Dad"."""
    mia, dad = two
    name(mia, "old print.png", 0, "Dad")      # one face
    name(dad, "DSC0003.jpg", 1, "Dad")        # quite another
    e = plan_of(mia, dad)["Dad"]
    assert e["kind"] == "ask" and e["here"] == "Dad" and e["why"]
    assert plan_of(mia, dad)["Alex"]["kind"] == "new"
    with pytest.raises(merge.CantMerge):
        merge.merge_library(mia, dad)
    assert not tagged(dad, "Alex")  # nothing was started
    before = tagged(dad, "Dad")
    merge.merge_library(mia, dad, {"Dad": {"as": "new"}}, label="Mia's drive")
    assert tagged(dad, "Dad") == before and tagged(dad, "Dad (Mia's drive)") == ["old print.png"]
    # the next time that is remembered
    merge.merge_library(mia, dad)
    assert tagged(dad, "Dad (Mia's drive)") == ["old print.png"]


def test_the_same_person_is_seen_from_the_faces(two):
    mia, dad = two
    name(dad, "DSC0004.jpg", 0, "alex")   # the same person, on another photo
    e = plan_of(mia, dad)["Alex"]
    assert (e["kind"], e["here"]) == ("same", "alex")
    name(dad, "DSC0003.jpg", 0, "Samuel")  # Mia's Sam
    e = plan_of(mia, dad)["Sam"]
    assert (e["kind"], e["here"]) == ("ask", "Samuel")
    merge.merge_library(mia, dad, {"Sam": {"as": "same"}})
    assert people.find(dad, "Sam") is None and tagged(dad, "Samuel") == tagged(mia, "Sam")
    assert people.details(dad, "Samuel")["aliases"] == "Sam"  # still found by it


def test_different_birth_dates_are_asked_about(two):
    mia, dad = two
    name(dad, "DSC0002.jpg", 0, "Alex")
    mia.set_person("Alex", "2002-05-01", None)
    dad.set_person("Alex", "1950", None)
    assert plan_of(mia, dad)["Alex"]["kind"] == "ask"


def test_left_out(two):
    mia, dad = two
    merge.merge_library(mia, dad, {"Sam": {"as": "skip"}})
    assert people.find(dad, "Sam") is None and tagged(dad, "Alex")


def rich(mia, dad):
    """Something of every kind to bring over, and work of Dad's own."""
    c = mia.conn()
    p = pid(mia, "DSC0002.jpg")
    mia.set_tag(p, "Activities", "swimming", "user")
    mia.set_person("Alex", "2002-05-01", "Al")
    people.save_details(mia, "Alex", {"relation": "my son", "location": "Lake"}, [{"other": "Sam", "kind": "sibling"}])
    mia.save_story("photo", path_of(mia, "DSC0002.jpg"), "We swam to the raft.")
    mia.save_story("person", "Alex", "Loved the water.")
    e = c.execute("SELECT event_id FROM photos WHERE id=?", (p,)).fetchone()[0]
    c.execute("UPDATE events SET name='Lake week', status='confirmed', source='user' WHERE id=?", (e,))
    mia.save_story("event", str(e), "It rained once.")
    s = pid(mia, "scan0001.jpg")
    prev = datefix.before(mia, [s])
    c.execute("UPDATE photos SET taken_at='1985-06-01T12:00:00', date_source='user', priority=1 WHERE id=?", (s,))
    datefix.remember(mia, [s], prev)
    c.commit()
    faces.ignore(mia, [face_ids(mia, path_of(mia, "old print.png"), 0)])
    v = c.execute("SELECT id FROM photos WHERE kind='video'").fetchone()
    if v:
        c.execute("INSERT INTO transcript_segments VALUES (?,0,900,'Blow out the candles')", (v[0],))
        c.execute("INSERT INTO transcript_progress(photo_id, done_ms, state, updated_at) VALUES (?,900,'done',?)", (v[0], now()))
        c.commit()
    dad.set_tag(pid(dad, "DSC0004.jpg"), "Things", "tent", "user")
    name(dad, "DSC0004.jpg", 1, "Jo")
    datefix.ensure_schema(dad.conn())
    dad.conn().commit()


def test_everything_else_comes_too(two):
    mia, dad = two
    rich(mia, dad)
    _, job = through_a_copy(mia, dad)
    c = dad.conn()
    p = pid(dad, "DSC0002.jpg")
    ev = c.execute("SELECT * FROM events WHERE id=(SELECT event_id FROM photos WHERE id=?)", (p,)).fetchone()
    assert (ev["name"], ev["status"]) == ("Lake week", "confirmed")
    assert {s["body"] for s in dad.stories_for_photo(p)} >= {"We swam to the raft.", "It rained once.", "Loved the water."}
    s = c.execute("SELECT * FROM photos WHERE filename='scan0001.jpg'").fetchone()
    assert (s["taken_at"], s["date_source"], s["priority"]) == ("1985-06-01T12:00:00", "user", 1)
    assert c.execute("SELECT 1 FROM date_fixes WHERE photo_id=?", (s["id"],)).fetchone()
    d = people.details(dad, "Alex")
    assert (d["birth_date"], d["location"], d["relation"]) == ("2002-05-01", "Lake", None)  # "my son" is only true on Mia's
    assert [(x["other"], x["kind"]) for x in d["links"]] == [("Sam", "sibling")]
    assert tagged(dad, "Jo") and "tent" in {t["name"] for t in dad.photo_tags(pid(dad, "DSC0004.jpg"))}
    # a second time there is nothing left to bring
    once = state(dad)
    _, again = through_a_copy(mia, dad)
    assert state(dad) == once and not again.result["tags"] and not again.result["faces"] and len(merge.runs(dad)) == 1


def test_undo_puts_everything_back(two):
    mia, dad = two
    rich(mia, dad)
    before = state(dad)
    _, job = through_a_copy(mia, dad)
    assert state(dad) != before
    r = merge.undo(dad, job.run)
    assert r["whole"] and not r["kept"]
    assert state(dad) == before
    assert not merge.runs(dad)


@pytest.mark.parametrize("n", [1, 2, 3])
def test_stopped_halfway_it_can_be_undone_or_finished(two, n):
    mia, dad = two
    rich(mia, dad)
    before = state(dad)
    _, job = through_a_copy(mia, dad, stop_after=n)
    assert job.status()["state"] == "stopped" and merge.runs(dad)[0]["state"] == "stopped"
    merge.undo(dad, job.run)
    assert state(dad) == before
    through_a_copy(mia, dad, stop_after=n)
    through_a_copy(mia, dad)
    whole = state(dad)
    for r in merge.runs(dad):
        merge.undo(dad, r["run"])
    assert state(dad) == before
    through_a_copy(mia, dad)
    now_ = state(dad)
    assert now_ == whole


def test_cut_off_at_any_step_it_can_be_undone(two, monkeypatch):
    """The drive is pulled out or the power goes in the middle of a photo: that photo's changes and their undo are both gone or both there."""
    mia, dad = two
    rich(mia, dad)
    before = state(dad)
    real = merge._Writer.undo
    for at in range(1, 40, 3):
        n = [0]

        def undo(self, *a, **k):
            n[0] += 1
            if n[0] == at:
                raise OSError("gone")
            return real(self, *a, **k)

        monkeypatch.setattr(merge._Writer, "undo", undo)
        try:
            merge.merge_library(mia, dad)
        except OSError:
            pass
        monkeypatch.setattr(merge._Writer, "undo", real)
        for r in merge.runs(dad):
            merge.undo(dad, r["run"])
        assert state(dad) == before, at


def test_undo_keeps_what_was_done_since(two):
    mia, dad = two
    _, job = through_a_copy(mia, dad)
    sam = face_ids(dad, path_of(dad, "IMG_20090704_153012.jpg"), 0)
    faces.name_faces(dad, [sam], "Samantha")
    dad.save_story("person", "Samantha", "Mine.")
    r = merge.undo(dad, job.run)
    assert r["kept"] >= 1
    assert dad.conn().execute("SELECT person FROM faces WHERE id=?", (sam,)).fetchone()[0] == "Samantha"
    assert not tagged(dad, "Alex") and tagged(dad, "Samantha")
    assert people.find(dad, "Alex") is None


def test_a_cropped_photo_names_the_whole_one(two):
    """Mia cropped theirs: it's another file now. The names go to Dad's whole photo, the places of the faces don't."""
    from familyphotos import crop

    mia, dad = two
    p = pid(mia, "DSC0002.jpg")
    crop.apply(mia, p, [0, 0, 0.8, 0.8])
    assert mia.conn().execute("SELECT quick_hash FROM photos WHERE id=?", (p,)).fetchone()[0] != \
        dad.conn().execute("SELECT quick_hash FROM photos WHERE id=?", (pid(dad, "DSC0002.jpg"),)).fetchone()[0]
    _, job = through_a_copy(mia, dad)
    assert job.result["only_there"] >= 1
    assert "DSC0002.jpg" in tagged(dad, "Alex")


def test_a_hidden_photo_leaves_nothing_in_the_undo_list(two):
    from familyphotos import vault

    mia, dad = two
    through_a_copy(mia, dad)
    p = pid(dad, "DSC0002.jpg")
    c = dad.conn()
    assert c.execute("SELECT COUNT(*) FROM merge_undo WHERE photo_id=?", (p,)).fetchone()[0]
    key, _ = vault.set_up(dad, "1234 abcd")
    vault.hide_one(dad, key, p)
    assert not c.execute("SELECT COUNT(*) FROM merge_undo WHERE photo_id=?", (p,)).fetchone()[0]


def test_bringing_names_in_needs_a_key_and_looking_does_not():
    assert "/api/merge/look" in licensing.FREE_POSTS and "/api/merge/start" not in licensing.FREE_POSTS and "/api/merge/undo" not in licensing.FREE_POSTS


def everyone(lib):
    """Who is on which photo, by the faces."""
    return sorted((r[0], r[1], r[2]) for r in lib.conn().execute(
        "SELECT p.filename, f.person, f.person_source FROM faces f JOIN photos p ON p.id=f.photo_id WHERE f.person IS NOT NULL AND p.status='ok'"))


def test_faces_go_on_working_after_names_were_brought_in(two, monkeypatch):
    """New photos, a face check, two people made one, bringing in again: names follow, and what Dad said stands every time."""
    mia, dad = two
    name(dad, "scan0001.jpg", 0, "Joanna")
    theirs = face_ids(dad, path_of(dad, "IMG_20090704_153012.jpg"), 0)
    faces.name_faces(dad, [theirs], "Robert")  # Mia calls this face Sam
    through_a_copy(mia, dad, {"Sam": {"as": "new"}})

    def robert_stays():
        assert tuple(dad.conn().execute("SELECT person, person_source FROM faces WHERE id=?", (theirs,)).fetchone()) == ("Robert", "user")
        assert "IMG_20090704_153012.jpg" in tagged(dad, "Robert")
    robert_stays()

    # photos that come in later get the names that were brought in, by themselves
    for i, who in enumerate(("alex", "alex", "jo")):
        rel = f"Photos/2020/later{i}.jpg"
        sample_drive._img(os.path.join(dad.drive_root, *rel.split("/")), (10 * i, 60, 90), exif_date=f"2020:0{i + 1}:02 10:00:00")
        monkeypatch.setitem(CAST, rel, [who])
    scan(dad)
    run_faces(dad, Elsewhere())
    assert {"later0.jpg", "later1.jpg"} <= set(tagged(dad, "Alex")) and "later2.jpg" in tagged(dad, "Joanna")
    robert_stays()

    # Dad already calls Alex something else: one person from then on, also after the next face check
    before = tagged(dad, "Alex")
    people.merge(dad, "Alex", "Alexander")
    for again in (lambda: faces.match_all(dad), lambda: run_faces(dad, Elsewhere())):
        again()
        assert tagged(dad, "Alexander") == before and not tagged(dad, "Alex")
    robert_stays()

    # bringing in again doesn't bring the old name back, or change anything
    was = everyone(dad)
    e = plan_of(mia, dad)["Alex"]
    assert (e["kind"], e["here"]) == ("same", "Alexander") or e["kind"] == "ask", e
    through_a_copy(mia, dad, {"Alex": {"as": "same"}, "Sam": {"as": "new"}})
    assert everyone(dad) == was and not tagged(dad, "Alex")
    robert_stays()


@pytest.mark.parametrize("how", ["delete", "archive"])
def test_names_reach_the_copy_that_was_kept(two, how):
    """Duplicates are often cleared out first. A name on the copy that's gone goes to the photo it was cleared out for."""
    mia, dad = two
    small = pid(dad, "DSC0002.jpg")
    root = dad.drive_root
    keep, better = [os.path.join(root, "Dads stuff", x) for x in ("last.jpg", "better.jpg")]
    for p, size in ((better, (1000, 750)), (keep, (1200, 900))):  # bigger ones only Dad has, sorted out one after the other
        Image.open(dad.abs_path(path_of(dad, "DSC0002.jpg"))).resize(size).save(p, quality=95)
    scan(dad)
    act = dupes.delete_files if how == "delete" else archive.archive_files
    for gone, kept in ((small, pid(dad, "better.jpg")), (pid(dad, "better.jpg"), pid(dad, "last.jpg"))):
        r = act(dad, [gone], keep_id=kept)
        assert not r["errors"], r
    assert not tagged(dad, "Alex")
    look, job = through_a_copy(mia, dad)
    assert "last.jpg" in tagged(dad, "Alex")
    faces.match_all(dad)
    assert "last.jpg" in tagged(dad, "Alex")
    run = job.result["run"] if "run" in job.result else merge.runs(dad)[0]["run"]
    merge.undo(dad, run)
    assert not tagged(dad, "Alex")


def _scene(path, seed, move=0, size=(1200, 900), quality=92, taken=None):
    """A made-up picture with enough in it to be told apart; `move`: the next shot of a burst, where somebody has moved."""
    rnd = random.Random(seed)
    im = Image.new("RGB", (1200, 900), tuple(rnd.randrange(60, 200) for _ in range(3)))
    dr = ImageDraw.Draw(im)
    for i in range(14):
        x, y, w = rnd.randrange(1000), rnd.randrange(700), rnd.randrange(80, 300)
        dr.ellipse((x + move * (i < 2), y, x + w + move * (i < 2), y + w), fill=tuple(rnd.randrange(256) for _ in range(3)))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ex = Image.Exif()
    if taken:
        ex.get_ifd(0x8769)[0x9003] = taken
    im.resize(size).save(path, quality=quality, exif=ex)


def test_a_smaller_or_saved_again_copy_gets_the_names_but_a_burst_doesnt_mix(tmp_path, monkeypatch):
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "computer"))
    a, b = str(tmp_path / "a"), str(tmp_path / "b")
    day = "2014:06:02 10:00:0"
    _scene(a + "/P/dated.jpg", 1, taken=day + "0")
    _scene(b + "/Q/dated small.jpg", 1, size=(640, 480), quality=60, taken=day + "0")
    _scene(a + "/P/undated.jpg", 2)
    _scene(b + "/Q/from facebook.jpg", 2, size=(800, 600), quality=70)
    # a burst: another moment, seconds later, with somebody else walking in
    _scene(a + "/P/burst1.jpg", 3, taken=day + "0")
    _scene(b + "/Q/burst2.jpg", 3, move=8, taken=day + "3")
    # the same without a time: nobody can say which one it is
    for i, m in enumerate((0, 6)):
        _scene(a + f"/P/either{i}.jpg", 4, move=m)
    _scene(b + "/Q/either.jpg", 4, move=3, size=(800, 600))
    _scene(a + "/P/one of two.jpg", 7)
    for i, m in enumerate((0, 6)):
        _scene(b + f"/Q/two{i}.jpg", 7, move=m, size=(800, 600))
    _scene(a + "/P/other.jpg", 5)
    _scene(b + "/Q/unrelated.jpg", 6)
    there, here = library(a, "There"), library(b, "Here")
    c, d = there.conn(), here.conn()
    for x in (c, d):
        lineage.ensure_schema(x)
    pairs, n = merge.match_photos(c, d)
    f = lambda con, i: con.execute("SELECT filename FROM photos WHERE id=?", (i,)).fetchone()[0]  # noqa: E731
    assert {f(c, k): [(f(d, i), same) for i, same in v] for k, v in pairs.items()} == {
        "dated.jpg": [("dated small.jpg", False)], "undated.jpg": [("from facebook.jpg", False)]}
    assert n == {"both": 0, "resized": 2, "only_there": 5}
    for x, who in (("dated.jpg", "Alex"), ("undated.jpg", "Sam"), ("burst1.jpg", "Jo")):
        there.set_tag(pid(there, x), "People", who, "user")
    c.commit()
    merge.merge_library(there, here)
    assert tagged(here, "Alex") == ["dated small.jpg"] and tagged(here, "Sam") == ["from facebook.jpg"] and not tagged(here, "Jo")


def test_only_photos_with_something_to_add_are_gone_through(two, monkeypatch):
    """Skipping the rest changes nothing about the result, and a second time nothing is left."""
    mia, dad = two
    rich(mia, dad)
    twin = str(dad.drive_root) + " twin"
    dad.close()
    shutil.copytree(dad.drive_root, twin)
    other = Library(twin, os.path.join(twin, os.path.relpath(dad.lib_dir, dad.drive_root)))
    seen = []
    real = merge._Writer.photo
    monkeypatch.setattr(merge._Writer, "photo", lambda self, sid, pid, same: (seen.append(sid), real(self, sid, pid, same))[1])
    r = merge.merge_library(mia, dad)
    some, seen[:] = set(seen), []
    monkeypatch.setattr(merge, "something_to_add", lambda s, d, pairs, person, keep=(): set(pairs))
    merge.merge_library(mia, other)
    assert state(other) == state(dad)
    assert 0 < len(some) < len(set(seen)) == r["both"]
    monkeypatch.undo()
    monkeypatch.setenv("FAMILYPHOTOS_DATA", twin + " app")
    look = merge.Look(dad, {"volume_id": "mia", "root": mia.drive_root, "library": mia.lib_dir, "label": "Mia's drive"}).start()
    merge.wait(look)
    assert look.state == "ready" and look.status()["to_add"] == 0
    look.close()


def test_the_other_library_is_copied_whole_while_it_is_being_closed(tmp_path, monkeypatch):
    """Closing a library folds its second file into the first and removes it. Copied right then, the copy is made again."""
    db, to = tmp_path / "catalog.sqlite", tmp_path / "copy"
    to.mkdir()
    c = sqlite3.connect(db, isolation_level=None)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE t(x)")
    c.execute("INSERT INTO t VALUES('the newest name')")
    copy, copied = shutil.copyfile, []

    def copyfile(src, dst):
        copy(src, dst)
        copied.append(src)
        if len(copied) == 1:
            c.close()  # the first file is copied, the second one goes now

    monkeypatch.setattr(merge.shutil, "copyfile", copyfile)
    merge._copy_db(str(db), str(to))
    assert len(copied) == 2 and not (tmp_path / "catalog.sqlite-wal").exists()
    x = sqlite3.connect(to / "catalog.sqlite")
    assert x.execute("SELECT x FROM t").fetchall() == [("the newest name",)]
    x.close()


def test_a_library_that_keeps_changing_is_not_read_halfway(tmp_path, monkeypatch):
    db, to = tmp_path / "catalog.sqlite", tmp_path / "copy"
    to.mkdir()
    db.write_bytes(b"1")
    copy = shutil.copyfile
    monkeypatch.setattr(merge.shutil, "copyfile", lambda s, d: (copy(s, d), db.write_bytes(db.read_bytes() + b"1")))
    monkeypatch.setattr(merge.time, "sleep", lambda s: None)
    with pytest.raises(merge.CantMerge, match="Close Hand-Down Drive"):
        merge._copy_db(str(db), str(to))


def test_a_stranger_there_is_still_a_question_here(two):
    mia, dad = two
    at = lambda lib, f, slot: face_ids(lib, path_of(lib, f), slot)  # noqa: E731
    faces.set_stranger(mia, [at(mia, "DSC0004.jpg", 1)])
    # the app here set aside a face that Mia knows; somebody here called another one a stranger
    c = dad.conn()
    c.execute("UPDATE faces SET status='stranger', match=0.6 WHERE id=?", (at(dad, "DSC0002.jpg", 0),))
    c.commit()
    faces.set_stranger(dad, [at(dad, "IMG_20090704_153012.jpg", 0)])
    merge.merge_library(mia, dad, {})
    row = lambda f, slot: tuple(c.execute("SELECT status, person FROM faces WHERE id=?", (at(dad, f, slot),)).fetchone())  # noqa: E731
    assert row("DSC0004.jpg", 1)[0] == "ok"
    assert row("DSC0002.jpg", 0) == ("ok", "Alex")
    assert row("IMG_20090704_153012.jpg", 0)[0] == "stranger"
    assert "A stranger" in {i["mine"] for i in merge.differences(dad)["items"]}


def test_only_places_of_photos_both_have_come_along(two):  # noqa: F811
    mia, dad = two
    here, only_mia = pid(mia, "DSC0002.jpg"), pid(mia, "IMG_20090704_153012.jpg")
    claude_tags.this_is(mia, [here], "The lake", "Maine")
    claude_tags.this_is(mia, [only_mia], "Our house", "12 Elm Street")
    for place in ("The lake", "Our house"):
        mia.conn().execute("INSERT INTO stories(target, target_key, body, created_at) VALUES ('place', ?, ?, ?)", (place, f"About {place}", now()))
    mia.conn().commit()
    dad.conn().execute("DELETE FROM photos WHERE filename='IMG_20090704_153012.jpg'")
    dad.conn().commit()
    before = state(dad)
    _, job = through_a_copy(mia, dad)
    assert [p["name"] for p in claude_tags.load_known_places(dad)["places"]] == ["The lake"]
    assert [r[0] for r in dad.conn().execute("SELECT body FROM stories WHERE target='place'")] == ["About The lake"]
    merge.undo(dad, job.run)
    assert state(dad) == before and not claude_tags.load_known_places(dad)["places"]

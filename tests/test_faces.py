"""Faces: grouping, naming, spreading names to every photo, and corrections.

A fake face finder stands in for the real models: it "sees" made-up people in the sample drive's
test images, so no real faces are needed.
"""
import json
import os
import threading
import time
import zlib

import numpy as np
import pytest

from familyphotos import faces, search
from familyphotos.catalog import Library
from familyphotos.faces import Face, FaceJob

from .test_app import call, env, lib, server  # noqa: F401  (fixtures)

# who appears in which sample image (left to right)
CAST = {
    "Pictures/2005 Lake Trip/DSC0001.jpg": ["alex", "sam"],
    "Pictures/2005 Lake Trip/DSC0002.jpg": ["alex"],
    "Pictures/2005 Lake Trip/DSC0003.jpg": ["sam", "jo"],
    "Pictures/2005 Lake Trip/DSC0004.jpg": ["alex", "jo"],
    "Pictures/Copies/DSC0001 (copy).jpg": ["alex", "sam"],
    "Pictures/Maine/IMG_1001.jpg": ["alex"],
    "Pictures/Phone Backup/IMG_20090704_153012.jpg": ["sam"],
    "Pictures/Downloads 2016-03-02/scan0001.jpg": ["jo", "alexish"],
    "Pictures/Misc/old print.png": ["grandpa"],
}
_rng = np.random.default_rng(7)
BASE = {k: v / np.linalg.norm(v) for k, v in ((k, _rng.normal(size=128)) for k in ("alex", "sam", "jo", "grandpa"))}
# someone who looks a bit like Alex but not enough to be named automatically
_mix = 0.45 * BASE["alex"] + 0.85 * _rng.normal(size=128) / np.sqrt(128)
BASE["alexish"] = _mix / np.linalg.norm(_mix)


class FakeEngine:
    def __init__(self):
        self.calls = 0

    def analyze(self, img, hint=""):
        self.calls += 1
        out = []
        who = CAST.get(hint, [])
        for i, p in enumerate(who):
            noise = np.random.default_rng(zlib.crc32(f'{hint}|{i}'.encode())).normal(size=128) * 0.025
            v = (BASE[p] + noise).astype(np.float32)
            box = (0.1 + i * 0.4, 0.2, 0.3, 0.4)
            W, H = img.size
            out.append(Face(box, 0.95, v / np.linalg.norm(v),
                            faces.crop_jpeg(img, box[0] * W, box[1] * H, box[2] * W, box[3] * H)))
        return out


def run_faces(lib, engine=None):
    engine = engine or FakeEngine()
    job = FaceJob(Library(lib.drive_root, lib.lib_dir), engine_factory=lambda: engine).start()
    job._thread.join(60)
    assert job.state == "done", job.message
    return job, engine


def face_ids(lib, path, person_slot=None):
    rows = lib.conn().execute(
        "SELECT f.id FROM faces f JOIN photos p ON p.id=f.photo_id WHERE p.path=? ORDER BY f.x", (path,)
    ).fetchall()
    ids = [r[0] for r in rows]
    return ids if person_slot is None else ids[person_slot]


def group_of(lib, fid):
    return lib.conn().execute("SELECT cluster_id FROM faces WHERE id=?", (fid,)).fetchone()[0]


def paths_of(lib, q):
    return sorted(i["path"] for i in search.find_photos(lib, {"q": [q]})["items"])


def test_find_and_group(lib):
    job, eng = run_faces(lib)
    assert job.faces == 14 and eng.calls >= 9
    alex = face_ids(lib, "Pictures/2005 Lake Trip/DSC0002.jpg", 0)
    sam = face_ids(lib, "Pictures/Phone Backup/IMG_20090704_153012.jpg", 0)
    jo = face_ids(lib, "Pictures/2005 Lake Trip/DSC0003.jpg", 1)
    assert len({group_of(lib, alex), group_of(lib, sam), group_of(lib, jo)}) == 3
    # the Maine photo's file already says People|Alex and it has one face: that face is Alex, no group needed
    maine = lib.conn().execute("SELECT person, person_source, cluster_id FROM faces WHERE id=?",
                               (face_ids(lib, "Pictures/Maine/IMG_1001.jpg", 0),)).fetchone()
    assert (maine["person"], maine["person_source"], maine["cluster_id"]) == ("Alex", "auto", None)
    # everyone else's faces landed in their own group
    assert group_of(lib, face_ids(lib, "Pictures/Downloads 2016-03-02/scan0001.jpg", 0)) == group_of(lib, jo)
    # one-off faces wait in "unsorted"
    grandpa = face_ids(lib, "Pictures/Misc/old print.png", 0)
    assert group_of(lib, grandpa) is None
    g = faces.groups(lib)
    assert g["total"] == 3 and g["groups"][0]["faces"] == 4  # Alex is in the most photos
    assert faces.read_crop(lib, alex)[:2] == b"\xff\xd8"
    s = faces.summary(lib)
    assert s["photos_to_check"] == 0 and s["faces"] == 14
    # a second run only looks at new or changed photos
    job2, eng2 = run_faces(lib)
    assert job2.total == 0 and eng2.calls == 0


def test_name_a_group_spreads_to_every_photo(lib):
    run_faces(lib)
    gid = group_of(lib, face_ids(lib, "Pictures/2005 Lake Trip/DSC0002.jpg", 0))
    members = [f["id"] for f in faces.group_faces(lib, gid)]
    # the family names a couple of the faces; the rest are found by matching
    r = faces.name_faces(lib, members[:2], "Alex")
    assert r["named"] == 2 and r["auto"] == len(members) - 2 + 1  # + the Maine face, named from its People|Alex tag
    expected = sorted(p for p, who in CAST.items() if "alex" in who)
    assert paths_of(lib, "Alex") == expected
    src = {row[0] for row in lib.conn().execute(
        "SELECT pt.source FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE t.name='Alex'")}
    assert "face" in src
    # the look-alike is only a suggestion, so it isn't tagged
    alexish = face_ids(lib, "Pictures/Downloads 2016-03-02/scan0001.jpg", 1)
    row = lib.conn().execute("SELECT person, person_source FROM faces WHERE id=?", (alexish,)).fetchone()
    assert tuple(row) == ("Alex", "suggested")
    assert "Pictures/Downloads 2016-03-02/scan0001.jpg" not in paths_of(lib, "Alex")
    pf = faces.person_faces(lib, "Alex")
    assert [f["id"] for f in pf["suggested"]] == [alexish] and len(pf["user"]) == 2
    # the named group is gone from "name these faces"
    assert all(g["id"] != gid for g in faces.groups(lib)["groups"])


def test_corrections_stick(lib):
    run_faces(lib)
    alex_faces = [face_ids(lib, p, CAST[p].index("alex")) for p in CAST if "alex" in CAST[p]]
    faces.name_faces(lib, alex_faces[:1], "Alex")
    wrong = face_ids(lib, "Pictures/Maine/IMG_1001.jpg", 0)
    assert lib.conn().execute("SELECT person_source FROM faces WHERE id=?", (wrong,)).fetchone()[0] == "auto"
    # "that's not Alex": it loses the name and the face tag, and later matching leaves it alone
    faces.not_person(lib, [wrong], "Alex")
    row = lib.conn().execute("SELECT person, solo, rejected FROM faces WHERE id=?", (wrong,)).fetchone()
    assert row["person"] is None and row["solo"] == 0 and "Alex" in row["rejected"]
    faces.match_all(lib)
    assert lib.conn().execute("SELECT person FROM faces WHERE id=?", (wrong,)).fetchone()[0] is None
    # Maine still shows Alex because the file's own keywords say so (that tag isn't from faces)
    assert "Pictures/Maine/IMG_1001.jpg" in paths_of(lib, "Alex")
    # the family removes Alex from a photo by hand: faces there are never matched to Alex again
    pid = lib.conn().execute("SELECT id FROM photos WHERE path='Pictures/2005 Lake Trip/DSC0004.jpg'").fetchone()[0]
    tid = lib.tag_id("People", "Alex", create=False)
    lib.conn().execute("UPDATE photo_tags SET status='rejected', source='user' WHERE photo_id=? AND tag_id=?", (pid, tid))
    lib.conn().commit()
    faces.match_all(lib)
    assert "Pictures/2005 Lake Trip/DSC0004.jpg" not in paths_of(lib, "Alex")
    assert lib.conn().execute(
        "SELECT source, status FROM photo_tags WHERE photo_id=? AND tag_id=?", (pid, tid)).fetchone()[:] == ("user", "rejected")
    # confirming a guess turns it into a confirmed face
    alexish = face_ids(lib, "Pictures/Downloads 2016-03-02/scan0001.jpg", 1)
    faces.confirm(lib, [alexish])
    assert "Pictures/Downloads 2016-03-02/scan0001.jpg" in paths_of(lib, "Alex")
    # ignoring a face takes it out of everything
    grandpa = face_ids(lib, "Pictures/Misc/old print.png", 0)
    faces.ignore(lib, [grandpa])
    assert faces.unsorted_faces(lib)["total"] == 2  # the two faces taken off Alex above


def test_user_tags_win_and_names_merge(lib):
    run_faces(lib)
    sam = [face_ids(lib, p, CAST[p].index("sam")) for p in CAST if "sam" in CAST[p]]
    # a tag the family typed by hand stays theirs
    pid = lib.conn().execute(
        "SELECT id FROM photos WHERE path='Pictures/Phone Backup/IMG_20090704_153012.jpg'").fetchone()[0]
    lib.set_tag(pid, "People", "Sam", "user")
    lib.conn().commit()
    faces.name_faces(lib, sam[:1], "sam")  # lower case joins the existing "Sam"
    tid = lib.tag_id("People", "Sam", create=False)
    assert lib.conn().execute("SELECT source FROM photo_tags WHERE photo_id=? AND tag_id=?", (pid, tid)).fetchone()[0] == "user"
    assert len(paths_of(lib, "Sam")) == 4
    # renaming a person carries their faces along
    from familyphotos import people

    people.merge(lib, "Sam", "Samantha")
    assert lib.conn().execute("SELECT COUNT(*) FROM faces WHERE person='Samantha'").fetchone()[0] == len(sam)
    faces.match_all(lib)
    assert len(paths_of(lib, "Samantha")) == 4


def test_changed_file_keeps_names(lib):
    run_faces(lib)
    fid = face_ids(lib, "Pictures/2005 Lake Trip/DSC0002.jpg", 0)
    faces.name_faces(lib, [fid], "Alex")
    lib.conn().execute("UPDATE photos SET quick_hash='edited' WHERE path='Pictures/2005 Lake Trip/DSC0002.jpg'")
    lib.conn().commit()
    job, eng = run_faces(lib)
    assert job.total == 1
    new = face_ids(lib, "Pictures/2005 Lake Trip/DSC0002.jpg", 0)
    assert lib.conn().execute("SELECT person, person_source FROM faces WHERE id=?", (new,)).fetchone()[:] == ("Alex", "user")


def test_faces_http(server, env, monkeypatch):
    from familyphotos import server as srv_mod

    eng = FakeEngine()
    real_job = faces.FaceJob
    monkeypatch.setattr(srv_mod.faces, "FaceJob", lambda lib, redo_all=False: real_job(lib, lambda: eng, redo_all))
    monkeypatch.setattr(srv_mod.faces, "support", lambda: {"ok": True, "models_ready": True})
    d = json.loads(call(server, "/api/drives")[1])["drives"][0]
    call(server, "/api/scan", {"volume_id": d["volume_id"], "store": "drive", "name": "Fam"})
    for _ in range(200):
        s = json.loads(call(server, "/api/scan")[1])
        if s["state"] in ("done", "error"):
            break
        time.sleep(0.2)
    call(server, "/api/faces/answer", {"yes": True})
    assert json.loads(call(server, "/api/faces/scan", {})[1])["started"]
    for _ in range(200):
        st = json.loads(call(server, "/api/faces/status")[1])
        if st["job"] and st["job"]["state"] in ("done", "error"):
            break
        time.sleep(0.1)
    assert st["job"]["state"] == "done", st
    assert json.loads(call(server, "/api/faces/support")[1])["ok"]
    groups = json.loads(call(server, "/api/faces/groups")[1])["groups"]
    top = groups[0]
    status, img, hdrs = call(server, f"/face/{top['sample'][0]['id']}")
    assert status == 200 and img[:2] == b"\xff\xd8"
    ids = [f["id"] for f in json.loads(call(server, f"/api/faces/group/{top['id']}")[1])["faces"]]
    r = json.loads(call(server, "/api/faces/name", {"face_ids": ids[1:], "name": "Alex"})[1])
    assert r["named"] == len(ids) - 1 and r["match_later"]  # saved; the page asks for the rest after its last change
    call(server, "/api/faces/match", {})
    assert json.loads(call(server, "/api/photos?q=Alex")[1])["total"] == 5
    people = json.loads(call(server, "/api/people")[1])["people"]
    alex = next(p for p in people if p["name"] == "Alex")
    assert alex["faces"]["confirmed"] == len(ids) - 1 and alex["faces"]["face_id"]
    pid = json.loads(call(server, "/api/photos?q=Alex")[1])["items"][0]["id"]
    assert json.loads(call(server, f"/api/photo/{pid}")[1])["faces"]


@pytest.mark.skipif(not faces.support().get("models_ready"), reason="face models not downloaded")
def test_real_models_load():
    from PIL import Image

    eng = faces.Engine()
    assert eng.analyze(Image.new("RGB", (640, 480), (120, 120, 120))) == []


def test_opencv_keeps_its_threads_while_tasks_use_it(lib, monkeypatch):
    """Another number of threads throws away the ones a task is using: the app then ended without a word (on Linux)."""
    import re
    from pathlib import Path

    from familyphotos import jobs

    calls = []

    class FakeCv2:
        @staticmethod
        def setNumThreads(n):
            calls.append(n)

    monkeypatch.setattr(faces, "cv2", FakeCv2)
    monkeypatch.setattr(jobs, "CPUS", 8)
    monkeypatch.setattr(jobs, "_limit", 25)
    faces._share_opencv()
    assert calls == [2], "8 threads at 25% is 2 threads"
    run_faces(lib)
    jobs.set_cpu_limit(50)
    assert calls == [2]
    places = [p.name for p in Path(faces.__file__).parent.glob("*.py") for _ in re.findall(r"setNumThreads\(", p.read_text(encoding="utf-8"))]
    assert places == ["faces.py"], "only _share_opencv may say it, before anything uses OpenCV"


def test_family_edits_dont_wait_for_face_finding(lib):
    """Face finding commits after every photo, so a tag edit while it runs (or is paused) never waits for it."""
    import sqlite3
    import threading

    gate = threading.Event()
    seen = []

    class Stuck(FakeEngine):
        def analyze(self, img, hint=""):
            seen.append(hint)
            if len(seen) == 3:
                gate.wait(20)  # the job sits here, between photos, like a slow or paused photo
            return super().analyze(img, hint)

    eng = Stuck()
    job = FaceJob(Library(lib.drive_root, lib.lib_dir), engine_factory=lambda: eng).start()
    for _ in range(200):
        if len(seen) >= 3:
            break
        time.sleep(0.02)
    try:
        c = sqlite3.connect(lib.db_path, timeout=0.5)
        c.execute("UPDATE photo_tags SET updated_at=datetime('now') WHERE rowid IN (SELECT rowid FROM photo_tags LIMIT 1)")
        c.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('edit_test', '1')")
        c.commit()  # raised "database is locked" when the job held its write lock for 100 photos at a time
        c.close()
    finally:
        gate.set()
        job._thread.join(60)
    assert job.state == "done", job.message


def test_deleting_a_photo_while_faces_are_found(lib):
    """Ben's case: delete a photo while face finding runs (and slows down for memory). It must not wait."""
    import threading

    from familyphotos import dupes, jobs

    gate = threading.Event()
    seen = []

    class Slow(FakeEngine):
        def analyze(self, img, hint=""):
            seen.append(hint)
            if len(seen) == 2:
                gate.wait(20)
            return super().analyze(img, hint)

    eng = Slow()
    job = FaceJob(Library(lib.drive_root, lib.lib_dir), engine_factory=lambda: eng).start()
    for _ in range(200):
        if len(seen) >= 2:
            break
        time.sleep(0.02)
    try:
        other = Library(lib.drive_root, lib.lib_dir)
        pid = other.conn().execute("SELECT id FROM photos WHERE filename='old print.png'").fetchone()[0]
        t0 = time.monotonic()
        with jobs.user_action():
            out = dupes.delete_files(other, [pid])
        assert out["deleted"] == 1 and time.monotonic() - t0 < 3
        other.close()
    finally:
        gate.set()
        job._thread.join(60)
    assert job.state == "done", job.message


def test_photo_deleted_while_faces_are_checked(lib):
    """Ben's case: a photo deleted from the app while face finding still had it on its list stopped the whole
    run with "FOREIGN KEY constraint failed". The deleted photo is skipped and the rest are checked."""
    from familyphotos import dupes

    gone = []

    class Deleting(FakeEngine):
        def analyze(self, img, hint=""):
            if not gone:
                other = Library(lib.drive_root, lib.lib_dir)
                rows = other.conn().execute("SELECT id, path FROM photos WHERE path!=? AND kind='photo'", (hint,)).fetchall()
                victim = next(r for r in rows if r["path"] in CAST)
                until = time.monotonic() + 30  # Windows doesn't delete a file that is just being read ahead
                while not dupes.delete_files(other, [victim["id"]])["deleted"] and time.monotonic() < until:
                    time.sleep(0.05)
                gone.append(victim["path"])
                other.close()
            return super().analyze(img, hint)

    job, _ = run_faces(lib, Deleting())
    assert gone and job.state == "done", job.message
    left = {r[0] for r in lib.conn().execute("SELECT p.path FROM faces f JOIN photos p ON p.id=f.photo_id")}
    assert gone[0] not in left and len(left) >= 3


def _by_itself(monkeypatch, yes=True):
    from familyphotos import server as srv_mod

    started = []

    class Job:
        active, state = False, "done"

        def __init__(self, lib, **kw):
            self.lib = lib

        def start(self):
            started.append(self.lib.lib_dir)
            return self

    monkeypatch.setattr(srv_mod, "FACES_BY_ITSELF", True)
    if yes:  # somebody said yes to looking for faces already
        monkeypatch.setattr(srv_mod.faces, "agreed", lambda lib: True)
    monkeypatch.setattr(srv_mod.faces, "FaceJob", Job)
    monkeypatch.setattr(srv_mod.faces, "support", lambda: {"ok": True, "models_ready": True})
    return srv_mod, started


def _order(srv_mod, monkeypatch):
    """What runs, in the order it runs."""
    ran, real = [], srv_mod.dupes.find_groups

    def find_groups(*a, **kw):
        ran.append("dupes")
        time.sleep(0.5)  # a big library takes a while
        out = real(*a, **kw)
        ran.append("dupes done")
        return out

    real_start = srv_mod.faces.FaceJob.start
    monkeypatch.setattr(srv_mod.dupes, "find_groups", find_groups)
    monkeypatch.setattr(srv_mod.faces.FaceJob, "start", lambda self: (ran.append("faces"), real_start(self))[1])
    return ran


def _wait_for(ok, secs=20):
    until = time.time() + secs
    while not ok():
        assert time.time() < until
        time.sleep(0.05)


def test_duplicates_then_faces_run_by_themselves_after_the_first_scan(server, env, monkeypatch):
    srv_mod, started = _by_itself(monkeypatch)
    ran = _order(srv_mod, monkeypatch)
    d = json.loads(call(server, "/api/drives")[1])["drives"][0]
    call(server, "/api/scan", {"volume_id": d["volume_id"], "store": "drive", "name": "Fam"})
    _wait_for(lambda: started)
    assert ran == ["dupes", "dupes done", "faces"]  # and nobody opened Manage
    lib = srv_mod.STATE.lib
    assert lib.meta_get("faces_state") == "running"  # closed in between, it would go on the next time
    srv_mod._resume_faces(lib)  # scanned by a version that waited for a click: it begins when the drive opens
    _wait_for(lambda: len(started) == 2)
    lib.meta_set("faces_enabled", "1")
    lib.meta_set("faces_state", "stopped")
    srv_mod._resume_faces(lib)  # stopped by hand: opening the app doesn't start it again
    time.sleep(0.5)
    assert len(started) == 2


def test_faces_wait_for_the_blur_check_and_for_more_photos(server, env, monkeypatch):
    srv_mod, started = _by_itself(monkeypatch)
    d = json.loads(call(server, "/api/drives")[1])["drives"][0]
    call(server, "/api/scan", {"volume_id": d["volume_id"], "store": "drive", "name": "Fam"})
    _wait_for(lambda: started)
    ran = _order(srv_mod, monkeypatch)
    more, blur_going = [True], [True]

    class Sharp:
        class ctl:
            paused = False

        class thread:
            is_alive = staticmethod(lambda: blur_going[0])

        stop = threading.Event()

    monkeypatch.setattr(srv_mod.STATE, "sharp", Sharp)
    monkeypatch.setattr(srv_mod.AfterPhotos, "_more_coming", staticmethod(lambda: more[0]))
    lib = srv_mod.STATE.lib
    lib.conn().execute("UPDATE photos SET dhash=dhash, size=size+1")  # something new to compare
    lib.conn().commit()
    srv_mod._after_photos(lib)
    first = srv_mod.AfterPhotos.now
    srv_mod._after_photos(lib)  # the next batch: only the newest goes on
    first.thread.join(5)
    assert not first.thread.is_alive() and ran == []
    more[0] = False
    _wait_for(lambda: srv_mod.AfterPhotos.now.at == "blurry")
    time.sleep(0.5)
    assert "faces" not in ran
    Sharp.ctl.paused = True  # paused by the family: faces don't wait for it
    _wait_for(lambda: "faces" in ran)


def test_faces_are_checked_again_after_names_from_another_drive(server, env, monkeypatch):
    srv_mod, started = _by_itself(monkeypatch)
    d = json.loads(call(server, "/api/drives")[1])["drives"][0]
    call(server, "/api/scan", {"volume_id": d["volume_id"], "store": "drive", "name": "Fam"})
    _wait_for(lambda: started)
    n = len(started)

    class Merger:
        done = threading.Event()

        def __init__(self, *a, **kw):
            self.thread = threading.Thread(target=self.done.wait, daemon=True)

        def start(self):
            self.thread.start()
            return self

        def running(self):
            return self.thread.is_alive()

        def status(self):
            return {}

    class Look:
        state = "ready"

        def close(self):
            pass

    monkeypatch.setattr(srv_mod.merge, "Merger", Merger)
    monkeypatch.setattr(srv_mod.STATE, "merge_look", Look())
    srv_mod.merge_post("/api/merge/start", {})
    time.sleep(0.5)
    assert len(started) == n  # not while names are being brought in
    Merger.done.set()
    _wait_for(lambda: len(started) == n + 1)
    srv_mod.STATE.merging = None


# ---- asked first, and forgotten when asked
def test_no_face_is_measured_before_somebody_says_yes(server, env, monkeypatch):
    srv_mod, started = _by_itself(monkeypatch, yes=False)
    d = json.loads(call(server, "/api/drives")[1])["drives"][0]
    call(server, "/api/scan", {"volume_id": d["volume_id"], "store": "drive", "name": "Fam"})
    _wait_for(lambda: srv_mod.STATE.lib and not srv_mod.STATE.scanning())
    lib = srv_mod.STATE.lib
    _wait_for(lambda: srv_mod.AfterPhotos.now and not srv_mod.AfterPhotos.now.thread.is_alive())
    assert not started and json.loads(call(server, "/api/faces/question")[1])["ask"]
    st, body, _ = call(server, "/api/faces/scan", {})
    assert st == 409 and "Say yes" in body.decode() and not started
    call(server, "/api/faces/answer", {"yes": False})
    assert not json.loads(call(server, "/api/faces/question")[1])["ask"]  # asked once
    srv_mod._resume_faces(lib)
    time.sleep(0.3)
    assert not started
    call(server, "/api/faces/answer", {"yes": True})  # changed their mind: after the duplicates, by itself
    _wait_for(lambda: started)


def test_a_library_that_has_faces_already_is_not_asked(server, env, monkeypatch, tmp_path):
    srv_mod, _ = _by_itself(monkeypatch, yes=False)
    d = json.loads(call(server, "/api/drives")[1])["drives"][0]
    call(server, "/api/scan", {"volume_id": d["volume_id"], "store": "drive", "name": "Fam"})
    _wait_for(lambda: srv_mod.STATE.lib and not srv_mod.STATE.scanning())
    srv_mod.STATE.lib.meta_set("faces_enabled", "1")
    assert not json.loads(call(server, "/api/faces/question")[1])["ask"]


def test_delete_all_face_data_leaves_no_faceprint_and_keeps_the_names_given(lib):
    import glob

    run_faces(lib)
    c = lib.conn()
    prints = [bytes(r[0]) for r in c.execute("SELECT embedding FROM faces")]
    faces.name_faces(lib, [face_ids(lib, "Pictures/2005 Lake Trip/DSC0002.jpg", 0)], "Alex")
    q = "SELECT p.path, pt.source FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id JOIN photos p ON p.id=pt.photo_id WHERE t.name='Alex' AND pt.source!='file'"
    assert len(c.execute(q).fetchall()) > 1  # the app found more of them
    from familyphotos import jobs, snapshots
    snapshots.take(lib, jobs.Job("snapshot", "x", stop=threading.Event()))
    everywhere = lambda: [p for folder in (lib.lib_dir, os.environ["FAMILYPHOTOS_DATA"]) for p in glob.glob(os.path.join(folder, "**", "*"), recursive=True) if os.path.isfile(p)]  # noqa: E731
    holds = lambda: [p for p in everywhere() if any(x in open(p, "rb").read() for x in prints)]  # noqa: E731
    aside = os.path.join(lib.lib_dir, "catalog.sqlite.damaged-20260101-120000")
    with open(os.path.join(lib.lib_dir, "catalog.sqlite"), "rb") as f, open(aside, "wb") as out:
        out.write(f.read() + prints[0])
    assert len(holds()) >= 3  # the catalog, its spare copy and a damaged one that was set aside
    photos = {p: open(lib.abs_path(p), "rb").read() for p, in c.execute("SELECT path FROM photos")}

    r = faces.delete_all(lib)
    assert r["faces"] == len(prints) and r["names_kept"] == 1 and r["names_gone"] >= 1
    assert holds() == []
    assert [tuple(x) for x in c.execute(q)] == [("Pictures/2005 Lake Trip/DSC0002.jpg", "user")]
    assert not faces.has_data(lib) and not faces.agreed(lib)
    assert faces.crop_store(lib).conn().execute("SELECT COUNT(*) FROM tiles").fetchone()[0] == 0
    assert photos == {p: open(lib.abs_path(p), "rb").read() for p in photos}
    faces.sync_tags(lib)  # and nothing later takes the name off again
    assert len(c.execute(q).fetchall()) == 1
    run_faces(lib)  # looking again later works
    assert faces.has_data(lib)


def test_deleting_face_data_needs_a_yes_and_works_without_a_key(server, env, monkeypatch):
    from familyphotos import licensing

    monkeypatch.setattr(faces, "support", lambda: {"ok": True, "models_ready": False})  # the app doesn't start a search of its own meanwhile
    assert licensing.allowed("/api/faces/delete", {}) and licensing.allowed("/api/faces/answer", {})
    d = json.loads(call(server, "/api/drives")[1])["drives"][0]
    call(server, "/api/scan", {"volume_id": d["volume_id"], "store": "drive", "name": "Fam"})
    from familyphotos import server as srv_mod
    _wait_for(lambda: srv_mod.STATE.lib and not srv_mod.STATE.scanning())
    run_faces(srv_mod.STATE.lib)
    assert call(server, "/api/faces/delete", {})[0] == 400 and faces.has_data(srv_mod.STATE.lib)
    assert call(server, "/api/faces/delete", {"confirm": True})[0] == 200 and not faces.has_data(srv_mod.STATE.lib)

"""What was said in the videos and the pets can stay behind: on a copy (Copy drive), its updates, and in Names and tags."""
import json
import os
import shutil

from familyphotos import clone, clone_update, drives, merge, pets, transcribe
from familyphotos.catalog import now

from .test_app import call, env, lib, scan  # noqa: F401
from .test_clone import _a_photo, _files, _run, _two_drives
from .test_clone_update import THEN, _age, _open, _photo
from .test_manage import base  # noqa: F401
from .test_merge_faces import two  # noqa: F401

SECRET = ("zanzibar", "biscuitine")  # said in a video; a dog


def _with_video(lib):  # noqa: F811
    """The made-up drive has a video only where ffmpeg is (sample_drive.py). Nothing here plays it, so any file will do."""
    p = os.path.join(lib.drive_root, "Videos", "1996 Birthday.mp4")
    if not os.path.exists(p):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(b"\0\0\0\x18ftypisom\0\0\2\0isomiso2" + bytes(range(256)) * 200)
        scan(lib)


def _video(lib):  # noqa: F811
    return lib.conn().execute("SELECT id FROM photos WHERE kind='video' AND status='ok' ORDER BY id").fetchone()[0]


def _say(lib, vid):  # noqa: F811
    transcribe.ensure_schema(lib.conn())
    lib.conn().execute("INSERT INTO transcript_segments VALUES (?, 0, 900, 'we went to Zanzibar')", (vid,))
    lib.conn().execute("INSERT INTO transcript_progress(photo_id, state) VALUES (?, 'done')", (vid,))
    lib.conn().commit()
    transcribe.write_srt(lib, vid)


def _tell(lib):  # noqa: F811
    _with_video(lib)
    c = lib.conn()
    pets.ensure_schema(c)
    _say(lib, _video(lib))
    pid = c.execute("SELECT id FROM photos WHERE kind='photo' AND status='ok' ORDER BY id").fetchone()[0]
    path = c.execute("SELECT path FROM photos WHERE id=?", (pid,)).fetchone()[0]
    lib.set_tag(pid, "Pets", "Biscuitine", "user", 1.0, "ok", note="Biscuitine")
    lib.set_tag(pid, "Things", "dog", "user", 1.0, "ok")
    c.execute("INSERT INTO pets(photo_id, x, y, w, h, name, source, rejected) VALUES (?, 0, 0, 1, 1, 'Biscuitine', 'user', 'Biscuitine')", (pid,))
    c.execute("INSERT INTO pet_scans(photo_id, pets) VALUES (?, 1)", (pid,))
    lib.meta_set(pets.STATE_KEY, "done")
    lib.meta_set("transcribe_state", "done")
    c.commit()
    os.makedirs(os.path.join(lib.lib_dir, "claude-tags"), exist_ok=True)
    with open(os.path.join(lib.lib_dir, "claude-tags", "one.json"), "w") as f:
        json.dump({"photos": [{"path": path, "tags": [{"group": "Pets", "name": "Biscuitine"}, {"group": "Things", "name": "dog"}]}]}, f)
    return pid


def _leaks(root):
    out = set()
    for rel in _files(root):
        with open(os.path.join(root, rel), "rb") as f:
            data = f.read().lower()
        out |= {w for w in SECRET if w.encode() in data or w in rel.lower()}
    return out


def _both(two):  # noqa: F811
    """Mia's drive, with a pet and a video with its words, and Dad's with the same video."""
    mia, dad = two
    _tell(mia)
    shutil.copytree(os.path.join(mia.drive_root, "Videos"), os.path.join(dad.drive_root, "Videos"))
    scan(dad)
    return mia, dad


def _then(gift):
    m = os.path.join(gift, drives.LIB_DIR, "library.json")
    info = json.load(open(m))
    json.dump({**info, "cloned_at": THEN}, open(m, "w"))
    return info


def _update(lib, gift, keep=None):  # noqa: F811
    t = next(x for x in clone.targets(lib) if x["root"] == os.path.abspath(gift))
    u = clone_update.Updater(lib, t, keep=keep).start()
    u.thread.join(60)
    assert u.result["finished"], u.result
    return u


def test_a_copy_without_speech_and_pets_says_nothing_about_them(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    pid = _tell(lib)
    assert clone.can_keep(lib) == {"speech": 1, "pets": 1, "pets_found": 1}
    st = _run(lib, gift, keep=["pets", "speech", "names"])
    assert st.result["finished"] and st.result["kept_back"] == ["speech", "pets"]
    assert _leaks(gift) == set()
    copy = _open(gift)
    c = copy.conn()
    assert [t["name"] for t in copy.photo_tags(pid) if t["grp"] == "Things"] == ["dog"]  # everything else goes
    assert c.execute("SELECT 1 FROM photos WHERE kind='video' AND status='ok'").fetchone()
    assert not copy.meta_get(pets.STATE_KEY) and not copy.meta_get("transcribe_state") and c.execute("PRAGMA foreign_key_check").fetchall() == []
    copy.close()
    with open(os.path.join(gift, drives.LIB_DIR, "claude-tags", "one.json")) as f:
        assert [t["name"] for t in json.load(f)["photos"][0]["tags"]] == ["dog"]
    assert _leaks(env) == set(SECRET)  # and here it's all still there


def test_one_of_them_can_go_without_the_other(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _tell(lib)
    _run(lib, gift, keep=["pets"])
    assert _leaks(gift) == {"zanzibar"}


def test_an_unfinished_copy_loses_what_is_unticked_when_it_goes_on(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    _tell(lib)
    gone = _a_photo(env)
    real = clone.make_plan

    def broken(*a, **kw):  # a file that can't be read: the copy isn't finished
        p = real(*a, **kw)
        p.errors.append((gone, "It can't be read."))
        return p

    monkeypatch.setattr(clone, "make_plan", broken)
    assert _run(lib, gift).result["missing"] and _leaks(gift) == set(SECRET)
    _run(lib, gift, keep=["speech", "pets"])
    assert _leaks(gift) == set()
    monkeypatch.setattr(clone, "make_plan", real)
    t = next(x for x in clone.targets(lib) if x["root"] == os.path.abspath(gift))
    assert t["resume_with"]["kept_back"] == ["speech", "pets"]
    st = _run(lib, gift)  # nobody says anything about it: as before
    assert st.result["finished"] and _leaks(gift) == set()


def test_an_update_keeps_them_off_and_brings_them_once_ticked(lib, env, tmp_path, monkeypatch):  # noqa: F811
    gift = _two_drives(env, tmp_path, monkeypatch)
    old = _tell(lib)
    _age(lib)
    _run(lib, gift, keep=["speech", "pets"])
    assert _then(gift)["kept_back"] == ["speech", "pets"]
    copy = _open(gift)
    copy.set_tag(old, "Pets", "Theirs", "user", 1.0, "ok")
    copy.conn().commit()
    copy.close()
    _photo(env, "Pictures/2024 Picnic/IMG_1.jpg", "green")
    scan(lib)
    new = lib.conn().execute("SELECT id FROM photos WHERE filename='IMG_1.jpg' AND folder LIKE '%Picnic'").fetchone()[0]
    lib.set_tag(new, "Pets", "Biscuitine", "user", 1.0, "ok")
    lib.conn().commit()
    root = os.path.abspath(gift)
    assert clone_update.whats_new(lib, root).summary()["kept_back"] == ["speech", "pets"]
    _update(lib, gift)
    assert _leaks(gift) == set() and _then(gift)["kept_back"] == ["speech", "pets"]
    copy = _open(gift)
    named = "SELECT t.name FROM tags t JOIN photo_tags pt ON pt.tag_id=t.id WHERE t.grp='Pets' ORDER BY t.name"
    assert [r[0] for r in copy.conn().execute(named)] == ["Theirs"]  # what they named there stays
    copy.close()
    _update(lib, gift, keep=[])
    assert _leaks(gift) == set(SECRET) and "kept_back" not in _then(gift)
    copy = _open(gift)
    assert [r[0] for r in copy.conn().execute(named)].count("Biscuitine") == 2
    copy.close()


def test_names_and_tags_can_leave_them_out(two):  # noqa: F811
    mia, dad = _both(two)
    for keep, speech, named in ((["speech", "pets"], 0, 0), (["pets"], 1, 0), ([], 1, 1)):
        pairs, _ = merge.match_photos(mia.conn(), dad.conn())
        who = merge.decide(dad, merge.people_plan(mia, dad, pairs), merge.recall(dad, mia.info["id"]), "Mia")
        merge._bring(mia, dad, pairs, who, "Mia", f"run{len(keep)}", keep=keep)
        assert bool(dad.conn().execute("SELECT COUNT(*) FROM transcript_segments").fetchone()[0]) == bool(speech)
        assert bool(dad.conn().execute("SELECT 1 FROM tags t JOIN photo_tags pt ON pt.tag_id=t.id WHERE t.grp='Pets'").fetchone()) == bool(named)


def test_the_counts_for_the_page_add_up(two):  # noqa: F811
    mia, dad = _both(two)
    s, d = mia.conn(), dad.conn()
    transcribe.ensure_schema(d)
    pairs, _ = merge.match_photos(s, d)
    every = merge.something_to_add(s, d, pairs, lambda n: n)
    rest = merge.something_to_add(s, d, pairs, lambda n: n, clone.KEEPABLE)
    speech, dogs = merge.speech_to_add(s, d, pairs), merge.pets_to_add(s, d, pairs)
    assert speech and dogs and every == rest | speech | dogs


def test_api(base, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos.server import STATE

    gift = _two_drives(env, tmp_path, monkeypatch)
    _tell(STATE.lib)
    info = json.loads(call(base, "/api/clone")[1])
    assert info["can_keep"]["speech"] == 1 and info["can_keep"]["pets"] == 1
    t = next(x for x in info["targets"] if x["root"] == os.path.abspath(gift))
    call(base, "/api/clone/start", {"volume_id": t["volume_id"], "confirm": True, "kept_back": ["pets"]})
    STATE.cloning.thread.join(60)
    assert STATE.cloning.result["finished"] and _leaks(gift) == {"zanzibar"}

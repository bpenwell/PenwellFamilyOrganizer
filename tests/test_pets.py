"""Pets: grouping, naming, spreading names, corrections, and what goes along when a photo is hidden or handed down.

A made-up pet finder stands in for the real models: it "sees" pets in the sample drive's test pictures."""
import json
import threading
import time
import zlib

import numpy as np
import pytest

from familyphotos import faces, labels, licensing, pets, search
from familyphotos.catalog import Library
from familyphotos.pets import Pet, PetJob

from .test_app import call, env, lib  # noqa: F401  (fixtures)
from .test_manage import base  # noqa: F401  (fixture)

LAKE = "Pictures/2005 Lake Trip/DSC000%d.jpg"
CAST = {
    LAKE % 1: ["rex", "tom"], LAKE % 2: ["rex"], LAKE % 3: ["tom"], LAKE % 4: ["rex"],
    "Pictures/Maine/IMG_1001.jpg": ["rex"], "Pictures/Phone Backup/IMG_20090704_153012.jpg": ["tom"],
    "Pictures/Downloads 2016-03-02/scan0001.jpg": ["rexish"], "Pictures/Misc/old print.png": ["bird"],
}
_rng = np.random.default_rng(5)
SIZE = 384
BASE = {k: v / np.linalg.norm(v) for k, v in ((k, _rng.normal(size=SIZE)) for k in ("rex", "tom", "bird", "other"))}
_like = (pets.AUTO_SIM + pets.SUGGEST_SIM) / 2  # looks a bit like Rex: a guess, never a name
_off = BASE["other"] - BASE["other"] @ BASE["rex"] * BASE["rex"]
BASE["rexish"] = _like * BASE["rex"] + np.sqrt(1 - _like ** 2) * _off / np.linalg.norm(_off)


class FakeEngine:
    def __init__(self):
        self.seen = []

    def analyze(self, small, whole, hint=""):
        self.seen.append(hint)
        out = []
        for i, who in enumerate(CAST.get(hint, [])):
            v = BASE[who] + np.random.default_rng(zlib.crc32(f"{hint}|{i}".encode())).normal(size=SIZE) * 0.004
            img = whole()
            out.append(Pet((0.1 + i * 0.4, 0.2, 0.3, 0.4), 0.9, "cat" if who == "tom" else "dog", (v / np.linalg.norm(v)).astype(np.float32),
                           faces.crop_jpeg(img, 10, 10, 60, 60)))
        return out


def run_pets(lib, engine=None, **kw):
    engine = engine or FakeEngine()
    job = PetJob(Library(lib.drive_root, lib.lib_dir), engine_factory=lambda: engine, **kw).start()
    job.thread.join(60)
    assert job.state == "done", job.message
    return job, engine


def pet_id(lib, path, slot=0):
    return [r[0] for r in lib.conn().execute("SELECT x.id FROM pets x JOIN photos p ON p.id=x.photo_id WHERE p.path=? ORDER BY x.x", (path,))][slot]


def row(lib, i):
    return lib.conn().execute("SELECT * FROM pets WHERE id=?", (i,)).fetchone()


def paths_of(lib, q):
    return sorted(i["path"] for i in search.find_photos(lib, {"q": [q]})["items"])


def having(who):
    return sorted(p for p, all_ in CAST.items() if who in all_)


def test_find_group_and_name(lib):
    job, _ = run_pets(lib)
    assert job.found == 9
    g = pets.groups(lib)
    assert g["total"] == 2 and [x["pictures"] for x in g["groups"]] == [4, 3]  # Rex, then Tom
    assert [x["species"] for x in g["groups"]] == ["dog", "cat"]
    assert pets.summary(lib)["loose"] == 2 and pets.summary(lib)["photos_to_check"] == 0
    r = pets.name_pets(lib, [pet_id(lib, LAKE % 2)], "Rex")
    assert (r["named"], r["new_auto"], r["photos"]) == (1, 3, 4)
    assert paths_of(lib, "Rex") == having("rex")
    # a look-alike is only a guess, so its photo doesn't get the name
    like = row(lib, pet_id(lib, "Pictures/Downloads 2016-03-02/scan0001.jpg"))
    assert (like["name"], like["source"]) == ("Rex", "suggested")
    assert [(p["name"], p["photos"], p["suggested"]) for p in pets.pets(lib)] == [("Rex", 4, 1)]
    assert pets.read_crop(lib, like["id"])[:2] == b"\xff\xd8"
    # a second run looks at nothing again; looking at everything again keeps the names given by hand
    job, eng = run_pets(lib)
    assert job.total == 0 and not eng.seen
    run_pets(lib, redo_all=True)
    assert row(lib, pet_id(lib, LAKE % 2))["source"] == "user" and paths_of(lib, "Rex") == having("rex")


def crowd(lib, sizes):
    """Groups of made-up look-alikes, in that many photos each; a name instead of a number gives the pet that name."""
    c = lib.conn()
    ids = [r[0] for r in c.execute("SELECT id FROM photos WHERE status='ok' ORDER BY id")]
    for i, (who, n) in enumerate(sizes):
        assert n <= len(ids)
        first = c.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM pets").fetchone()[0]
        look = np.random.default_rng(first).normal(size=SIZE).astype(np.float32)  # like no other group
        look = (look / np.linalg.norm(look)).tobytes()
        c.executemany("INSERT INTO pets(id, photo_id, x, y, w, h, score, species, embedding, name, source, cluster_id, status)"
                      " VALUES (?,?,.1,.1,.2,.2,.9,'dog',?,?,?,?,'ok')",
                      [(first + k, ids[k], look, who, "user" if who else None, None if who else first) for k in range(n)])
    c.commit()


def test_automatic_lists_pets_from_five_photos_once_the_list_is_long(lib):
    crowd(lib, [(None, 6), (None, 5), (None, 4), ("Rex", 7)] + [(None, 2)] * 16)
    assert pets.least(lib) == 0  # 19 groups and a name: short enough to show whole
    crowd(lib, [(None, 2)])
    assert pets.least(lib) == 5 and pets.least(lib, "0") == 0 and pets.least(lib, "10") == 10
    g = pets.groups(lib, min_photos=5)
    assert g["total"] == 2 and [x["photos"] for x in g["groups"]] == [6, 5]
    assert pets.groups(lib, 1, min_photos=5)["groups"][0]["photos"] == 5
    assert pets.groups(lib)["total"] == 20 == pets.summary(lib)["groups"]


def test_pets_are_not_people(lib):
    """A pet's name is no person: it isn't on the People list, and no face gets it."""
    run_pets(lib)
    pets.name_pets(lib, [pet_id(lib, LAKE % 2)], "Rex")
    faces.match_all(lib)
    assert "Rex" not in [p["name"] for p in lib.people()]
    assert paths_of(lib, "Rex") == having("rex")


def test_corrections_stick(lib):
    run_pets(lib)
    pets.name_pets(lib, [pet_id(lib, LAKE % 2)], "Rex")
    wrong = pet_id(lib, "Pictures/Maine/IMG_1001.jpg")
    assert row(lib, wrong)["source"] == "auto"
    pets.not_pet(lib, [wrong], "Rex")
    pets.match_all(lib)
    assert row(lib, wrong)["name"] is None and "Pictures/Maine/IMG_1001.jpg" not in paths_of(lib, "Rex")
    # moved to another pet: never handed back
    pets.name_pets(lib, [pet_id(lib, LAKE % 4)], "Bella")
    assert row(lib, pet_id(lib, LAKE % 4))["rejected"] == "Rex"
    # a guess that is right
    like = pet_id(lib, "Pictures/Downloads 2016-03-02/scan0001.jpg")
    pets.name_pets(lib, [like], "rex")  # joins Rex
    assert row(lib, like)["name"] == "Rex"
    # not a pet at all
    pets.ignore(lib, [pet_id(lib, "Pictures/Misc/old print.png")])
    assert pets.summary(lib)["pets"] == 8


def test_over_the_page_and_through_hiding(base):  # noqa: F811
    from familyphotos import server as srv_mod

    lib = Library(srv_mod.STATE.lib.drive_root, srv_mod.STATE.lib.lib_dir)
    run_pets(lib)
    get = lambda path: json.loads(call(base, path)[1])  # noqa: E731
    post = lambda path, **body: json.loads(call(base, path, body)[1])  # noqa: E731
    g = get("/api/pets")["groups"][0]
    ids = [p["id"] for p in get(f"/api/pets/pictures?group={g['id']}")["pets"]]
    assert len(ids) == 4 and call(base, f"/pet/{ids[0]}")[1][:2] == b"\xff\xd8"
    assert post("/api/pets/name", pet_ids=ids, name="Rex")["photos"] == 4
    assert call(base, "/api/pets/name", {"pet_ids": ids, "name": " "})[0] == 400
    # taking the tag off a photo unnames the pet in it, and matching doesn't bring it back
    maine = pet_id(lib, "Pictures/Maine/IMG_1001.jpg")
    photo = row(lib, maine)["photo_id"]
    tag = next(t for t in get(f"/api/photo/{photo}")["tags"] if t["grp"] == "Pets")
    post("/api/tags", ids=[photo], remove=[tag["id"]])
    pets.match_all(lib)
    assert row(lib, maine)["name"] is None and "Pictures/Maine/IMG_1001.jpg" not in paths_of(lib, "Rex")
    # a hidden photo leaves no pet behind, and comes back with it
    pid = row(lib, pet_id(lib, LAKE % 2))["photo_id"]
    assert call(base, "/api/vault/setup", {"passcode": "blue canoe summer"})[0] == 200
    assert call(base, "/api/vault/hide", {"ids": [pid], "confirm": True})[0] == 200
    until(lambda: not lib.conn().execute("SELECT 1 FROM photos WHERE id=?", (pid,)).fetchone())
    for t in ("pets", "pet_scans"):
        assert not lib.conn().execute(f"SELECT 1 FROM {t} WHERE photo_id=?", (pid,)).fetchone()
    until(lambda: not srv_mod.STATE.vault_job.running())
    entry = get("/api/vault/list")["items"][0]["entry"]
    assert call(base, "/api/vault/unhide", {"entries": [entry], "confirm": True})[0] == 200
    until(lambda: LAKE % 2 in paths_of(lib, "Rex"))


def until(true, seconds=20):
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end
        time.sleep(0.05)


def test_rename_joins_and_delete(lib):
    run_pets(lib)
    pets.name_pets(lib, [pet_id(lib, LAKE % 2)], "Rex")
    pets.name_pets(lib, [pet_id(lib, LAKE % 3)], "Tom")
    lib.set_tag(lib.conn().execute("SELECT id FROM photos WHERE path='Pictures/Misc/old print.png'").fetchone()[0], "Pets", "Rex", "user")
    lib.conn().commit()
    pets.rename(lib, "Rex", "Rexy")
    assert paths_of(lib, "Rexy") == sorted(having("rex") + ["Pictures/Misc/old print.png"]) and [p["name"] for p in pets.pets(lib)] == ["Rexy", "Tom"]
    pets.rename(lib, "Tom", "rexy")
    assert [p["name"] for p in pets.pets(lib)] == ["Rexy"]
    pets.delete(lib, "Rexy")
    assert not pets.pets(lib) and pets.groups(lib)["total"] == 2
    assert not lib.conn().execute("SELECT 1 FROM tags WHERE grp='Pets'").fetchone()
    with pytest.raises(ValueError):
        pets.name_pets(lib, [], "Rex")


def test_leaving_a_folder_out_takes_the_small_pictures(lib):
    run_pets(lib)
    i = pet_id(lib, LAKE % 2)
    rows = lib.conn().execute("SELECT * FROM photos WHERE path=?", (LAKE % 2,)).fetchall()
    labels.leave(lib, rows)
    assert row(lib, i)["crop"] is None and all(p["photo_id"] != rows[0]["id"] for g in pets.groups(lib)["groups"] for p in g["sample"])


def test_it_waits_for_other_work_and_can_be_stopped(lib):
    hold = threading.Event()
    hold.set()
    job = PetJob(Library(lib.drive_root, lib.lib_dir), engine_factory=FakeEngine, busy=hold.is_set).start()
    time.sleep(0.3)
    assert job.done == 0 and job.thread.is_alive()
    job.ctl.cancel()
    job.thread.join(20)
    assert job.state == "cancelled" and lib.meta_get(pets.STATE_KEY) == "stopped" and not pets.wanted(lib)


def test_the_free_version_looks_but_does_not_name():
    assert "/api/pets/scan" in licensing.FREE_POSTS and "/api/pets/name" not in licensing.FREE_POSTS

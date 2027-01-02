"""Hidden photos (vault.py) and the favorite / low priority levels.

A hidden photo must leave nothing readable on the drive: no file, preview, catalog row or tag. A copy of
the drive carries only sealed files, which open with the passcode or the recovery code and nothing else."""
import glob
import json
import os
import shutil
import sqlite3
import time

from familyphotos import drives, vault

from .test_app import call, env  # noqa: F401
from .test_manage import base  # noqa: F401
from .waiting import wait_for

PASS = "blue canoe summer"


def _ids(base):  # noqa: F811
    items = json.loads(call(base, "/api/photos?limit=500")[1])["items"]
    return {i["path"]: i["id"] for i in items}


def _wait(base):  # noqa: F811
    def over():
        st = json.loads(call(base, "/api/vault/job")[1])
        return st if st["state"] not in ("working", "paused", "waiting", "stopping") else None
    return wait_for(over, "the hiding")


def _post(base, path, body):  # noqa: F811
    st, raw, _ = call(base, path, body)
    return st, json.loads(raw)


def _drive_bytes(root):
    """Everything on the drive, as one blob, to look for leftovers. Windows keeps others out of a catalog while a
    background job saves to it, so such a file is asked for again until it can be read. A file that goes while we read (SQLite
    takes its -wal and -shm away when the last one closes a catalog) starts the reading over: what was in it is in the catalog now."""
    def read(p):
        for _ in range(200):
            try:
                with open(p, "rb") as f:
                    return f.read()
            except PermissionError:
                time.sleep(0.05)
        with open(p, "rb") as f:
            return f.read()

    for left in range(20, -1, -1):
        try:
            return b"".join(read(p) for p in glob.glob(os.path.join(root, "**", "*"), recursive=True) if os.path.isfile(p))
        except FileNotFoundError:
            if not left:
                raise
            time.sleep(0.05)


def test_hide_keeps_nothing_readable_and_put_back_restores(base, env):  # noqa: F811
    ids = _ids(base)
    path = "Pictures/Focus/sharp.jpg"
    pid = ids[path]
    src = os.path.join(env, *path.split("/"))
    with open(src, "rb") as f:
        original = f.read()
    assert call(base, "/api/tags", {"ids": [pid], "add": [{"group": "Things", "name": "zeppelinhat"}]})[0] == 200
    assert call(base, "/api/stories", {"target": "photo", "key": path, "body": "Quokkaride secret"})[0] == 200
    before = json.loads(call(base, "/api/photos?limit=500")[1])["total"]

    st = json.loads(call(base, "/api/vault")[1])
    assert st["set_up"] is False and st["unlocked"] is False and st["cant"] is None
    # hiding needs the vault, and a passcode long enough to stand up to guessing
    assert _post(base, "/api/vault/hide", {"ids": [pid], "confirm": True})[0] == 403
    assert _post(base, "/api/vault/setup", {"passcode": "1234"})[0] == 400
    st, r = _post(base, "/api/vault/setup", {"passcode": PASS})
    assert st == 200 and r["unlocked"] and len(r["recovery_code"].replace("-", "")) == 24
    code = r["recovery_code"]
    assert _post(base, "/api/vault/setup", {"passcode": PASS})[0] == 400  # only once

    assert _post(base, "/api/vault/hide", {"ids": [pid]})[0] == 400  # not without the confirmation
    st, r = _post(base, "/api/vault/hide", {"ids": [pid], "confirm": True})
    assert st == 200, r
    done = _wait(base)
    assert done["state"] == "done" and done["done"] == 1 and not done["errors"], done

    # gone from the drive, the library, searches and counts
    assert not os.path.exists(src)
    r = json.loads(call(base, "/api/photos?limit=500")[1])
    assert r["total"] == before - 1 and pid not in {i["id"] for i in r["items"]}
    assert json.loads(call(base, "/api/photos?q=zeppelinhat")[1])["total"] == 0
    assert call(base, f"/api/photo/{pid}")[0] == 404
    assert call(base, f"/media/{pid}")[0] == 404
    lib_dir = os.path.join(env, drives.LIB_DIR)
    con = sqlite3.connect(os.path.join(lib_dir, "catalog.sqlite"))
    assert not con.execute("SELECT 1 FROM photos WHERE path=?", (path,)).fetchone()
    assert not con.execute("SELECT 1 FROM stories WHERE body LIKE '%Quokkaride%'").fetchone()
    assert not con.execute("SELECT 1 FROM vault_wipe").fetchone()
    con.close()
    # nothing on the drive says what it was: not its name, its tag, its story or its bytes
    from familyphotos import server as srv_mod

    srv_mod.STATE.lib.release()  # let SQLite fold its log in, like closing the app
    blob = _drive_bytes(env)
    for secret in (b"sharp.jpg", b"Quokkaride", original[2000:2400]):
        assert secret not in blob, secret
    srv_mod.STATE.lib.hold()

    # listed and viewable while unlocked
    lst = json.loads(call(base, "/api/vault/list")[1])
    assert lst["total"] == 1 and lst["items"][0]["filename"] == "sharp.jpg" and "zeppelinhat" in lst["items"][0]["tags"]
    entry = lst["items"][0]["entry"]
    st, data, headers = call(base, f"/vault/media/{entry}")
    assert st == 200 and data == original and headers["Cache-Control"] == "no-store"
    st, part, _ = call(base, f"/vault/media/{entry}", headers={"Range": "bytes=100-199"})
    assert st == 206 and part == original[100:200]
    assert call(base, f"/vault/thumb/{entry}")[0] == 200

    # locked: nothing shows, and only the right passcode or recovery code opens it
    assert _post(base, "/api/vault/lock", {})[0] == 200
    assert call(base, "/api/vault/list")[0] == 403
    assert call(base, f"/vault/media/{entry}")[0] == 403
    assert _post(base, "/api/vault/unlock", {"passcode": "wrong passcode"})[0] == 403
    assert _post(base, "/api/vault/unlock", {"recovery": code.lower().replace("-", " ")})[0] == 200
    # a new passcode (after using the recovery code); the old one stops working
    assert _post(base, "/api/vault/passcode", {"new_passcode": "red kite autumn"})[0] == 200
    _post(base, "/api/vault/lock", {})
    assert _post(base, "/api/vault/unlock", {"passcode": PASS})[0] == 403
    assert _post(base, "/api/vault/unlock", {"passcode": "red kite autumn"})[0] == 200

    # put back: the same file where it was, with its tag and story
    st, r = _post(base, "/api/vault/unhide", {"entries": [entry], "confirm": True})
    assert st == 200, r
    done = _wait(base)
    assert done["done"] == 1 and not done["errors"], done
    with open(src, "rb") as f:
        assert f.read() == original
    hits = json.loads(call(base, "/api/photos?q=zeppelinhat")[1])
    assert hits["total"] == 1
    d = json.loads(call(base, f"/api/photo/{hits['items'][0]['id']}")[1])
    assert any(s["body"] == "Quokkaride secret" for s in d["stories"])
    assert json.loads(call(base, "/api/vault/list")[1])["total"] == 0


def test_hiding_takes_exact_copies_too_and_a_copy_of_the_drive_stays_locked(base, env, tmp_path):  # noqa: F811
    ids = _ids(base)
    pid, twin = ids["Pictures/Maine/IMG_1001.jpg"], ids["Copies/IMG_1001 copy.jpg"]
    copies = json.loads(call(base, f"/api/vault/copies?ids={pid}")[1])["copies"]
    assert copies == [twin]
    _post(base, "/api/vault/setup", {"passcode": PASS})
    assert _post(base, "/api/vault/hide", {"ids": [pid], "copies": True, "confirm": True})[0] == 200
    assert _wait(base)["done"] == 2
    assert not os.path.exists(os.path.join(env, "Copies", "IMG_1001 copy.jpg"))

    # copy the drive like the family does, and open the copy: the vault is there but locked
    clone = str(tmp_path / "clone")
    # the preview cache's side files come and go as the app's threads open and close it, and Windows can hold the catalog's
    # -shm, which SQLite makes again from the -wal
    shutil.copytree(env, clone, ignore=shutil.ignore_patterns("tiles.sqlite-*", "*.sqlite-shm"))
    from familyphotos.catalog import Library

    other = Library(clone, os.path.join(clone, drives.LIB_DIR))
    assert vault.is_set_up(other) and vault.entry_count(other) == 2
    try:
        vault.unlock(other, "not the passcode")
        raise AssertionError("opened with a wrong passcode")
    except vault.WrongSecret:
        pass
    assert not other.conn().execute("SELECT 1 FROM photos WHERE path LIKE '%IMG_1001%'").fetchone()
    key = vault.unlock(other, PASS)
    assert vault.listing(other, key)["total"] == 2
    other.close()


def test_hide_also_empties_what_older_versions_left_in_the_catalog(base, env):  # noqa: F811
    """The photo's earlier text can sit in the catalog file's unused space, written before old text was zeroed."""
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    pid = _ids(base)["Pictures/Focus/sharp.jpg"]
    c = sqlite3.connect(lib.db_path, timeout=30)  # the way an older version saved
    c.execute("PRAGMA secure_delete = OFF")
    c.execute("CREATE TABLE scratch(id INTEGER PRIMARY KEY, t TEXT)")
    c.executemany("INSERT INTO scratch(t) VALUES (?)", [("Quokkaride/old place " + "x" * 300,)] * 200)
    c.commit()
    c.execute("DELETE FROM scratch")
    c.commit()
    c.close()
    lib.close()
    srv_mod.STATE.lib.release()  # Windows won't let a file in use be read
    assert b"Quokkaride" in _drive_bytes(lib.lib_dir)
    srv_mod.STATE.lib.hold()
    assert _post(base, "/api/vault/setup", {"passcode": PASS})[0] == 200
    assert _post(base, "/api/vault/hide", {"ids": [pid], "confirm": True})[0] == 200
    assert _wait(base)["done"] == 1
    if lib.conn().execute("SELECT value FROM meta WHERE key=?", (vault.CLEAN,)).fetchone()[0] != "1":
        vault.finish_wipes(lib)  # something was reading just then: opening the library tries again
    assert lib.conn().execute("SELECT value FROM meta WHERE key=?", (vault.CLEAN,)).fetchone()[0] == "1"
    lib.close()
    srv_mod.STATE.lib.release()
    assert b"Quokkaride" not in _drive_bytes(lib.lib_dir)
    # from now on nothing is left behind in the first place
    assert lib.conn().execute("PRAGMA secure_delete").fetchone()[0] == 1


def test_hide_left_half_done_is_finished_on_open(base, env):  # noqa: F811
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    vault.ensure_schema(lib.conn())
    stray = os.path.join(env, "Pictures", "stray.jpg")
    with open(stray, "wb") as f:
        f.write(b"x" * 5000)
    lib.conn().execute("INSERT INTO vault_wipe(path, at) VALUES ('Pictures/stray.jpg', 'now')")
    lib.conn().commit()
    assert vault.finish_wipes(lib) == 1 and not os.path.exists(stray)


def test_favorites_rank_first_and_low_priority_last(base):  # noqa: F811
    ids = _ids(base)
    lake = sorted(p for p in ids if "Lake Trip" in p)
    fav, low = ids[lake[0]], ids[lake[-1]]
    assert _post(base, "/api/priority", {"ids": [fav], "level": "favorite"})[0] == 200
    assert _post(base, "/api/priority", {"ids": [low], "level": "low"})[0] == 200
    assert _post(base, "/api/priority", {"ids": [fav], "level": "best"})[0] == 400

    r = json.loads(call(base, "/api/photos?q=lake&limit=50")[1])
    order = [i["id"] for i in r["items"]]
    assert order[0] == fav and order[-1] == low and r["items"][0]["priority"] == 1
    # browsing (no words) stays in date order
    plain = [i["id"] for i in json.loads(call(base, "/api/photos?folder=Pictures/2005%20Lake%20Trip&order=asc")[1])["items"]]
    assert plain == sorted(plain, key=lambda i: [ids[p] for p in lake].index(i))
    # "favorites" in the search box, and the sidebar filter
    r = json.loads(call(base, "/api/photos?q=favorites")[1])
    assert [i["id"] for i in r["items"]] == [fav] and r["chips"][0]["type"] == "priority"
    assert [i["id"] for i in json.loads(call(base, "/api/photos?priority=low")[1])["items"]] == [low]
    f = json.loads(call(base, "/api/facets")[1])
    assert f["priority"] == {"favorite": 1, "low": 1}

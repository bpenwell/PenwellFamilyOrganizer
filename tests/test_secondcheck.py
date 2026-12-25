"""Manage › Check a second copy: every file read on both drives, nothing changed, and a copy that lacks anything never passes."""
import json
import os
import shutil
import sqlite3
import unicodedata

import pytest

from familyphotos import copycheck, drives, labels, secondcheck

from .messy_drive import files_only, fingerprint
from .test_app import call
from .test_labels import lib  # noqa: F401  (fixture)


def at(root, rel):
    return os.path.join(root, *rel.split("/"))


def write(root, rel, data):
    os.makedirs(os.path.dirname(at(root, rel)), exist_ok=True)
    with open(at(root, rel), "wb") as f:
        f.write(data)


def damage(path, where=None):
    """One byte in the middle: the same size, and the same first and last 64 KB."""
    t = os.stat(path)
    with open(path, "r+b") as f:
        f.seek(t.st_size // 2 if where is None else where)
        b = f.read(1)
        f.seek(-1, os.SEEK_CUR)
        f.write(bytes([b[0] ^ 1]))
    os.utime(path, ns=(t.st_atime_ns, t.st_mtime_ns))


def copy_by_hand(lib, dest):  # noqa: F811
    """The whole drive with the app's own folder. The app is still busy with its small databases, so those aren't copied as files:
    they come and go. The catalog goes along whole, the way it is after the app was closed."""
    shutil.copytree(lib.drive_root, dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.sqlite", "*.sqlite-*", "*.tmp"))
    out = sqlite3.connect(os.path.join(dest, drives.LIB_DIR, "catalog.sqlite"))
    lib.conn().backup(out)
    out.close()


@pytest.fixture()
def pair(lib):  # noqa: F811
    """The drive, and a copy of it made by hand (with File Explorer: the app's own folder came along)."""
    root = lib.drive_root
    write(root, "Papers/taxes 2009.pdf", b"numbers" * 40000)
    write(root, "Papers/empty.txt", b"")
    copy_by_hand(lib, lib.gift)
    lib.copy = lib.gift
    return lib


def target(lib, root=None):  # noqa: F811
    return next(t for t in secondcheck.targets(lib.state.lib) if t["root"] == (root or lib.gift))


def check(lib, how="new", folder="", state="done"):  # noqa: F811
    job = secondcheck.Check(lib.state.lib, target(lib), folder, how)
    job._run()
    assert job.ctl.state == state, job.status()
    return (secondcheck.last(lib.state.lib) or {}).get("result")


def listed(lib, kind):  # noqa: F811
    return [f["path"] for f in secondcheck.names(lib.state.lib, kind)["files"]]


def a_photo(lib, n=0):  # noqa: F811
    return lib.conn().execute("SELECT id, path FROM photos WHERE kind='photo' AND status='ok' AND path LIKE '%.jpg' ORDER BY id LIMIT 1 OFFSET ?", (n,)).fetchone()


def both(lib):  # noqa: F811
    return files_only(fingerprint(lib.drive_root)), files_only(fingerprint(lib.gift))


# ------------------------------------------------------------------ passing, and what covers a photo
def test_a_whole_copy_passes_and_nothing_is_changed(pair):
    before = both(pair)
    r = check(pair)
    assert r["passed"] and r["ok"] == r["files"] > 5 and not r["dates"]
    assert both(pair) == before
    ids = {x[0] for x in pair.conn().execute("SELECT id FROM photos WHERE status!='missing'")}
    assert copycheck.covered(pair.state.lib) == ids
    assert copycheck.last_check(pair.state.lib)["how"] == "checked"
    # a photo that comes later isn't covered, and only that one
    pid = a_photo(pair)["id"]
    pair.conn().execute("INSERT INTO photos (path, folder, filename, kind, status, ext, size, mtime, quick_hash) VALUES ('new.jpg','','new.jpg','photo','ok','.jpg',5,1,'x')")
    pair.conn().commit()
    assert copycheck.look(pair.state.lib, ids)["uncovered"] == 0
    assert copycheck.look(pair.state.lib, [pid, max(ids) + 1])["uncovered"] == 1


def test_renamed_moved_and_differently_written_names_count_as_there(pair):
    p = a_photo(pair)["path"]
    os.makedirs(at(pair.gift, "Elsewhere"))
    os.rename(at(pair.gift, p), at(pair.gift, "Elsewhere/renamed.jpg"))
    write(pair.drive_root, unicodedata.normalize("NFC", "Papers/caf\u00e9.txt"), b"menu")
    write(pair.gift, unicodedata.normalize("NFD", "Papers/caf\u00e9.TXT"), b"menu")
    write(pair.gift, "Only there.txt", b"extra")
    r = check(pair)
    assert r["passed"], r
    assert r["extra"] == 1 and listed(pair, "extra") == ["Only there.txt"]


def test_a_copy_inside_a_folder(pair):
    os.makedirs(at(pair.gift, "Old PC"))
    for name in os.listdir(pair.gift):
        if name != "Old PC":
            os.rename(at(pair.gift, name), at(pair.gift, f"Old PC/{name}"))
    assert target(pair)["guess"] == "Old PC"
    assert check(pair, folder="Old PC")["passed"]


def test_an_unrelated_drive_is_not_recognised(lib):  # noqa: F811
    write(lib.gift, "Music/song.mp3", b"la la la")
    assert target(lib)["guess"] is None
    assert not check(lib)["passed"]


# ------------------------------------------------------------------ never passing
def test_missing_damaged_and_unreadable_files_never_pass(pair, monkeypatch):
    gone, hurt, shut = (a_photo(pair, n) for n in range(3))
    os.remove(at(pair.gift, gone["path"]))
    write(pair.drive_root, "Papers/big.bin", os.urandom(400_000))
    shutil.copy2(at(pair.drive_root, "Papers/big.bin"), at(pair.gift, "Papers/big.bin"))
    damage(at(pair.gift, "Papers/big.bin"))
    damage(at(pair.gift, hurt["path"]), os.path.getsize(at(pair.gift, hurt["path"])) - 40)
    real = secondcheck.Check._digest

    def digest(self, table, row, count=False):
        if table == "there" and row["path"] == shut["path"]:
            raise OSError(5, "Input/output error")
        return real(self, table, row, count)

    monkeypatch.setattr(secondcheck.Check, "_digest", digest)
    r = check(pair)
    assert not r["passed"]
    assert listed(pair, "missing") == [gone["path"]]
    assert sorted(listed(pair, "differ")) == sorted(["Papers/big.bin", hurt["path"]])
    assert listed(pair, "unread") == [shut["path"]]
    left = {x["id"] for x in (gone, hurt, shut)}
    assert not copycheck.covered(pair.state.lib) & left and copycheck.covered(pair.state.lib)


def test_a_damaged_file_here_is_not_called_fine(pair, monkeypatch):
    p = a_photo(pair)["path"]
    real = secondcheck.Check._digest

    def digest(self, table, row, count=False):
        if table == "here" and row["path"] == p:
            raise OSError(5, "Input/output error")
        return real(self, table, row, count)

    monkeypatch.setattr(secondcheck.Check, "_digest", digest)
    r = check(pair)
    assert not r["passed"] and listed(pair, "unread") == [p]


def test_a_date_saved_on_one_side_is_the_same_picture(pair):
    import piexif

    p = a_photo(pair)
    exif = piexif.dump({"0th": {piexif.ImageIFD.DateTime: b"1999:05:06 12:00:00"}})
    piexif.insert(exif, at(pair.drive_root, p["path"]))
    r = check(pair)
    assert r["passed"] and r["dates"] == 1 and listed(pair, "dates") == [p["path"]]
    damage(at(pair.gift, p["path"]), os.path.getsize(at(pair.gift, p["path"])) - 40)  # ...but not when the picture itself differs
    r = check(pair)
    assert not r["passed"] and listed(pair, "differ") == [p["path"]]


def test_a_file_that_changes_while_it_is_read_is_left_open(pair, monkeypatch):
    p = a_photo(pair)["path"]
    real = secondcheck.clone._forget_cached

    def touched(path):
        real(path)
        if path == at(pair.drive_root, p):
            os.utime(path, (1, 1))

    monkeypatch.setattr(secondcheck.clone, "_forget_cached", touched)
    r = check(pair)
    assert not r["passed"] and listed(pair, "changed") == [p]


# ------------------------------------------------------------------ stopping, going on, unplugging
def test_stopped_and_gone_on_with_reads_the_rest_only(pair, monkeypatch):
    real, read = secondcheck.Check._read_here, []

    def some(self, r, count=True):
        if len(read) == 4 and not self.stop.is_set():
            self.stop.set()
        read.append(r["path"])
        return real(self, r, count)

    monkeypatch.setattr(secondcheck.Check, "_read_here", some)
    assert check(pair, state="stopped") is None
    done = set(read[:4])
    read.clear()
    read.extend([""] * 9)  # no second stop
    r = check(pair, how="again")
    assert r["passed"] and not done & set(read)


def test_an_unplugged_drive_never_passes(pair, monkeypatch):
    real, n = secondcheck.Check._digest, []

    def digest(self, table, row, count=False):
        n.append(1)
        if len(n) == 5:
            shutil.move(pair.gift, pair.gift + "-away")
        return real(self, table, row, count)

    monkeypatch.setattr(secondcheck.Check, "_digest", digest)
    job = secondcheck.Check(pair.state.lib, target(pair))
    job._run()
    assert job.ctl.state == "failed" and "unplugged" in job.ctl.detail and not job.error_id
    assert secondcheck.last(pair.state.lib)["result"] is None and not copycheck.covered(pair.state.lib)
    shutil.move(pair.gift + "-away", pair.gift)
    monkeypatch.setattr(secondcheck.Check, "_digest", real)
    assert check(pair, how="again")["passed"]


def test_checking_again_sees_what_changed_on_the_copy(pair):
    assert check(pair)["passed"]
    p = a_photo(pair)["path"]
    os.remove(at(pair.gift, p))
    r = check(pair, how="again")
    assert not r["passed"] and listed(pair, "missing") == [p]


# ------------------------------------------------------------------ copying over what's missing
def test_missing_files_are_copied_over_and_nothing_else_is_touched(pair):
    gone, hurt = a_photo(pair, 0)["path"], a_photo(pair, 1)["path"]
    os.remove(at(pair.gift, gone))
    shutil.rmtree(at(pair.gift, "Papers"))
    damage(at(pair.gift, hurt), os.path.getsize(at(pair.gift, hurt)) - 40)
    check(pair)
    here, there = both(pair)
    r = check(pair, how="fill")
    assert r["missing"] == 0 and listed(pair, "differ") == [hurt]
    here2, there2 = both(pair)
    assert here2 == here and all(there2[k] == v for k, v in there.items())
    for p in (gone, "Papers/taxes 2009.pdf"):
        assert open(at(pair.gift, p), "rb").read() == open(at(pair.drive_root, p), "rb").read()
    assert not [f for _, _, fs in os.walk(pair.gift) for f in fs if f.endswith(secondcheck.clone.PART)]


def test_a_file_that_appeared_meanwhile_is_never_overwritten(pair):
    p = a_photo(pair)["path"]
    os.remove(at(pair.gift, p))
    check(pair)
    write(pair.gift, p, b"somebody put this here")
    r = check(pair, how="fill")
    assert open(at(pair.gift, p), "rb").read() == b"somebody put this here"
    assert not r["passed"] and listed(pair, "differ") == [p]


# ------------------------------------------------------------------ what isn't said, and what isn't believed
def test_private_folders_are_a_number(pair):
    write(pair.drive_root, "Secret/letter.txt", b"dear")
    pair.state.lib.meta_set(labels.KEY, json.dumps({"Secret": "private"}))
    assert labels.private_check(pair.state.lib)("Secret/letter.txt")
    r = check(pair)
    assert not r["passed"] and r["missing"] == 1 and r["private"] == {"missing": 1}
    assert listed(pair, "missing") == []


def test_the_list_forgets_a_hidden_photo(pair):
    check(pair)
    p = a_photo(pair)["path"]
    db = secondcheck._db_path(pair.state.lib)
    name = p.rpartition("/")[2].encode()
    assert name in open(db, "rb").read()
    others = [x for x in sqlite3.connect(db).execute("SELECT path FROM here WHERE path LIKE ?", (f"%{name.decode()}",))]
    secondcheck.forget(pair.state.lib, {x for (x,) in others})
    assert name not in open(db, "rb").read() and name.lower() not in open(db, "rb").read()


def test_a_check_copied_along_with_the_drive_counts_for_nothing_there(pair, monkeypatch):
    check(pair)
    monkeypatch.setattr(copycheck, "open_drive", lambda: {"volume_id": "ANOTHER"})
    assert secondcheck.last(pair.state.lib) is None and not copycheck.covered(pair.state.lib)


def test_the_same_disk_is_no_second_copy(pair, monkeypatch):
    monkeypatch.setattr(drives, "disk_number", lambda root: (7, 1))
    assert "same disk" in target(pair)["cant"]
    st, raw, _ = call(pair.url, "/api/second-copy/check", {"volume_id": target(pair)["volume_id"]})
    assert st == 409 and b"same disk" in raw


# ------------------------------------------------------------------ over the wire
def test_the_page_can_run_it(pair):
    os.remove(at(pair.gift, a_photo(pair)["path"]))
    vid = target(pair)["volume_id"]
    st, raw, _ = call(pair.url, "/api/second-copy/check", {"volume_id": vid, "folder": "../x"})
    assert st == 400
    st, raw, _ = call(pair.url, "/api/second-copy/check", {"volume_id": vid, "root": pair.gift, "folder": ""})
    assert st == 200, raw
    pair.state.checking_copy.thread.join(60)
    st, raw, _ = call(pair.url, "/api/second-copy")
    d = json.loads(raw)
    assert d["last"]["result"]["missing"] == 1 and d["job"]["state"] == "done"
    st, raw, _ = call(pair.url, "/api/second-copy/files?kind=missing")
    assert json.loads(raw)["total"] == 1
    assert call(pair.url, "/api/second-copy/check", {"volume_id": vid, "how": "fill"})[0] == 400  # not without a yes
    assert call(pair.url, "/api/second-copy/check", {"volume_id": vid, "how": "fill", "confirm": True})[0] == 200
    pair.state.checking_copy.thread.join(60)
    assert secondcheck.last(pair.state.lib)["result"]["passed"]

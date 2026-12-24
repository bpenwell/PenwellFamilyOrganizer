"""Import from phone when things go wrong (server side): connections that die, closed tabs, Stop, a photo drive that is
full or pulled out, a card pulled out halfway. Nothing is lost, nothing comes in twice, and the reason is in plain words."""
import json
import os
import shutil
import socket
import threading
import time
from collections import namedtuple

import pytest

from familyphotos import diag, phones

from .test_app import env, scan  # noqa: F401
from .test_phones import IPHONE, _files, _import, _photo_bytes, _req, _source, setup, wifi  # noqa: F401

Usage = namedtuple("Usage", "total used free")


def _wait(what, secs=6.0):
    end = time.time() + secs
    while time.time() < end:
        if what():
            return True
        time.sleep(0.03)
    return False


def _begin(rx, name, size, data, offset=0):
    """Start an upload and leave it hanging after `data`."""
    s = socket.create_connection((rx.ip, rx.port), timeout=10)
    s.sendall((f"POST /{rx.token}/upload?name={name}&size={size}&offset={offset} HTTP/1.1\r\nHost: {rx.ip}:{rx.port}\r\n"
               f"User-Agent: {IPHONE}\r\nContent-Length: {size - offset}\r\n\r\n").encode() + data)
    return s


def _up(rx, name, data, offset=0):
    st, raw = _req(rx, "POST", f"/{rx.token}/upload?name={name}&size={len(data)}&offset={offset}", data[offset:])
    return st, json.loads(raw)


def _say(rx, sid="s1", **kw):
    st, raw = _req(rx, "POST", f"/{rx.token}/state", json.dumps({"session": sid, **kw}))
    assert st == 200
    return json.loads(raw)


def _staged(rx):
    return os.listdir(rx.staging) if os.path.isdir(rx.staging) else []


def test_a_dead_connection_is_taken_over_and_every_byte_that_came_is_kept(wifi, tmp_path):  # noqa: F811
    """Wi-Fi gone without a goodbye: this side still waits on the old connection when the phone comes back."""
    lib, rx = wifi
    rx.STALLED = 0.5
    data = os.urandom(300_000)
    dead = _begin(rx, "IMG_1.MOV", len(data), data[:100_001])
    assert _wait(lambda: any(a["done"] == 100_001 for a in rx.active.values()))  # not only whole megabytes
    st, r = _up(rx, "IMG_1.MOV", data)
    assert st == 409 and r["busy"]  # maybe still sending: ask again in a moment
    time.sleep(0.6)
    st, r = _up(rx, "IMG_1.MOV", data)
    assert st == 409 and r["offset"] == 100_001 and "busy" not in r
    st, r = _up(rx, "IMG_1.MOV", data, 100_001)
    assert st == 200, r
    with open(lib.abs_path(r["path"]), "rb") as f:
        assert f.read() == data
    assert rx.added == 1 and not rx.active
    dead.close()
    # Finish doesn't wait long for a phone that went silent halfway
    rx.LAST_FILE = 1
    silent = _begin(rx, "IMG_2.MOV", 900_000, b"x" * 1000)
    assert _wait(lambda: rx.active)
    t = time.time()
    rx.stop("finished")
    assert time.time() - t < 6 and not _staged(rx)
    silent.close()


def test_the_same_photo_after_the_page_was_reloaded_or_from_another_phone_comes_in_once(wifi, tmp_path):  # noqa: F811
    lib, rx = wifi
    data = _photo_bytes(tmp_path)
    assert _up(rx, "IMG_5000.JPG", data)[1]["outcome"] == "added"
    q = f"/{rx.token}/upload?name=image.jpg&size={len(data)}&offset=0"
    assert json.loads(_req(rx, "POST", q, data, {"User-Agent": "Mozilla/5.0 (Linux; Android 14)"})[1])["outcome"] == "dupe"
    rx.stop("closed")
    # scanned again before the library read the new photo, and the phone gives it another date
    rx2 = phones.WifiReceiver(lib, "From phones").start()
    try:
        st, raw = _req(rx2, "POST", f"/{rx2.token}/upload?name=IMG_5000.JPG&size={len(data)}&modified=1746515289000&offset=0", data)
        assert st == 200 and json.loads(raw)["outcome"] == "dupe"
    finally:
        rx2.stop("closed")
    assert _files(lib.drive_root, "From phones") == {"iPhone/2025-05/IMG_5000.JPG"}


def test_a_page_closed_halfway_is_replaced_by_the_new_one(wifi):  # noqa: F811
    lib, rx = wifi
    _say(rx, "old", phase="sending", total=9, sent=2)
    rx.phones["old"]["at"] -= rx.PHONE_STALE + 5
    assert [p["session"] for p in rx.status()["phones"]] == ["old"]  # maybe only asleep
    _say(rx, "new", phase="choosing")
    assert [p["session"] for p in rx._busy_phones(time.time())] == ["new"]
    _say(rx, "new", phase="finished")
    t = time.time() + rx.PAGE_GONE + 1
    assert rx._background_over(t)  # the old one doesn't keep the computer waiting


def test_stopped_with_photos_left_is_kept_apart_from_done(wifi):  # noqa: F811
    lib, rx = wifi
    _say(rx, phase="sending", total=9, sent=2)
    _say(rx, phase="stopped", sent=3, unsent=6)
    p = rx.status()["phones"][0]
    assert (p["phase"], p["sent"], p["unsent"], p["total"], p["stale"]) == ("stopped", 3, 6, 9, False)
    t = time.time()
    with rx.lock:
        assert not rx._busy_phones(t)
    assert not rx._background_over(t) and rx._background_over(t + rx.BACKGROUND_IDLE + 1)  # it may send the rest


@pytest.mark.parametrize("how", ["bar", "app"])
def test_stop_on_the_computer_is_heard_by_the_phone_and_leaves_nothing_behind(wifi, how):  # noqa: F811
    lib, rx = wifi
    _say(rx, phase="sending", total=3)
    size = 5_000_000
    s = _begin(rx, "IMG_2.MOV", size, b"x" * 200_000)
    assert _wait(lambda: rx.active)
    threading.Thread(target=rx.ctl.cancel if how == "bar" else lambda: rx.stop("closed", wait=False)).start()
    assert _wait(lambda: rx.stop_event.is_set())
    head = s.recv(65536).decode()
    assert " 503 " in head and "stopped receiving" in (head + s.recv(65536).decode())
    s.close()
    assert _say(rx)["on"] is False  # and its page hears it before the address is gone
    assert _wait(lambda: rx.ctl.finished_at is not None, 8)
    assert not os.path.exists(os.path.join(lib.drive_root, "From phones", phones.STAGING))
    assert not rx.active
    with pytest.raises(OSError):
        _say(rx)


def test_uploads_work_with_many_files_open(wifi):  # noqa: F811
    lib, rx = wifi
    held = []
    try:
        while not held or (os.name != "nt" and held[-1].fileno() < 1100):
            held.append(open(os.devnull, "rb"))
        assert _up(rx, "IMG_3.JPG", b"\xff" * 500_000)[0] == 200
    except OSError as e:
        pytest.skip(f"this computer allows too few open files: {e}")
    finally:
        for f in held:
            f.close()


def test_an_error_answer_arrives_although_the_file_was_not_read(wifi):  # noqa: F811
    lib, rx = wifi
    data = b"\xff" * 3_000_000
    rx.closing = True
    st, r = _up(rx, "IMG_3.JPG", data)
    assert st == 503 and "stopped receiving" in r["error"]
    assert _req(rx, "POST", f"/{rx.token}/check", b"[]")[0] == 503
    rx.closing = False
    assert _up(rx, "IMG_3.EXE", data)[0] == 415


def test_a_full_drive_is_said_once_in_plain_words_and_clears_by_itself(wifi, monkeypatch):  # noqa: F811
    lib, rx = wifi
    real = shutil.disk_usage
    monkeypatch.setattr(phones.shutil, "disk_usage", lambda p: Usage(10 ** 12, 10 ** 12, 1000))
    for i in range(3):
        st, r = _up(rx, f"IMG_{i}.JPG", b"\xff" * 5000)
        assert st == 507 and r["all"] is True and "full" in r["error"] and r["error_id"]
    w = rx.status()
    assert w["trouble"]["code"] == "full" and len(w["errors"]) == 1  # not one for every photo
    assert _say(rx)["trouble"]["code"] == "full"
    # room for small ones only: just the big file is refused
    monkeypatch.setattr(phones.shutil, "disk_usage", lambda p: Usage(10 ** 12, 10 ** 12, phones.SPARE_BYTES + 6000))
    st, r = _up(rx, "IMG_8.MOV", b"\xff" * 9000)
    assert st == 507 and "all" not in r and "for this file" in r["error"]
    assert _up(rx, "IMG_9.JPG", b"\xff" * 5000)[0] == 200
    monkeypatch.setattr(phones.shutil, "disk_usage", real)
    assert _wait(lambda: rx.trouble is None)


def test_the_drive_fills_up_or_fails_in_the_middle_of_a_file(wifi, monkeypatch):  # noqa: F811
    import errno

    lib, rx = wifi
    boom = [OSError(errno.ENOSPC, "No space left on device")]

    class Bad:
        def __init__(self, f):
            self.f = f

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.f.close()

        def write(self, b):
            raise boom[0]

    monkeypatch.setattr(phones, "open", lambda p, m="r", *a: Bad(open(p, m, *a)) if m == "ab" else open(p, m, *a), raising=False)
    st, r = _up(rx, "IMG_1.JPG", b"\xff" * 5000)
    assert st == 507 and "enough room" in r["error"] and not _staged(rx)
    boom[0] = OSError(errno.EIO, "Input/output error")
    st, r = _up(rx, "IMG_1.JPG", b"\xff" * 5000)
    assert st == 500 and "still on the phone" in r["error"] and r["error_id"]
    for e in rx.status()["errors"]:
        assert "Error" not in e["error"] and "Errno" not in e["error"]
    assert "Input/output error" in [e for e in diag.errors() if e["id"] == r["error_id"]][0]["message"]


@pytest.mark.skipif(os.name == "nt", reason="Windows can't move a folder with open files; the next test covers it there")
def test_photo_drive_pulled_out_in_the_middle_of_a_file(wifi):  # noqa: F811
    lib, rx = wifi
    data = os.urandom(400_000)
    s = _begin(rx, "IMG_4.MOV", len(data), data[:100_000])
    assert _wait(lambda: any(a["done"] == 100_000 for a in rx.active.values()))
    away = lib.drive_root + "-away"
    os.rename(lib.drive_root, away)
    try:
        s.sendall(data[100_000:])
        got = b""
        while b"}" not in got:
            got += s.recv(65536)
        assert b" 507 " in got and b"isn't connected" in got
        s.close()
        st, r = _up(rx, "IMG_5.JPG", b"\xff" * 5000)
        assert st == 507 and r["all"] and r["code"] == "gone"
        st, raw = _req(rx, "POST", f"/{rx.token}/check", json.dumps([{"name": "IMG_5.JPG", "size": 5000}]))
        assert st in (200, 507) and b"Error" not in raw
        assert not os.path.exists(lib.drive_root)  # nothing was written where the drive used to be
        assert [e["error"] for e in rx.status()["errors"]] == [phones.DRIVE_TROUBLE["gone"]]
    finally:
        shutil.rmtree(lib.drive_root, ignore_errors=True)
        os.rename(away, lib.drive_root)
    assert _wait(lambda: rx.trouble is None)
    assert _up(rx, "IMG_5.JPG", b"\xff" * 5000)[0] == 200


def test_photo_drive_that_stops_answering_in_the_middle_of_a_file(wifi, monkeypatch):  # noqa: F811
    """What Windows does when the drive goes: open files fail, and the folders are no longer there."""
    lib, rx = wifi
    gone = [False]
    isdir, usage = os.path.isdir, shutil.disk_usage
    away = lambda p: gone[0] and str(p).startswith(lib.drive_root)  # noqa: E731

    class Pulled:
        def __init__(self, f):
            self.f = f

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.f.close()

        def write(self, b):
            if gone[0]:
                raise OSError(22, "Invalid argument")
            return self.f.write(b)

        def __getattr__(self, name):
            return getattr(self.f, name)

    def no_usage(p):
        if away(p):
            raise FileNotFoundError(2, "The system cannot find the path specified")
        return usage(p)

    monkeypatch.setattr(phones, "open", lambda p, m="r", *a: Pulled(open(p, m, *a)) if m == "ab" else open(p, m, *a), raising=False)
    monkeypatch.setattr(phones.os.path, "isdir", lambda p: not away(p) and isdir(p))
    monkeypatch.setattr(phones.shutil, "disk_usage", no_usage)
    data = os.urandom(400_000)
    s = _begin(rx, "IMG_4.MOV", len(data), data[:100_000])
    assert _wait(lambda: any(a["done"] == 100_000 for a in rx.active.values()))
    gone[0] = True
    s.sendall(data[100_000:])
    got = b""
    while b"}" not in got:
        got += s.recv(65536)
    s.close()
    assert b" 507 " in got and b"isn't connected" in got
    assert [e["error"] for e in rx.status()["errors"]] == [phones.DRIVE_TROUBLE["gone"]]
    gone[0] = False
    assert _wait(lambda: rx.trouble is None)
    assert _up(rx, "IMG_5.JPG", b"\xff" * 5000)[0] == 200


def test_a_drive_that_cant_be_written_to(wifi, monkeypatch):  # noqa: F811
    lib, rx = wifi

    def no(*a, **k):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(phones, "open", no, raising=False)
    st, r = _up(rx, "IMG_5.JPG", b"\xff" * 5000)
    assert st == 507 and r["code"] == "locked" and "write-protected" in r["error"]
    monkeypatch.setattr(phones, "open", open, raising=False)


def test_a_catalog_that_cant_be_written_doesnt_fail_a_saved_photo(wifi, monkeypatch, tmp_path):  # noqa: F811
    lib, rx = wifi

    def locked(*a):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(phones, "remember", locked)
    st, r = _up(rx, "IMG_5000.JPG", _photo_bytes(tmp_path))
    assert st == 200 and r["outcome"] == "added" and rx.added == 1 and rx.unscanned == 1


def test_empty_and_huge_files_are_refused_with_a_reason(wifi):  # noqa: F811
    lib, rx = wifi
    st, r = _up(rx, "IMG_0.JPG", b"")
    assert st == 400 and "empty" in r["error"]
    st, raw = _req(rx, "POST", f"/{rx.token}/upload?name=IMG_0.MOV&size={phones.MAX_UPLOAD + 1}&offset=0", b"")
    assert st == 413 and b"too big" in raw


# ------------------------------------------------------------------ memory card
class _Break:
    """A card reader that runs `at` before the n-th file."""

    def __init__(self, src, n, at):
        self.src, self.n, self.at = src, n, at

    def __getattr__(self, k):
        return getattr(self.src, k)

    def fetch(self, items, staging, job):
        def some():
            for i, it in enumerate(items):
                if i == self.n:
                    self.at(job)
                yield it
        yield from self.src.fetch(some(), staging, job)


def _new(lib, src):
    items = src.list_items()
    phones.classify(lib, src.device_key, items, src.fingerprint)
    return [i for i in items if i.status == "new"]


def _go(lib, src):
    imp = phones.Importer(lib, src, _new(lib, src), "From phones", "Card").start()
    imp.thread.join(60)
    assert not imp.thread.is_alive()
    return imp.status()


def test_card_pulled_out_then_import_again_copies_the_rest(setup):  # noqa: F811
    lib, card = setup
    src = _source(lib)
    dcim = os.path.join(card, "DCIM")
    st = _go(lib, _Break(src, 2, lambda job: os.rename(dcim, dcim + "-out")))
    assert st["phase"] == "failed" and st["added"] == 2
    assert len(st["errors"]) == 1, st["errors"]  # one message, not one for every photo left
    assert "taken out" in st["errors"][0]["error"] and "2 are left" in st["errors"][0]["error"]
    assert not os.path.exists(os.path.join(lib.drive_root, "From phones", phones.STAGING))
    os.rename(dcim + "-out", dcim)
    imp = _import(lib, src)
    assert imp.status()["phase"] == "done" and imp.status()["added"] == 2
    assert _files(lib.drive_root, "From phones") == {"Card/2024-07/IMG_0001.JPG", "Card/2024-07/IMG_0001.MOV", "Card/2024-07/IMG_0001.AAE",
                                                     "Card/2024-08/IMG_0002.JPG", "Card/2024-08/IMG_0003.MOV"}
    assert not _new(lib, src)


def test_a_live_photo_cut_in_two_gets_its_clip_with_the_next_import(setup):  # noqa: F811
    lib, card = setup
    src = _source(lib)
    d = os.path.join(card, "DCIM", "100APPLE")
    os.utime(os.path.join(d, "IMG_0001.MOV"), (1_500_000_000,) * 2)  # another month: it still belongs with its photo
    st = _go(lib, _Break(src, 1, lambda job: job.cancel()))
    assert _files(lib.drive_root, "From phones") == {"Card/2024-07/IMG_0001.JPG"} and st["added"] == 1
    scan(lib)
    assert {i.name for i in _new(lib, src)} == {"IMG_0001.MOV", "IMG_0001.AAE", "IMG_0002.JPG", "IMG_0003.MOV"}
    _import(lib, src)
    assert {"Card/2024-07/IMG_0001.MOV", "Card/2024-07/IMG_0001.AAE"} <= _files(lib.drive_root, "From phones")
    scan(lib)
    c = lib.conn()
    assert [tuple(r) for r in c.execute("SELECT filename, live FROM photos WHERE path LIKE 'From phones/%IMG_0001%'")] == [("IMG_0001.JPG", 1)]
    assert not _new(lib, src)


def test_stop_halfway_then_import_again_copies_the_rest(setup):  # noqa: F811
    lib, card = setup
    src = _source(lib)
    st = _go(lib, _Break(src, 3, lambda job: job.cancel()))
    assert st["phase"] == "stopped" and not st["errors"]
    before = _files(lib.drive_root, "From phones")
    assert len(before) == 3
    assert _import(lib, src).status()["added"] == 2
    after = _files(lib.drive_root, "From phones")
    assert len(after) == 5 and set(before) < set(after)


def test_photo_drive_full_or_gone_during_a_card_import(setup, monkeypatch):  # noqa: F811
    lib, card = setup
    src = _source(lib)
    why = []
    real = phones.drive_trouble
    monkeypatch.setattr(phones, "drive_trouble", lambda lib, d: why[0] if why else real(lib, d))

    def fill(job):
        why.append("full")
        monkeypatch.setattr(phones.Placer, "place", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left on device")))

    st = _go(lib, _Break(src, 1, fill))
    assert st["phase"] == "failed" and st["added"] == 1
    assert [e["error"] for e in st["errors"]] == [phones.DRIVE_TROUBLE["full"] + " 3 are left to copy."]


def test_an_unexpected_problem_is_said_in_plain_words(setup):  # noqa: F811
    lib, card = setup

    def boom(job):
        raise RuntimeError("secret internals")

    st = _go(lib, _Break(_source(lib), 1, boom))
    assert st["phase"] == "failed" and st["error_id"]
    assert "Press Import again" in st["errors"][0]["error"] and "secret" not in json.dumps(st["errors"])


# ------------------------------------------------------------------ saved means saved
def test_a_file_the_drive_kept_wrongly_isnt_called_saved(wifi, monkeypatch):  # noqa: F811
    """Every file is read back whole: one wrong byte in the middle, where the quick fingerprint doesn't look."""
    lib, rx = wifi
    data = os.urandom(600_000)
    real = phones._uncached

    def rot(path):
        with open(path, "r+b") as f:
            f.seek(300_000)
            f.write(bytes([data[300_000] ^ 0xFF]))

    monkeypatch.setattr(phones, "_uncached", rot)
    st, raw = _up(rx, "IMG_7.JPG", data)
    assert st == 500 and "didn't save correctly" in raw["error"] and rx.added == 0
    on_drive = [f for _, _, fs in os.walk(lib.abs_path("From phones")) for f in fs]
    assert "IMG_7.JPG" not in on_drive
    monkeypatch.setattr(phones, "_uncached", real)
    st, raw = _up(rx, "IMG_7.JPG", data)  # the phone sends it again
    assert st == 200 and raw["outcome"] == "added" and rx.added == 1
    with open(lib.abs_path(raw["path"]), "rb") as f:
        assert f.read() == data


def _said(rx, name, size):
    st, raw = _req(rx, "POST", f"/{rx.token}/check", json.dumps([{"name": name, "size": size}]))
    assert st == 200, raw
    return json.loads(raw)["files"][0]


def test_already_here_means_the_file_is_on_the_drive(wifi):  # noqa: F811
    from familyphotos import lineage

    lib, rx = wifi
    data = os.urandom(5000)
    path = _up(rx, "IMG_8.JPG", data)[1]["path"]
    f = _said(rx, "IMG_8.JPG", 5000)
    assert f["have"] and not f["removed"]
    # sorted into another folder under another name: still here
    scan(lib)
    c = lib.conn()
    pid = c.execute("SELECT id FROM photos WHERE path=?", (path,)).fetchone()[0]
    new = "Sorted/2024 IMG_8.JPG"
    os.makedirs(lib.abs_path("Sorted"))
    lineage.record(lib, pid, "move", new)
    os.rename(lib.abs_path(path), lib.abs_path(new))
    c.execute("UPDATE photos SET path=?, folder='Sorted', filename='2024 IMG_8.JPG' WHERE id=?", (new, pid))
    c.commit()
    f = _said(rx, "IMG_8.JPG", 5000)
    assert f["have"] and not f["removed"]
    # gone from the drive without the app: the phone sends it again, and it's saved again
    os.remove(lib.abs_path(new))
    assert not _said(rx, "IMG_8.JPG", 5000)["have"]
    r = _up(rx, "IMG_8.JPG", data)[1]
    assert r["outcome"] == "added" and os.path.isfile(lib.abs_path(r["path"]))


def test_photos_deleted_in_the_app_are_left_out_but_never_called_here(wifi):  # noqa: F811
    from familyphotos import lineage

    lib, rx = wifi
    data = os.urandom(5000)
    path = _up(rx, "IMG_9.JPG", data)[1]["path"]
    scan(lib)
    c = lib.conn()
    pid = c.execute("SELECT id FROM photos WHERE path=?", (path,)).fetchone()[0]
    lineage.record(lib, pid, "delete", "")
    os.remove(lib.abs_path(path))
    c.execute("DELETE FROM photos WHERE id=?", (pid,))
    c.commit()
    f = _said(rx, "IMG_9.JPG", 5000)
    assert f["have"] and f["removed"]
    rx._hashes.clear()  # a later import, and the phone gives it another name
    rx.placers.clear()
    r = _up(rx, "image.jpg", data)[1]
    assert r == {"outcome": "dupe", "removed": True} and rx.status()["removed"] == 1 and rx.dupes == 0


def test_a_missing_photo_counts_as_perhaps_hidden_while_hidden_photos_are_locked(wifi, monkeypatch):  # noqa: F811
    lib, rx = wifi
    path = _up(rx, "IMG_10.JPG", os.urandom(5000))[1]["path"]
    os.remove(lib.abs_path(path))
    monkeypatch.setattr("familyphotos.vault.entry_count", lambda lib: 3)
    monkeypatch.setattr("familyphotos.vault.SESSION.get", lambda lib: None)
    f = _said(rx, "IMG_10.JPG", 5000)
    assert f["have"] and f["removed"]

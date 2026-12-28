"""Photos that are on the drive aren't sent again: the list phones get is made from the drive (knownsums.py), a phone's sign-in goes with the drive
(phonelogins.py), and so does the name it looks for (homename.py)."""
import hashlib
import os
import socket
import struct
import threading

import pytest

from familyphotos import homename, immich, jobs, knownsums, lineage, phonelogins, phones
from familyphotos.catalog import Library

from .test_app import env, scan  # noqa: F401
from .test_immich import Phone, _sum
from .test_localsend import _photos
from .test_phones import setup, wifi  # noqa: F401

LAKE = "Pictures/2005 Lake Trip/DSC0001.jpg"


@pytest.fixture()
def computer(wifi, tmp_path, monkeypatch):  # noqa: F811
    """`computer("b")`: the same drive on another computer, with its import on."""
    lib, first = wifi
    on = [first]

    def use(name, listing=True):
        on[-1].stop("closed", wait=False)
        monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / f"computer-{name}"))
        rx = phones.WifiReceiver(Library(lib.drive_root, lib.lib_dir), "From phones", ip="127.0.0.1").start()
        on.append(rx)
        if listing:
            rx.list_known = lambda asked: _listed(lib)
        rx.use_immich()
        return rx

    yield use
    on[-1].stop("closed", wait=False)


def _listed(lib):
    job = knownsums.Listing(lib).look()
    job.join(30)
    assert job.folded.is_set()
    return job


def _abs(lib, rel):
    return lib.abs_path(rel)


def _again(rx, phone):
    """The same phone, still with its key, at another computer."""
    p = Phone(rx)
    p.key, p.here = phone.key, phone.here
    return p


def test_a_phone_hears_of_every_photo_on_the_drive_before_it_sends(wifi, computer):  # noqa: F811
    lib, _ = wifi
    phone = Phone(computer("a"))
    assert phone.sign_in()[0] == 201
    phone.sync()
    assert _sum(_abs(lib, LAKE)) in phone.here, "nobody ever sent this one"
    assert all(immich.uuid.UUID(i) for i in phone.here.values())
    assert phone.sync() == ["SyncCompleteV1"]


def test_another_computer_knows_the_phone_and_what_it_sent(wifi, computer, tmp_path):  # noqa: F811
    lib, _ = wifi
    a = computer("a")
    phone = Phone(a)
    a.immich.rename("", "Mom")
    st, me = phone.sign_in()
    phone.sync()
    files = _photos(tmp_path, 3)
    assert {phone.send(f)[0] for f in files} == {201}
    phone.sync()
    ids = dict(phone.here)
    scan(lib)

    b = computer("b")
    phone = _again(b, phone)
    st, user = phone.ask("GET", "/api/users/me")
    assert st == 200 and user["id"] == me["userId"] and user["name"] == "Mom's phone", "signed in, and the same account"
    assert phone.sync() == ["SyncResetV1"]  # what it noted at the other computer starts over ...
    phone.sync()
    assert phone.here == ids, "... and is the same again, with the same ids"
    assert phone.sync() == ["SyncCompleteV1"]

    phone = _again(computer("a"), phone)  # and back
    assert phone.sync() == ["SyncResetV1"]
    phone.sync()
    assert phone.here == ids


def test_a_reset_that_was_cut_off_is_said_again(wifi, computer):  # noqa: F811
    phone = Phone(computer("a"))
    phone.sign_in()
    phone.sync()
    phone = _again(computer("b"), phone)
    for _ in range(2):  # the answer got lost
        assert [x["type"] for x in phone.ask("POST", "/api/sync/stream", {"types": ["AssetsV2"]})[1]] == ["SyncResetV1"]
    assert phone.sync() == ["SyncResetV1"] and phone.sync()[-1] == "SyncCompleteV1"


def test_a_removed_phone_is_out_on_every_computer(wifi, computer):  # noqa: F811
    phone = Phone(computer("a"))
    phone.sign_in()
    phone.sync()
    b = computer("b")
    phone = _again(b, phone)
    assert phone.ask("GET", "/api/users/me")[0] == 200
    b.immich.remove(b.immich.status()["phones"][0]["id"])
    assert phone.ask("GET", "/api/users/me")[0] == 401
    phone = _again(computer("a"), phone)
    assert phone.ask("GET", "/api/users/me")[0] == 401


def test_the_drive_never_has_a_key_that_lets_somebody_in(wifi, computer):  # noqa: F811
    lib, _ = wifi
    phone = Phone(computer("a"))
    phone.sign_in()
    phone.sync()
    row = dict(lib.conn().execute("SELECT * FROM phone_logins").fetchone())
    assert phone.key not in str(row) and row["key"] == immich.Seen._print(phone.key)


def test_deleted_photos_leave_the_list_and_are_never_called_here(wifi, computer):  # noqa: F811
    lib, _ = wifi
    s = _sum(_abs(lib, LAKE))
    phone = Phone(computer("a"))
    phone.sign_in()
    phone.sync()
    assert s in phone.here
    c = lib.conn()
    for r in c.execute("SELECT path FROM photos WHERE sha1=(SELECT sha1 FROM photos WHERE path=?)", (LAKE,)).fetchall():
        os.remove(_abs(lib, r[0]))  # by another program: the catalog doesn't know yet
    rx = computer("a")
    assert rx.immich.seen.find(rx.immich.lib_id, s) is None
    pid = c.execute("SELECT id FROM photos WHERE path='Pictures/Maine/IMG_1001.jpg'").fetchone()[0]
    c.execute("INSERT INTO phone_sums VALUES (?, ?, '2000-01-01T00:00:00')", (pid, "ab" * 20))  # about a photo that had this number before
    c.commit()
    knownsums.fold(lib, rx.immich.seen, rx.immich.lib_id)
    assert rx.immich.seen.find(rx.immich.lib_id, knownsums._b64("ab" * 20)) is None


def test_an_unplugged_drive_empties_nothing(wifi, computer, monkeypatch):  # noqa: F811
    lib, _ = wifi
    rx = computer("a", listing=False)
    _listed(lib)
    im = rx.immich
    had = len(im.seen.after(im.lib_id, 0))
    assert had
    monkeypatch.setattr(knownsums, "_here", lambda lib, going: iter(()))
    monkeypatch.setattr(knownsums.os.path, "isdir", lambda p: False)
    knownsums.fold(lib, im.seen, im.lib_id)
    assert len(im.seen.after(im.lib_id, 0)) == had


@pytest.fixture()
def older(wifi, monkeypatch):  # noqa: F811
    """A library from before fingerprints: ten photos a phone may have, one for each day, the newest last. None is more than 1,000 bytes."""
    lib, _ = wifi
    c = lib.conn()
    knownsums.ensure_schema(c, lib.db_path)
    assert c.execute("SELECT COUNT(*) FROM photos WHERE kind='photo' AND status='ok' AND sha1 IS NULL").fetchone()[0] == 0, "the scan does it by the way"
    os.makedirs(lib.abs_path("Phone"))
    c.execute("UPDATE photos SET taken_at='1999-01-01T00:00:00'")
    rows = []
    for i in range(10):
        rel, data = f"Phone/{i}.jpg", b"%d" % i * (900 + i)
        with open(lib.abs_path(rel), "wb") as f:
            f.write(data)
        c.execute("INSERT INTO photos (path, folder, filename, ext, kind, size, quick_hash, status, taken_at, added_at, camera_make)"
                  " VALUES (?, 'Phone', ?, '.jpg', 'photo', ?, ?, 'ok', ?, '2026-01-01', 'Apple')", (rel, f"{i}.jpg", len(data), f"q{i}", f"2015-01-{i + 1:02d}T12:00:00"))
        rows.append((rel, len(data)))
    c.commit()
    monkeypatch.setattr(knownsums, "FIRST", 1500)
    monkeypatch.setattr(knownsums, "FURTHEST", 6000)
    job = _listed(lib)
    yield lib, rows, job
    job.ctl.halt()
    job.join(10)


def _known(lib):
    return sorted(int(r[0][6:-4]) for r in lib.conn().execute("SELECT path FROM photos WHERE path LIKE 'Phone/%' AND sha1 IS NOT NULL"))


def test_nothing_is_read_until_a_phone_sends_what_is_here(older):
    lib, rows, job = older
    assert _known(lib) == [] and not job.skipping() and "phonesums" not in {j["key"] for j in jobs.all_status() if j["state"] == "working"}


def test_it_reads_ahead_of_the_phone_and_further_each_time(older):
    lib, rows, job = older
    job.ahead("mom", *rows[9])
    job.join(10)
    assert _known(lib) == [7, 8, 9] or _known(lib) == [8, 9], "only the next ones, however many there are"
    assert job.skipping()
    first = _known(lib)
    job.ahead("mom", *rows[9])  # one that was on its way already says nothing new
    job.join(10)
    assert _known(lib) == first
    job.ahead("mom", *rows[first[0] - 1])
    job.join(10)
    assert len(_known(lib)) >= len(first) + 3, "twice as far"
    path = lib.abs_path(rows[8][0])
    assert lib.conn().execute("SELECT sha1 FROM photos WHERE path=?", (rows[8][0],)).fetchone()[0] == hashlib.sha1(open(path, "rb").read()).hexdigest()


def test_it_only_reads_what_a_phone_may_have(older):
    lib, rows, job = older
    c = lib.conn()
    c.execute("UPDATE photos SET camera_make='Canon' WHERE path='Phone/8.jpg'")
    c.execute("UPDATE photos SET taken_at='1985-01-01T00:00:00' WHERE path='Phone/7.jpg'")
    c.execute("INSERT INTO phone_sums SELECT id, ?, '2026-01-02' FROM photos WHERE path='Phone/6.jpg'", ("ab" * 20,))  # a phone sent that one already
    c.commit()
    job.ahead("mom", *rows[9])
    job.join(10)
    assert 5 in _known(lib) and not {6, 7, 8} & set(_known(lib))


def test_a_photo_that_is_another_file_says_nothing_about_the_ones_beside_it(older):
    lib, rows, job = older
    job.ahead("mom", rows[9][0], rows[9][1] + 1)  # an iPhone photo a cable had turned into a JPG
    job.ahead("mom", "Phone/nowhere.jpg", 5)
    job.join(10)
    assert _known(lib) == []


def test_it_goes_where_the_phone_is(older, monkeypatch):
    """The phone was quicker: what it has passed isn't read any more."""
    lib, rows, job = older
    gate, began, real = threading.Event(), threading.Event(), knownsums.of_file
    monkeypatch.setattr(knownsums, "of_file", lambda path, going=lambda: True: (began.set(), gate.wait(10), real(path, going))[2])
    monkeypatch.setattr(knownsums, "FIRST", 10 ** 6)
    monkeypatch.setattr(knownsums.drives, "spins", lambda root: True)
    job.ahead("mom", *rows[9])
    assert began.wait(10)
    job.been["mom"] = rows[9][0], "2015-01-08T00:00:00", 1500  # (as if only that far had been asked for)
    job.ahead("mom", *rows[3])
    gate.set()
    job.join(10)
    assert {0, 1, 2, 3} <= set(_known(lib)) and not {5, 6} & set(_known(lib))


def test_a_phone_is_told_while_it_sends_and_skips_the_rest(wifi, computer, monkeypatch):  # noqa: F811
    """The whole way: it sends its newest photo, which is here, and hears of the next ones before it gets to them."""
    lib, _ = wifi
    c = lib.conn()
    paths = [r[0] for r in c.execute("SELECT path FROM photos WHERE kind='photo' AND status='ok' AND ext='.jpg' GROUP BY quick_hash ORDER BY path LIMIT 5")]
    c.execute("UPDATE photos SET sha1=NULL, taken_at='1999-01-01T00:00:00'")
    c.executemany("UPDATE photos SET taken_at=?, camera_make='Apple' WHERE path=?", [(f"2015-01-{20 - i}T00:00:00", p) for i, p in enumerate(paths)])
    c.commit()
    rx = computer("a")
    phone = Phone(rx)
    phone.sign_in()
    phone.sync()
    assert not phone.here and not rx.immich.status()["skipping"]
    assert phone.send(_abs(lib, paths[0]))[1]["status"] == "duplicate"
    rx.listing.join(10)
    assert rx.immich.status()["skipping"]
    phone.sync()
    assert {_sum(_abs(lib, p)) for p in paths} <= set(phone.here)


def test_a_photo_the_app_changed_is_still_the_one_on_the_phone(wifi, computer):  # noqa: F811
    lib, _ = wifi
    c = lib.conn()
    was = _sum(_abs(lib, LAKE))
    pid = c.execute("SELECT id FROM photos WHERE path=?", (LAKE,)).fetchone()[0]
    c.execute("UPDATE photos SET sha1=NULL WHERE id=?", (pid,))
    lineage.record(lib, pid, "move")  # sorted before anybody knew its fingerprint
    c.execute("UPDATE photos SET sha1=? WHERE id=?", (knownsums.of_file(_abs(lib, LAKE)), pid))
    c.commit()
    lineage.record(lib, pid, "date-write")
    with open(_abs(lib, LAKE), "ab") as f:
        f.write(b"changed")
    c.execute("UPDATE photos SET sha1=NULL, size=? WHERE id=?", (os.path.getsize(_abs(lib, LAKE)), pid))
    c.commit()
    rx = computer("a")
    find = rx.immich.seen.find
    assert find(rx.immich.lib_id, was)


def test_a_different_file_of_a_photo_here_is_sent_once_only(wifi, computer, monkeypatch, tmp_path):  # noqa: F811
    """An iPhone photo a cable had turned into a JPG: only recognised once it arrived. The next computer knows it."""
    lib, _ = wifi
    phone = Phone(computer("a"))
    phone.sign_in()
    phone.sync()
    monkeypatch.setattr(phones.Placer, "place", lambda self, staged, item, expect_size=None: (os.remove(staged), {"outcome": "dupe", "path": LAKE})[1])
    f = _photos(tmp_path, 1)[0]
    assert phone.send(f)[1]["status"] == "duplicate"
    phone = _again(computer("b"), phone)
    phone.sync(), phone.sync()
    assert _sum(f) in phone.here


def test_stop_means_stop_until_the_next_import(older):
    lib, rows, job = older
    job.busy = lambda: True
    job.ahead("mom", *rows[9])
    jobs.get("phonesums").cancel()
    job.join(10)
    job.ahead("mom", *rows[5])
    assert not job.reader.is_alive() and job.state == "stopped" and _known(lib) == [] and not job.skipping()


def test_the_name_is_the_drives_own_and_lets_the_phone_in(wifi, computer):  # noqa: F811
    a = computer("a").immich.name_host
    rx = computer("b")
    assert rx.immich.name_host == a and a.startswith("handdown-") and a.endswith(".local")
    phone = Phone(rx)
    phone.sign_in()
    host = {"Host": f"{a}:{rx.immich.port}"}
    assert phone.ask("GET", "/api/users/me", headers=host)[0] == 200
    assert rx.immich.status()["phones"][0]["state"] == "here", "it isn't told to sign in again because of another address"
    assert phone.ask("GET", "/api/users/me", headers={"Host": f"other.local:{rx.immich.port}"})[0] == 404


def _ask(name, kind=1, klass=1):
    return struct.pack("!HHHHHH", 7, 0, 1, 0, 0, 0) + homename._labels(name) + struct.pack("!HH", kind, klass)


def test_only_its_own_name_is_answered():
    n = homename.HomeName.__new__(homename.HomeName)
    n.name, n.ip, n.port = "handdown-ab2c.local", "192.168.1.20", 5353
    data, to = n.reply(_ask("HandDown-ab2c.local"), ("192.168.1.9", 5353))
    assert to == ("224.0.0.251", 5353) and socket.inet_aton("192.168.1.20") in data and data[:2] == b"\0\0"
    assert n.reply(_ask("handdown-ab2c.local", 28, 0x8001), ("192.168.1.9", 5353))[1] == ("192.168.1.9", 5353)
    data, to = n.reply(_ask("handdown-ab2c.local"), ("192.168.1.9", 40000))
    assert to[1] == 40000 and data[:2] == struct.pack("!H", 7) and data[4:6] == b"\0\1"
    assert n.reply(_ask("printer.local"), ("192.168.1.9", 5353)) is None
    for broken in (b"", b"\0" * 5, _ask("a.local")[:-3], struct.pack("!HHHHHH", 0, 0, 1, 0, 0, 0) + b"\xc0\x0c", homename.answer(n.name, n.ip)):
        assert n.reply(broken, ("192.168.1.9", 5353)) is None


def test_the_code_on_the_computer_tries_the_name_first(wifi, computer, monkeypatch):  # noqa: F811
    rx = computer("a")
    page = phones.login_page(rx, rx.immich.password)
    assert "no-cors" not in page, "the name isn't answered here"
    monkeypatch.setattr(rx.immich, "naming", type("N", (), {"stop": lambda self: None})())
    page = phones.login_page(rx, rx.immich.password)
    assert f"http://{rx.immich.name_host}:{rx.immich.port}" in page and f">http://127.0.0.1:{rx.immich.port}<" in page


def test_a_copy_for_family_has_nobody_signed_in(wifi, computer):  # noqa: F811
    import inspect

    from familyphotos import clone

    assert '"phone_logins"' in inspect.getsource(clone.Cloner._catalog)
    assert phonelogins.came_from_another(wifi[0], computer("a").immich.seen, "nobody") is False


def _at_once(fn, n=8):
    gate, wrong = threading.Barrier(n), []

    def go():
        gate.wait()
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            wrong.append(e)

    ts = [threading.Thread(target=go) for _ in range(n)]
    [t.start() for t in ts], [t.join() for t in ts]
    return wrong


def test_the_list_of_an_older_version_can_be_opened_twice_at_once(tmp_path, monkeypatch):
    """The import and the job that fills the list both open it when the app starts after the update."""
    import sqlite3

    for i in range(15):
        d = tmp_path / str(i)
        d.mkdir()
        monkeypatch.setenv("FAMILYPHOTOS_DATA", str(d))
        c = sqlite3.connect(d / "immich.sqlite")
        c.execute("CREATE TABLE sums (n INTEGER PRIMARY KEY AUTOINCREMENT, lib TEXT NOT NULL, sha1 TEXT NOT NULL, id TEXT NOT NULL, kind TEXT, taken TEXT, at TEXT, UNIQUE(lib, sha1))")
        c.execute("INSERT INTO sums(lib, sha1, id) VALUES ('l', 's', 'old-id')")
        c.commit(), c.close()
        assert not _at_once(lambda: immich.Seen().close())
        s = immich.Seen()
        s.on_drive("l", [("s", "photo", None)])
        assert s.find("l", "s") == "old-id"
        s.close()


def test_the_columns_for_people_can_be_added_twice_at_once(tmp_path):
    import sqlite3

    from familyphotos import bestshot

    def add(path):
        c = sqlite3.connect(path, timeout=20)
        try:
            bestshot.ensure_schema(c)
            c.commit()
        finally:
            c.close()

    for i in range(15):
        path = tmp_path / f"{i}.sqlite"
        c = sqlite3.connect(path)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("CREATE TABLE people_hint (photo_id INTEGER PRIMARY KEY, faces INTEGER, checked_at TEXT)")
        c.commit(), c.close()
        assert not _at_once(lambda: add(path))

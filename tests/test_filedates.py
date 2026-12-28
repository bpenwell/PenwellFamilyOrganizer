"""The date inside a photo or video goes before the import's day and its folder's name: while importing (filing.py, phones.py) and for
photos that are in the library already (filedates.py)."""
import os
import shutil
import struct
import subprocess
from datetime import datetime, timezone

import pytest
from PIL import Image

from familyphotos import filedates, metadata, phones

from .test_app import call, env  # noqa: F401  (fixture and helper)
from .test_filing import _photo, _start, _state, _until
from .test_immich import Phone
from .test_phones import _files, _get, base, setup, wifi  # noqa: F401  (fixtures and helpers)

DAY = "2014:06:02 10:00:00"
TAKEN = "2014-06-02T10:00:00"


def _jpg(path, look, main=None, sub=None):
    ex = Image.Exif()
    for k, v in (main or {}).items():
        ex[k] = v
    for k, v in (sub or {}).items():
        ex.get_ifd(0x8769)[k] = v
    Image.effect_noise((640, 480), look).convert("RGB").save(path, "JPEG", exif=ex)
    return str(path)


def _box(name, *parts):
    body = b"".join(parts)
    return struct.pack(">I4s", len(body) + 8, name) + body


def _mov(path, exported=datetime(2026, 12, 20, tzinfo=timezone.utc), filmed="2014-06-02T10:00:00-0500", fill=b"x"):
    """A video as an iPhone writes it: the day it was exported in one place, the day it was filmed in another."""
    secs = int((exported - datetime(1904, 1, 1, tzinfo=timezone.utc)).total_seconds())
    key, text = b"com.apple.quicktime.creationdate", filmed.encode()
    meta = _box(b"meta", _box(b"hdlr", b"\0" * 24), _box(b"keys", struct.pack(">II", 0, 1), _box(b"mdta", key)),
                _box(b"ilst", _box(struct.pack(">I", 1), _box(b"data", struct.pack(">II", 1, 0), text))))
    with open(path, "wb") as f:
        f.write(_box(b"ftyp", b"qt  \0\0\0\0qt  ") + _box(b"mdat", fill * 20000)
                + _box(b"moov", _box(b"mvhd", struct.pack(">IIIII", 0, secs, secs, 600, 600), b"\0" * 80), meta))
    return str(path)


def test_a_video_has_the_day_it_was_filmed_not_the_day_it_was_exported(tmp_path):
    p = _mov(tmp_path / "IMG_1.MOV")
    assert metadata.mp4_creation_time(p)[:10] == "2026-12-20"
    md = metadata.read_metadata(p, "IMG_1.MOV")
    assert (md["taken_at"], md["date_source"]) == (TAKEN, "video")
    assert metadata.quicktime_date(_mov(tmp_path / "b.MOV", filmed="2014")) is None  # a year alone isn't a date
    with open(p, "rb") as f:
        whole = f.read()
    for n in range(0, len(whole), 997):  # cut off anywhere: no date, and no error
        (tmp_path / "cut.MOV").write_bytes(whole[:n])
        metadata.read_metadata(str(tmp_path / "cut.MOV"), "cut.MOV")


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_video_other_programs_saved_keeps_it_too(tmp_path):
    p = str(tmp_path / "a.mov")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=64x64:d=1", "-metadata", "com.apple.quicktime.creationdate=2014-06-02T10:00:00-0500",
                    "-metadata", "creation_time=2026-12-20T10:00:00Z", "-movflags", "use_metadata_tags", p], check=True)
    assert metadata.read_metadata(p, "a.mov")["taken_at"] == TAKEN


def test_a_photo_the_reader_cannot_open_still_has_its_date(tmp_path):
    ex = Image.Exif()
    ex[271], ex[272] = "Apple", "iPhone 17"
    ex.get_ifd(0x8769)[36867] = DAY
    p = tmp_path / "IMG_2.HEIC"
    p.write_bytes(b"\0\0\0\x18ftypheic" + b"?" * 500 + ex.tobytes() + b"?" * 5000)
    md = metadata.read_metadata(str(p), "IMG_2.HEIC")
    assert md["error"] and (md["taken_at"], md["date_source"], md["camera_model"]) == (TAKEN, "exif", "iPhone 17")


def test_a_file_is_read_by_the_name_it_will_have(tmp_path):
    p = _jpg(tmp_path / "up-123", 10, {271: "Apple"}, {36867: DAY})  # an import's own name for it, without an ending
    assert metadata.read_metadata(p, "IMG_3.JPG")["taken_at"] == TAKEN


def test_the_earliest_date_of_the_phone_counts():
    new, old = "2026-12-20T10:00:00.000Z", "2014-06-02T10:00:00.000Z"
    assert phones.first_date(new, old) == old and phones.first_date(old, new) == old
    assert phones.first_date(new, "1970-01-01T00:00:00.000Z") == new and phones.first_date(None, new) == new and phones.first_date(None, "") is None


def _today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def test_immich_photos_get_the_date_in_the_file_not_the_phones(base, tmp_path):  # noqa: F811
    """A new phone: its list of files has today for every photo."""
    url, lib = base
    rx = _start(url)
    rx.use_immich()
    p = Phone(rx)
    assert p.sign_in()[0] == 201
    sent = {
        "Camera.JPG": _jpg(tmp_path / "Camera.JPG", 10, {271: "Apple", 272: "iPhone 5"}, {36867: DAY}),
        "Edited.JPG": _jpg(tmp_path / "Edited.JPG", 20, {305: "17.1", 306: DAY}),
        "Scan.JPG": _jpg(tmp_path / "Scan.JPG", 30, {305: "EPSON Scan"}, {36867: DAY}),
        "Reset.JPG": _jpg(tmp_path / "Reset.JPG", 40, {271: "Canon"}, {36867: "1980:01:01 00:00:00"}),
        "None.JPG": _jpg(tmp_path / "None.JPG", 50),
        "Film.MOV": _mov(tmp_path / "Film.MOV"),
    }
    for path in sent.values():
        assert p.send(path, fileCreatedAt=_today(), fileModifiedAt=_today())[0] == 201
    first = {r[0].rpartition("/")[2]: r[0].split("/")[2] for r in lib.conn().execute("SELECT path FROM phone_imports WHERE outcome='added'")}
    this_month = datetime.now().strftime("%Y-%m")
    assert first == {"Camera.JPG": "2014-06", "Edited.JPG": "2014-06", "Scan.JPG": "2014-06", "Film.MOV": "2014-06", "Reset.JPG": this_month, "None.JPG": this_month}
    _until(lambda: rx.in_library == len(sent) and not rx.scanning_now)
    got = {n: (_photo(lib, n)["taken_at"][:10], _photo(lib, n)["date_source"]) for n in sent}
    today = datetime.now().date().isoformat()
    assert got == {"Camera.JPG": ("2014-06-02", "exif"), "Edited.JPG": ("2014-06-02", "phone"), "Scan.JPG": ("2014-06-02", "suspect"),
                   "Film.MOV": ("2014-06-02", "video"), "None.JPG": (today, "file"), "Reset.JPG": (today, "file")}
    assert _files(lib.drive_root, "Photos") >= {"2014/June/Camera.JPG", "2014/June/Edited.JPG", "2014/June/Film.MOV"}


def _wrong(lib, tmp_path, monkeypatch):
    """Photos an older version put under this month."""
    c = lib.conn()
    month = datetime.now().strftime("%Y-%m")
    folder = f"Photos/Date unknown/{month}"
    os.makedirs(lib.abs_path(folder))
    _jpg(lib.abs_path(f"{folder}/Camera.JPG"), 10, {271: "Apple", 272: "iPhone 5"}, {36867: DAY})
    _jpg(lib.abs_path(f"{folder}/Edited.JPG"), 20, {306: DAY})
    _jpg(lib.abs_path(f"{folder}/Mine.JPG"), 30, {271: "Apple"}, {36867: DAY})
    _jpg(lib.abs_path(f"{folder}/None.JPG"), 40)
    _mov(lib.abs_path(f"{folder}/Film.MOV"))
    os.makedirs(lib.abs_path("Pictures/1985 Christmas"))
    _jpg(lib.abs_path("Pictures/1985 Christmas/Print.JPG"), 50, {305: "EPSON Scan"}, {36867: DAY})
    _jpg(lib.abs_path("Pictures/1985 Christmas/Real.JPG"), 60, {271: "Canon"}, {36867: DAY})
    from .test_app import scan

    scan(lib)
    phones.ensure_schema(c, lib.db_path)
    now = datetime.now().isoformat(timespec="seconds")
    for n in ("Camera.JPG", "Edited.JPG", "None.JPG", "Film.MOV"):
        c.execute("INSERT INTO phone_imports(device, item_key, name, size, path, outcome, at) VALUES ('wifi:iPhone',?,?,1,?,'added',?)", (n, n, f"{folder}/{n}", now))
    c.execute("UPDATE photos SET taken_at=?, date_source='file' WHERE filename IN ('Camera.JPG','Edited.JPG','None.JPG')", (now,))
    c.execute("UPDATE photos SET taken_at=?, date_source='video' WHERE filename='Film.MOV'", (now,))
    c.execute("UPDATE photos SET taken_at='1999-01-01T12:00:00', date_source='user' WHERE filename='Mine.JPG'")
    c.execute("UPDATE photos SET taken_at='1985-01-01T00:00:00', date_source='folder' WHERE filename='Real.JPG'")
    c.commit()
    return now, folder


def _check(url):
    assert call(url, "/api/file-dates/scan", {})[0] == 200
    _until(lambda: _get(url, "/api/file-dates")["job"]["state"] == "done")
    return _get(url, "/api/file-dates")


def _bytes(lib):
    return sorted(open(os.path.join(d, f), "rb").read() for d, _, fs in os.walk(lib.drive_root) if "_PhotoLibrary" not in d for f in fs)


def test_photos_in_the_library_get_the_date_in_their_file_and_back(base, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import copycheck

    monkeypatch.setattr(copycheck, "ASK", False)
    url, lib = base
    was, folder = _wrong(lib, tmp_path, monkeypatch)
    files = _bytes(lib)
    before = [tuple(r) for r in lib.conn().execute("SELECT id, taken_at, date_source FROM photos ORDER BY id")]
    assert _get(url, "/api/file-dates")["to_check"] >= 5
    r = _check(url)
    assert [tuple(x) for x in lib.conn().execute("SELECT id, taken_at, date_source FROM photos ORDER BY id")] == before  # looking changes nothing
    ours = {x["filename"]: x["sure"] for x in r["photos"]}
    assert ours == {"Camera.JPG": True, "Edited.JPG": True, "Film.MOV": True, "Real.JPG": True}  # not the scanned print, nor the date set by hand
    assert r["waiting"] == r["sure"] == 4 and r["to_check"] == 0 and _get(url, "/api/manage")["file_dates"] == 4
    st, raw, _ = call(url, "/api/file-dates/use", {"all_sure": True})
    assert st == 200, raw
    for n, source in (("Camera.JPG", "exif"), ("Edited.JPG", "user"), ("Film.MOV", "video"), ("Real.JPG", "exif")):
        assert (_photo(lib, n)["taken_at"], _photo(lib, n)["date_source"]) == (TAKEN, source), n
    assert _photo(lib, "Mine.JPG")["taken_at"][:4] == "1999" and _photo(lib, "Print.JPG")["taken_at"][:4] == "1985"
    _until(lambda: _files(lib.drive_root, "Photos") >= {"2014/June/Camera.JPG", "2014/June/Edited.JPG", "2014/June/Film.MOV"})
    _until(lambda: not (_state().reorganizing and _state().reorganizing.running()))
    assert _bytes(lib) == files  # moved, never changed
    e = {n: _photo(lib, n)["event_id"] for n in ("Camera.JPG", "None.JPG")}
    assert e["Camera.JPG"] != e["None.JPG"]  # what came in on one day isn't one event any more
    r = _get(url, "/api/file-dates")
    assert r["waiting"] == 0 and r["used"] == 4
    assert call(url, "/api/file-dates/undo", {"all": True})[0] == 200
    assert (_photo(lib, "Camera.JPG")["taken_at"], _photo(lib, "Film.MOV")["date_source"]) == (was, "video")
    assert _get(url, "/api/file-dates")["waiting"] == 4
    _until(lambda: not (_state().reorganizing and _state().reorganizing.running()))


def test_keep_the_old_date_and_a_date_changed_since(base, tmp_path, monkeypatch):  # noqa: F811
    url, lib = base
    _wrong(lib, tmp_path, monkeypatch)
    r = _check(url)
    pid = {x["filename"]: x["id"] for x in r["photos"]}
    assert call(url, "/api/file-dates/no", {"ids": [pid["Real.JPG"]]})[0] == 200
    assert _check(url)["waiting"] == 3  # not offered again
    assert call(url, "/api/file-dates/use", {"ids": [pid["Camera.JPG"]]})[0] == 200
    lib.conn().execute("UPDATE photos SET taken_at='2001-01-01T12:00:00', date_source='user' WHERE id=?", (pid["Camera.JPG"],))
    lib.conn().commit()
    assert filedates.undo(lib) == [] and _photo(lib, "Camera.JPG")["taken_at"][:4] == "2001"

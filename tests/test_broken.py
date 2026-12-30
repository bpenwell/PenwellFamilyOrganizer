"""Damaged videos are no copies of each other: they are in no duplicate set, and on a list of their own."""
import json
import os
import shutil
import struct

import pytest

from familyphotos import broken, dupes, posters, scanner
from familyphotos import server as srv_mod

from .test_app import call, env, lib, scan, server  # noqa: F401  (fixtures)


@pytest.fixture()
def damaged(env):
    ff = scanner.find_ffmpeg()
    if not ff:
        pytest.skip("no ffmpeg here")
    at = os.path.join(env, "Old videos")
    os.makedirs(os.path.join(at, "Good"))
    from familyphotos import jobs

    jobs.run_small([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=duration=2:size=160x120:rate=10", "-pix_fmt", "yuv420p", os.path.join(at, "Good", "MOV1.mp4")], 60)
    jobs.run_small([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=duration=2", os.path.join(at, "sound only.mp4")], 60)
    shutil.copy(os.path.join(at, "sound only.mp4"), os.path.join(at, "sound only (2).mp4"))
    shutil.copy(os.path.join(at, "Good", "MOV1.mp4"), os.path.join(at, "Good", "MOV1 (2).mp4"))
    for name, data in {
        "MOV1.mp4": b"", "MOV2.mov": b"", "MOV3.avi": bytes(200_000), "MOV4.avi": bytes(200_000),
        "MOV5.wmv": b"no video at all" * 9000, "MOV6.wmv": b"no video at all" * 9000,
        "MOV7.mp4": struct.pack(">I4s", 16, b"ftyp") + b"isom0000" + struct.pack(">I4s", 90_000, b"mdat") + b"\x07" * 50_000,
        "late.avi": bytes(5_000_000) + b"RIFF" + bytes(10),
    }.items():
        with open(os.path.join(at, name), "wb") as f:
            f.write(data)
    return env


WRONG = {"MOV1.mp4": "empty", "MOV2.mov": "empty", "MOV3.avi": "blank", "MOV4.avi": "blank", "MOV5.wmv": "unreadable", "MOV6.wmv": "unreadable",
         "MOV7.mp4": "cut", "late.avi": "unreadable"}


def _said(lib_):
    return {r["path"].removeprefix("Old videos/"): r["broken"] for r in lib_.conn().execute("SELECT path, broken FROM photos WHERE path LIKE 'Old videos/%'")}


def test_the_scan_says_what_is_wrong_and_duplicates_leave_them_out(damaged, lib):
    scan(lib)
    assert _said(lib) == {**WRONG, "Good/MOV1.mp4": "", "Good/MOV1 (2).mp4": "", "sound only.mp4": "", "sound only (2).mp4": ""}
    videos = [sorted(i["filename"] for i in g["items"]) for g in dupes.find_groups(lib)["groups"] if g["items"][0]["kind"] == "video"]
    assert sorted(videos) == [["MOV1 (2).mp4", "MOV1.mp4"], ["sound only (2).mp4", "sound only.mp4"]]  # real copies are still found
    p = broken.page(lib)
    assert p["total"] == p["files"] == len(WRONG)
    first = next(i for i in p["items"] if i["filename"] == "MOV1.mp4")
    assert first["why"] == "The file is empty" and first["good"]["path"] == "Old videos/Good/MOV1.mp4"
    assert not [i for i in p["items"] if i["filename"] == "MOV5.wmv"][0]["good"]


def test_ones_from_before_are_looked_at_when_the_drive_opens(damaged, lib):
    scan(lib)
    c = lib.conn()
    c.execute("UPDATE photos SET broken=NULL")
    c.execute("CREATE TABLE IF NOT EXISTS poster_failed (photo_id INTEGER PRIMARY KEY, at TEXT)")
    c.execute("INSERT OR REPLACE INTO poster_failed SELECT id, '' FROM photos WHERE path LIKE 'Old videos/%' AND thumb IS NULL")
    c.commit()
    job = posters.Posters(lib).start()
    job.thread.join(120)
    assert job.state == "done" and job.broken == len(WRONG)
    said = _said(lib)
    assert {k: said[k] for k in WRONG} == WRONG and said["sound only.mp4"] == ""
    again = posters.Posters(lib).start()
    again.thread.join(60)
    assert again.total == 0


def test_the_drive_or_a_slow_video_is_never_called_a_damaged_file(tmp_path, monkeypatch):
    p = tmp_path / "a.avi"
    assert broken.look("a.avi", str(p), "video", "ffmpeg") is None  # gone
    p.write_bytes(b"something" * 100)
    assert broken.look("a.avi", str(p), "video", None) is None
    monkeypatch.setattr(broken, "_gives", lambda *a: (_ for _ in ()).throw(TimeoutError("slow")))
    assert broken.look("a.avi", str(p), "video", "ffmpeg") in (None, "")


def test_leave_alone_and_archive(damaged, lib, server):
    d = json.loads(call(server, "/api/drives")[1])["drives"][0]
    scan(lib)
    assert call(server, "/api/open", {"volume_id": d["volume_id"]})[0] == 200
    get = lambda q="": json.loads(call(server, "/api/damaged" + q)[1])  # noqa: E731
    n = len(WRONG)
    ids = get("?all=1")["ids"]
    assert len(ids) == n and json.loads(call(server, "/api/duplicates")[1])["damaged"]["files"] == n
    assert call(server, "/api/damaged/ok", {"ids": []})[0] == 400
    call(server, "/api/damaged/ok", {"ids": ids[:2]})
    assert get()["total"] == n - 2 and get()["left_alone"] == 2 and get("?kept=1")["total"] == 2
    assert all(i["id"] not in ids for g in json.loads(call(server, "/api/duplicates")[1])["groups"] for i in g["items"])
    call(server, "/api/damaged/ok", {"ids": ids[:2], "ok": False})
    assert get()["total"] == n
    st, body, _ = call(server, "/api/delete", {"sets": [{"ids": ids[:3], "keep_id": None}], "action": "archive", "confirm": True})
    assert st == 200, body
    srv_mod.STATE.deleting.thread.join(60)
    assert get()["total"] == n - 3
    there = [r["path"] for r in lib.conn().execute("SELECT path FROM photos WHERE status='archived'")]
    assert len(there) == 3 and all(os.path.isfile(lib.abs_path(x)) for x in there)


def test_a_dvd_is_never_judged_by_one_file(tmp_path):
    """A bought DVD is locked: ffmpeg can't read its videos, and nothing is wrong with them."""
    p = tmp_path / "x.vob"
    p.write_bytes(b"locked" * 9000)
    for rel in ("Our DVD/VIDEO_TS/VTS_01_1.VOB", "Our DVD/VTS_01_1.VOB", "Clips/solo.vob"):
        assert broken.look(rel, str(p), "video", scanner.find_ffmpeg() or "ffmpeg") == ""
    p.write_bytes(b"")
    assert broken.look("Our DVD/VIDEO_TS/VTS_01_1.VOB", str(p), "video", "ffmpeg") == ""
    assert broken.look("Clips/solo.vob", str(p), "video", "ffmpeg") == "empty"

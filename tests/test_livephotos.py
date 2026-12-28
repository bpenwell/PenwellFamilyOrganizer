"""HEIC photos and iPhone Live Photos (livephotos.py): the HEIC and its short .MOV are one photo everywhere."""
import json
import os
import shutil
import subprocess

import pytest
from PIL import Image, ImageDraw

from familyphotos import crop, datefix, drives, lineage, livephotos
from familyphotos.catalog import Library

from .sample_drive import heic
from .test_app import call, env, scan  # noqa: F401  (fixture and helpers)
from .test_archive import _run
from .test_manage import _start, _stop
from .test_vault import PASS, _post, _wait
from .waiting import wait_for

imageio_ffmpeg = pytest.importorskip("imageio_ffmpeg")
FF = imageio_ffmpeg.get_ffmpeg_exe()


def _heic(path, color, date="2022:05:01 10:00:00", fmt="HEIF"):
    if fmt == "HEIF":
        return heic(path, color, date)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    im = Image.new("RGB", (640, 480), color)
    d = ImageDraw.Draw(im)
    for i in range(0, 640, 16):  # some detail, so it isn't "blurry"
        d.line((i, 0, 640 - i, 480), fill=(255, 255, 255), width=2)
    ex = Image.Exif()
    ex[271], ex[272] = "Apple", "iPhone 14"
    ex.get_ifd(0x8769)[36867] = date
    g = ex.get_ifd(0x8825)
    g[1], g[2], g[3], g[4] = "N", (44.0, 23.0, 15.0), "W", (68.0, 12.0, 14.0)
    im.save(path, fmt, exif=ex.tobytes(), quality=85)


def _clip(path, seconds, hevc=True):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    codec = ["-c:v", "libx265", "-tag:v", "hvc1", "-x265-params", "log-level=none"] if hevc else ["-c:v", "libx264"]
    subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size=320x240:rate=10",
                    "-pix_fmt", "yuv420p", *codec, "-f", "mov", path], check=True)


@pytest.fixture()
def phone(env):  # noqa: F811
    """An iPhone folder: a Live Photo with an edit recipe, one saved twice (HEIC + JPG) with its clip, and a
    real video that shares a photo's name."""
    P = os.path.join(env, "iPhone")
    _heic(f"{P}/IMG_0001.HEIC", (200, 60, 40))
    _clip(f"{P}/IMG_0001.MOV", 3)
    with open(f"{P}/IMG_0001.AAE", "w") as f:
        f.write("<plist>edit recipe</plist>")
    _heic(f"{P}/IMG_0002.HEIC", (40, 160, 60), date="2022:05:02 11:00:00")
    _heic(f"{P}/IMG_0002.JPG", (40, 160, 60), date="2022:05:02 11:00:00", fmt="JPEG")
    _clip(f"{P}/IMG_0002.MOV", 2)
    _heic(f"{P}/IMG_0003.JPG", (60, 60, 200), date="2022:05:03 12:00:00", fmt="JPEG")
    _clip(f"{P}/IMG_0003.MOV", 12, hevc=False)  # too long for a Live clip: a video of its own
    return env


@pytest.fixture()
def base(phone, monkeypatch):
    from familyphotos import server as srv_mod

    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    srv_mod.STATE.__init__()
    srv_mod.open_library(d["volume_id"])
    srv, url = _start(srv_mod)
    yield url
    _stop(srv_mod, srv)


def _rows(base):
    from familyphotos import server as srv_mod

    c = srv_mod.STATE.lib.conn()
    return {r["path"]: dict(r) for r in c.execute("SELECT * FROM photos WHERE path LIKE 'iPhone/%'")}


def test_heic_is_read_previewed_and_croppable(base, phone):
    r = _rows(base)["iPhone/IMG_0001.HEIC"]
    assert r["kind"] == "photo" and r["status"] == "ok"
    assert r["taken_at"] == "2022-05-01T10:00:00" and r["date_source"] == "exif" and r["camera_model"] == "iPhone 14"
    assert abs(r["lat"] - 44.3875) < 1e-3 and r["lon"] < 0
    assert r["thumb"] and r["content_key"] and r["dhash"] and r["sharpness"] is not None
    # the browser can't show HEIC: the viewer gets a JPEG
    st, data, h = call(base, f"/media/{r['id']}")
    assert st == 200 and h["Content-Type"] == "image/jpeg" and data[:2] == b"\xff\xd8"
    d = json.loads(call(base, f"/api/photo/{r['id']}")[1])
    assert d["can_crop"]
    from familyphotos import server as srv_mod

    out = crop.apply(srv_mod.STATE.lib, r["id"], [0.1, 0.1, 0.9, 0.9])
    assert out["cropped"]
    with Image.open(os.path.join(phone, "iPhone", "IMG_0001.jpg")) as im:
        assert im.format == "JPEG" and im.size == (out["width"], out["height"]) == (512, 384)


def _files(phone):
    return sorted(os.listdir(os.path.join(phone, "iPhone")))


def test_cropping_a_heic_saves_a_jpg_and_undo_brings_the_heic_back(base, phone):
    P = os.path.join(phone, "iPhone")
    lib, before = _lib(), _files(phone)
    row = _rows(base)["iPhone/IMG_0001.HEIC"]
    pid = row["id"]
    orig = open(f"{P}/IMG_0001.HEIC", "rb").read()
    clip = open(f"{P}/IMG_0001.MOV", "rb").read()
    assert call(base, "/api/stories", {"target": "photo", "key": row["path"], "body": "The red one"})[0] == 200
    lib.set_tag(pid, "People", "Alex", "user", 1.0, "ok")
    lib.conn().commit()
    assert json.loads(call(base, f"/api/photo/{pid}")[1])["crop_makes_jpg"] is True
    st, body, _ = call(base, "/api/crop", {"id": pid, "box": [0.1, 0.1, 0.9, 0.9], "confirm": True})
    r = json.loads(body)
    assert st == 200 and r["filename"] == "IMG_0001.jpg", body

    # same photo in the catalog, under its new name; the Live clip and edit file stay with it
    d = json.loads(call(base, f"/api/photo/{pid}")[1])
    assert (d["path"], d["ext"], d["live"], d["crop_makes_jpg"]) == ("iPhone/IMG_0001.jpg", ".jpg", True, False)
    assert d["taken_at"] == row["taken_at"] and [s["body"] for s in d["stories"]] == ["The red one"]
    assert any(t["name"] == "Alex" for t in d["tags"]) and d["last_crop"]
    assert _files(phone) == sorted(set(before) - {"IMG_0001.HEIC"} | {"IMG_0001.jpg"})
    with Image.open(f"{P}/IMG_0001.jpg") as im:  # the date, camera and place are in the JPG itself
        ex = im.getexif()
        assert ex[272] == "iPhone 14" and ex.get_ifd(0x8769)[36867] == "2022:05:01 10:00:00"
        assert ex.get_ifd(0x8825)[2] == (44.0, 23.0, 15.0)
    # the backup is the untouched HEIC, and lineage knows where the photo came from
    assert open(os.path.join(lib.lib_dir, *r["backup"].split("/")), "rb").read() == orig
    assert lineage.origin(lib, pid)["orig_path"] == "iPhone/IMG_0001.HEIC"
    h = lineage.history(lib, pid)[-1]
    assert (h["reason"], h["from_path"], h["to_path"]) == ("crop", "iPhone/IMG_0001.HEIC", "iPhone/IMG_0001.jpg")
    assert h["content_key_after"] == _rows(base)["iPhone/IMG_0001.jpg"]["content_key"]
    scan(lib)  # nothing is lost, new or found twice
    rows = _rows(base)
    assert rows["iPhone/IMG_0001.jpg"]["id"] == pid and rows["iPhone/IMG_0001.jpg"]["live"] == 1
    assert "iPhone/IMG_0001.HEIC" not in rows and "iPhone/IMG_0001.MOV" not in rows

    # a second change is undone first, then the HEIC itself comes back
    assert call(base, "/api/rotate", {"id": pid, "turns": 1, "confirm": True})[0] == 200
    assert call(base, "/api/crop/undo", {"id": pid})[0] == 200 and "IMG_0001.jpg" in _files(phone)
    st, body, _ = call(base, "/api/crop/undo", {"id": pid})
    assert st == 200 and json.loads(body)["filename"] == "IMG_0001.HEIC", body
    assert _files(phone) == before
    assert open(f"{P}/IMG_0001.HEIC", "rb").read() == orig and open(f"{P}/IMG_0001.MOV", "rb").read() == clip
    row2 = _rows(base)["iPhone/IMG_0001.HEIC"]
    assert row2["id"] == pid and row2["live"] == 1 and (row2["width"], row2["height"]) == (640, 480)
    assert json.loads(call(base, f"/api/photo/{pid}")[1])["stories"]


def test_a_cropped_heic_never_goes_over_another_file(base, phone):
    """IMG_0002 is there twice, as HEIC and as JPG, and shares one clip."""
    P = os.path.join(phone, "iPhone")
    jpg = open(f"{P}/IMG_0002.JPG", "rb").read()
    rows = _rows(base)
    pid, twin = rows["iPhone/IMG_0002.HEIC"]["id"], rows["iPhone/IMG_0002.JPG"]["id"]
    r = crop.apply(_lib(), pid, [0.1, 0.1, 0.9, 0.9])
    assert r["filename"] == "IMG_0002 (1).jpg"
    assert open(f"{P}/IMG_0002.JPG", "rb").read() == jpg
    rows = {x["id"]: x for x in _rows(base).values()}
    assert rows[twin]["live"] == 1 and rows[pid]["live"] == 0  # the clip stays with the copy that has its name
    assert "IMG_0002.MOV" in _files(phone)
    crop.undo(_lib(), pid)
    rows = {x["id"]: x for x in _rows(base).values()}
    assert rows[pid]["path"] == "iPhone/IMG_0002.HEIC" and rows[pid]["live"] == 1
    # its old name was taken meanwhile: the original comes back beside that file, not over it
    crop.apply(_lib(), pid, [0.1, 0.1, 0.9, 0.9])
    with open(f"{P}/IMG_0002.HEIC", "wb") as f:
        f.write(b"someone else's file")
    assert crop.undo(_lib(), pid)["filename"] == "IMG_0002 (1).HEIC"
    assert open(f"{P}/IMG_0002.HEIC", "rb").read() == b"someone else's file"


def test_an_upright_heic_is_turned_and_keeps_its_colours(env):  # noqa: F811
    P = os.path.join(env, "iPhone")
    heic(f"{P}/IMG_0009.HEIC", "upright")
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    r = lib.conn().execute("SELECT * FROM photos WHERE path='iPhone/IMG_0009.HEIC'").fetchone()
    assert (r["width"], r["height"]) == (480, 640) and r["status"] == "ok"
    out = crop.rotate(lib, r["id"], 1)  # red on top becomes red on the right
    assert (out["width"], out["height"], out["filename"]) == (640, 480, "IMG_0009.jpg")
    with Image.open(f"{P}/IMG_0009.jpg") as im:
        assert im.size == (640, 480) and im.getexif().get(0x0112, 1) == 1 and im.info.get("icc_profile")
        left, right = im.convert("RGB").getpixel((20, 240)), im.convert("RGB").getpixel((620, 240))
        assert left[2] > 150 > left[0] and right[0] > 150 > right[2]


def test_nothing_changes_when_the_heic_cant_be_taken_away(base, phone, monkeypatch):
    before = _files(phone)
    pid = _rows(base)["iPhone/IMG_0001.HEIC"]["id"]
    real = os.remove

    def held(p, *a, **k):
        if str(p).endswith("IMG_0001.HEIC") and "backups" not in str(p):
            raise PermissionError("in use")
        return real(p, *a, **k)

    monkeypatch.setattr(os, "remove", held)
    with pytest.raises(crop.CantCrop):
        crop.apply(_lib(), pid, [0.1, 0.1, 0.9, 0.9])
    monkeypatch.undo()
    assert _files(phone) == before and _rows(base)["iPhone/IMG_0001.HEIC"]["id"] == pid
    assert crop.last_crop(_lib(), pid) is None


def test_hiding_a_cropped_heic_leaves_no_backup_behind(base, phone):
    pid = _rows(base)["iPhone/IMG_0001.HEIC"]["id"]
    backup = os.path.join(_lib().lib_dir, *crop.apply(_lib(), pid, [0.1, 0.1, 0.9, 0.9])["backup"].split("/"))
    assert os.path.isfile(backup)
    assert _post(base, "/api/vault/setup", {"passcode": PASS})[0] == 200
    assert _post(base, "/api/vault/hide", {"ids": [pid], "confirm": True})[0] == 200
    assert _wait(base)["done"] == 1
    assert not os.path.exists(backup) and "IMG_0001.jpg" not in _files(phone)


def test_live_clip_is_part_of_the_photo(base, phone):
    rows = _rows(base)
    # the short clips aren't videos of their own; the long one is
    assert "iPhone/IMG_0001.MOV" not in rows and "iPhone/IMG_0002.MOV" not in rows
    assert rows["iPhone/IMG_0003.MOV"]["kind"] == "video"
    assert rows["iPhone/IMG_0001.HEIC"]["live"] == 1
    assert rows["iPhone/IMG_0002.HEIC"]["live"] == 1 and rows["iPhone/IMG_0002.JPG"]["live"] == 1
    assert rows["iPhone/IMG_0003.JPG"]["live"] == 0
    vids = json.loads(call(base, "/api/videos")[1])
    assert not any(v["path"].endswith(("IMG_0001.MOV", "IMG_0002.MOV")) for v in vids["items"])

    pid = rows["iPhone/IMG_0001.HEIC"]["id"]
    d = json.loads(call(base, f"/api/photo/{pid}")[1])
    assert d["live"]
    assert not json.loads(call(base, f"/api/photo/{rows['iPhone/IMG_0003.JPG']['id']}")[1])["live"]
    # the clip plays as a plain H.264 MP4 (the iPhone's HEVC doesn't play on many PCs), kept for next time
    st, data, h = call(base, f"/media/{pid}/live")
    assert st == 200 and h["Content-Type"] == "video/mp4" and b"ftyp" in data[:16] and b"avc1" in data
    assert len(livephotos.cached_clips(_lib(), pid)) == 1
    st, part, h = call(base, f"/media/{pid}/live", headers={"Range": "bytes=0-99"})
    assert st == 206 and len(part) == 100
    assert call(base, f"/media/{rows['iPhone/IMG_0003.JPG']['id']}/live")[0] == 404
    # the grid marks it and a search finds Live Photos
    items = json.loads(call(base, "/api/photos?q=live+photos")[1])["items"]
    assert {i["path"] for i in items} == {"iPhone/IMG_0001.HEIC", "iPhone/IMG_0002.HEIC", "iPhone/IMG_0002.JPG"}
    assert all(i["live"] for i in items)
    # the clip never shows up as a duplicate of anything
    groups = json.loads(call(base, "/api/duplicates")[1]).get("groups", [])
    assert not any(i["path"].endswith(".MOV") for g in groups for i in g["items"])


def _lib():
    from familyphotos import server as srv_mod

    return srv_mod.STATE.lib


def test_clip_and_edits_follow_archive_and_put_back(base, phone):
    P = os.path.join(phone, "iPhone")
    pid = _rows(base)["iPhone/IMG_0001.HEIC"]["id"]
    _run(base, "archive", [{"ids": [pid], "keep_id": None}])
    arch = os.path.join(_lib().lib_dir, "Archive", "iPhone")
    assert sorted(os.listdir(arch)) == ["IMG_0001.AAE", "IMG_0001.HEIC", "IMG_0001.MOV"]
    assert not any(n.startswith("IMG_0001") for n in os.listdir(P))
    assert json.loads(call(base, f"/api/photo/{pid}")[1])["live"]  # still plays from the Archive
    _run(base, "restore", [{"ids": [pid], "keep_id": None}])
    assert {"IMG_0001.AAE", "IMG_0001.HEIC", "IMG_0001.MOV"} <= set(os.listdir(P))
    assert not os.listdir(arch)
    # a rescan still sees one Live Photo, not a new video
    scan(_lib())
    rows = _rows(base)
    assert "iPhone/IMG_0001.MOV" not in rows and rows["iPhone/IMG_0001.HEIC"]["live"] == 1


def test_clip_stays_with_the_other_copy_and_goes_with_the_last(base, phone):
    P = os.path.join(phone, "iPhone")
    rows = _rows(base)
    heic, jpg = rows["iPhone/IMG_0002.HEIC"]["id"], rows["iPhone/IMG_0002.JPG"]["id"]
    _run(base, "delete", [{"ids": [jpg], "keep_id": heic}])
    assert not os.path.exists(f"{P}/IMG_0002.JPG") and os.path.exists(f"{P}/IMG_0002.MOV")
    assert json.loads(call(base, f"/api/photo/{heic}")[1])["live"]
    call(base, f"/media/{heic}/live")
    _run(base, "delete", [{"ids": [heic], "keep_id": None}])
    assert not any(n.startswith("IMG_0002") for n in os.listdir(P))
    assert not livephotos.cached_clips(_lib(), heic)


def test_hidden_live_photo_takes_its_clip_into_the_vault(base, phone):
    P = os.path.join(phone, "iPhone")
    pid = _rows(base)["iPhone/IMG_0001.HEIC"]["id"]
    clip = open(f"{P}/IMG_0001.MOV", "rb").read()
    call(base, f"/media/{pid}/live")  # leaves a playable copy in the cache
    _post(base, "/api/vault/setup", {"passcode": PASS})
    assert _post(base, "/api/vault/hide", {"ids": [pid], "confirm": True})[0] == 200
    assert _wait(base)["done"] == 1
    assert not any(n.startswith("IMG_0001") for n in os.listdir(P))
    assert not livephotos.cached_clips(_lib(), pid)
    entry = json.loads(call(base, "/api/vault/list")[1])["items"][0]["entry"]
    assert _post(base, "/api/vault/unhide", {"entries": [entry], "confirm": True})[0] == 200
    assert not _wait(base)["errors"]
    assert open(f"{P}/IMG_0001.MOV", "rb").read() == clip and os.path.exists(f"{P}/IMG_0001.AAE")


def test_date_rename_takes_the_clip_along_and_undo_brings_it_back(phone):
    P = os.path.join(phone, "iPhone")
    _heic(f"{P}/IMG_20090704_153012.HEIC", (90, 90, 90))
    _clip(f"{P}/IMG_20090704_153012.MOV", 2)
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    c = lib.conn()
    pid = c.execute("SELECT id FROM photos WHERE path='iPhone/IMG_20090704_153012.HEIC'").fetchone()[0]
    c.execute("UPDATE photos SET taken_at='2010-05-01T12:00:00', date_source='user' WHERE id=?", (pid,))
    datefix.remember(lib, [pid])
    c.commit()
    run = datefix.apply(lib)["run"]
    assert os.path.exists(f"{P}/IMG_20100501_120000.HEIC") and os.path.exists(f"{P}/IMG_20100501_120000.MOV")
    assert not os.path.exists(f"{P}/IMG_20090704_153012.MOV")
    datefix.undo(lib, run)
    assert os.path.exists(f"{P}/IMG_20090704_153012.MOV") and not os.path.exists(f"{P}/IMG_20100501_120000.MOV")


def test_clip_cataloged_by_an_older_version_is_folded_into_its_photo(phone, monkeypatch):
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    with monkeypatch.context() as m:  # how older versions scanned: every .MOV a video
        m.setattr(livephotos, "maybe_pairs", lambda names: {})
        scan(lib)
    c = lib.conn()
    clip_id = c.execute("SELECT id FROM photos WHERE path='iPhone/IMG_0001.MOV'").fetchone()[0]
    lib.set_tag(clip_id, "People", "Alex", "user", 1.0, "ok")
    c.commit()
    scan(lib)
    assert not c.execute("SELECT 1 FROM photos WHERE path LIKE 'iPhone/IMG_000_.MOV' AND path != 'iPhone/IMG_0003.MOV'").fetchone()
    heic = c.execute("SELECT id, live FROM photos WHERE path='iPhone/IMG_0001.HEIC'").fetchone()
    assert heic["live"] == 1 and any(t["name"] == "Alex" for t in lib.photo_tags(heic["id"]))
    assert os.path.exists(os.path.join(phone, "iPhone", "IMG_0001.MOV"))  # the file itself is left alone



def test_organize_folders_moves_the_clip_with_its_photo_and_leaves_real_videos(base, phone):
    
    from familyphotos import reorganize

    st, raw, _ = call(base, "/api/reorganize/preview", {"options": {"layout": "year_month", "dest": "Photos", "scope": "all"}})
    assert st == 200, raw
    p = json.loads(raw)
    assert p["sidecars"] == 3  # IMG_0001.MOV and .AAE, and IMG_0002.MOV (with one of its two copies)
    assert call(base, "/api/reorganize/apply", {"run": p["run"], "confirm": True})[0] == 200
    wait_for(lambda: json.loads(call(base, "/api/reorganize/job")[1])["state"] not in reorganize.ACTIVE, "the sort")
    s = json.loads(call(base, "/api/reorganize/job")[1])
    assert s["state"] == "done" and not s["errors"], s
    new = os.path.join(phone, "Photos", "2022", "May")
    names = set(os.listdir(new))
    assert {"IMG_0001.HEIC", "IMG_0001.MOV", "IMG_0001.AAE", "IMG_0002.MOV"} <= names
    rows = {r["path"]: r for r in _rows_all()}
    pid = rows["Photos/2022/May/IMG_0001.HEIC"]["id"]
    assert json.loads(call(base, f"/api/photo/{pid}")[1])["live"]
    vid = [r for r in rows.values() if r["filename"] == "IMG_0003.MOV"]
    assert len(vid) == 1 and vid[0]["kind"] == "video"  # the real video is filed by its own date, as a video
    assert os.path.isfile(os.path.join(phone, *vid[0]["path"].split("/")))
    scan(_lib())
    assert not any(p.endswith("IMG_0001.MOV") for p in {r["path"] for r in _rows_all()})


def _rows_all():
    return [dict(r) for r in _lib().conn().execute("SELECT * FROM photos")]


def test_clips_are_looked_into_after_the_photos_and_only_once(phone, monkeypatch):
    from familyphotos import scanner

    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    did, clip, read = [], livephotos.is_clip, scanner.read_file
    monkeypatch.setattr(livephotos, "is_clip", lambda p, size=None: did.append("clip") or clip(p, size))
    monkeypatch.setattr(scanner, "read_file", lambda lib, rel, *a: did.append(rel) or read(lib, rel, *a))
    monkeypatch.setattr(scanner.os, "cpu_count", lambda: 2)
    scan(lib)
    first = did.index("clip")
    assert [x for x in did[:first] if x != "clip"] and not [x for x in did[first + 3:] if x.lower().endswith((".heic", ".jpg"))]
    live = lib.conn().execute("SELECT COUNT(*) FROM photos WHERE live=1").fetchone()[0]
    assert live
    did.clear()
    scan(lib)  # Refresh: the drive isn't asked again
    assert not [x for x in did if x != "clip"] and len(did) <= 1  # (a real video with a photo's name is)
    assert lib.conn().execute("SELECT COUNT(*) FROM photos WHERE live=1").fetchone()[0] == live


def test_a_real_video_named_like_a_photo_keeps_its_tags_when_both_are_moved(phone):
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    P = os.path.join(phone, "iPhone")
    long = os.path.join(P, "IMG_0003.MOV")
    shutil.copy(os.path.join(P, "IMG_0001.HEIC"), os.path.join(P, "IMG_0003.HEIC"))
    with open(os.path.join(P, "IMG_0003.HEIC"), "ab") as f:
        f.write(b"another")
    scan(lib)
    c = lib.conn()
    vid = c.execute("SELECT id FROM photos WHERE path='iPhone/IMG_0003.MOV'").fetchone()[0]
    lib.set_tag(vid, "People", "Alex", "user")
    c.commit()
    os.makedirs(os.path.join(phone, "Moved"))
    for n in ("IMG_0003.MOV", "IMG_0003.HEIC"):
        os.rename(os.path.join(P, n), os.path.join(phone, "Moved", n))
    assert not os.path.exists(long)
    scan(lib)
    assert c.execute("SELECT path FROM photos WHERE id=?", (vid,)).fetchone()[0] == "Moved/IMG_0003.MOV"

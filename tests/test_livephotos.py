"""HEIC photos and iPhone Live Photos (livephotos.py): the HEIC and its short .MOV are one photo everywhere."""
import json
import os
import subprocess

import pytest
from PIL import Image, ImageDraw

from familyphotos import crop, datefix, drives, livephotos
from familyphotos.catalog import Library

from .test_app import call, env, scan  # noqa: F401  (fixture and helpers)
from .test_archive import _run
from .test_manage import _start, _stop
from .test_vault import PASS, _post, _wait

pillow_heif = pytest.importorskip("pillow_heif")
imageio_ffmpeg = pytest.importorskip("imageio_ffmpeg")
FF = imageio_ffmpeg.get_ffmpeg_exe()


def _heic(path, color, date="2022:05:01 10:00:00", fmt="HEIF"):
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
    with Image.open(os.path.join(phone, "iPhone", "IMG_0001.HEIC")) as im:
        assert im.format == "HEIF" and im.size == (out["width"], out["height"])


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
        m.setattr(livephotos, "pair_folder", lambda names, abs_dir: (set(), set()))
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
    import time

    from familyphotos import reorganize

    st, raw, _ = call(base, "/api/reorganize/preview", {"options": {"layout": "year_month", "dest": "Photos", "scope": "all"}})
    assert st == 200, raw
    p = json.loads(raw)
    assert p["sidecars"] == 3  # IMG_0001.MOV and .AAE, and IMG_0002.MOV (with one of its two copies)
    assert call(base, "/api/reorganize/apply", {"run": p["run"], "confirm": True})[0] == 200
    for _ in range(200):
        s = json.loads(call(base, "/api/reorganize/job")[1])
        if s["state"] not in reorganize.ACTIVE:
            break
        time.sleep(0.05)
    assert s["state"] == "done" and not s["errors"], s
    new = os.path.join(phone, "Photos", "2022", "2022-05 May")
    names = set(os.listdir(new))
    assert {"IMG_0001.HEIC", "IMG_0001.MOV", "IMG_0001.AAE", "IMG_0002.MOV"} <= names
    rows = {r["path"]: r for r in _rows_all()}
    pid = rows["Photos/2022/2022-05 May/IMG_0001.HEIC"]["id"]
    assert json.loads(call(base, f"/api/photo/{pid}")[1])["live"]
    vid = [r for r in rows.values() if r["filename"] == "IMG_0003.MOV"]
    assert len(vid) == 1 and vid[0]["kind"] == "video"  # the real video is filed by its own date, as a video
    assert os.path.isfile(os.path.join(phone, *vid[0]["path"].split("/")))
    scan(_lib())
    assert not any(p.endswith("IMG_0001.MOV") for p in {r["path"] for r in _rows_all()})


def _rows_all():
    return [dict(r) for r in _lib().conn().execute("SELECT * FROM photos")]

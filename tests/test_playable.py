"""Camcorder, DVD and old computer videos: they are in the library, with their date, and play in the viewer (playable.py)."""
import os
import shutil
import subprocess
import urllib.error
import urllib.request

import pytest

from familyphotos import clone, metadata, phones, playable, reorganize, server

from .test_app import env, lib  # noqa: F401  (fixtures)
from .test_ui import app_url  # noqa: F401  (fixture)

FF = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(not FF, reason="makes its videos with ffmpeg")

KINDS = {  # name on the drive -> how that kind of machine writes it
    "Tapes/Lake 1994.avi": ["-c:v", "mpeg4", "-c:a", "libmp3lame", "-f", "avi"],
    "Camcorder/MOV001.MOD": ["-c:v", "mpeg2video", "-c:a", "mp2", "-f", "vob"],
    "Discs/VIDEO_TS/VTS_01_1.VOB": ["-c:v", "mpeg2video", "-c:a", "ac3", "-f", "vob"],
    "Tapes/party.dv": ["-s", "720x480", "-pix_fmt", "yuv411p", "-r", "30000/1001", "-ar", "48000", "-ac", "2", "-f", "dv"],
    "Clips/beach.webm": ["-c:v", "libvpx", "-c:a", "libvorbis", "-f", "webm"],
    "Clips/old camera.mov": ["-c:v", "mpeg4", "-vtag", "XVID", "-c:a", "pcm_s16le", "-f", "mov"],
}


def film(path, args, secs=8):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=duration={secs}:size=320x240:rate=25",
                    "-f", "lavfi", "-i", f"sine=duration={secs}", *args, path], check=True)


@pytest.fixture(scope="module")
def reels(tmp_path_factory):
    """The videos, made once."""
    top = str(tmp_path_factory.mktemp("reels"))
    for name, args in KINDS.items():
        film(os.path.join(top, *name.split("/")), args)
    with open(os.path.join(top, "Camcorder", "MOV001.MOI"), "wb") as f:  # July 4, 2006, 15:30
        f.write(b"V6" + b"\0\0\x01\x10" + (2006).to_bytes(2, "big") + bytes([7, 4, 15, 30]) + b"\0\0")
    os.makedirs(os.path.join(top, "Code"))
    with open(os.path.join(top, "Code", "go.mod"), "w") as f:
        f.write("module example.com/thing\n" * 300)
    for menu in ("VIDEO_TS.VOB", "VTS_01_0.VOB", "VTS_01_0.IFO"):
        shutil.copyfile(os.path.join(top, "Discs/VIDEO_TS/VTS_01_1.VOB"), os.path.join(top, "Discs/VIDEO_TS", menu))
    return top


@pytest.fixture
def filmed(env, reels):  # noqa: F811
    """On the drive before its library is made: ask for it before `lib` or `app_url`."""
    shutil.copytree(reels, env, dirs_exist_ok=True)


def rows(lib):
    return {r["path"]: r for r in lib.conn().execute("SELECT * FROM photos WHERE kind='video'")}


@needs_ffmpeg
def test_old_videos_are_in_the_library(filmed, lib):  # noqa: F811
    got = rows(lib)
    assert set(KINDS) <= set(got)
    assert all(got[p]["thumb"] for p in KINDS), {p: got[p]["thumb"] for p in KINDS}
    assert not [p for p in got if p.startswith("Code/") or p.endswith(("VIDEO_TS.VOB", "_0.VOB"))]
    mod = got["Camcorder/MOV001.MOD"]
    assert (mod["taken_at"], mod["date_source"]) == ("2006-07-04T15:30:00", "video")


def test_a_camcorder_clock_that_was_never_set_isnt_believed(tmp_path):
    (tmp_path / "MOV1.MOD").write_bytes(b"\0\0\x01\xba" + b"\0" * 100)
    (tmp_path / "MOV1.MOI").write_bytes(b"V6\0\0\0\0" + (2004).to_bytes(2, "big") + bytes([1, 1, 0, 5]) + b"\0\0")
    assert metadata.read_metadata(str(tmp_path / "MOV1.MOD"), "MOV1.MOD")["date_source"] != "video"
    (tmp_path / "MOV1.MOI").write_bytes(b"V6\0")  # cut short
    assert metadata.moi_date(str(tmp_path / "MOV1.MOD")) is None


def test_the_date_file_goes_along():
    assert ".moi" in reorganize.SIDECAR_EXTS and phones.wanted("MOV001.MOI") and phones.wanted("MOV001.MOD")


@needs_ffmpeg
@pytest.mark.parametrize("name", list(KINDS))
def test_every_kind_plays_from_any_place(reels, tmp_path, name):
    path = os.path.join(reels, *name.split("/"))
    before = os.stat(path)
    lengths = []
    for start in (0, 5):
        out = tmp_path / f"{start}.mp4"
        out.write_bytes(b"".join(playable.stream(path, start)))
        said = subprocess.run([FF, "-hide_banner", "-i", str(out), "-f", "null", "-"], capture_output=True).stderr.decode()
        assert "Video: h264" in said and "Audio: aac" in said, said
        clock = [x for x in said.split("time=")[1:]][-1][:11]
        lengths.append(float(clock[6:]))
    assert 7 < lengths[0] < 9 and 2 < lengths[1] < 4.5, lengths
    after = os.stat(path)
    assert (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns)


@needs_ffmpeg
def test_closing_the_viewer_stops_the_work(reels, monkeypatch):
    started = []
    real = subprocess.Popen
    monkeypatch.setattr(playable.subprocess, "Popen", lambda *a, **k: started.append(real(*a, **k)) or started[-1])
    s = playable.stream(os.path.join(reels, "Tapes/Lake 1994.avi"))
    next(s)
    s.close()
    assert started[0].poll() is not None


@needs_ffmpeg
def test_a_file_that_isnt_a_video_says_so(tmp_path):
    p = tmp_path / "broken.avi"
    p.write_bytes(b"nothing to see" * 500)
    assert playable.stream(str(p)) is None


@needs_ffmpeg
def test_a_dvd_goes_onto_a_copy_whole(filmed, lib):  # noqa: F811
    have = {rel.replace(os.sep, "/") for _, rel, _, _ in clone.make_plan(lib).items}
    assert {f"Discs/VIDEO_TS/{n}" for n in ("VTS_01_1.VOB", "VIDEO_TS.VOB", "VTS_01_0.VOB", "VTS_01_0.IFO")} <= have
    assert "Camcorder/MOV001.MOI" in have and "Code/go.mod" not in have


@needs_ffmpeg
def test_the_page_asks_for_it(filmed, app_url):  # noqa: F811
    lib = server.STATE.lib
    pid = rows(lib)["Tapes/Lake 1994.avi"]["id"]
    with urllib.request.urlopen(f"{app_url}media/{pid}/play?t=2") as r:
        assert r.headers["Content-Type"] == "video/mp4" and b"ftyp" in r.read()[:64]
    with urllib.request.urlopen(f"{app_url}api/videos/{pid}/length") as r:
        assert 7500 < int(r.read().split(b":")[1].strip(b" }")) < 8500
    photo = lib.conn().execute("SELECT id FROM photos WHERE kind='photo'").fetchone()[0]
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(f"{app_url}media/{photo}/play")
    assert e.value.code == 404


@needs_ffmpeg
def test_old_videos_play_in_the_viewer(filmed, app_url):  # noqa: F811
    playwright = pytest.importorskip("playwright.sync_api")
    lib = server.STATE.lib
    got = rows(lib)
    with playwright.sync_playwright() as p:
        if not os.path.exists("/usr/bin/google-chrome"):
            pytest.skip("needs Google Chrome: the free Chromium can't play these")
        browser = p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--autoplay-policy=no-user-gesture-required"])
        pg = browser.new_page(viewport={"width": 1200, "height": 800})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        for name in ("Tapes/Lake 1994.avi", "Discs/VIDEO_TS/VTS_01_1.VOB", "Clips/old camera.mov"):
            pg.goto(f"{app_url}#/photos?photo={got[name]['id']}")
            pg.reload()
            pg.wait_for_function("() => { const v = document.querySelector('.viewer video.made'); return v && v.videoWidth && v.currentTime > 0.3; }")
            pg.wait_for_selector(".vplace:not([hidden])")
            assert "/ 0:0" in pg.inner_text(".vplace-t")
            # to another place with the slider: it goes on from there
            pg.evaluate("""() => { const s = document.querySelector('.vplace input'); s.value = 5;
                s.dispatchEvent(new Event('input')); s.dispatchEvent(new Event('change')); }""")
            pg.wait_for_function("() => { const v = document.querySelector('.viewer video'); return v.currentTime > 0.2 && v.placeNow() > 5.1; }")
            if os.environ.get("SHOTS"):
                pg.screenshot(path=os.path.join(os.environ["SHOTS"], name.split("/")[-1] + ".png"))
        browser.close()
        assert not errors, errors

"""Speech to text is offered once, on a drive with hours of home videos (speechoffer.py, web/speech.js)."""
import json
import os
import time

import pytest

from familyphotos import licensing, playable, speechoffer, transcribe, videos

from .test_app import call, env, lib, server  # noqa: F401  (fixtures and helpers)
from .test_ui import app_url, page, playwright  # noqa: F401  (fixtures)

HOUR = 3_600_000


@pytest.fixture(autouse=True)
def speech_works_here(monkeypatch, tmp_path):
    """As on a Windows PC that has the speech tool, with nothing left from the older script."""
    monkeypatch.setattr(transcribe, "ENGINE", lambda *a: [])
    monkeypatch.setattr(transcribe, "script_dirs", lambda: [])
    monkeypatch.setattr(speechoffer, "_tried", set())


def tape(lib, name, ms=None, size=2_000_000_000, status="ok"):  # noqa: F811
    c = lib.conn()
    videos.ensure_schema(c)
    pid = c.execute("INSERT INTO photos(path, folder, filename, ext, kind, size, status) VALUES (?,'Tapes',?,?,'video',?,?)",
                    (f"Tapes/{name}", name, os.path.splitext(name)[1], size, status)).lastrowid
    if ms:
        c.execute("INSERT INTO video_info VALUES (?,?,datetime('now'))", (pid, ms))
    c.commit()
    return pid


def measured(lib):  # noqa: F811
    end = time.monotonic() + 30
    while speechoffer.measure(lib):
        assert time.monotonic() < end
        time.sleep(0.05)


def test_offered_for_hours_of_long_videos(lib, monkeypatch):  # noqa: F811
    monkeypatch.setattr(speechoffer.jobs, "threads_for_program", lambda: 5)
    assert speechoffer.known(lib) is None
    for i in range(20):
        tape(lib, f"clip{i}.mp4", 9 * 60_000)  # three hours of phone clips aren't home movies
    assert speechoffer.known(lib) is None
    tape(lib, "a.mp4", HOUR // 2)
    assert speechoffer.known(lib) is None, "half an hour isn't worth a word"
    tape(lib, "b.avi", 2 * HOUR)
    tape(lib, "gone.avi", 9 * HOUR, status="missing")
    tape(lib, "set aside.avi", 9 * HOUR, status="archived")
    o = speechoffer.known(lib)
    assert (o["videos"], o["hours"]) == (2, 2.5)
    assert o["takes_from"] == pytest.approx(2.5 / (5 * speechoffer.FASTEST), abs=0.1)
    assert o["takes_to"] == pytest.approx(2.5 / (5 * speechoffer.SLOWEST), abs=0.1)


def test_what_is_written_down_already_does_not_count(lib):  # noqa: F811
    done, silent = tape(lib, "done.mp4", 3 * HOUR), tape(lib, "silent.mp4", 3 * HOUR)
    tape(lib, "left.mp4", 2 * HOUR)
    c = lib.conn()
    for pid, state in ((done, "done"), (silent, "failed")):  # brought in from another drive, or no sound
        c.execute("INSERT INTO transcript_progress(photo_id, state) VALUES (?,?)", (pid, state))
    c.commit()
    assert speechoffer.known(lib)["videos"] == 1


def test_not_offered_once_started_or_where_it_cannot_run(lib, monkeypatch):  # noqa: F811
    tape(lib, "a.mp4", 5 * HOUR)
    assert speechoffer.known(lib)
    for state in ("running", "paused", "stopped", "done"):
        lib.meta_set("transcribe_state", state)
        assert speechoffer.known(lib) is None
    lib.meta_set("transcribe_state", "")
    monkeypatch.setattr(transcribe, "supported", lambda: False)
    assert speechoffer.known(lib) is None and not speechoffer.measure(lib)


def test_big_videos_are_measured_once(lib, monkeypatch):  # noqa: F811
    folder = os.path.join(lib.drive_root, "Tapes")
    os.makedirs(folder)
    ids = {n: tape(lib, n) for n in ("mp4.mp4", "camcorder.avi", "unreadable.avi")}
    tape(lib, "unplugged.avi")  # no such file right now
    small = tape(lib, "small.mp4", size=1000)
    for n in (*ids, "small.mp4"):
        open(os.path.join(folder, n), "wb").close()
    asked = []

    def header(path):
        asked.append(os.path.basename(path))
        return HOUR if path.endswith("mp4.mp4") else None

    monkeypatch.setattr(speechoffer.metadata, "mp4_duration_ms", header)
    monkeypatch.setattr(playable.transcribe, "video_ms", lambda ff, path: 2 * HOUR if "camcorder" in path else None)
    monkeypatch.setattr("familyphotos.scanner.find_ffmpeg", lambda: "ffmpeg")
    measured(lib)
    kept = dict(lib.conn().execute("SELECT photo_id, duration_ms FROM video_info").fetchall())
    assert kept.get(ids["mp4.mp4"]) == HOUR and kept.get(ids["camcorder.avi"]) == 2 * HOUR
    assert ids["unreadable.avi"] not in kept and small not in kept
    assert sorted(asked) == ["camcorder.avi", "mp4.mp4", "unreadable.avi"], "each file once"
    assert speechoffer.known(lib)["videos"] == 2


def test_measuring_stops_when_the_drive_is_closed(lib, monkeypatch):  # noqa: F811
    tape(lib, "a.avi")
    monkeypatch.setattr(speechoffer, "_length", lambda *a: pytest.fail("the drive is closed"))
    assert speechoffer.measure(lib, alive=lambda: False, busy=lambda: True)
    end = time.monotonic() + 10
    while speechoffer._measuring and time.monotonic() < end:
        time.sleep(0.02)
    assert not speechoffer._measuring and not speechoffer._tried


def test_offer_over_http(app_url):  # noqa: F811
    from familyphotos import server as srv

    base = app_url.rstrip("/")
    assert json.loads(call(base, "/api/transcribe/offer")[1]) == {"measuring": False, "offer": None}
    tape(srv.STATE.lib, "a.mp4", 5 * HOUR)
    o = json.loads(call(base, "/api/transcribe/offer")[1])["offer"]
    assert o["unlocked"] and o["hours"] == 5 and o["download_mb"] == 0
    assert json.loads(call(base, "/api/manage")[1])["speech"]["hours"] == 5


# ------------------------------------------------------------------ the page
def shot(pg, name):
    folder = os.environ.get("SPEECH_SHOTS")
    if folder:
        pg.wait_for_timeout(600)
        pg.screenshot(path=os.path.join(folder, name + ".png"))


def home(pg, url):
    pg.goto(url + "#/photos")
    pg.reload()


def test_not_now_is_remembered(page, app_url, monkeypatch):  # noqa: F811
    from familyphotos import server as srv

    real = transcribe.SETUP.status
    monkeypatch.setattr(transcribe.SETUP, "status", lambda: {**real(), "installed": False, "download_mb": 476})
    for i in range(6):
        tape(srv.STATE.lib, f"Tape {i + 1}.avi", 2 * HOUR)
    home(page, app_url)
    page.wait_for_selector(".home-notes .speech-offer")
    words = page.inner_text(".speech-offer")
    assert "6 long videos, about 12 hours in all" in words and "on this computer" in words and "476 MB" in words and "hours, and you can pause it" in words
    shot(page, "home-light")
    page.click("#tabs button[data-tab=videos]")
    page.wait_for_selector(".videos-page .speech-offer")
    shot(page, "videos-light")
    page.fill("header.top input[type=search]", "garden party")  # looking for something: it stays out of the way
    page.wait_for_selector("#vchips .chip")
    assert page.locator(".speech-offer").count() == 0
    page.click("#vchips button.link")
    page.click(".speech-later")
    page.wait_for_selector(".speech-offer", state="detached")
    page.reload()
    page.wait_for_selector(".vcard")
    page.wait_for_load_state("networkidle")
    assert page.locator(".speech-offer").count() == 0
    home(page, app_url)
    page.wait_for_selector(".hero-input")
    page.wait_for_load_state("networkidle")
    assert page.locator(".speech-offer").count() == 0
    assert not page.errors, page.errors


def test_the_button_opens_speech_to_text(page, app_url):  # noqa: F811
    from familyphotos import server as srv

    tape(srv.STATE.lib, "Tape 1.avi", 2 * HOUR)
    page.evaluate("localStorage.setItem('fp.theme', '\"dark\"')")
    home(page, app_url)
    page.wait_for_selector(".speech-offer")
    assert "downloads" not in page.inner_text(".speech-offer"), "the tool is here already"
    shot(page, "home-dark")
    page.click(".speech-go")
    page.wait_for_selector("button:text-is('Start')")
    assert srv.STATE.transcribe is None, "nothing starts before they press Start"
    assert not page.errors, page.errors


def test_without_a_key_it_says_what_a_key_adds(page, app_url, monkeypatch):  # noqa: F811
    from familyphotos import server as srv

    st = {**licensing.status(), "unlocked": False, "level": "viewer", "keys_on_sale": True, "ask": None, "has_key": False}
    monkeypatch.setattr(licensing, "status", lambda *a, **k: st)
    monkeypatch.setattr(licensing, "unlocked_for", lambda *a, **k: st["unlocked"])
    tape(srv.STATE.lib, "Tape 1.avi", 3 * HOUR)
    page.set_viewport_size({"width": 390, "height": 844})
    home(page, app_url)
    page.wait_for_selector(".speech-offer")
    assert "With a key" in page.inner_text(".speech-offer") and page.locator(".speech-go").count() == 0
    shot(page, "home-free-phone")
    page.click(".speech-key")
    page.wait_for_selector(".unlock-chip")
    assert "3 hours of home videos to search by what people say" in page.inner_text(".unlock-waiting")
    home(page, app_url)
    page.wait_for_selector(".hero-input")
    page.wait_for_load_state("networkidle")
    assert page.locator(".speech-offer").count() == 0, "answered"
    st["unlocked"] = True  # they bought a key: now it's something they can use
    home(page, app_url)
    page.wait_for_selector(".speech-go")
    assert not page.errors, page.errors

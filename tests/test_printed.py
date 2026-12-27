"""Dates printed on the photos and in videos: what counts as a date, that nothing changes until somebody says yes, and undo.

A made-up reader stands in for the real one: it "reads" the date the test gave each picture."""
import io
import json
import threading
import time
import zipfile
from datetime import date

import pytest
from PIL import Image, ImageDraw

from familyphotos import datefix, licensing, printed, tapedates
from familyphotos.catalog import Library
from familyphotos.printed import Found, PrintedJob, dates_in

from .test_app import call, env, lib  # noqa: F401  (fixtures)
from .test_manage import base  # noqa: F401  (fixture)

SURE, UNSURE, TWO_WAYS, NEW_YEAR, NOTHING = "sure", "unsure", "two", "newyear", "nothing"
SAYS = {SURE: Found(["1998-06-22"], "JUN.22 1998", 0.95, (0.5, 0.8, 0.4, 0.08)), UNSURE: Found(["1998-06-23"], "JUN.23 1998", 0.5, (0.5, 0.8, 0.4, 0.08)),
        TWO_WAYS: Found(["1998-06-07", "1998-07-06"], "6 7 98", 0.95, (0.5, 0.8, 0.4, 0.08)),
        NEW_YEAR: Found(["1990-01-01"], "JAN. 1 1990", 0.95, (0.5, 0.8, 0.4, 0.08)), NOTHING: None}


class FakeEngine:
    """Knows what to say by the width of the picture."""
    WIDE = {301 + i: k for i, k in enumerate(SAYS)}

    def __init__(self):
        self.seen = 0

    def analyze(self, img):
        self.seen += 1
        return SAYS.get(self.WIDE.get(img.width))


@pytest.fixture()
def stills(lib):  # noqa: F811
    """One picture for each thing the reader can say, with only the file's own date to go by."""
    import os

    from .test_app import scan

    d = os.path.join(lib.drive_root, "Pictures", "stills")
    os.makedirs(d)
    for wide, kind in FakeEngine.WIDE.items():
        im = Image.effect_noise((wide, 220), 40).convert("RGB")  # (a flat one is too small a file: the scan skips icons)
        ImageDraw.Draw(im).text((160, 180), kind, fill="white")
        im.save(os.path.join(d, kind + ".jpg"))
    scan(lib)
    return {r["filename"][:-4]: r["id"] for r in lib.conn().execute("SELECT id, filename FROM photos WHERE folder='Pictures/stills'")}


def run(lib, engine=None, **kw):  # noqa: F811
    engine = engine or FakeEngine()
    job = PrintedJob(Library(lib.drive_root, lib.lib_dir), engine_factory=lambda: engine, **kw).start()
    job.thread.join(60)
    assert job.state == "done", job.message
    return job, engine


def dated(lib, pid):  # noqa: F811
    return tuple(lib.conn().execute("SELECT taken_at, date_source FROM photos WHERE id=?", (pid,)).fetchone())


@pytest.mark.parametrize("text, want", [
    ("JUN.22 1998", ["1998-06-22"]), ("JUN. 5 1998", ["1998-06-05"]), ("JUN.51998", ["1998-06-05"]), ("0CT.15 2000", ["2000-10-15"]),
    ("22 JUN 1998", ["1998-06-22"]), ("AM 10:32 JUN 22 1998", ["1998-06-22"]), ("JUL 4 1976 PM 3:15", ["1976-07-04"]),
    ("'98 6 22", ["1998-06-22"]), ("098 6 22", ["1998-06-22"]), ("98 6 22", ["1998-06-22"]), ("6 22 '98", ["1998-06-22"]), ("12/25/1999", ["1999-12-25"]),
    ("2005.08.13", ["2005-08-13"]), ("6/7/98", ["1998-06-07", "1998-07-06"]), ("03 6 22", ["2003-06-22", "2022-03-06"]),
    # no date, a date that can't be, or one with its end cut off
    ("4:22:55PM", []), ("1998", []), ("CLASS OF 1998", []), ("Merry XMAS 1998", []), ("555 12 34", []), ("JUN 31 1998", []), ("JUL.11-20", []),
    ("6.22.19", []), ("JAN.14.20011", []), ("", []), (f"JUN 22 {date.today().year + 2}", []), ("MAYOR 5 2001", []), ("Marcel 5 2001", []),
])
def test_what_a_printed_line_says(text, want):
    assert dates_in(text) == want


def test_a_sheet_of_stills_has_more_than_one_date(monkeypatch):
    says = {0: "NOV.27 1999", 1: "DEC.25 1999", 2: "DEC.25 1999", 3: "JUN.22 1998"}
    eng = object.__new__(printed.Engine)
    eng.lock = threading.Lock()
    monkeypatch.setattr(eng, "lines", lambda rgb: [(0.1, 0.1 + i * 0.2, 0.3, 0.05) for i in says], raising=False)
    turn = iter([0, 1, 2, 3])
    monkeypatch.setattr(eng, "read", lambda cut: (says[i := next(turn)], [0.8, 0.95, 0.9, 0.5][i]), raising=False)
    found = eng.analyze(Image.new("RGB", (400, 300)))
    assert found.dates == ["1999-12-25"] and found.more == ["1999-11-27"]  # one that was hard to read and seen once isn't offered


def test_a_line_in_two_pieces_is_read_as_one_too():
    a, b, far = (0.5, 0.8, 0.1, 0.05), (0.65, 0.8, 0.1, 0.05), (0.1, 0.2, 0.1, 0.05)
    out = printed._joined([a, b, far], 1.33)
    assert len(out) == 4 and out[-1] == pytest.approx((0.5, 0.8, 0.25, 0.05))


def test_reading_changes_no_date_and_saying_yes_can_be_undone(lib, stills):  # noqa: F811
    before = {k: dated(lib, i) for k, i in stills.items()}
    assert all(s == "file" for _, s in before.values())
    sure_ones = lib.conn().execute("SELECT COUNT(*) FROM photos WHERE date_source='exif'").fetchone()[0]
    todo = printed.to_check(lib)
    job, eng = run(lib)
    assert sure_ones and eng.seen == todo and job.found == 4  # photos with a sure date aren't read at all
    assert {k: dated(lib, i) for k, i in stills.items()} == before
    assert printed.waiting(lib) == 4 and printed.to_check(lib) == 0
    rows = {r["filename"][:-4]: r for r in printed.to_answer(lib)}
    assert {k: r["sure"] for k, r in rows.items()} == {SURE: True, UNSURE: False, TWO_WAYS: False, NEW_YEAR: False}
    assert rows[SURE]["label"] == "June 22, 1998" and rows[TWO_WAYS]["other"] == "1998-07-06"
    # all of them: only the sure one goes by itself, the others only when they're ticked
    assert printed.accept(lib) == [stills[SURE]]
    assert dated(lib, stills[SURE]) == ("1998-06-22T12:00:00", "user")
    assert printed.accept(lib, [stills[UNSURE]]) == [stills[UNSURE]] and printed.waiting(lib) == 2
    assert datefix.forget(lib, [stills[SURE]])["undone"] == 1
    assert dated(lib, stills[SURE]) == before[SURE] and printed.waiting(lib) == 3


def test_a_date_set_by_hand_is_never_replaced(lib, stills):  # noqa: F811
    run(lib)
    c = lib.conn()
    c.execute("UPDATE photos SET taken_at='1997-01-01T12:00:00', date_source='user' WHERE id=?", (stills[SURE],))
    c.commit()
    assert printed.accept(lib, [stills[SURE]]) == [] and dated(lib, stills[SURE]) == ("1997-01-01T12:00:00", "user")


def test_not_its_date_is_remembered(lib, stills):  # noqa: F811
    run(lib)
    printed.dismiss(lib, [stills[SURE]])
    assert stills[SURE] not in [r["id"] for r in printed.to_answer(lib)]
    c = lib.conn()
    c.execute("UPDATE photos SET quick_hash='changed' WHERE id=?", (stills[SURE],))  # the file changed: read again, the answer stays
    c.commit()
    _, eng = run(lib)
    assert eng.seen == 1 and stills[SURE] not in [r["id"] for r in printed.to_answer(lib)]


def test_the_open_photo_goes_first_and_stop_is_kept(lib, stills):  # noqa: F811
    wait = threading.Event()
    job = PrintedJob(Library(lib.drive_root, lib.lib_dir), engine_factory=FakeEngine, busy=lambda: not wait.is_set(), first=stills[SURE]).start()
    end = time.time() + 20
    while time.time() < end and not printed.waiting(lib):
        time.sleep(0.05)
    assert printed.waiting(lib) == 1  # read although every other photo waits for another task
    job.ctl.cancel()
    job.thread.join(20)
    assert job.state == "cancelled" and lib.meta_get(printed.STATE_KEY) == "stopped" and not printed.wanted(lib)


def test_pages(base, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    monkeypatch.setattr(printed, "support", lambda: {"ok": True, "models_ready": True, "download_mb": 27})
    monkeypatch.setattr(printed, "engine", lambda: type("E", (), {"analyze": lambda self, img: SAYS[SURE]})())
    lib = srv_mod.STATE.lib  # noqa: F811
    pid = lib.conn().execute("SELECT id FROM photos WHERE date_source='exif' AND kind='photo'").fetchone()[0]
    st, body, _ = call(base, "/api/printed/read", {"id": pid})  # Fix the date works on any photo, also one with a sure date
    assert st == 200 and json.loads(body) == {"state": "found", "dates": [{"date": "1998-06-22", "label": "June 22, 1998", "early": []}], "more": []}
    st, pic, _ = call(base, f"/printed/{pid}?v=1")
    assert st == 200 and Image.open(io.BytesIO(pic)).format == "JPEG"
    assert json.loads(call(base, "/api/printed")[1])["waiting"] == 0  # but a sure date is never offered another in the list
    assert call(base, "/api/printed/scan", {})[0] == 200
    end = time.time() + 30
    while time.time() < end and srv_mod.STATE.printed.active:
        time.sleep(0.1)
    page = json.loads(call(base, "/api/printed")[1])
    assert page["waiting"] and page["photos"][0]["label"] == "June 22, 1998"
    st, body, _ = call(base, "/api/printed/use", {"ids": [page["photos"][0]["id"]]})
    assert st == 200 and json.loads(body)["changed"] == 1
    assert json.loads(call(base, "/api/printed")[1])["waiting"] == page["waiting"] - 1


def test_free_version_reads_but_saves_nothing():
    assert {"/api/printed/read", "/api/printed/scan", "/api/printed/cancel"} <= licensing.FREE_POSTS
    assert "/api/printed/use" not in licensing.FREE_POSTS


def test_a_same_guess_is_no_suggestion(lib, stills):  # noqa: F811
    """Four neighbours that all say "today, about" don't help anyone."""
    from familyphotos import server as srv_mod

    srv_mod.STATE.lib, was = lib, srv_mod.STATE.lib
    try:
        assert srv_mod.date_suggestions(stills[SURE])["suggestions"] == []
        c = lib.conn()
        c.execute("UPDATE photos SET taken_at='1998-06-22T12:00:00', date_source='user' WHERE id=?", (stills[UNSURE],))
        c.commit()
        assert [s["id"] for s in srv_mod.date_suggestions(stills[SURE])["suggestions"]] == [stills[UNSURE]]
    finally:
        srv_mod.STATE.lib = was


def test_a_broken_download_is_refused(monkeypatch, tmp_path):
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path))
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as z:
        for name, _ in printed.MODELS.values():
            z.writestr("rapidocr/models/" + name, b"not a model")
    monkeypatch.setattr(printed.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(blob.getvalue()))
    with pytest.raises(RuntimeError, match="didn't download properly"):
        printed.download_models()
    assert not any(printed.find_model(k) and str(tmp_path) in printed.find_model(k) for k in printed.MODELS)


# ---------------------------------------------------------------- home videos (tapedates.py)
def _read(day, score=0.95, *ways):
    return Found([day, *ways], day, score, (0.5, 0.8, 0.4, 0.08))


def test_the_days_on_a_tape():
    june, july = [(t, _read("1998-06-22")) for t in (0, 2, 4, 6)], [(t, _read("1998-07-04", 0.8)) for t in (60, 62)]
    d = tapedates.days(june + july)
    assert d.dates == ["1998-06-22"] and d.more == ["1998-07-04"] and d.score == 0.8
    assert d.spans == [("1998-06-22", 0), ("1998-07-04", 60)] and d.at in (2, 4)
    # a misread between good reads isn't a day; one good read far from the others is, but it's never sure
    assert tapedates.days([*june, (5, _read("1998-06-23"))]).more == []
    far = tapedates.days([*june, (300, _read("1998-06-23"))])
    assert far.more == ["1998-06-23"] and far.score < printed.SURE_SCORE
    assert tapedates.days([(8, _read("1998-06-23", 0.5))]) is None and tapedates.days([]) is None
    assert tapedates.days([*june, *[(t, _read("1998-06-07", 0.95, "1998-07-06")) for t in (60, 62)]]).score < printed.SURE_SCORE
    # a camera whose clock wasn't set yet
    assert tapedates.days([(0, _read("1990-01-01")), (2, _read("1990-01-01")), *[(t + 20, f) for t, f in june]]).dates == ["1998-06-22"]


@pytest.fixture()
def tape(lib):  # noqa: F811
    """A 12 second video that is 312 dots wide and has only the file's own date."""
    import os
    import subprocess

    from familyphotos.scanner import find_ffmpeg

    from .test_app import scan

    if not find_ffmpeg():
        pytest.skip("no ffmpeg")
    d = os.path.join(lib.drive_root, "Tapes")
    os.makedirs(d)
    subprocess.run([find_ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=312x200:rate=10:duration=12", "-pix_fmt", "yuv420p", os.path.join(d, "tape.mp4")], check=True)
    scan(lib)
    return lib.conn().execute("SELECT id FROM photos WHERE folder='Tapes'").fetchone()[0]


class TapeEngine(FakeEngine):
    """June 22 for the first stills of the tape, July 4 after that."""
    def __init__(self, wait=None):
        super().__init__()
        self.frames, self.wait = 0, wait

    def analyze(self, img):
        if img.width != 312:
            return super().analyze(img)
        if self.wait:
            self.wait.wait(10)
        self.frames += 1
        return _read("1998-06-22" if self.frames <= 3 else "1998-07-04")


def test_a_tape_is_read_and_a_yes_takes_all_its_days(lib, stills, tape):  # noqa: F811
    before = dated(lib, tape)
    assert before[1] == "file" and printed.of_photo(lib, tape, TapeEngine()) == {"state": "offer", "dates": []}  # takes minutes: only when asked
    job, eng = run(lib, TapeEngine())
    assert eng.frames == 6 and job.status()["unit"] == "videos" and "video" in job.message
    assert dated(lib, tape) == before and printed.to_check(lib) == 0
    row = next(r for r in printed.to_answer(lib) if r["id"] == tape)
    assert row["sure"] and row["date"] == "1998-06-22" and row["more_labels"] == ["July 4, 1998"]
    c = lib.conn()
    assert printed.days_in(c, tape, before[0]) == []  # nobody said yes yet
    assert Image.open(io.BytesIO(printed.strip(lib, tape))).format == "JPEG"
    assert tape in printed.accept(lib)
    assert dated(lib, tape) == ("1998-06-22T12:00:00", "user") and datefix.other_days(c, tape) == ["1998-07-04"]
    assert [(d["label"], d["at"]) for d in printed.days_in(c, tape, "1998-06-22")] == [("June 22, 1998", 0.0), ("July 4, 1998", 6.0)]
    assert datefix.forget(lib, [tape])["undone"] == 1
    assert dated(lib, tape) == before and datefix.other_days(c, tape) == []


def test_only_the_video_somebody_asked_for(lib, stills, tape):  # noqa: F811
    job, eng = run(lib, TapeEngine(), first=tape, only=True, busy=lambda: True)
    assert eng.frames == 6 and eng.seen == 0  # it waits for no other task, and nothing else is looked at
    assert printed.of_photo(lib, tape)["state"] == "found" and not lib.meta_get(printed.STATE_KEY, "")


def test_the_open_video_comes_before_the_others(lib, stills, tape):  # noqa: F811
    go = threading.Event()
    job = PrintedJob(Library(lib.drive_root, lib.lib_dir), engine_factory=lambda: TapeEngine(go), busy=lambda: not go.is_set()).start()
    end = time.time() + 20
    while job.state != "reading" and time.time() < end:
        time.sleep(0.05)
    job.ask(tape)
    while not (job.now and job.at_work_on(tape).startswith("Looking")) and time.time() < end:
        time.sleep(0.05)
    assert job.at_work_on(tape) == "Looking through the video: 0%" and job.at_work_on(stills[SURE]) == ""
    go.set()
    job.thread.join(60)
    assert job.state == "done" and printed.of_photo(lib, tape)["state"] == "found" and printed.to_check(lib) == 0


def test_a_video_that_went_away_is_left_for_later(lib, tape, monkeypatch):  # noqa: F811
    real = tapedates.about
    monkeypatch.setattr(tapedates, "about", lambda p: (__import__("os").rename(p, p + ".gone"), real(p + ".gone"))[1])
    run(lib, TapeEngine())
    assert printed.to_check(lib, "video") >= 1 and not lib.conn().execute("SELECT 1 FROM printed_dates WHERE photo_id=?", (tape,)).fetchone()


def test_a_catalog_from_before_videos_gets_the_new_columns(lib):  # noqa: F811
    c = lib.conn()
    c.executescript("DROP TABLE printed_dates; CREATE TABLE printed_dates (photo_id INTEGER PRIMARY KEY, quick_hash TEXT, date TEXT)")
    printed.ensure_schema(c)
    assert {"at", "spans"} <= {r[1] for r in c.execute("PRAGMA table_info(printed_dates)")}


def test_the_reader_starts_with_the_widest_line(monkeypatch):
    """OpenCV on Windows ends the whole app when the first line it reads is narrow and a later one is wide (0xC0000409)."""
    if printed.cv2 is None:
        pytest.skip("no OpenCV")
    widths = []

    class Net:
        def setInput(self, x):
            widths.append(x.shape[-1])

        def forward(self):
            return printed.np.zeros((1, 4, 10), printed.np.float32)

    monkeypatch.setattr(printed, "find_model", lambda kind: kind)
    monkeypatch.setattr(printed.cv2.dnn, "readNet", lambda path: Net())
    eng = printed.Engine()
    for w in (60, 5000):
        eng.read(printed.np.zeros((48, w, 3), printed.np.uint8))
    assert widths[0] == max(widths) and widths[1] < 100


@pytest.mark.skipif(not all(printed.find_model(k) for k in printed.MODELS), reason="date readers not downloaded")
def test_a_narrow_line_and_then_a_wide_one():
    import os
    import subprocess
    import sys

    code = "import numpy as np; from familyphotos import printed; e = printed.Engine(); [e.read(np.zeros((48, w, 3), np.uint8)) for w in (72, 960)]; print('fine')"
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    assert p.returncode == 0 and "fine" in p.stdout, p.stderr[-500:]

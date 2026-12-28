"""Dates printed on the picture itself: the "JUN.22 1998" of a camcorder, the orange "'98 6 22" of a film camera.

Two small text readers (PP-OCRv6, downloaded once when somebody first asks: docs/printed-dates.md) run on this computer:

1. **Find.** Where in the photo is a line of writing?
2. **Read.** What does each line say? Only a line that is a whole date counts (`dates_in`).

A date that was read is only ever a suggestion, kept in `printed_dates`: Fix the date offers it for the open photo, and Manage › Dates
lists them all to say yes or no to. Nobody's date changes until somebody presses the button (`accept`), and then it is an
ordinary fixed date (`date_source='user'`) that can be undone. Photos are only read. No picture is kept: the page cuts the
date out of the photo when it shows it (`strip`). Home videos are read too, a still for every other second (tapedates.py): one tape can
hold several days, and `spans` says where each one starts.
"""
from __future__ import annotations

import collections
import io
import json
import os
import re
import sqlite3
import threading
import time
import urllib.request
import zipfile
from datetime import date

from PIL import Image, ImageOps

from . import datefix, diag, downloads, faces, jobs, metadata, paths, tooearly
from .catalog import Library, add_column, now

np, cv2 = faces.np, faces.cv2

# --------------------------------------------------------------------------- tuning (measured: docs/printed-dates.md)
SMALL_SIDE, FIND_SIDE = 640, 960   # the finder looks at small pictures and stills in 640, at photos in 960
OPEN_SIDE = 2400                   # and the reader gets the line cut out of the photo at this size
INK = 0.30                         # the finder: how sure a dot is part of writing...
LINE = 0.50                        # ...and a whole line, on average
MIN_SCORE = 0.45                   # the reader: the letter it was least sure of
SURE_SCORE = 0.70                  # over this the date is ticked on the Dates page
MAX_LINES = 80                     # a page of text isn't a photo with a date on it; a sheet of 30 stills is
FIRST_YEAR = 1950

# The package is where the makers of the readers publish them; the file at this address never changes
PACKAGE = ("https://files.pythonhosted.org/packages/95/6b/9867b4316ef83931a631470c9a79145a4f1206866085363b012b7bf58c75/"
           "rapidocr-3.10.1-py3-none-any.whl")
MODELS = {
    "finder": ("PP-OCRv6_det_small.onnx", "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f"),
    "reader": ("PP-OCRv6_rec_small.onnx", "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884"),
}
DOWNLOAD_MB = 27

SCHEMA = """
CREATE TABLE IF NOT EXISTS printed_dates (
    photo_id INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE,
    quick_hash TEXT,
    date TEXT,                          -- YYYY-MM-DD, or NULL: looked at, no date on it
    other TEXT,                         -- 6/7/98 can be June 7 or July 6: the second way to read it
    more TEXT,                          -- the other dates on a sheet of stills or an album page, with a comma between them
    score REAL,
    x REAL, y REAL, w REAL, h REAL,     -- where, as a fraction of the (upright) picture
    answer TEXT,                        -- 'no': somebody said it isn't the photo's date
    read_at TEXT,
    at REAL,                            -- a video: the second where the date can be seen best
    spans TEXT                          -- a video: [[date, second it starts], ...]
);
"""
NEW_COLUMNS = {"at": "REAL", "spans": "TEXT"}  # (after 2.62)
UNSURE = "COALESCE(p.date_source,'') NOT IN ('user','claude') AND (p.taken_at IS NULL OR p.date_source IS NULL OR p.date_source IN (" + \
    ",".join(f"'{s}'" for s in sorted(metadata.UNCERTAIN_SOURCES)) + "))"
STATE_KEY = "printed_state"  # "" never asked for | running | paused | stopped | done


def ensure_schema(c) -> None:
    c.executescript(SCHEMA)
    have = {r[1] for r in c.execute("PRAGMA table_info(printed_dates)")}
    for name, kind in NEW_COLUMNS.items():
        if name not in have:
            add_column(c, "printed_dates", f"{name} {kind}")


# --------------------------------------------------------------------------- what a line of writing says
_MONTHS = ("JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST", "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER")
_MONTH = {m[:3]: i + 1 for i, m in enumerate(_MONTHS)}
_AS_LETTER = str.maketrans("015682", "OISGBZ")
_AS_DIGIT = str.maketrans("OoQDIil|", "00001111")
_YEAR = r"((?:19|20)\d\d|'\d\d)"
_CLOCK = re.compile(r"(?:\b(?:AM|PM)\s*)?\b\d{1,2}:\d\d(?::\d\d)?\s*(?:AM|PM)?(?![A-Z0-9])|\b(?:AM|PM)\b", re.I)


def _day(y: str, m: int, d: int) -> str | None:
    n = int(y.strip("'"))
    if len(y.strip("'")) == 2:
        n += 2000 if n <= date.today().year % 100 else 1900
    try:
        got = date(n, m, d)
    except ValueError:
        return None
    return got.isoformat() if FIRST_YEAR <= n and got <= date.today() else None


def _cut_short(year: str) -> bool:
    """"JUL.11 20": far more likely 2002 with its end lost in a bright spot than the year 2020."""
    return year in ("19", "20")


def dates_in(text: str) -> list[str]:
    """The dates a printed line can mean: none, one, or two when the day and the month could be either way round.
    The whole line has to be a date (a time beside it is fine): a sentence with a year in it is no stamp."""
    s = " ".join(_CLOCK.sub(" ", re.sub("[’‘`´]", "'", text)).split()).strip(" .,-/:")
    # JUN.22 1998, JUN. 5 '98, 22 JUN 1998: the reader often loses the gap ("JUN.51998")
    for word, day, year in ((1, 2, 3), (2, 1, 3)):
        parts = {word: r"([A-Z0-9]{3,4}|[A-Z]{3,9})", day: r"([\dOoIl|]{1,2})", year: r"((?:19|20)\d\d|'?\d\d)"}
        m = re.fullmatch(r"[\s.,\-/]*".join(parts[i] for i in (1, 2, 3)), s, re.I)
        if m:
            name = m[word].upper()[:3].translate(_AS_LETTER)
            if name in _MONTH and _MONTHS[_MONTH[name] - 1].startswith(name + m[word].upper()[3:]) and not _cut_short(m[year]):
                got = _day(m[year], _MONTH[name], int(m[day].translate(_AS_DIGIT)))
                return [got] if got else []
    s = re.sub(r"(?<!\d)0(\d\d)(?!\d)", r"'\1", s.translate(_AS_DIGIT))  # the ' of a film camera's '98 looks like a 0 to the reader
    sep = r"\s*[\s./\-,:]\s*"
    if m := re.fullmatch(rf"{_YEAR}{sep}(\d{{1,2}}){sep}(\d{{1,2}})", s):  # '98 6 22, 1998/06/22
        got = _day(m[1], int(m[2]), int(m[3]))
        return [got] if got else []
    if m := re.fullmatch(rf"(\d{{1,2}}){sep}(\d{{1,2}}){sep}((?:19|20)\d\d|'?\d\d)", s):  # 6/22/98, 22.6.1998
        a, b = int(m[1]), int(m[2])
        both = [] if _cut_short(m[3]) else [_day(m[3], a, b), _day(m[3], b, a)]  # the month first, as in the US
        if len(m[1]) == 2 and re.fullmatch(r"\d\d?", m[3]):  # 98 6 22: the reader missed the ' of a camera that prints the year first
            first = _day(m[1], b, int(m[3]))
            both = [first] + both if first and not any(x and x < "2010" for x in both) else both
        return list(dict.fromkeys(x for x in both if x))[:2]
    return []


# --------------------------------------------------------------------------- the readers
def find_model(kind: str) -> str | None:
    for d in (*faces.model_dirs(), downloads.on_drive()):
        p = os.path.join(d or "", MODELS[kind][0])
        if d and os.path.isfile(p) and os.path.getsize(p) > 100_000:
            return p
    return None


def _settle() -> None:
    """Before a task: one on the drive that got damaged goes (and is downloaded again), and the drive gets what only this computer has."""
    have = [(p, MODELS[k][1]) for k in MODELS if (p := find_model(k))]
    downloads.carry([(p, sha) for p, sha in have if downloads.sound(p, sha) and p.startswith(paths.app_data_dir())])


def support() -> dict:
    if np is None or cv2 is None or not hasattr(cv2, "dnn"):
        return {"ok": False, "reason": "Reading printed dates isn't included in this copy of the app."}
    return {"ok": True, "models_ready": all(find_model(k) for k in MODELS), "download_mb": DOWNLOAD_MB}


def download_models(progress=None, stop=None) -> bool:
    """Fetch the readers once, checked against known fingerprints. False: stopped halfway."""
    dest = downloads.home(os.path.join(paths.app_data_dir(), "models"), DOWNLOAD_MB * 1_000_000)
    got = io.BytesIO()  # 27 MB, and only the two readers in it are kept
    req = urllib.request.Request(PACKAGE, headers={"User-Agent": "FamilyPhotos"})
    with urllib.request.urlopen(req, timeout=60) as r:
        while chunk := r.read(1 << 16):
            if stop is not None and stop.is_set():
                return False
            got.write(chunk)
            if progress:
                progress(got.tell())
    try:
        with zipfile.ZipFile(got) as z:
            for name, sha in MODELS.values():
                tmp = os.path.join(dest, name + downloads.PART)
                try:
                    with open(tmp, "wb") as f:
                        f.write(z.read("rapidocr/models/" + name))
                    if faces._sha256(tmp) != sha:
                        raise ValueError(name)
                    downloads.keep(tmp, os.path.join(dest, name))
                finally:
                    downloads.drop(tmp)
    except (zipfile.BadZipFile, KeyError, ValueError) as e:
        raise RuntimeError("The date reader didn't download properly. Try again later.") from e
    return True


class Found:
    """`dates`: the ways to read the line it was surest of. `more`: other dates elsewhere on the picture, or in the video."""
    __slots__ = ("dates", "text", "score", "box", "more", "at", "spans")

    def __init__(self, dates, text, score, box, more=()):
        self.dates, self.text, self.score, self.box, self.more = dates, text, score, box, list(more)
        self.at, self.spans = None, None  # in a video (tapedates.days)


class Engine:
    # the reader knows 18,000 signs, most of them Chinese; these are the ones a date can have, and where they are in its list
    SIGNS = {33 + i: ch for i, ch in enumerate("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")}
    SIGNS |= {7: "'", 12: ",", 13: "-", 14: ".", 15: "/", 16: ":", 28: "'", 702: "'", 703: "'", 18709: " "}
    TALL, WIDEST = 48, 960

    def __init__(self):
        got = {k: find_model(k) for k in MODELS}
        if not all(p and downloads.sound(p, MODELS[k][1]) for k, p in got.items()):
            raise RuntimeError("The date reader isn't downloaded yet.")
        self.find_net = cv2.dnn.readNet(got["finder"])
        self.read_net = cv2.dnn.readNet(got["reader"])
        self.lock = threading.Lock()
        # The widest line first, a blank one. OpenCV 5.1 gets a part of the reader ready for the first line it sees: when that is a narrow one
        # (up to 96 dots), a wider one later is written past the end of its memory, and Windows ends the app at once (0xC0000409 in cv2.pyd).
        self.read(np.zeros((self.TALL, self.WIDEST, 3), np.uint8))

    def lines(self, rgb: "np.ndarray") -> list[tuple[float, float, float, float]]:
        """Where there is a line of writing: x, y, w, h as fractions of the picture, the lowest first."""
        H, W = rgb.shape[:2]
        s = (SMALL_SIDE if max(H, W) <= SMALL_SIDE else FIND_SIDE) / max(H, W)
        w, h = (max(32, round(v * s / 32) * 32) for v in (W, H))
        x = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)[:, :, ::-1].astype(np.float32) / 255
        x = (x - np.float32((0.485, 0.456, 0.406))) / np.float32((0.229, 0.224, 0.225))
        self.find_net.setInput(x.transpose(2, 0, 1)[None])
        ink = self.find_net.forward()[0, 0]
        out = []
        for c in cv2.findContours((ink > INK).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
            bx, by, bw, bh = cv2.boundingRect(c)
            long, short = max(bw, bh), min(bw, bh)
            if short < 4 or long < 1.5 * short or short > 0.15 * min(w, h):
                continue
            mask = np.zeros((bh, bw), np.uint8)
            cv2.drawContours(mask, [c - (bx, by)], -1, 1, -1)
            if cv2.mean(ink[by:by + bh, bx:bx + bw], mask)[0] < LINE:
                continue
            grow = 0.45 * short  # the finder marks the middle of the letters
            x0, y0 = max(0.0, bx - grow), max(0.0, by - grow)
            out.append((x0 / w, y0 / h, (min(w, bx + bw + grow) - x0) / w, (min(h, by + bh + grow) - y0) / h))
        out.sort(key=lambda b: -b[1])
        return out

    def read(self, cut: "np.ndarray") -> tuple[str, float]:
        """What a line says, and how sure the reader was of the letter it was least sure of."""
        h, w = cut.shape[:2]
        x = cv2.resize(cut, (min(self.WIDEST, max(48, round(self.TALL * w / h / 8) * 8)), self.TALL), interpolation=cv2.INTER_CUBIC)
        self.read_net.setInput((x[:, :, ::-1].astype(np.float32) / 127.5 - 1).transpose(2, 0, 1)[None])
        p = self.read_net.forward()[0]
        text, score, before = "", 1.0, 0
        for k, v in zip(p.argmax(axis=1).tolist(), p.max(axis=1).tolist()):
            if k and k != before:
                ch = self.SIGNS.get(k, "?")
                text += ch
                if ch.isalnum() or ch == "?":
                    score = min(score, v)
            before = k
        return text.strip(), score if text else 0.0

    def analyze(self, img: Image.Image) -> Found | None:
        """The date printed on this picture, if there is one, and the others on a page with several."""
        rgb = np.asarray(img.convert("RGB"))
        H, W = rgb.shape[:2]
        with self.lock:
            lines = self.lines(rgb)
            if len(lines) > MAX_LINES:
                return None
            hits: dict[str, list[Found]] = {}
            for x, y, w, h in _joined(lines, W / H):
                cut = rgb[int(y * H):max(int(y * H) + 1, round((y + h) * H)), int(x * W):max(int(x * W) + 1, round((x + w) * W))]
                ways = [cut] if cut.shape[1] >= cut.shape[0] else [np.rot90(cut, 1), np.rot90(cut, 3)]  # a photo scanned on its side
                for way in ways:
                    text, score = self.read(np.ascontiguousarray(way))
                    dates = dates_in(text) if score >= MIN_SCORE else []
                    if dates:
                        hits.setdefault(dates[0], []).append(Found(dates, text, round(score, 3), (x, y, w, h)))
        if not hits:
            return None
        best = max((f for fs in hits.values() for f in fs), key=lambda f: f.score)
        best.more = sorted(d for d, fs in hits.items() if d != best.dates[0] and (len(fs) > 1 or fs[0].score >= SURE_SCORE))
        return best


def _joined(lines, aspect: float) -> list[tuple[float, float, float, float]]:
    """The lines, and then neighbours on one line as one: a wide gap ("JUN.22    1998") makes two of a date."""
    out = list(lines)
    for i, a in enumerate(lines):
        for b in lines[i + 1:]:
            left, right = (a, b) if a[0] <= b[0] else (b, a)
            tall = max(a[3], b[3])
            gap = (right[0] - left[0] - left[2]) * aspect
            if abs((a[1] + a[3] / 2) - (b[1] + b[3] / 2)) < 0.35 * tall and min(a[3], b[3]) > 0.6 * tall and gap < 3 * tall:
                x, y = left[0], min(a[1], b[1])
                out.append((x, y, max(a[0] + a[2], b[0] + b[2]) - x, max(a[1] + a[3], b[1] + b[3]) - y))
    return out


_engine: Engine | None = None
_making = threading.Lock()


def engine() -> Engine:
    """One pair of readers for the task and the dialog together."""
    global _engine
    with _making:
        if _engine is None:
            _engine = Engine()
        return _engine


# --------------------------------------------------------------------------- one photo
def open_photo(lib: Library, r) -> Image.Image | None:
    """The photo, upright, big enough to read small writing. The preview when the file can't be opened."""
    for path in (lib.abs_path(r["path"]), r["thumb"] and os.path.join(lib.lib_dir, *r["thumb"].split("/"))):
        if not path:
            continue
        try:
            with Image.open(path) as im:
                im.draft("RGB", (OPEN_SIDE, OPEN_SIDE))
                im = ImageOps.exif_transpose(im)
                im.thumbnail((OPEN_SIDE, OPEN_SIDE), Image.Resampling.BILINEAR)
                return im.convert("RGB")
        except Exception:  # noqa: BLE001 - not a picture, gone, or damaged
            continue
    return None


def _keep(c, r, found: Found | None) -> None:
    d = found.dates if found else []
    c.execute("INSERT INTO printed_dates(photo_id, quick_hash, date, other, more, score, x, y, w, h, read_at, at, spans) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)"
              " ON CONFLICT(photo_id) DO UPDATE SET answer=CASE WHEN date IS excluded.date THEN answer END, quick_hash=excluded.quick_hash,"
              " date=excluded.date, other=excluded.other, more=excluded.more, score=excluded.score, x=excluded.x, y=excluded.y, w=excluded.w, h=excluded.h,"
              " read_at=excluded.read_at, at=excluded.at, spans=excluded.spans",
              (r["id"], r["quick_hash"], d[0] if d else None, d[1] if len(d) > 1 else None, ",".join(found.more) if found and found.more else None, found.score if found else None,
               *(found.box if found else (None,) * 4), now(), found.at if found else None,
               json.dumps(found.spans) if found and found.spans else None))


ROW = "p.id, p.path, p.kind, p.thumb, p.quick_hash"


def of_photo(lib: Library, pid: int, eng=None) -> dict:
    """The printed date of one photo, for the open Fix the date: from the catalog, or read now."""
    c = lib.conn()
    r = c.execute(f"SELECT {ROW}, d.photo_id AS seen, d.date, d.other, d.more, d.quick_hash AS was FROM photos p"
                  " LEFT JOIN printed_dates d ON d.photo_id=p.id WHERE p.id=?", (pid,)).fetchone()
    if not r or r["kind"] not in ("photo", "video"):
        return {"state": "none", "dates": []}
    if r["seen"] is None or (r["was"] or "") != (r["quick_hash"] or ""):
        if eng is None and not support().get("models_ready"):
            return {"state": "ask" if support()["ok"] else "none", "dates": [], "download_mb": DOWNLOAD_MB}
        if r["kind"] == "video":  # takes minutes: `PrintedJob` does it, once somebody asks
            return {"state": "offer" if can_read_videos() else "none", "dates": []}
        img = open_photo(lib, r)
        if img is None:
            return {"state": "none", "dates": []}
        found = (eng or engine()).analyze(img)
        _keep(c, r, found)
        c.commit()
        dates, more = (found.dates, found.more) if found else ([], [])
    else:
        dates, more = [x for x in (r["date"], r["other"]) if x], (r["more"] or "").split(",") if r["more"] else []
    return {"state": "found" if dates else "none", "dates": [{"date": x, "label": datefix.describe_typed(x), "early": [p["name"] for p in tooearly.who(c, pid, x)]} for x in dates],
            "more": [{"date": x, "label": datefix.describe_typed(x)} for x in more]}


def strip(lib: Library, pid: int) -> bytes | None:
    """The printed date, cut out of the photo, so the family can check it with their own eyes."""
    r = lib.conn().execute(f"SELECT {ROW}, d.x, d.y, d.w, d.h, d.at FROM printed_dates d JOIN photos p ON p.id=d.photo_id"
                           " WHERE p.id=? AND d.date IS NOT NULL", (pid,)).fetchone()
    img = r and (tapedates.still_at(lib.abs_path(r["path"]), r["at"] or 0) if r["kind"] == "video" else open_photo(lib, r))
    if not img:
        return None
    W, H = img.size
    x, y, w, h = r["x"] * W, r["y"] * H, r["w"] * W, r["h"] * H
    pad = 0.35 * min(w, h)
    cut = img.crop((int(max(0, x - pad)), int(max(0, y - pad)), int(min(W, x + w + pad)), int(min(H, y + h + pad))))
    s = 72 / min(cut.size)
    cut = cut.resize((max(1, round(cut.width * s)), max(1, round(cut.height * s))), Image.Resampling.BICUBIC)
    out = io.BytesIO()
    cut.save(out, "JPEG", quality=88)
    return out.getvalue()


# --------------------------------------------------------------------------- the list on the Dates page
LIVE = "p.status NOT IN ('missing','archived')"
WAITING = f" FROM printed_dates d JOIN photos p ON p.id=d.photo_id WHERE d.date IS NOT NULL AND d.answer IS NULL AND {LIVE} AND {UNSURE}"


def waiting(lib: Library) -> int:
    return lib.conn().execute("SELECT COUNT(*)" + WAITING).fetchone()[0]


def _sure(r, early=()) -> bool:
    """Ticked from the start. Not when somebody in it wasn't born yet (`early`), it was hard to read, can be read two ways, isn't the only date on a photo (a tape often has several
    days), or is the January 1 of a camera whose clock was never set."""
    return not early and r["score"] >= SURE_SCORE and not r["other"] and (not r["more"] or r["kind"] == "video") and "-01-01" not in f"{r['date']},{r['more'] or ''}"


def to_answer(lib: Library, limit: int = 60) -> list[dict]:
    c, out = lib.conn(), []
    for r in c.execute(f"SELECT p.id, p.filename, p.path, p.thumb, p.kind, p.taken_at, d.date, d.other, d.more, d.score{WAITING}"
                       " ORDER BY p.folder, p.filename LIMIT ?", (limit,)).fetchall():
        early = [x["name"] for x in tooearly.who(c, r["id"], r["date"])]
        out.append({**{k: r[k] for k in ("id", "filename", "path", "thumb", "kind", "taken_at", "date", "other", "more")}, "label": datefix.describe_typed(r["date"]),
                    "more_labels": [datefix.describe_typed(x) for x in (r["more"] or "").split(",") if x], "early": early, "sure": _sure(r, early)})
    return out


def accept(lib: Library, ids=None) -> list[int]:
    """The family says these printed dates are right (no ids: every one that is sure). Kept like a date typed by hand, so it can be undone."""
    c = lib.conn()
    rows = c.execute("SELECT p.id, p.kind, d.date, d.other, d.more, d.score" + WAITING).fetchall()
    want = None if ids is None else {int(i) for i in ids}
    rows = [r for r in rows if (_sure(r, tooearly.who(c, r["id"], r["date"])) if want is None else r["id"] in want)]
    done = [r["id"] for r in rows]
    prev = datefix.before(lib, done)
    c.executemany("UPDATE photos SET taken_at=?, date_source='user' WHERE id=?", [(r["date"] + "T12:00:00", r["id"]) for r in rows])
    for r in rows:
        if r["kind"] == "video" and r["more"]:  # every day on the tape: it shows up for each of them
            datefix.set_other_days(c, r["id"], r["more"].split(","))
    datefix.remember(lib, done, prev)
    c.commit()
    return done


def days_in(c, pid: int, taken_at: str | None) -> list[dict]:
    """Where each day starts in a video with several, for the video's own page. Only once somebody said that these are its days."""
    r = c.execute("SELECT spans FROM printed_dates WHERE photo_id=? AND spans IS NOT NULL", (pid,)).fetchone()
    its = {(taken_at or "")[:10], *datefix.other_days(c, pid)}
    out = [{"date": d, "label": datefix.describe_typed(d), "at": at} for d, at in (json.loads(r["spans"]) if r else []) if d in its]
    return out if len(out) > 1 else []


def dismiss(lib: Library, ids) -> int:
    c = lib.conn()
    c.executemany("UPDATE printed_dates SET answer='no' WHERE photo_id=?", [(int(i),) for i in ids])
    c.commit()
    return len(ids)


# --------------------------------------------------------------------------- the task
TODO = (f" FROM photos p LEFT JOIN printed_dates d ON d.photo_id=p.id WHERE p.status='ok' AND p.kind=? AND {UNSURE}"
        " AND (d.photo_id IS NULL OR COALESCE(d.quick_hash,'')!=COALESCE(p.quick_hash,''))")


def can_read_videos() -> bool:
    from .scanner import find_ffmpeg

    return bool(find_ffmpeg())


def to_check(lib: Library, kind: str | None = None) -> int:
    """How many photos, videos, or both."""
    if kind is None:
        return to_check(lib, "photo") + to_check(lib, "video")
    if kind == "video" and not can_read_videos():
        return 0
    return lib.conn().execute("SELECT COUNT(*)" + TODO, (kind,)).fetchone()[0]


def wanted(lib: Library) -> bool:
    """Somebody asked for printed dates on this drive and didn't stop it, and there are photos left to look at."""
    return lib.meta_get(STATE_KEY, "") in ("running", "done") and bool(support().get("models_ready")) and to_check(lib) > 0


def _remember(db_path: str, value: str) -> None:
    """So it carries on by itself the next time the app opens."""
    try:
        c = sqlite3.connect(db_path, timeout=30)
        try:
            with c:
                c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (STATE_KEY, value))
        finally:
            c.close()
    except sqlite3.Error:
        pass


class _Ctl(jobs.Job):
    def __init__(self, db_path: str, stop, busy):
        super().__init__("printed", "Finding Printed Dates", stop=stop, unit="photos", busy=busy)
        self.db_path = db_path
        self.keeps = True  # what somebody presses here is still so the next time the app opens (not for one video by itself)

    def _keep(self, value: str) -> None:
        if self.keeps:
            _remember(self.db_path, value)

    def pause(self) -> None:
        super().pause()
        self._keep("paused")

    def resume(self) -> None:
        super().resume()
        self._keep("running")

    def cancel(self) -> None:
        super().cancel()
        self._keep("stopped")


class PrintedJob:
    """Look for a printed date on every photo whose date is only a guess, then on every such video. It gives way to every other task
    (`busy`), apart from the photo or video somebody has open (`first`, `ask`): that one is read as soon as the readers are here.
    `only`: nothing but that one."""

    def __init__(self, lib: Library, engine_factory=None, busy=lambda: False, first: int | None = None, start_paused: bool = False, only: bool = False):
        self.lib, self.engine_factory, self.only = lib, engine_factory, only
        self.asked = collections.deque([first] if first else [])
        self.unit, self.videos, self.now = "photos", 0, None  # `now`: the video it is in, and how far, 0 to 1
        self.state, self.message, self.error_id = "starting", "", None
        self.total = self.done = self.found = 0
        self.stop = threading.Event()
        self.ctl = _Ctl(lib.db_path, self.stop, lambda: False if self.asked or self.now and self.now[2] else busy())
        self.ctl.keeps = not only
        if start_paused:
            self.ctl.pause()
        self.thread = threading.Thread(target=self._work, name="printed", daemon=True)

    def start(self) -> "PrintedJob":
        self.ctl._keep("paused" if self.ctl.paused else "running")
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def ask(self, pid: int) -> None:
        """Somebody has this one open: before the others."""
        if pid not in self.asked and not (self.now and self.now[0] == pid):
            self.asked.append(pid)

    def all_of_them(self) -> None:
        """It was here for one video, and now somebody wants the rest looked at too."""
        self.only, self.ctl.keeps = False, True
        self.ctl._keep("paused" if self.ctl.paused else "running")

    def at_work_on(self, pid: int) -> str:
        """What to say on the page of this one, or "" when it isn't its turn."""
        if not self.active or not (pid in self.asked or self.now and self.now[0] == pid):
            return ""
        if self.ctl.paused:
            return "Paused. Press Resume in the bar at the bottom to go on."
        return self.message or (f"Looking through the video: {round(self.now[1] * 100)}%" if self.now and self.now[0] == pid else "Getting ready to look through the video…")

    @property
    def active(self) -> bool:
        return self.state in ("starting", "downloading", "reading")

    def status(self) -> dict:
        s = self.ctl.status()
        return {"state": self.state, "total": self.total, "done": self.done, "found": self.found, "message": self.message, "unit": self.unit,
                "paused": self.ctl.paused, "waiting": s["state"] == "waiting", "eta_seconds": s["eta_seconds"], "error_id": self.error_id}

    def _work(self) -> None:
        end = "failed"
        try:
            end = self._run()
            self.state = {"done": "done", "stopped": "cancelled"}[end]
        except Exception as e:  # noqa: BLE001
            self.error_id = diag.record("Reading printed dates", e)
            self.message = f"Stopped. {diag.plain(e)}"
            self.state = "error"
        finally:
            self.ctl.finish(end)
            self.lib.close()

    def _run(self) -> str:
        c = self.lib.conn()
        if self.engine_factory is None and support()["ok"]:
            _settle()
        if self.engine_factory is None and not support()["models_ready"]:
            self.state = "downloading"

            def said(got):
                self.message = f"Downloading the date reader: {got // 1_000_000} of {DOWNLOAD_MB} MB, only this once"
                self.ctl.note = self.message

            if not download_models(said, self.stop):
                return self._stopped()
            self.message = self.ctl.note = ""
        eng = (self.engine_factory or engine)()
        self._those_asked_for(c, eng)
        self.state = "reading"
        tried: set[int] = set()

        def left(kind):
            return [r for r in c.execute(f"SELECT {ROW}{TODO} ORDER BY p.folder, p.filename", (kind,)).fetchall() if r["id"] not in tried]

        looked = {"photos": 0, "videos": 0}
        while not self.only:  # photos that came in meanwhile are looked at too
            if not self._go_on(c, eng):
                return self._stopped()
            todo = left("photo")
            if not todo:
                videos = left("video") if can_read_videos() else []
                if not videos:
                    if self.asked:
                        continue
                    break
                self._now_for("videos", looked["videos"], looked["videos"] + len(videos))
                tried.add(videos[0]["id"])
                if self._look_through(c, eng, videos[0]) is None:
                    return self._stopped()
                looked["videos"] = self.done = self.done + 1
                self.ctl.progress(self.done, self.total)
                continue
            self._now_for("photos", looked["photos"], looked["photos"])
            tried |= {r["id"] for r in todo}
            self.total += len(todo)
            for r, img in jobs.prefetch(self._open, todo, self.ctl, workers=2, ahead=4):
                if not self._go_on(c, eng):
                    return self._stopped()
                if img is not None:
                    self._look(c, eng, r, img)
                looked["photos"] = self.done = self.done + 1
                self.ctl.progress(self.done, self.total)
            if self.stop.is_set():
                return self._stopped()
        if self.stop.is_set():
            return self._stopped()
        if not self.only:
            _remember(self.lib.db_path, "done")
            what = " and ".join(diag.n_of(n, k[:-1]) for k, n in looked.items() if n) or "0 photos"
            self.message = f"Looked at {what}, and found {diag.n_of(self.found, 'printed date')}."
        return "done"

    def _now_for(self, unit: str, done: int, total: int) -> None:
        self.unit = self.ctl.unit = unit
        self.done, self.total = done, total
        self.ctl.progress(done, total)

    def _go_on(self, c, eng) -> bool:
        """Between two pieces of work. The one somebody has open comes in between."""
        if not self.ctl.checkpoint():
            return False
        self._those_asked_for(c, eng)
        return not self.stop.is_set()

    def _those_asked_for(self, c, eng) -> None:
        while self.asked and not self.stop.is_set():
            r = c.execute(f"SELECT {ROW} FROM photos p WHERE p.id=?", (self.asked[0],)).fetchone()
            if r and r["kind"] == "video" and can_read_videos():
                self._look_through(c, eng, r, asked=True)
            elif r and r["kind"] == "photo":
                self.found += of_photo(self.lib, r["id"], eng)["state"] == "found"
            self.asked.popleft()

    def _stopped(self) -> str:
        self.message = "Stopped. Start it again to carry on where it left off."
        return "stopped"

    def _open(self, r):
        return r, open_photo(self.lib, r) if self.ctl.wait_while_paused() else None

    def _look_through(self, c, eng, r, asked: bool = False) -> bool | None:
        """One video from start to end. None: stopped. False: the drive went away, so nothing is said about this video."""
        path = self.lib.abs_path(r["path"])
        was, self.now = self.now, [r["id"], 0.0, asked]
        frames = None
        try:
            if not os.path.isfile(path):
                return False
            secs, wide = tapedates.about(path)
            reads, frames, began = [], tapedates.stills(path, wide), self.ctl.active_seconds()
            for t, img in frames:
                if not (self._go_on(c, eng) if not asked else self.ctl.checkpoint()):
                    return None
                found = img and self._read(eng, img)
                if found:
                    reads.append((t, found))
                if secs:
                    self.now[1] = min(1.0, t / secs)
                    if not asked:
                        self.ctl.progress(self.done + self.now[1], self.total)
            if not os.path.isfile(path):
                return False
            self._save(c, r, tapedates.days(reads))
            if secs:
                jobs.tell_speed("printed", "video seconds", secs, self.ctl.active_seconds() - began)
            return True
        finally:
            if frames:
                frames.close()
            self.now = was

    def _read(self, eng, img) -> Found | None:
        try:
            return eng.analyze(img)
        except (cv2.error, OSError, ValueError) as e:
            diag.record("Reading the printed date of one photo", e)
            return None

    def _look(self, c, eng, r, img) -> None:
        self._save(c, r, self._read(eng, img))

    def _save(self, c, r, found: Found | None) -> None:
        try:
            _keep(c, r, found)
            c.commit()  # after every photo: the family's own changes never wait for this
            self.found += found is not None
        except sqlite3.IntegrityError:  # deleted or hidden while it was being looked at
            c.rollback()


from . import tapedates  # noqa: E402 - it takes its scores and `Found` from here

"""Speech to text for home videos, run on this computer with whisper.cpp. Nothing is uploaded.

How it works:
  * Each video is done in 5-minute pieces: ffmpeg cuts out the sound of one piece (to a temporary file in this
    computer's app data folder), whisper turns it into timed lines, and the lines go into the catalog at once.
    So Stop loses at most the piece in progress, and the next Start carries on from there, even days later.
  * Pause suspends the programs in place; Resume continues the same second. The processor limit
    (jobs.py) caps whisper and ffmpeg while they run, and can be changed while they run.
  * Tapes the old transcription script (transcribe.ps1) already finished are imported, not redone: it left
    transcripts\\NN.csv plus NN.done next to itself, NN being the "NN of 42" tape number in the file name.
    The app also uses that script's copy of whisper and the speech model, so nothing is downloaded twice.
  * When a video is finished its transcript is also saved as an .srt subtitle file in _PhotoLibrary/transcripts,
    so it travels with the drive and other players can show it.
  * Videos are never changed. The whisper prompt is primed with the People names in this catalog, so family
    names come out spelled the family's way (no names are kept in the app itself).
"""
from __future__ import annotations

import csv
import glob
import hashlib
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile

from . import diag, downloads, jobs, paths
from .catalog import Library

log = logging.getLogger("familyphotos")

CHUNK_SECONDS = 300
MODEL = "small.en"
# SHA-1 of the speech models, from whisper.cpp's models/README.md
MODEL_SHA1 = {
    "small.en": "db8a495a91d927739e50b3fc1cc4c6b8f6c2d022",
    "base.en": "137c40403d78fd54d454da0f9bd998f78703390c",
    "tiny.en": "c78c86eb1a8faa21b369bcd33207cc90d64ae9df",
}
MODEL_MB = {"small.en": 466, "base.en": 142, "tiny.en": 75}
MODEL_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-{model}.bin"
# The speech program is in the app (tools/build_app.py puts it there). For Windows it's one whisper.cpp made ready: this very file, never
# "the newest release". From 1.9.4 on their releases have no program for Windows any more, and speech to text couldn't be set up.
WHISPER_READY = "v1.9.2"
WHISPER_ZIP = f"https://github.com/ggml-org/whisper.cpp/releases/download/{WHISPER_READY}/whisper-bin-x64.zip"
WHISPER_SHA256 = "49dcc16de826f20bd53d44f947a1ae49dfa81f86cad67a64d80820cb192d674a"
WHISPER_MB = 8
WHISPER_FILES = re.compile(r"(whisper-cli\.exe|whisper\.dll|ggml[\w.-]*\.dll)", re.I)  # what it needs of all that is in there
WHISPER_BUILT = "v1.9.6@96ec4d9823e9d0211944172da35f9f29134af990"  # made from source for the Mac and Linux apps
EXE_NAMES = ("whisper-cli.exe", "main.exe", "whisper-cli")
TAPE_RX = re.compile(r"(\d+)\s+of\s+\d+", re.I)
TAPE_NAME_RX = re.compile(r"(?<![a-z])(?:tape|vhs|cassette)[\s_#.-]*(?:no\.?\s*)?(\d{1,3})(?!\d)", re.I)  # "Tape 12.mp4", "VHS_03.avi"
NOISE = {"[blank_audio]", "[ silence ]", "[silence]", "(silence)", "[no speech]"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS transcript_segments (
    photo_id INTEGER NOT NULL,
    start_ms INTEGER NOT NULL,
    end_ms INTEGER NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_tseg_photo ON transcript_segments(photo_id, start_ms);
CREATE TABLE IF NOT EXISTS transcript_progress (
    photo_id INTEGER PRIMARY KEY,
    done_ms INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER,
    state TEXT NOT NULL DEFAULT 'partial',   -- partial | done | failed
    source TEXT,                             -- app | script
    model TEXT,
    updated_at TEXT
);
"""


class CantTranscribe(Exception):
    pass


def ensure_schema(c: sqlite3.Connection) -> None:
    c.executescript(SCHEMA)
    c.commit()


# ------------------------------------------------------------------ where things are
def tool_dir() -> str:
    return os.path.join(paths.app_data_dir(), "whisper")


def script_dirs() -> list[str]:
    """Folders the old transcription script may live in (Documents\\PhotoCatalog, also under OneDrive)."""
    out = []
    env = os.environ.get("FAMILYPHOTOS_SCRIPT_DIR")
    if env:
        out.append(env)
    home = os.path.expanduser("~")
    for docs in (os.path.join(home, "Documents"), os.path.join(os.environ.get("OneDrive", ""), "Documents")
                 if os.environ.get("OneDrive") else None, os.path.join(home, "OneDrive", "Documents")):
        if docs:
            out.append(os.path.join(docs, "PhotoCatalog"))
    seen, uniq = set(), []
    for d in out:
        k = os.path.normcase(os.path.abspath(d))
        if k not in seen and os.path.isdir(d):
            seen.add(k)
            uniq.append(d)
    return uniq


def _find_exe(folder: str) -> str | None:
    best = None
    for root, _dirs, files in os.walk(folder):
        for name in EXE_NAMES:
            if name in files:
                cand = os.path.join(root, name)
                if best is None or EXE_NAMES.index(name) < EXE_NAMES.index(os.path.basename(best)):
                    best = cand
    return best


def bundled_dir() -> str | None:
    """The app carries the speech program itself."""
    base = getattr(sys, "_MEIPASS", None)
    return os.path.join(base, "whisper") if base else None


def find_tools(model: str = MODEL) -> tuple[str | None, str | None]:
    """(whisper program, speech model file): the app's own copy first, then the old script's copy; the model on the drive when this computer has none."""
    exe = mod = None
    for folder in [d for d in (bundled_dir(), tool_dir()) if d] + [os.path.join(d, "tools", "whisper") for d in script_dirs()]:
        if not os.path.isdir(folder):
            continue
        e = _find_exe(folder)
        m = os.path.join(folder, f"ggml-{model}.bin")
        if e and not exe:
            exe = e
        if os.path.isfile(m) and os.path.getsize(m) > 10_000_000 and not mod:
            mod = m
    if not mod and (d := downloads.on_drive()):
        m = os.path.join(d, f"ggml-{model}.bin")
        if os.path.isfile(m) and os.path.getsize(m) > 10_000_000:
            mod = m
    return exe, mod


def supported() -> bool:
    return sys.platform == "win32" or ENGINE is not whisper_engine or bool(find_tools()[0])


# ------------------------------------------------------------------ setup (download once, on request)
class Setup:
    def __init__(self):
        self.lock = threading.Lock()
        self.state, self.progress, self.error, self.step = "idle", 0.0, None, ""

    def status(self) -> dict:
        exe, mod = find_tools()
        ready = (bool(exe) and bool(mod)) or ENGINE is not whisper_engine
        return {"installed": ready, "supported": supported(), "state": self.state,
                "progress": round(self.progress, 3), "error": self.error, "step": self.step,
                "for_drive": not mod and downloads.room(MODEL_MB[MODEL] * 1_048_576),
                "download_mb": (0 if exe else WHISPER_MB) + (0 if mod else MODEL_MB[MODEL]),
                "uses_script_copy": bool(exe and not exe.startswith(tuple(d for d in (tool_dir(), bundled_dir()) if d)))}

    def start(self) -> dict:
        with self.lock:
            if self.state == "downloading":
                return self.status()
            if not supported():
                raise CantTranscribe("This copy of the app came without speech to text. Get the app again at handdowndrive.com.")
            self.state, self.progress, self.error = "downloading", 0.0, None
            threading.Thread(target=self._run, daemon=True).start()
        return self.status()

    def _run(self) -> None:
        try:
            exe, mod = find_tools()
            if not exe:
                self.step = "the speech program"
                install_whisper(lambda p: setattr(self, "progress", p * 0.05 if not mod else p))
            if not mod:
                self.step = "what it needs to understand speech"
                install_model(MODEL, lambda p: setattr(self, "progress", 0.05 + p * 0.95))
            self.state, self.step, self.progress = "done", "", 1.0
        except Exception as e:
            diag.record("Setting up speech to text", e)
            self.state, self.error = "failed", diag.plain(e)


def _download(url: str, dest: str, progress, expect_size: int = 0, accept: str = "*/*"):
    """Download to dest, returning (sha1, sha256)."""
    req = urllib.request.Request(url, headers={"User-Agent": "FamilyPhotos", "Accept": accept})
    h1, h256, got = hashlib.sha1(), hashlib.sha256(), 0
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or expect_size or 1)
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            h1.update(chunk)
            h256.update(chunk)
            got += len(chunk)
            progress(min(got / total, 0.99))
    return h1.hexdigest(), h256.hexdigest()


def unpack_whisper(zip_path: str, dest: str) -> None:
    """The program and its libraries, side by side in `dest`; nothing else in the zip is touched."""
    with zipfile.ZipFile(zip_path) as zf:
        want = {n.rsplit("/", 1)[-1]: n for n in zf.namelist() if WHISPER_FILES.fullmatch(n.rsplit("/", 1)[-1])}
        if "whisper-cli.exe" not in want:
            raise CantTranscribe("The speech program came without everything it needs, so it wasn't used. Try again later.")
        os.makedirs(dest, exist_ok=True)
        for base, name in want.items():
            with zf.open(name) as a, open(os.path.join(dest, base), "wb") as b:
                shutil.copyfileobj(a, b)


def install_whisper(progress=lambda p: None) -> None:
    """Only for a copy without the program in it: one run from source, or one a virus scanner took it out of."""
    os.makedirs(paths.app_data_dir(), exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="whisper-", dir=paths.app_data_dir())
    try:
        z = os.path.join(tmp, "w.zip")
        _sha1, sha256 = _download(WHISPER_ZIP, z, progress, WHISPER_MB * 1_000_000, "application/octet-stream")
        if sha256 != WHISPER_SHA256:
            raise CantTranscribe("The speech program got damaged on the way, so it wasn't used. Try again.")
        staging = os.path.join(tmp, "out")
        unpack_whisper(z, staging)
        os.makedirs(tool_dir(), exist_ok=True)
        for f in os.listdir(staging):
            os.replace(os.path.join(staging, f), os.path.join(tool_dir(), f))
        progress(1.0)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def install_model(model: str = MODEL, progress=lambda p: None) -> None:
    size = MODEL_MB[model] * 1_048_576
    dest = os.path.join(downloads.home(tool_dir(), size), f"ggml-{model}.bin")
    part = dest + downloads.PART
    try:
        sha1, _ = _download(MODEL_URL.format(model=model), part, progress, size)
        if sha1 != MODEL_SHA1[model]:
            raise CantTranscribe("The speech download got damaged on the way, so it wasn't used. Try again.")
        downloads.keep(part, dest)
    finally:
        downloads.drop(part)
    progress(1.0)


SETUP = Setup()


# ------------------------------------------------------------------ the old script
def script_transcripts() -> list[str]:
    return [os.path.join(d, "transcripts") for d in script_dirs() if os.path.isdir(os.path.join(d, "transcripts"))]


def script_running() -> bool:
    """Is the old transcription script still going? (Its window, or its whisper, or a fresh sound file.)"""
    for d in script_transcripts():
        for wav in glob.glob(os.path.join(d, "*.tmp.wav")):
            try:
                if time.time() - os.path.getmtime(wav) < 15 * 60:
                    return True
            except OSError:
                pass
    if sys.platform != "win32":
        return False
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             # $PID: this very query mentions transcribe.ps1 in its own command line, so leave it out
             "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and "
             "(($_.Name -like 'powershell*' -or $_.Name -like 'pwsh*') -and $_.CommandLine -like '*transcribe.ps1*'"
             " -or $_.ExecutablePath -like '*PhotoCatalog*whisper*') } | Select-Object -ExpandProperty ProcessId"],
            capture_output=True, text=True, timeout=30, creationflags=0x08000000)
        mine = {os.getpid()}
        return any(line.strip().isdigit() and int(line) not in mine for line in out.stdout.splitlines())
    except Exception:
        return False


def tape_number(filename: str) -> int | None:
    m = TAPE_RX.search(filename) or TAPE_NAME_RX.search(filename)
    return int(m.group(1)) if m else None


def read_csv(path: str) -> list[tuple[int, int, str]]:
    out = []
    with open(path, encoding="utf-8", errors="replace", newline="") as f:
        for row in csv.reader(f):
            if len(row) < 3 or not row[0].strip().lstrip("-").isdigit():
                continue
            text = ",".join(row[2:]).strip().strip('"').strip()
            if text and text.lower() not in NOISE:
                out.append((int(row[0]), int(row[1]), text))
    return out


def import_script(lib: Library) -> int:
    """Bring in tapes the old script finished. Returns how many tapes were imported."""
    c = lib.conn()
    ensure_schema(c)
    videos = {}
    for r in c.execute("SELECT id, filename FROM photos WHERE kind='video' AND status NOT IN ('missing','archived')"):
        n = tape_number(r["filename"])
        if n is not None:
            videos.setdefault(n, r["id"])
    done = {r[0] for r in c.execute("SELECT photo_id FROM transcript_progress WHERE state='done'")}
    count = 0
    for d in script_transcripts():
        for marker in glob.glob(os.path.join(d, "*.done")):
            stem = os.path.splitext(os.path.basename(marker))[0]
            if not stem.isdigit() or int(stem) not in videos:
                continue
            pid = videos[int(stem)]
            src = os.path.join(d, stem + ".csv")
            if pid in done or not os.path.isfile(src):
                continue
            segs = read_csv(src)
            c.execute("DELETE FROM transcript_segments WHERE photo_id=?", (pid,))
            c.executemany("INSERT INTO transcript_segments VALUES (?,?,?,?)", [(pid, a, b, t) for a, b, t in segs])
            end = max((b for _a, b, _t in segs), default=0)
            c.execute("INSERT OR REPLACE INTO transcript_progress VALUES (?,?,?,?,?,?,datetime('now'))",
                      (pid, end, end or None, "done", "script", MODEL))
            c.commit()
            write_srt(lib, pid)
            done.add(pid)
            count += 1
    return count


# ------------------------------------------------------------------ reading results
def segments(lib: Library, pid: int) -> list[dict]:
    c = lib.conn()
    ensure_schema(c)
    return [dict(r) for r in c.execute(
        "SELECT start_ms, end_ms, text FROM transcript_segments WHERE photo_id=? ORDER BY start_ms", (pid,))]


def progress_of(lib: Library, pid: int) -> dict | None:
    r = lib.conn().execute("SELECT * FROM transcript_progress WHERE photo_id=?", (pid,)).fetchone()
    return dict(r) if r else None


def summary(lib: Library) -> dict:
    c = lib.conn()
    ensure_schema(c)
    videos = c.execute("SELECT COUNT(*) FROM photos WHERE kind='video' AND status='ok'").fetchone()[0]
    row = c.execute(
        "SELECT SUM(state='done'), SUM(state='partial'), SUM(state='failed'), SUM(done_ms), SUM(duration_ms)"
        " FROM transcript_progress tp JOIN photos p ON p.id=tp.photo_id AND p.status='ok'").fetchone()
    lines = c.execute("SELECT COUNT(*) FROM transcript_segments").fetchone()[0]
    script_done = sum(len(glob.glob(os.path.join(d, "*.done"))) for d in script_transcripts())
    return {"videos": videos, "done": row[0] or 0, "partial": row[1] or 0, "failed": row[2] or 0,
            "hours_done": round((row[3] or 0) / 3_600_000, 1), "hours_known": round((row[4] or 0) / 3_600_000, 1),
            "lines": lines, "script_found": bool(script_transcripts()), "script_done": script_done,
            "wanted": lib.meta_get("transcribe_state", "")}


def _srt_time(ms: int) -> str:
    h, rem = divmod(int(ms), 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(lib: Library, pid: int) -> str | None:
    r = lib.conn().execute("SELECT filename FROM photos WHERE id=?", (pid,)).fetchone()
    if not r:
        return None
    folder = os.path.join(lib.lib_dir, "transcripts")
    os.makedirs(folder, exist_ok=True)
    stem = re.sub(r'[<>:"/\\|?*]', "_", os.path.splitext(r["filename"])[0])
    path = os.path.join(folder, f"{stem} [{pid}].srt")
    with open(path, "w", encoding="utf-8") as f:
        for i, s in enumerate(segments(lib, pid), 1):
            f.write(f"{i}\n{_srt_time(s['start_ms'])} --> {_srt_time(s['end_ms'])}\n{s['text']}\n\n")
    return path


# ------------------------------------------------------------------ the engine
def prompt_for(lib: Library) -> str:
    names = [r[0] for r in lib.conn().execute(
        "SELECT t.name FROM tags t JOIN photo_tags pt ON pt.tag_id=t.id AND pt.status!='rejected'"
        " WHERE t.grp='People' GROUP BY t.id ORDER BY COUNT(*) DESC LIMIT 20")]
    base = "Family home videos."
    if names:
        base += " " + ", ".join(names) + "."
    return base + " Happy birthday. Merry Christmas."


PCT_RX = re.compile(r"progress\s*=\s*(\d+)\s*%")


def whisper_engine(wav: str, out_base: str, prompt: str, job: jobs.Job | None, on_pct) -> list[tuple[int, int, str]]:
    exe, mod = find_tools()
    if not exe or not mod or not downloads.sound(mod, MODEL_SHA1[MODEL]):
        raise CantTranscribe("Speech to text isn't set up yet. Press Set up speech to text.")
    threads = jobs.threads_for_program()

    def line(s: str):
        m = PCT_RX.search(s)
        if m:
            on_pct(int(m.group(1)) / 100)

    code = jobs.run([exe, "-m", mod, "-f", wav, "-t", str(threads), "-l", "en", "--prompt", prompt,
                     "-ocsv", "-of", out_base, "-pp", "-np"], job, threads=threads, on_line=line)
    if code != 0 or not os.path.isfile(out_base + ".csv"):
        log.warning("whisper stopped with code %s", code)
        raise CantTranscribe("Speech to text stopped unexpectedly. Press Start to carry on from where it stopped.")
    return read_csv(out_base + ".csv")


ENGINE = whisper_engine  # tests swap in a fake


DUR_RX = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


def video_ms(ffmpeg: str, path: str) -> int | None:
    secs = video_look(ffmpeg, path)[0]
    return None if secs is None else int(secs * 1000)


def video_look(ffmpeg: str, path: str) -> tuple[float | None, int]:
    """What ffmpeg says of a video without reading it: its length in seconds (None: it doesn't say) and its width (0)."""
    kw = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
    try:
        p = subprocess.run([ffmpeg, "-hide_banner", "-i", path], capture_output=True, timeout=60, **kw)
    except (OSError, subprocess.TimeoutExpired):
        return None, 0
    said = p.stderr.decode("utf-8", "replace")
    m, wide = DUR_RX.search(said), re.search(r"Video:.*?\b(\d{2,5})x\d{2,5}\b", said)
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else None, int(wide.group(1)) if wide else 0


def cut_audio(ffmpeg: str, src: str, start_s: float, secs: float, wav: str, job: jobs.Job | None) -> bool:
    code = jobs.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start_s:.3f}", "-i", src,
                     "-t", f"{secs:.3f}", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav], job)
    return code == 0 and os.path.isfile(wav) and os.path.getsize(wav) > 1000


# ------------------------------------------------------------------ the job
def _set_wanted(db_path: str, value: str) -> None:
    try:
        with sqlite3.connect(db_path, timeout=10) as c:
            c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('transcribe_state', ?)", (value,))
    except sqlite3.Error:
        pass


class TranscribeJob(jobs.Job):
    """Works through every video not transcribed yet. Remembers whether it should carry on next time."""

    def __init__(self, lib: Library, busy=lambda: False, start_paused: bool = False):
        super().__init__("transcribe", "Video Transcription", unit="seconds", busy=busy)
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.db_path = lib.db_path
        self.current = ""
        self.message = ""
        self.videos_left = 0
        if start_paused:
            self._go.clear()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "TranscribeJob":
        _set_wanted(self.db_path, "paused" if self.paused else "running")
        jobs.register(self)
        self.thread.start()
        return self

    def pause(self) -> None:
        super().pause()
        _set_wanted(self.db_path, "paused")

    def resume(self) -> None:
        super().resume()
        _set_wanted(self.db_path, "running")

    def cancel(self) -> None:
        super().cancel()
        _set_wanted(self.db_path, "stopped")

    def status(self) -> dict:
        st = super().status()
        st.update({"current": self.current, "message": self.message, "videos_left": self.videos_left})
        return st

    def _run(self) -> None:
        from .scanner import find_ffmpeg

        lib = self.lib
        tmp = None
        try:
            c = lib.conn()
            ensure_schema(c)
            downloads.carry([(find_tools()[1], MODEL_SHA1[MODEL])])
            ffmpeg = find_ffmpeg()
            if not ffmpeg:
                raise CantTranscribe("This copy of the app can't read the sound in videos.")
            rows = c.execute(
                "SELECT p.id, p.path, p.filename, tp.done_ms, tp.duration_ms, tp.state FROM photos p"
                " LEFT JOIN transcript_progress tp ON tp.photo_id=p.id"
                " WHERE p.kind='video' AND p.status='ok' AND COALESCE(tp.state,'') NOT IN ('done','failed')"
            ).fetchall()
            rows = sorted(rows, key=lambda r: [int(t) if t.isdigit() else t.lower()
                                               for t in re.split(r"(\d+)", r["path"])])
            # how long is everything still to do? (asks ffmpeg once per video, then remembers)
            self.detail = "Measuring the videos…"
            todo = []
            for r in rows:
                if not self.wait_while_paused():
                    raise jobs.Stopped()
                dur = r["duration_ms"]
                if not dur:
                    dur = video_ms(ffmpeg, lib.abs_path(r["path"]))
                    if dur:
                        c.execute("INSERT INTO transcript_progress(photo_id, done_ms, duration_ms, state, source,"
                                  " model, updated_at) VALUES (?,0,?,'partial','app',?,datetime('now'))"
                                  " ON CONFLICT(photo_id) DO UPDATE SET duration_ms=excluded.duration_ms",
                                  (r["id"], dur, MODEL))
                        c.commit()
                todo.append((r, dur or 0, r["done_ms"] or 0))
            total_s = sum(d for _r, d, _o in todo) / 1000
            base_s = sum(min(o, d or o) for _r, d, o in todo) / 1000
            self.progress(base_s, total_s, "")
            prompt = prompt_for(lib)
            os.makedirs(paths.app_data_dir(), exist_ok=True)
            tmp = tempfile.mkdtemp(prefix="transcribe-", dir=paths.app_data_dir())
            finished_s = base_s
            self.videos_left = len(todo)
            for r, dur, offset in todo:
                if not self.checkpoint():
                    raise jobs.Stopped()
                pid, src = r["id"], lib.abs_path(r["path"])
                self.current = r["filename"]
                if not os.path.isfile(src):
                    self.videos_left -= 1
                    continue
                if offset == 0:
                    c.execute("DELETE FROM transcript_segments WHERE photo_id=?", (pid,))
                    c.commit()  # never hold a write open while whisper runs
                tail = ""
                no_sound = False
                while not dur or offset < dur:
                    secs = CHUNK_SECONDS if not dur else min(CHUNK_SECONDS, (dur - offset) / 1000)
                    if secs < 0.5:
                        break
                    wav = os.path.join(tmp, "piece.wav")
                    if not cut_audio(ffmpeg, src, offset / 1000, secs, wav, self):
                        # no sound track, a damaged end, or the end of a video whose length ffmpeg didn't know
                        no_sound = offset == 0
                        break
                    self.detail = f"{r['filename']}, minute {offset // 60000 + 1}"
                    here = finished_s

                    def pct(p, here=here, secs=secs):
                        self.progress(here + p * secs)

                    out_base = os.path.join(tmp, "piece")
                    for f in glob.glob(out_base + ".csv"):
                        os.remove(f)
                    segs = ENGINE(wav, out_base, prompt + (" " + tail if tail else ""), self, pct)
                    c.executemany("INSERT INTO transcript_segments VALUES (?,?,?,?)",
                                  [(pid, offset + a, offset + b, t) for a, b, t in segs])
                    offset += int(secs * 1000)
                    finished_s += secs
                    tail = " ".join(t for _a, _b, t in segs)[-200:]
                    c.execute("UPDATE transcript_progress SET done_ms=?, updated_at=datetime('now') WHERE photo_id=?",
                              (offset, pid))
                    c.execute("INSERT OR IGNORE INTO transcript_progress(photo_id, done_ms, duration_ms, state,"
                              " source, model, updated_at) VALUES (?,?,?,'partial','app',?,datetime('now'))",
                              (pid, offset, dur or None, MODEL))
                    c.commit()
                    self.progress(finished_s)
                    if not self.checkpoint():
                        raise jobs.Stopped()
                if no_sound:
                    c.execute("INSERT OR REPLACE INTO transcript_progress VALUES (?,0,?,'failed','app',?,datetime('now'))",
                              (pid, dur or None, MODEL))
                    c.commit()
                    finished_s += dur / 1000
                    self.progress(finished_s)
                    self.videos_left -= 1
                    continue
                c.execute("UPDATE transcript_progress SET state='done', duration_ms=COALESCE(duration_ms, ?),"
                          " updated_at=datetime('now') WHERE photo_id=?", (offset, pid))
                c.execute("INSERT OR IGNORE INTO transcript_progress(photo_id, done_ms, duration_ms, state, source,"
                          " model, updated_at) VALUES (?,?,?,'done','app',?,datetime('now'))",
                          (pid, offset, offset, MODEL))
                c.commit()
                write_srt(lib, pid)
                self.videos_left -= 1
            self.current = ""
            self.message = "Every video is done."
            _set_wanted(self.db_path, "done")
            self.finish("done", "")
        except jobs.Stopped:
            self.message = "Stopped. Press Start to carry on from where it stopped."
            self.finish("stopped", "")
        except Exception as e:
            diag.record("Speech to text", e)
            self.message = diag.plain(e)
            self.finish("failed", "")
        finally:
            self.current = ""
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)
            lib.close()

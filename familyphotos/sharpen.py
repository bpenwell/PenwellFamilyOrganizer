"""Sharper copies of blurry photos, made with a free AI model that runs on this computer.

The model is Real-ESRGAN (x4plus, for real photos) in its portable ncnn/Vulkan build: one small
program plus model files, which works on any graphics card with Vulkan (Intel, AMD, NVIDIA). Nothing is
uploaded anywhere. The app downloads it once from the project's GitHub release, on request, checks its
SHA-256 and keeps only the files it needs in the app's data folder on this computer. The download itself stays on the photo
drive (downloads.py), so another computer of the same kind unpacks it from there.

Rules (the family's):
  * the original is never changed; the sharper picture is a NEW file next to it: "<name> (sharpened).jpg"
  * every sharpened picture has a visible "Edited with AI" label (aimark.stamp) and an EXIF note
  * faces are not "restored" (that model invents faces); this only sharpens and cleans up the whole picture

The new file is added to the catalog at once, with the original's date, event and tags, and linked to it in
the `enhanced` table, so the viewer can show the two side by side.
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.request
import zipfile

from PIL import Image, ImageOps

from . import aimark, diag, downloads, metadata, paths, platforms  # noqa: F401  (metadata lets Pillow open HEIC photos)
from .catalog import Library, now

log = logging.getLogger("familyphotos")

_ZIP = "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesrgan-ncnn-vulkan-20220424-%s.zip"
_TOOLS = {  # (download, its SHA-256, its size, the program and what it needs)
    "windows": (_ZIP % "windows", "abc02804e17982a3be33675e4d471e91ea374e65b70167abc09e31acb412802d", 45474481,
                ("realesrgan-ncnn-vulkan.exe", "vcomp140.dll")),
    "mac": (_ZIP % "macos", "e0ad05580abfeb25f8d8fb55aaf7bedf552c375b5b4d9bd3c8d59764d2cc333a", 51817124, ("realesrgan-ncnn-vulkan",)),
    "linux": (_ZIP % "ubuntu", "e5aa6eb131234b87c0c51f82b89390f5e3e642b7b70f2b9bbe95b6a285a40c96", 46931474, ("realesrgan-ncnn-vulkan",)),
}
TOOL_URL, TOOL_SHA256, TOOL_SIZE, _PROGRAM = _TOOLS[platforms.system()]
TOOL_FILES = _PROGRAM + ("models/realesrgan-x4plus.param", "models/realesrgan-x4plus.bin")
MODEL = "realesrgan-x4plus"
SCALE = 4
WORK_SIDE = 1600  # bigger photos are sharpened at this size, then scaled back up to their own size


class CantSharpen(Exception):
    pass


# ------------------------------------------------------------------ the tool
def tool_dir() -> str:
    return os.path.join(paths.app_data_dir(), "sharpen-tool")


def tool_exe() -> str | None:
    exe = os.path.join(tool_dir(), _PROGRAM[0])
    ok = all(os.path.isfile(os.path.join(tool_dir(), *f.split("/"))) for f in TOOL_FILES)
    return exe if ok else None


def on_drive() -> str | None:
    """The download as the drive keeps it, for this kind of computer."""
    d = downloads.on_drive()
    z = os.path.join(d, TOOL_URL.rsplit("/", 1)[1]) if d else ""
    return z if z and os.path.isfile(z) else None


def supported() -> bool:
    return True


class Setup:
    """Download the tool once (about 45 MB), check it, keep only the files that are needed."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state, self.progress, self.error = "idle", 0.0, None
        self.thread: threading.Thread | None = None

    def status(self) -> dict:
        return {"installed": bool(tool_exe() or on_drive()) or ENGINE is not run_model, "supported": supported() or ENGINE is not run_model,
                "state": self.state, "progress": round(self.progress, 3), "error": self.error,
                "download_mb": round(TOOL_SIZE / 1e6)}

    def start(self) -> dict:
        with self.lock:
            if self.state == "downloading":
                return self.status()
            if not supported():
                raise CantSharpen("AI sharpening doesn't work on this computer.")
            self.state, self.progress, self.error = "downloading", 0.0, None
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()
        return self.status()

    def _run(self) -> None:
        try:
            install(lambda p: setattr(self, "progress", p))
            self.state = "done"
        except Exception as e:
            diag.record("Setting up AI sharpening", e)
            self.state, self.error = "failed", diag.plain(e)


def install(progress=lambda p: None, url: str = TOOL_URL, sha256: str = TOOL_SHA256) -> None:
    os.makedirs(paths.app_data_dir(), exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="sharpen-", dir=paths.app_data_dir())
    try:
        zpath = os.path.join(tmp, "tool.zip")
        req = urllib.request.Request(url, headers={"User-Agent": "FamilyPhotos", "Accept": "application/octet-stream"})
        h, got = hashlib.sha256(), 0
        with urllib.request.urlopen(req, timeout=60) as r, open(zpath, "wb") as f:
            total = int(r.headers.get("Content-Length") or TOOL_SIZE)
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                got += len(chunk)
                progress(min(got / total, 0.99))
        if h.hexdigest() != sha256:
            raise CantSharpen("The download got damaged on the way, so it wasn't used. Try again.")
        unpack(zpath)
        downloads.keep_copy(zpath, url.rsplit("/", 1)[1], sha256)
        progress(1.0)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def unpack(zpath: str) -> None:
    tmp = tempfile.mkdtemp(prefix="sharpen-", dir=paths.app_data_dir())
    try:
        staging = os.path.join(tmp, "tool")
        with zipfile.ZipFile(zpath) as z:
            for want in TOOL_FILES:  # only these names are copied, so nothing in the zip can land anywhere else
                src = next((n for n in z.namelist() if n == want or n.endswith("/" + want)), None)
                if not src:
                    raise CantSharpen("The download came without everything it needs, so it wasn't used. Try again later.")
                dst = os.path.join(staging, *want.split("/"))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with z.open(src) as a, open(dst, "wb") as b:
                    shutil.copyfileobj(a, b)
        if sys.platform != "win32":
            os.chmod(os.path.join(staging, _PROGRAM[0]), 0o755)
        if os.path.isdir(tool_dir()):
            shutil.rmtree(tool_dir(), ignore_errors=True)
        os.replace(staging, tool_dir())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_model(src_png: str, out_png: str) -> None:
    """Run Real-ESRGAN on one picture (4x bigger out). Raises CantSharpen with a plain reason."""
    if not tool_exe() and (z := on_drive()) and downloads.sound(z, TOOL_SHA256):
        unpack(z)
    exe = tool_exe()
    if not exe:
        raise CantSharpen("The sharpening tool isn't set up on this computer yet.")
    kw = {"creationflags": 0x08000000} if sys.platform == "win32" else {}  # no console window
    try:
        p = subprocess.run([exe, "-i", src_png, "-o", out_png, "-n", MODEL, "-s", str(SCALE), "-f", "png",
                            "-m", os.path.join(tool_dir(), "models")],
                           cwd=tool_dir(), capture_output=True, timeout=900, **kw)
    except subprocess.TimeoutExpired:
        raise CantSharpen("Sharpening took too long and was stopped.")
    if p.returncode != 0 or not os.path.isfile(out_png):
        msg = (p.stderr or p.stdout or b"").decode("utf-8", "replace").strip().splitlines()
        hint = " This computer may be too old for it." if any("vulkan" in m.lower() for m in msg) else ""
        log.warning("sharpening tool: code %s: %s", p.returncode, " | ".join(msg[-3:])[:600])
        raise CantSharpen("The sharpening tool couldn't do this photo." + hint)


ENGINE = run_model  # tests swap in a stand-in


# ------------------------------------------------------------------ catalog
def ensure_schema(c) -> None:
    c.execute("CREATE TABLE IF NOT EXISTS enhanced (id INTEGER PRIMARY KEY, photo_id INTEGER UNIQUE, source_id INTEGER,"
              " kind TEXT, model TEXT, made TEXT)")
    c.execute("CREATE INDEX IF NOT EXISTS ix_enh_src ON enhanced(source_id)")
    c.commit()


def copies_of(lib: Library, pid: int) -> list[dict]:
    c = lib.conn()
    ensure_schema(c)
    return [dict(r) for r in c.execute(
        "SELECT p.id, p.path, p.filename, p.thumb, e.made FROM enhanced e JOIN photos p ON p.id=e.photo_id"
        " WHERE e.source_id=? AND p.status NOT IN ('missing','archived') ORDER BY e.id DESC", (pid,))]


def source_of(lib: Library, pid: int) -> dict | None:
    c = lib.conn()
    ensure_schema(c)
    r = c.execute("SELECT p.id, p.path, p.filename, p.thumb, e.made FROM enhanced e JOIN photos p ON p.id=e.source_id"
                  " WHERE e.photo_id=?", (pid,)).fetchone()
    return dict(r) if r else None


def _target(lib: Library, rel: str) -> str:
    folder, filename = (rel.rsplit("/", 1) if "/" in rel else ("", rel))
    stem = os.path.splitext(filename)[0]
    n = 1
    while True:
        name = f"{stem} (sharpened{'' if n == 1 else f' {n}'}).jpg"
        new_rel = f"{folder}/{name}" if folder else name
        if not os.path.exists(lib.abs_path(new_rel)):
            return new_rel
        n += 1


def sharpen_photo(lib: Library, pid: int) -> dict:
    """Make the sharper copy of one photo. Returns {'id': new photo id, 'path': ...}."""
    from .crop import refresh_row

    if (lib.info or {}).get("stored_on") == "computer":
        raise CantSharpen("This drive was set up so nothing on it is ever changed. "
                          "Sharper copies can't be saved on it.")
    c = lib.conn()
    ensure_schema(c)
    r = c.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
    if not r or r["kind"] != "photo":
        raise CantSharpen("Only photos can be sharpened.")
    if c.execute("SELECT 1 FROM enhanced WHERE photo_id=?", (pid,)).fetchone():
        raise CantSharpen("This is already a sharpened copy.")
    src = lib.abs_path(r["path"])
    if not os.path.isfile(src):
        raise CantSharpen("The file isn't on this drive any more.")
    with Image.open(src) as im:
        icc = im.info.get("icc_profile")
        exif = im.getexif()
        pic = ImageOps.exif_transpose(im).convert("RGB")
    size = pic.size
    work = pic
    if max(size) > WORK_SIDE:
        work = pic.copy()
        work.thumbnail((WORK_SIDE, WORK_SIDE), Image.Resampling.LANCZOS)
    tmp = tempfile.mkdtemp(prefix="sharpen-", dir=paths.app_data_dir())
    try:
        a, b = os.path.join(tmp, "in.png"), os.path.join(tmp, "out.png")
        work.save(a)
        ENGINE(a, b)
        with Image.open(b) as out:
            result = out.convert("RGB").resize(size, Image.Resampling.LANCZOS)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    result = aimark.stamp(result)
    exif[0x0112] = 1
    aimark.mark_exif(exif)
    new_rel = _target(lib, r["path"])
    dst = lib.abs_path(new_rel)
    part = dst + ".part"
    kw = {"exif": exif.tobytes(), "quality": 93, "optimize": True}
    if icc:
        kw["icc_profile"] = icc
    result.save(part, "JPEG", **kw)
    os.replace(part, dst)
    folder, filename = (new_rel.rsplit("/", 1) if "/" in new_rel else ("", new_rel))
    keep = ("taken_at", "date_source", "camera_make", "camera_model", "lat", "lon", "event_id")
    vals = {"path": new_rel, "folder": folder, "filename": filename, "ext": ".jpg", "kind": "photo",
            "status": "ok", "added_at": now(), **{k: r[k] for k in keep}}
    from . import lineage

    new_id = c.execute(f"INSERT INTO photos(id, {', '.join(vals)}) VALUES ({lineage.NEW_ID}, {', '.join('?' * len(vals))})",
                       list(vals.values())).lastrowid
    c.execute("INSERT INTO photo_tags (photo_id, tag_id, source, confidence, status, note, updated_at)"
              " SELECT ?, tag_id, source, confidence, status, note, ? FROM photo_tags WHERE photo_id=? AND status!='rejected'",
              (new_id, now(), pid))
    c.execute("INSERT INTO enhanced (photo_id, source_id, kind, model, made) VALUES (?,?,?,?,?)",
              (new_id, pid, "sharpen", MODEL, now()))
    # the copy's original is the source photo's original, so it can be matched to the master drive too
    lineage.record(lib, pid, "sharpen-copy", new_path=new_rel, commit=False)
    cols = ("orig_path, orig_filename, orig_folder, content_key, sha1, quick_hash, dhash, taken_at, size, volume_id,"
            " recorded_at")
    c.execute(f"INSERT OR IGNORE INTO origins (photo_id, {cols}) SELECT ?, {cols} FROM origins WHERE photo_id=?",
              (new_id, pid))
    c.commit()
    refresh_row(lib, c.execute("SELECT * FROM photos WHERE id=?", (new_id,)).fetchone(), *size)
    return {"id": new_id, "path": new_rel, "source_id": pid}


class Job:
    """Sharpen a list of photos one after another in the background."""

    def __init__(self, lib: Library, ids: list[int], archive_original: bool = False):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.archive_original = archive_original  # the family confirmed it in the Make sharper copies dialog
        self.lib.info = lib.info
        self.ids = list(dict.fromkeys(int(i) for i in ids))
        self.total, self.done = len(self.ids), 0
        self.state, self.current = "working", None
        self.made: list[dict] = []
        self.errors: list[dict] = []
        self.archived = 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Job":
        self.thread.start()
        return self

    def status(self) -> dict:
        return {"state": self.state, "total": self.total, "done": self.done, "current": self.current,
                "made": self.made, "errors": self.errors, "archived": self.archived}

    def _run(self) -> None:
        try:
            for pid in self.ids:
                if self.stop.is_set():
                    break
                r = self.lib.conn().execute("SELECT filename FROM photos WHERE id=?", (pid,)).fetchone()
                self.current = r["filename"] if r else None
                try:
                    made = sharpen_photo(self.lib, pid)
                    self.made.append(made)
                    if self.archive_original:
                        self._archive(pid, made["id"])
                except CantSharpen as e:
                    self.errors.append({"id": pid, "filename": self.current, "error": str(e)})
                except Exception as e:  # one bad file doesn't stop the rest
                    diag.record("Making a sharper copy", e)
                    self.errors.append({"id": pid, "filename": self.current, "error": diag.plain(e)})
                self.done += 1
            self.state = "stopped" if self.stop.is_set() else "done"
        except Exception as e:  # never left "working", which would refuse every later run until a restart
            eid = diag.record("Making sharper copies", e)
            self.errors.append({"id": None, "filename": self.current, "error": diag.plain(e), "error_id": eid})
            self.state = "failed"
        finally:
            self.current = None
            self.lib.close()

    def _archive(self, pid: int, copy_id: int) -> None:
        """Searches show only the sharpened copy (2.3): the original goes to the Archive, where Manage › Archive
        can put it back. Its stories go to the copy (its tags are on the copy already)."""
        from . import archive

        try:
            r = archive.archive_files(self.lib, [pid], keep_id=copy_id)
        except archive.CantArchive as e:
            self.errors.append({"id": pid, "filename": self.current, "error": f"The original wasn't archived. {e}"})
            return
        self.archived += r.get("archived", 0)
        for e in r.get("errors", []):
            self.errors.append({"id": pid, "filename": self.current, "error": f"The original wasn't archived. {e['error']}"})

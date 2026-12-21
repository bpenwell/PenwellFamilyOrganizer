"""Import from phone: copy new photos and videos off a phone, camera or memory card onto the library's drive.

The family asked for this (2.9): before, they dragged DCIM folders off the phone in File Explorer, lost track of
what was already copied, and ended up with piles of duplicates. Here:

* **Sources** all look the same to the import (`list_items()` and `fetch()`):
  - `FolderSource`: anything with a DCIM folder that has a drive letter or folder (cameras, SD cards, some
    Android phones in USB-stick mode). Also what the tests use (FAMILYPHOTOS_ROOTS).
  - `UsbSource`: an iPhone or Android phone on a cable. Windows shows these as portable devices (WPD/MTP), not
    as drive letters, so they are read through the Windows Shell (Shell.Application, "This PC") from a small
    PowerShell script run with `jobs.run`. The parsing of what the script prints is plain Python
    (`parse_devices`, `parse_items`, `parse_copy_line`) so it is tested with canned output.
  - Wi-Fi (`WifiReceiver`): a second, tiny web server on the home network, only while the import page is
    open, that serves one phone page and takes uploads. See its docstring for the safety rules.
* **What's new**: every item is checked against a per-phone ledger in the catalog (`phone_imports`), then
  against the library (same file name and size, or the same fingerprint `scanner.quick_hash` where the
  file can be read before copying). After copying, the fingerprint is checked again, so a photo already on
  the drive under another name is never added twice.
* **Copying** (`Importer`, a `jobs.Job`): into `<drive>/<folder>/<phone name>/<YYYY-MM>/` (default folder
  "From phones"), always to a hidden staging file first, size checked, then renamed into place. Nothing is
  ever overwritten (a name that's taken gets " (2)") and nothing is ever deleted from the phone.
  Live Photo pairs (IMG_1234.HEIC + IMG_1234.MOV) and iPhone edit files (IMG_1234.AAE) stay together.
* **Afterwards** the new folders are scanned into the catalog (the server passes `scan`), and the page offers
  Organize folders for just these photos.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import jobs, metadata
from .catalog import Library, now

DEFAULT_DEST = "From phones"
STAGING = ".kinshelf-incoming"   # hidden folder inside the destination, on the same drive (renames, not copies)
SIDECARS = {".aae", ".xmp"}      # iPhone edit notes and edit sidecars: copied with their photo
SPARE_BYTES = 300 * 1024 * 1024  # leave this much free on the drive
GOOD_DATES = {"exif", "xmp", "video", "filename"}
CHUNK = 4 * 1024 * 1024
MAX_UPLOAD = 64 * 1024 ** 3      # one file over Wi-Fi (long 4K videos are a few GB)


class CantImport(Exception):
    pass


# ------------------------------------------------------------------ small helpers
def wanted(name: str) -> bool:
    """A file worth importing: a photo, a video, or an edit file that belongs to one."""
    low = name.lower()
    if low.startswith(".") or low in ("thumbs.db", "desktop.ini"):
        return False
    ext = os.path.splitext(low)[1]
    return metadata.kind_for(low) in ("photo", "video") or ext in SIDECARS


def clean_name(name: str, fallback: str = "photo") -> str:
    from .reorganize import clean

    base = re.split(r"[\\/]", str(name or ""))[-1]
    return clean(base, fallback, limit=120)


def stem_of(name: str) -> str:
    """The shared part of a Live Photo pair and its edit file: IMG_1234 for IMG_1234.HEIC/.MOV/.AAE.
    iPhone also writes IMG_O1234.AAE for the original's edit notes."""
    s = os.path.splitext(name)[0].lower()
    m = re.match(r"^img_o(\d+)$", s)
    return f"img_{m.group(1)}" if m else s


def _iso(value) -> str | None:
    """An ISO date from a phone listing (ISO text, or seconds / milliseconds since 1970)."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)) or re.fullmatch(r"\d{9,13}", str(value)):
            v = float(value)
            if v > 1e11:
                v /= 1000
            return datetime.fromtimestamp(v).isoformat(timespec="seconds")
        s = str(value).strip().replace("Z", "")
        return datetime.fromisoformat(s[:19]).isoformat(timespec="seconds")
    except (ValueError, OSError, OverflowError):
        return None


def _month(iso: str | None) -> str | None:
    if iso and re.match(r"^(19[7-9]\d|20\d\d)-(0[1-9]|1[0-2])", iso):
        return iso[:7]
    return None


def _year(iso: str | None) -> str:
    m = _month(iso)
    return m[:4] if m else "unknown"


def only_years(items: list[Item], years) -> list[Item]:
    """The new items of the chosen years ("unknown" for photos without a date). A Live Photo's clip and edit
    files go with their photo, so a group is in when any of its photos or videos is."""
    want = {str(y) for y in years}
    groups = {i.group for i in items if i.kind in ("photo", "video") and _year(i.date) in want}
    return [i for i in items if i.group in groups]


class Item:
    """One file on a phone or card."""

    __slots__ = ("key", "name", "size", "date", "folder", "ref", "status", "qh")

    def __init__(self, key: str, name: str, size: int, date: str | None = None, folder: str = "", ref=None):
        self.key, self.name, self.size, self.date, self.folder, self.ref = key, name, int(size or 0), date, folder, ref
        self.status = "new"  # new | ledger | library
        self.qh: str | None = None

    @property
    def group(self) -> str:
        return f"{self.folder.lower()}/{stem_of(self.name)}"

    @property
    def kind(self) -> str:
        return metadata.kind_for(self.name) or ("sidecar" if os.path.splitext(self.name)[1].lower() in SIDECARS else "")

    def public(self) -> dict:
        return {"key": self.key, "name": self.name, "size": self.size, "date": self.date, "kind": self.kind,
                "status": self.status}


# ------------------------------------------------------------------ the ledger (what each phone already gave us)
_SCHEMA_DONE: set[str] = set()


def ensure_schema(c, db_path: str = "") -> None:
    if db_path and db_path in _SCHEMA_DONE:
        return
    c.execute("CREATE TABLE IF NOT EXISTS phone_imports (device TEXT NOT NULL, item_key TEXT NOT NULL, name TEXT,"
              " size INTEGER, path TEXT, outcome TEXT, at TEXT, PRIMARY KEY (device, item_key))")
    c.commit()
    if db_path:
        _SCHEMA_DONE.add(db_path)


def ledger_keys(lib: Library, device: str) -> set[str]:
    c = lib.conn()
    ensure_schema(c, lib.db_path)
    return {r[0] for r in c.execute("SELECT item_key FROM phone_imports WHERE device=?", (device,))}


def remember(lib: Library, device: str, item: Item, path: str | None, outcome: str) -> None:
    c = lib.conn()
    ensure_schema(c, lib.db_path)
    c.execute("INSERT OR REPLACE INTO phone_imports(device, item_key, name, size, path, outcome, at) VALUES (?,?,?,?,?,?,?)",
              (device, item.key, item.name, item.size, path, outcome, now()))
    c.commit()  # after every file: never hold the catalog's write lock across a batch


class Known:
    """What the library already has, for telling new photos from old ones. Counts as "have it":
    * photos on the drive, archived ones too (the family set those aside; they don't want them back),
      but not files that went missing;
    * photos the family deleted for good (`lineage` keeps their name, size and fingerprint), so a phone
      doesn't bring back what was weeded out;
    * hidden photos, while Hidden photos is unlocked (their details are sealed otherwise: `vault_locked`).
    A name and size match is trusted on its own only where the phone's file can't be read before copying
    (cable phones); every copy is checked by fingerprint again before it's kept (`Placer`)."""

    def __init__(self, lib: Library):
        self.lib = lib
        c = lib.conn()
        self.names: set[tuple[str, int]] = {
            (r[0], r[1]) for r in c.execute("SELECT lower(filename), size FROM photos WHERE status != 'missing'"
                                            " AND kind IN ('photo','video')")}
        self.extra_hashes: set[str] = set()
        try:
            for r in c.execute("SELECT lower(o.orig_filename), o.size, o.quick_hash FROM origins o"
                               " WHERE NOT EXISTS (SELECT 1 FROM photos p WHERE p.id = o.photo_id)"):
                if r[0] and r[1]:
                    self.names.add((r[0], r[1]))
                if r[2]:
                    self.extra_hashes.add(r[2])
        except Exception:  # noqa: BLE001 - no lineage table yet
            pass
        self.vault_locked = False
        try:
            from . import vault

            if vault.entry_count(lib):
                key = vault.SESSION.get(lib)
                if key is None:
                    self.vault_locked = True
                else:
                    for e in vault._entry_dirs(lib):
                        try:
                            ph = vault.meta(lib, key, e).get("photo") or {}
                        except Exception:  # noqa: BLE001 - a damaged entry
                            continue
                        if ph.get("filename") and ph.get("size"):
                            self.names.add((str(ph["filename"]).lower(), int(ph["size"])))
                        if isinstance(ph.get("quick_hash"), str):
                            self.extra_hashes.add(ph["quick_hash"])
        except Exception:  # noqa: BLE001 - Hidden photos never stops an import
            pass

    def has_name(self, name: str, size: int) -> bool:
        return (name.lower(), int(size or 0)) in self.names

    def has_hash(self, qh: str | None) -> bool:
        if not qh:
            return False
        if qh in self.extra_hashes:
            return True
        return self.lib.conn().execute(
            "SELECT 1 FROM photos WHERE quick_hash=? AND status != 'missing' LIMIT 1", (qh,)).fetchone() is not None


def classify(lib: Library, device: str, items: list[Item], fingerprint=None) -> dict:
    """Mark each item new / ledger (this phone gave it before) / library (already on the drive).
    `fingerprint(item)` may return scanner.quick_hash of the file on the phone (folder sources can read it):
    then a name and size match is confirmed by it, so a different IMG_0001.JPG of the same size from another
    camera is never skipped."""
    known_keys = ledger_keys(lib, device)
    known = Known(lib)
    for it in items:
        if it.kind not in ("photo", "video"):
            continue
        if it.key in known_keys:
            it.status = "ledger"
        elif fingerprint is not None:
            it.qh = fingerprint(it)
            if known.has_hash(it.qh):
                it.status = "library"
        elif known.has_name(it.name, it.size):
            it.status = "library"
    # a Live Photo's clip (IMG_1.MOV next to IMG_1.HEIC) isn't in the catalog on its own (livephotos.py):
    # it goes with its photo, so it's only new when the photo is
    photo_seen = {i.group: i.status for i in items if i.kind == "photo"}
    for it in items:
        if it.kind == "video" and it.status == "new" and photo_seen.get(it.group, "new") != "new":
            it.status = photo_seen[it.group]
    # edit files go with their photo: new if any photo or video of the same name is new
    groups_new = {i.group for i in items if i.kind in ("photo", "video") and i.status == "new"}
    for it in items:
        if it.kind == "sidecar":
            it.status = "ledger" if it.key in known_keys else "new" if it.group in groups_new else "library"
    new = [i for i in items if i.status == "new"]
    media_new = [i for i in new if i.kind in ("photo", "video")]
    months: dict[str, int] = {}
    for i in media_new:
        m = _month(i.date) or "Date unknown"
        months[m] = months.get(m, 0) + 1
    media = [i for i in items if i.kind in ("photo", "video")]
    years: dict[str, list[int]] = {}
    for i in media_new:
        y = years.setdefault(_year(i.date), [0, 0])
        y[0] += 1
        y[1] += i.size
    return {"total": len(media), "new": len(media_new), "new_files": len(new),
            "years": [{"year": k, "count": v[0], "bytes": v[1]} for k, v in sorted(years.items(), reverse=True)],
            "already": sum(1 for i in media if i.status != "new"),
            "photos": sum(1 for i in media_new if i.kind == "photo"), "videos": sum(1 for i in media_new if i.kind == "video"),
            "bytes": sum(i.size for i in new), "vault_locked": known.vault_locked,
            "months": [{"month": k, "count": v} for k, v in sorted(months.items(), reverse=True)]}


# ------------------------------------------------------------------ sources
class Source:
    kind = "folder"
    id = ""
    name = ""
    device_key = ""

    def list_items(self, on_found=None) -> list[Item]:
        raise NotImplementedError

    def fetch(self, items: list[Item], staging: str, job: jobs.Job):
        """Copy each item into `staging` (on the destination drive). Yields (item, staged_path or None, error)."""
        raise NotImplementedError

    def fingerprint(self, item: Item) -> str | None:
        return None

    def public(self) -> dict:
        return {"id": self.id, "kind": self.kind, "name": self.name, "state": "ready", "message": ""}


class FolderSource(Source):
    """A camera, memory card or phone with a drive letter (or a mounted folder): files under DCIM."""

    kind = "folder"

    def __init__(self, root: str, label: str, volume_id: str):
        self.root = root
        self.dcim = os.path.join(root, "DCIM")
        self.name = label or os.path.basename(root.rstrip("\\/")) or root
        self.id = f"folder:{volume_id}"
        self.device_key = f"card:{volume_id}:{self.name}"
        self.letter = root

    def list_items(self, on_found=None) -> list[Item]:
        out: list[Item] = []
        for d, dirs, files in os.walk(self.dcim):
            dirs[:] = sorted(x for x in dirs if not x.startswith("."))
            rel = os.path.relpath(d, self.dcim).replace(os.sep, "/")
            rel = "" if rel == "." else rel
            for f in sorted(files):
                if not wanted(f):
                    continue
                p = os.path.join(d, f)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                key = f"{rel}/{f}|{st.st_size}"
                out.append(Item(key, f, st.st_size, datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"), rel, p))
                if on_found and len(out) % 50 == 0:
                    on_found(len(out))
        return out

    def fingerprint(self, item: Item) -> str | None:
        from .scanner import quick_hash

        return quick_hash(item.ref, item.size)

    def fetch(self, items, staging, job):
        for n, it in enumerate(items):
            if not job.checkpoint():
                return
            dst = os.path.join(staging, f"{n:06d}-{clean_name(it.name)}")
            part = dst + ".part"
            try:
                with open(it.ref, "rb") as src, open(part, "wb") as out:
                    while True:
                        if not job.wait_while_paused():
                            break
                        buf = src.read(CHUNK)
                        if not buf:
                            break
                        out.write(buf)
                        job.progress(job.done + len(buf))
                if job.stopping:
                    _rm(part)
                    return
                os.replace(part, dst)
                yield it, dst, None
            except OSError as e:
                _rm(part)
                yield it, None, _os_error(e)


def _rm(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _os_error(e: OSError) -> str:
    if getattr(e, "errno", None) == 28 or getattr(e, "winerror", None) in (39, 112):
        return "The drive is full."
    if isinstance(e, FileNotFoundError):
        return "The file isn't on the phone any more (or the phone was unplugged)."
    if isinstance(e, PermissionError):
        return "Windows wouldn't let Hand-Down Drive read or write it."
    return str(e.strerror or e)


def folder_sources(lib: Library | None) -> list[FolderSource]:
    from . import drives

    out = []
    lib_root = os.path.normcase(os.path.abspath(lib.drive_root)) if lib else None
    for d in drives.list_drives():
        root = d["root"]
        if lib_root and os.path.normcase(os.path.abspath(root)) == lib_root:
            continue  # the library's own drive: its DCIM folders are already in the library
        if os.path.isdir(os.path.join(root, "DCIM")):
            out.append(FolderSource(root, d.get("label") or "", d["volume_id"]))
    return out


# ------------------------------------------------------------------ USB phones on Windows (Shell / WPD)
# Every script prints one JSON object per line on stdout (listing) or a tab-separated line per file on the
# error output (copying, so jobs.run can read it while it runs). $jobFile is put in front by _ps_script.
_PS_HEAD = r"""
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = New-Object Text.UTF8Encoding $false } catch {}  # UTF-8 names, no BOM
$shell = New-Object -ComObject Shell.Application
$pc = $shell.NameSpace(17)
function Emit($o) { [Console]::Out.WriteLine(($o | ConvertTo-Json -Compress -Depth 4)) }
function Child($folder, $name) {
  foreach ($i in $folder.Items()) { if ($i.Name -eq $name) { return $i } }
  return $null
}
function DeviceOf($job) {
  # by its Windows path first (two iPhones are both called "Apple iPhone"), then by name
  if ($job.path) { foreach ($i in $pc.Items()) { if ([string]$i.Path -eq [string]$job.path) { return $i } } }
  return (Child $pc $job.device)
}
function FileName($i) {
  $n = $null
  try { $n = $i.ExtendedProperty('System.FileName') } catch {}
  if (-not $n) { $n = $i.Name }
  return [string]$n
}
"""

PS_DEVICES = _PS_HEAD + r"""
foreach ($dev in $pc.Items()) {
  if ($dev.IsFileSystem) { continue }
  $o = @{ t = 'device'; name = [string]$dev.Name; type = [string]$dev.Type; path = [string]$dev.Path; storages = @() }
  try { $kids = @($dev.GetFolder.Items()) } catch { $kids = @(); $o.error = [string]$_.Exception.Message }
  foreach ($s in $kids) {
    if (-not $s.IsFolder) { continue }
    $dcim = $false; $count = -1
    try {
      $inside = @($s.GetFolder.Items())
      $count = $inside.Count
      foreach ($k in $inside) { if ($k.Name -eq 'DCIM') { $dcim = $true; break } }
    } catch {}
    $o.storages += @{ name = [string]$s.Name; dcim = $dcim; items = $count }
  }
  Emit $o
}
Emit @{ t = 'end' }
"""

PS_LIST = _PS_HEAD + r"""
$job = Get-Content -Raw -Encoding UTF8 -LiteralPath $jobFile | ConvertFrom-Json
$dev = DeviceOf $job
if (-not $dev) { Emit @{ t = 'error'; code = 'gone' }; exit }
$st = Child $dev.GetFolder $job.storage
if (-not $st) { Emit @{ t = 'error'; code = 'locked' }; exit }
$dcim = Child $st.GetFolder 'DCIM'
if (-not $dcim) { Emit @{ t = 'error'; code = 'nodcim' }; exit }
function Walk($f, $rel) {
  foreach ($i in $f.Items()) {
    if ($i.IsFolder) {
      $sub = if ($rel) { $rel + '/' + $i.Name } else { [string]$i.Name }
      Walk $i.GetFolder $sub
      continue
    }
    $size = 0; $date = $null
    try { $size = [int64]$i.ExtendedProperty('System.Size') } catch {}
    try { $d = $i.ExtendedProperty('System.ItemDate'); if (-not $d) { $d = $i.ExtendedProperty('System.DateModified') }; if ($d) { $date = ([datetime]$d).ToString('s') } } catch {}
    Emit @{ t = 'item'; folder = $rel; name = (FileName $i); size = $size; date = $date }
  }
}
Walk $dcim.GetFolder ''
Emit @{ t = 'end' }
"""

PS_COPY = _PS_HEAD + r"""
$job = Get-Content -Raw -Encoding UTF8 -LiteralPath $jobFile | ConvertFrom-Json
function Say($s) { [Console]::Error.WriteLine($s); [Console]::Error.Flush() }
$dev = DeviceOf $job
if (-not $dev) { Say "GONE`t-1`tgone"; exit 3 }
$st = Child $dev.GetFolder $job.storage
if (-not $st) { Say "GONE`t-1`tlocked"; exit 3 }
$dcim = Child $st.GetFolder 'DCIM'
if (-not $dcim) { Say "GONE`t-1`tnodcim"; exit 3 }
$folders = @{}
$names = @{}
function FolderAt($rel) {
  if ($folders.ContainsKey($rel)) { return $folders[$rel] }
  $f = $dcim.GetFolder
  if ($rel) { foreach ($p in $rel.Split('/')) { $c = Child $f $p; if (-not $c) { return $null }; $f = $c.GetFolder } }
  $folders[$rel] = $f
  $map = @{}
  foreach ($i in $f.Items()) { if (-not $i.IsFolder) { $map[(FileName $i)] = $i } }
  $names[$rel] = $map
  return $f
}
foreach ($x in $job.items) {
  try {
    $f = FolderAt ([string]$x.folder)
    if (-not $f) { Say "FAIL`t$($x.i)`tgone"; continue }
    $item = $names[[string]$x.folder][[string]$x.name]
    if (-not $item) { Say "FAIL`t$($x.i)`tgone"; continue }
    [void][IO.Directory]::CreateDirectory([string]$x.out)  # not New-Item: [ ] in a folder name are wildcards there
    $dest = $shell.NameSpace([string]$x.out)
    $dest.CopyHere($item, 4 + 16 + 512 + 1024)
    # wait until the file stops growing and Windows lets go of it; give up after $x.stall seconds without
    # progress (counted in loop turns, so a paused import doesn't run the clock)
    $done = $null; $last = -1; $still = 0; $limit = [int]([double]$x.stall / 0.3)
    while ($still -lt $limit) {
      Start-Sleep -Milliseconds 300
      $files = @(Get-ChildItem -LiteralPath $x.out -File -Force -ErrorAction SilentlyContinue)
      if ($files.Count -eq 0) { $still++; continue }
      $fi = $files[0]; $len = $fi.Length
      if ($len -eq $last -and $len -gt 0) {
        try { $s = [IO.File]::Open($fi.FullName, 'Open', 'Read', 'None'); $s.Close(); $done = $fi; break } catch {}
        $still++
      } elseif ($len -eq $last) { $still++ } else { $still = 0 }
      $last = $len
    }
    if ($done) { Say "OK`t$($x.i)`t$($done.Name)`t$($done.Length)" } else { Say "FAIL`t$($x.i)`ttimeout" }
  } catch {
    $m = ([string]$_.Exception.Message) -replace "[`t`r`n]+", ' '
    Say "FAIL`t$($x.i)`t$m"
  }
}
Say "END`t-1`t"
"""

APPLE = re.compile(r"iphone|ipad|ipod|apple", re.I)
PHONEISH = re.compile(r"iphone|ipad|ipod|apple|android|galaxy|pixel|phone|tablet|camera|portable|mtp|xiaomi|oneplus|"
                      r"motorola|moto |huawei|oppo|vivo|nokia|sony|lg-|htc", re.I)


def usb_supported() -> bool:
    return sys.platform == "win32" and not os.environ.get("FAMILYPHOTOS_ROOTS")


def _ps_script(body: str, job_file: str = "") -> str:
    return f"$jobFile = '{job_file.replace(chr(39), chr(39) * 2)}'\n" + body


def _ps_cmd(script: str) -> list[str]:
    import base64

    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-STA", "-EncodedCommand", enc]


def _ps_lines(script: str, timeout: float = 60, on_line=None, stop: threading.Event | None = None) -> list[str]:
    """Run a listing script; its output lines (stdout). Raises CantImport if PowerShell can't run."""
    kw = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
    try:
        p = subprocess.Popen(_ps_cmd(script), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, **kw)
    except OSError as e:
        raise CantImport(f"Windows PowerShell didn't start ({e}). Hand-Down Drive needs it to read phones on a cable.") from e
    lines: list[str] = []
    killer = threading.Timer(timeout, p.kill)
    killer.daemon = True
    killer.start()
    try:
        for raw in iter(p.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if line:
                lines.append(line)
                if on_line:
                    on_line(line)
            if stop is not None and stop.is_set():
                p.kill()
                break
        p.wait()
    finally:
        killer.cancel()
        if p.poll() is None:
            p.kill()
    return lines


def _loads(line: str) -> dict | None:
    line = line.strip().lstrip("\ufeff")
    if not line.startswith("{"):
        return None
    try:
        v = json.loads(line)
    except ValueError:
        return None
    return v if isinstance(v, dict) else None


def _as_list(v) -> list:
    """ConvertTo-Json writes a one-element array as the element itself."""
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def parse_devices(lines: list[str]) -> list[dict]:
    """What PS_DEVICES printed → phones (and their state, with what to do about it in plain words)."""
    out = []
    for line in lines:
        o = _loads(line)
        if not o or o.get("t") != "device":
            continue
        name = str(o.get("name") or "Phone")
        storages = [s for s in _as_list(o.get("storages")) if isinstance(s, dict)]
        path = str(o.get("path") or "")
        low = path.lower()
        wpd = "usb#" in low or "\\\\?\\" in path  # a portable device (phone, camera) Windows reads over USB
        if not wpd and not PHONEISH.search(name + " " + str(o.get("type") or "")):
            continue  # some other shell item under This PC (network places, media servers, Control Panel)
        m = re.search(r"usb#vid_([0-9a-f]{4})&pid_[0-9a-f]{4}[^#]*#([^#]+)#", low)
        apple = bool(APPLE.search(name)) or bool(m and m.group(1) == "05ac")
        serial = m.group(2) if m and "&" not in m.group(2) else ""  # "6&2a1b..." is a port, not the phone's own number
        dev = {"name": name, "apple": apple, "storages": [], "state": "ready", "message": "", "path": path,
               "serial": serial}
        with_dcim = [s for s in storages if s.get("dcim")]
        if with_dcim:
            dev["storages"] = [str(s.get("name") or "") for s in with_dcim]
        elif not storages:
            dev["state"] = "locked"
            dev["message"] = ("Unlock your iPhone. If it asks \"Trust This Computer?\", tap Trust and type your passcode. "
                              "Then leave it unlocked while it copies." if apple else
                              "Unlock the phone, swipe down from the top, tap the USB notice (\"Charging this device via USB\") "
                              "and choose File transfer (sometimes called Transfer files / Android Auto, or MTP).")
        else:
            empty = all((s.get("items") or 0) <= 0 for s in storages)
            dev["state"] = "locked" if apple or empty else "nodcim"
            dev["message"] = ("Your iPhone is connected but locked, so Windows can't see the photos yet. Unlock it and keep "
                              "it on the Home Screen." if apple else
                              "The phone is connected, but there's no camera folder (DCIM) on it. Unlock it and choose "
                              "File transfer in the USB notice. If it's set to Charging only or PTP, photos may not show.")
        out.append(dev)
    return out


def parse_items(lines: list[str]) -> tuple[list[Item], str | None]:
    """What PS_LIST printed → items, and an error code (gone | locked | nodcim | cut) if it didn't finish."""
    items: list[Item] = []
    error = None
    ended = False
    for line in lines:
        o = _loads(line)
        if not o:
            continue
        t = o.get("t")
        if t == "error":
            error = str(o.get("code") or "error")
        elif t == "end":
            ended = True
        elif t == "item":
            name = str(o.get("name") or "")
            folder = str(o.get("folder") or "").strip("/")
            if not name or not wanted(name):
                continue
            size = int(o.get("size") or 0)
            items.append(Item(f"{folder}/{name}|{size}", name, size, _iso(o.get("date")), folder, None))
    if not ended and not error:
        error = "cut"
    return items, error


def parse_copy_line(line: str) -> tuple[str, int, str, int | None] | None:
    """One line of PS_COPY's progress: (OK | FAIL | GONE | END, item index, file name or reason, size)."""
    parts = line.lstrip("\ufeff").rstrip("\r\n").split("\t")
    if len(parts) < 3 or parts[0] not in ("OK", "FAIL", "GONE", "END"):
        return None
    try:
        idx = int(parts[1])
    except ValueError:
        return None
    size = None
    if parts[0] == "OK" and len(parts) > 3:
        try:
            size = int(parts[3])
        except ValueError:
            size = None
    return parts[0], idx, parts[2], size


COPY_ERRORS = {
    "gone": "The phone was unplugged or locked while copying. Plug it back in, unlock it and press Import again; "
            "what was copied is kept.",
    "locked": "The phone locked itself. Unlock it, keep it on the Home Screen and press Import again.",
    "nodcim": "The phone stopped showing its photos. Unlock it and press Import again.",
    "timeout": "The phone stopped sending this file. Keep the phone unlocked and press Import again.",
}


class UsbSource(Source):
    """An iPhone or Android phone on a USB cable, read through the Windows Shell."""

    kind = "usb"
    BATCH_FILES = 12
    BATCH_BYTES = 400 * 1024 * 1024

    def __init__(self, device: dict, storage: str):
        self.device = device["name"]
        self.path = device.get("path") or ""
        self.storage = storage
        self.apple = device.get("apple", False)
        self.name = self.device if len(device.get("storages") or []) < 2 else f"{self.device} ({storage})"
        serial = device.get("serial") or ""
        self.id = "usb:" + hashlib.sha1(f"{self.device}|{storage}|{serial}".encode()).hexdigest()[:12]
        # per phone: two iPhones are both "Apple iPhone", so their USB serial number tells them apart
        self.device_key = f"usb:{self.device}|{storage}" + (f"|{serial}" if serial else "")
        self.state = device.get("state", "ready")
        self.message = device.get("message", "")

    def public(self) -> dict:
        return {"id": self.id, "kind": self.kind, "name": self.name, "state": self.state, "message": self.message,
                "apple": self.apple}

    def _job_file(self, payload: dict) -> str:
        import tempfile

        fd, path = tempfile.mkstemp(prefix="kinshelf-phone-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        return path

    def list_items(self, on_found=None) -> list[Item]:
        jf = self._job_file({"device": self.device, "path": self.path, "storage": self.storage})
        count = [0]

        def seen(line):
            if '"t":"item"' in line.replace(" ", ""):
                count[0] += 1
                if on_found and count[0] % 25 == 0:
                    on_found(count[0])

        USB.hold(True)
        try:
            lines = _ps_lines(_ps_script(PS_LIST, jf), timeout=3600, on_line=seen)
        finally:
            USB.hold(False)
            _rm(jf)
        items, err = parse_items(lines)
        if err:
            raise CantImport(COPY_ERRORS.get(err, "The phone stopped answering while Hand-Down Drive listed its photos. "
                                                  "Unlock it and try again."))
        return items

    def fetch(self, items, staging, job):
        USB.hold(True)
        try:
            yield from self._fetch(items, staging, job)
        finally:
            USB.hold(False)

    def _fetch(self, items, staging, job):
        batches, cur, cur_bytes = [], [], 0
        for it in items:
            cur.append(it)
            cur_bytes += it.size
            if len(cur) >= self.BATCH_FILES or cur_bytes >= self.BATCH_BYTES:
                batches.append(cur)
                cur, cur_bytes = [], 0
        if cur:
            batches.append(cur)
        n = 0
        for batch in batches:
            if not job.checkpoint():
                return
            todo = []
            for it in batch:
                out = os.path.join(staging, f"u{n:06d}")
                todo.append({"i": n, "folder": it.folder, "name": it.name, "out": out,
                             "stall": 180})
                n += 1
            by_idx = {t["i"]: (it, t["out"]) for t, it in zip(todo, batch)}
            results: dict[int, tuple] = {}
            base_done = job.done

            def on_line(line, results=results, by_idx=by_idx, base=base_done):
                r = parse_copy_line(line)
                if not r:
                    return
                results[r[1]] = r
                job.progress(base + sum(by_idx[i][0].size for i in results if i in by_idx))

            jf = self._job_file({"device": self.device, "path": self.path, "storage": self.storage, "items": todo})
            try:
                jobs.run(_ps_cmd(_ps_script(PS_COPY, jf)), job, on_line=on_line)
            except jobs.Stopped:
                return
            finally:
                _rm(jf)
            gone = next((r for r in results.values() if r[0] == "GONE"), None)
            for t in todo:
                it, out = by_idx[t["i"]]
                r = results.get(t["i"])
                if r and r[0] == "OK":
                    p = os.path.join(out, r[2])
                    if not os.path.isfile(p):  # Windows renamed it at the very end: the one file in its folder
                        try:
                            got = [os.path.join(out, f) for f in os.listdir(out) if os.path.isfile(os.path.join(out, f))]
                        except OSError:
                            got = []
                        p = got[0] if len(got) == 1 else p
                    if os.path.isfile(p):
                        yield it, p, None
                        continue
                why = (r[2] if r else (gone[2] if gone else "")) or "gone"
                yield it, None, COPY_ERRORS.get(why, why)
            if gone:
                return


class _UsbWatch:
    """Looks for phones on a cable in the background while the import page is open, so the page never waits
    for Windows: `devices()` answers at once from the last look. Checking starts on the first ask and stops
    by itself a little after the page stops asking."""

    EVERY = 3.0      # seconds between looks while the page is open
    KEEP_ON = 20.0   # stop looking this long after the last ask

    def __init__(self):
        self.devices: list[dict] = []
        self.error: str | None = None
        self.looked = False      # at least one look finished
        self.asked = 0.0
        self.busy = 0            # a phone is being listed or copied: don't talk to Windows' phone layer meanwhile
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None

    def hold(self, on: bool) -> None:
        with self.lock:
            self.busy += 1 if on else -1

    def get(self) -> tuple[list[dict], str | None, bool]:
        self.asked = time.time()
        with self.lock:
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._run, name="phones-usb", daemon=True)
                self.thread.start()
        return self.devices, self.error, self.looked

    def _run(self) -> None:
        while time.time() - self.asked < self.KEEP_ON:
            if self.busy > 0:  # the phone stays as it was last seen while it's being read
                time.sleep(self.EVERY)
                continue
            try:
                devices, error = parse_devices(_ps_lines(_ps_script(PS_DEVICES), timeout=40)), None
            except CantImport as e:
                devices, error = [], str(e)
            except Exception as e:  # noqa: BLE001 - keep looking; tell the page once
                devices, error = self.devices, f"Hand-Down Drive couldn't look for phones: {e}"
            self.devices, self.error, self.looked = devices, error, True
            time.sleep(self.EVERY)


USB = _UsbWatch()


def usb_devices() -> tuple[list[dict], str | None]:
    """Phones on a cable (Windows only), from the last background look (never waits for Windows)."""
    if not usb_supported():
        return [], None
    devices, error, _ = USB.get()
    return devices, error


def usb_sources() -> tuple[list[UsbSource], list[dict], str | None]:
    devices, error = usb_devices()
    sources, waiting = [], []
    for d in devices:
        if d["state"] == "ready":
            sources.extend(UsbSource(d, s) for s in d["storages"])
        else:
            waiting.append(UsbSource(d, "").public())
    return sources, waiting, error


def all_sources(lib: Library | None) -> tuple[list[Source], list[dict], str | None]:
    usb, waiting, error = usb_sources()
    return [*usb, *folder_sources(lib)], waiting, error


# ------------------------------------------------------------------ where things go
def can_import(lib: Library) -> str | None:
    if (lib.info or {}).get("stored_on") == "computer":
        return ("This library keeps its catalog on this computer so its drive is never written to, "
                "so Hand-Down Drive can't copy photos onto it.")
    if not os.access(lib.drive_root, os.W_OK):
        return "The photos' drive is read-only, so nothing can be copied onto it."
    return None


def clean_dest(lib: Library, dest: str | None) -> str:
    from .reorganize import CantReorganize, clean_dest as _clean

    try:
        return _clean(lib, dest or DEFAULT_DEST)
    except CantReorganize as e:
        raise CantImport(str(e)) from None


def device_folder(name: str) -> str:
    from .reorganize import clean

    return clean(name, "Phone", limit=50)


def phone_names(lib: Library) -> dict:
    try:
        return json.loads(lib.meta_get("phone_names") or "{}")
    except (ValueError, TypeError):
        return {}


def set_phone_name(lib: Library, device_key: str, name: str) -> None:
    names = phone_names(lib)
    names[device_key] = name
    lib.meta_set("phone_names", json.dumps(names))


def options(lib: Library) -> dict:
    try:
        o = json.loads(lib.meta_get("phone_import") or "{}")
    except (ValueError, TypeError):
        o = {}
    return {"dest": o.get("dest") or DEFAULT_DEST}


def save_options(lib: Library, dest: str) -> None:
    lib.meta_set("phone_import", json.dumps({"dest": dest}))


class Placer:
    """Moves copied files from the staging folder into <dest>/<phone>/<YYYY-MM>/, never over another file, and
    skips copies of photos already in the library. One per import; safe to call from several threads."""

    def __init__(self, lib: Library, dest_rel: str, device_label: str):
        self.lib = lib
        self.base_rel = f"{dest_rel}/{device_folder(device_label)}"
        self.groups: dict[str, tuple[str, str]] = {}  # group -> (folder rel, final stem)
        self.hashes: set[str] = set()                 # fingerprints added by this import
        self.folders: set[str] = set()
        self.known: Known | None = None
        self.lock = threading.Lock()

    def _is_dupe(self, qh: str | None) -> bool:
        if not qh:
            return False
        if qh in self.hashes:
            return True
        if self.known is None:
            self.known = Known(self.lib)
        return self.known.has_hash(qh)

    def _date(self, staged: str, name: str, fallback: str | None) -> str | None:
        if metadata.kind_for(name) in ("photo", "video"):
            try:
                md = metadata.read_metadata(staged, name)
                if md.get("taken_at") and md.get("date_source") in GOOD_DATES:
                    return md["taken_at"]
            except Exception:  # noqa: BLE001 - a picture the reader can't open still gets copied
                pass
        return fallback

    def place(self, staged: str, item: Item, expect_size: int | None = None) -> dict:
        """Returns {"outcome": "added", "path": rel} or {"outcome": "dupe"}. Raises OSError / CantImport."""
        from .scanner import quick_hash

        size = os.path.getsize(staged)
        name = clean_name(item.name)
        ext = os.path.splitext(name)[1]
        same_type = os.path.splitext(os.path.basename(staged))[1].lower() == ext.lower()
        if expect_size is not None and same_type and size != expect_size:
            raise CantImport(f"The copy of {item.name} came out a different size ({size:,} of {expect_size:,} bytes).")
        if size == 0:
            raise CantImport(f"The copy of {item.name} is empty.")
        if not same_type:  # iPhone's "Automatic" transfer sent a JPG for a HEIC: keep the name it really has
            name = os.path.splitext(name)[0] + os.path.splitext(staged)[1]
            ext = os.path.splitext(name)[1]
        media = metadata.kind_for(name) in ("photo", "video")
        qh = quick_hash(staged, size) if media else None
        with self.lock:
            if media and self._is_dupe(qh):
                _rm(staged)
                return {"outcome": "dupe"}
            g = self.groups.get(item.group)
            if g:
                folder, stem = g
            else:
                taken = self._date(staged, name, item.date)
                folder = f"{self.base_rel}/{_month(taken) or 'Date unknown'}"
                stem = os.path.splitext(name)[0]
            final_rel = self._free(folder, stem, ext)
            if not g:
                self.groups[item.group] = (folder, os.path.splitext(final_rel.rsplit("/", 1)[1])[0])
            dst = self.lib.abs_path(final_rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            _move_new(staged, dst)
            if item.date:
                try:  # the phone's date on the file (Wi-Fi uploads and some cables give it today's date)
                    t = datetime.fromisoformat(item.date).timestamp()
                    os.utime(dst, (t, t))
                except (ValueError, OSError, OverflowError):
                    pass
            if qh:
                self.hashes.add(qh)
            self.folders.add(folder)
        return {"outcome": "added", "path": final_rel}

    def _free(self, folder: str, stem: str, ext: str) -> str:
        n = 1
        while True:
            cand = f"{folder}/{stem}{ext}" if n == 1 else f"{folder}/{stem} ({n}){ext}"
            if not os.path.lexists(self.lib.abs_path(cand)):
                return cand
            n += 1


def _move_new(src: str, dst: str) -> None:
    """Rename src to dst on the same drive, never replacing a file that is already there."""
    if sys.platform == "win32":
        os.rename(src, dst)  # raises FileExistsError instead of replacing
        return
    try:
        os.link(src, dst)  # fails if dst exists, atomically
        os.remove(src)
    except FileExistsError:
        raise
    except OSError:
        if os.path.lexists(dst):
            raise FileExistsError(dst) from None
        os.rename(src, dst)


def clean_staging(path: str) -> None:
    """Leftovers of an import that was stopped or cut off (our own temporary copies, never family files).
    `path` is one import's folder inside the staging folder; the staging folder goes too once it's empty."""
    parent = os.path.dirname(path)
    if os.path.basename(parent) != STAGING:
        return
    shutil.rmtree(path, ignore_errors=True)
    try:
        os.rmdir(parent)
    except OSError:
        pass  # a Wi-Fi import is using it too


# ------------------------------------------------------------------ listing (a phone with thousands of photos takes a while)
class Lister:
    """Lists one source in the background and works out what's new."""

    def __init__(self, lib: Library, source: Source):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.source = source
        self.state = "listing"
        self.found = 0
        self.items: list[Item] = []
        self.summary: dict = {}
        self.error = ""
        self.error_id = None
        self.at = time.time()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Lister":
        self.thread.start()
        return self

    def _run(self) -> None:
        try:
            items = self.source.list_items(on_found=lambda n: setattr(self, "found", n))
            self.found = len(items)
            self.state = "checking"
            self.summary = classify(self.lib, self.source.device_key, items,
                                    self.source.fingerprint if self.source.kind == "folder" else None)
            self.items = items
            self.state = "ready"
        except CantImport as e:
            self.state, self.error = "error", str(e)
        except Exception as e:  # noqa: BLE001
            from . import diag

            self.state, self.error = "error", f"Hand-Down Drive couldn't read the photos on {self.source.name}: {e}"
            self.error_id = diag.record("Import from phone (listing)", e)
        finally:
            self.lib.close()

    def status(self, sample: int = 60) -> dict:
        out = {"state": self.state, "found": self.found, "error": self.error, "error_id": self.error_id,
               "source": self.source.public()}
        if self.state == "ready":
            new = [i for i in self.items if i.status == "new" and i.kind in ("photo", "video")]
            new.sort(key=lambda i: i.date or "", reverse=True)
            out.update(self.summary)
            out["sample"] = [i.public() for i in new[:sample]]
            out["thumbs"] = self.source.kind == "folder"
        return out


def thumb(source: FolderSource, item: Item, size: int = 240) -> bytes | None:
    """A small preview of a photo on a card (for the preview grid)."""
    from io import BytesIO

    from PIL import Image, ImageOps

    if metadata.kind_for(item.name) != "photo":
        return None
    try:
        with Image.open(item.ref) as im:
            im.draft("RGB", (size * 2, size * 2))
            im = ImageOps.exif_transpose(im)
            im.thumbnail((size, size))
            buf = BytesIO()
            im.convert("RGB").save(buf, "JPEG", quality=78)
            return buf.getvalue()
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------ the import job
ACTIVE = ("working", "paused", "waiting", "stopping")


class Importer:
    """Copy the new items of one source onto the drive (job key "phone_import"), then scan the new folders."""

    def __init__(self, lib: Library, source: Source, items: list[Item], dest_rel: str, device_label: str, scan=None):
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.source = source
        self.items = self._ordered(items)
        self.dest_rel = dest_rel
        self.placer = Placer(self.lib, dest_rel, device_label)
        self.scan = scan
        self.no_scan = False  # set when the app is closing or updating: the next start scans them instead
        self.stop = threading.Event()
        total = sum(i.size for i in self.items)
        self.ctl = jobs.Job("phone_import", f"Importing from {source.name}", stop=self.stop, unit="bytes")
        self.ctl.total = total
        self.result = {"added": 0, "dupes": 0, "errors": [], "phase": "copying", "folder": self.placer.base_rel,
                       "folders": [], "files": len(self.items), "bytes": total, "source": source.name,
                       "scan": None, "error_id": None}
        self.staging = os.path.join(self.lib.abs_path(dest_rel), STAGING, "cable")
        self.thread = threading.Thread(target=self._run, daemon=True)

    @staticmethod
    def _ordered(items: list[Item]) -> list[Item]:
        """Photo first in each group (its date picks the folder), then its video, then its edit file."""
        rank = {"photo": 0, "video": 1, "sidecar": 2}
        return sorted(items, key=lambda i: (i.folder.lower(), stem_of(i.name), rank.get(i.kind, 3), i.name.lower()))

    def start(self) -> "Importer":
        need = sum(i.size for i in self.items) + SPARE_BYTES
        try:
            free = shutil.disk_usage(self.lib.drive_root).free
        except OSError:
            free = None
        if free is not None and free < need:
            raise CantImport(f"There isn't enough room on the drive: these need {_gb(need)} and {_gb(free)} is free. "
                             "Make room (or archive some photos) and try again.")
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def running(self) -> bool:
        return self.ctl.state in ACTIVE or self.result["phase"] == "adding"

    def status(self) -> dict:
        st = {**self.ctl.status(), **self.result}
        st["folders"] = sorted(self.placer.folders)
        if self.result["phase"] == "adding" and self.result.get("scan_job") is not None:
            st["scan"] = self.result["scan_job"].status()
        st.pop("scan_job", None)
        return st

    def _fail(self, item: Item | None, msg: str) -> None:
        if len(self.result["errors"]) < 200:
            self.result["errors"].append({"name": item.name if item else "", "error": msg})

    def _run(self) -> None:
        state = "done"
        dev = self.source.device_key
        try:
            clean_staging(self.staging)  # left from an import the app was closed in the middle of
            os.makedirs(self.staging, exist_ok=True)
            done_bytes = 0
            for it, staged, err in self.source.fetch(self.items, self.staging, self.ctl):
                done_bytes += it.size
                self.ctl.progress(done_bytes, detail=it.name)
                if err or not staged:
                    self._fail(it, err or "It didn't copy.")
                    continue
                try:
                    r = self.placer.place(staged, it, expect_size=it.size if self.source.kind == "folder" else None)
                except (OSError, CantImport) as e:
                    _rm(staged)
                    self._fail(it, str(e) if isinstance(e, CantImport) else _os_error(e))
                    continue
                if r["outcome"] == "dupe":
                    self.result["dupes"] += it.kind in ("photo", "video")
                    remember(self.lib, dev, it, None, "dupe")
                else:
                    self.result["added"] += it.kind in ("photo", "video")
                    remember(self.lib, dev, it, r["path"], "added")
            if self.stop.is_set():
                state = "stopped"
        except Exception as e:  # noqa: BLE001
            from . import diag

            self.result["error_id"] = diag.record("Import from phone", e)
            self._fail(None, f"{type(e).__name__}: {e}")
            state = "failed"
        finally:
            clean_staging(self.staging)
            self.result["folders"] = sorted(self.placer.folders)
        self._add_to_library(state)

    def _add_to_library(self, state: str) -> None:
        """Scan just the new folders (so the photos show up), then finish the job."""
        folders = sorted(self.placer.folders)
        if folders and self.scan is not None and not self.no_scan:
            self.result["phase"] = "adding"
            self.ctl.detail = "Adding them to the library"
            deadline = time.time() + 3600
            job = None
            while job is None and time.time() < deadline and not self.no_scan:
                job = self.scan(folders)
                if job is None:  # another scan is running: wait for it
                    time.sleep(1.0)
            job = job or None
            self.result["scan_job"] = job
            if job is not None:
                t = getattr(job, "_thread", None)
                while t is not None and t.is_alive():
                    t.join(0.5)
                self.result["scan"] = job.status()
        self.result.pop("scan_job", None)
        self.result["phase"] = state
        word = f"Added {self.result['added']:,} photos and videos"
        self.ctl.finish(state, word)
        self.lib.close()


def _gb(n: float) -> str:
    return f"{n / 1024 ** 3:.1f} GB" if n >= 1024 ** 3 else f"{n / 1024 ** 2:.0f} MB"


# ------------------------------------------------------------------ Wi-Fi
def lan_ips() -> list[str]:
    """This computer's addresses on a home network, best first (no traffic is sent). A VPN, a virtual machine
    or WSL add addresses a phone can't reach, so home-router ranges come first; the page can switch."""
    import ipaddress

    forced = os.environ.get("FAMILYPHOTOS_LAN_IP")
    if forced:
        return [forced]
    routed: list[str] = []
    for probe in ("192.168.255.255", "10.255.255.255"):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((probe, 9))  # picks the interface that network is on
            routed.append(s.getsockname()[0])
        except OSError:
            pass
        finally:
            s.close()
    found = list(routed)
    try:
        found += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    out: list[str] = []
    for ip in found:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if a.version == 4 and not a.is_loopback and not a.is_link_local and not a.is_unspecified and ip not in out:
            out.append(ip)

    def rank(ip: str) -> tuple:
        if ip.startswith("192.168.") and not ip.startswith(("192.168.56.", "192.168.99.")):  # not VirtualBox
            r = 0
        elif ip.startswith("10."):
            r = 1
        elif _private(ip):
            r = 2   # 172.16-31: often Hyper-V, WSL or Docker
        else:
            r = 3
        return (r, ip not in routed)

    return sorted(out, key=rank)


def lan_ip() -> str | None:
    ips = lan_ips()
    return ips[0] if ips else None


def _private(ip: str) -> bool:
    import ipaddress

    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_private and not a.is_loopback


def device_from_agent(ua: str) -> str:
    ua = ua or ""
    if "iPad" in ua:
        return "iPad"
    if "iPhone" in ua:
        return "iPhone"
    if "Android" in ua:
        return "Android phone"
    return "Phone"


class WifiReceiver:
    """The Over Wi-Fi import: a second, tiny web server for the phone.

    Safety rules (the main app server stays on 127.0.0.1 and never changes):
    * It runs only while the import page is open: it stops when the page stops asking about it (about a
      minute), after 30 minutes without a phone, or when the family presses Finish or Stop.
    * It listens on the home-network address only, and answers only on `/<token>/...`, where the token is
      a long random string that is only in the QR code. Every other address gets a plain 404.
    * It answers to its own address only (Host header), so a web page can't reach it by a trick name.
    * It serves the phone page, `check` (which of these files are already here), `state` (the phone says
      where it is, the computer answers with its side, so both show the same progress) and `upload` (one file,
      streamed straight to a staging file on the drive in small pieces, never held in memory; the phone
      sends a few at once). A file name
      is reduced to a plain name, only photos, videos and edit files are taken, and nothing is written
      outside the destination's staging folder until it is moved into the phone's folder by the Placer.
    """

    IDLE_STOP = 30 * 60
    PAGE_GONE = 75
    FIREWALL_HINT_AFTER = 45
    QUIET_ADD = 6        # seconds without uploads before what came in is added to the library (page still open)
    PHONE_STALE = 25     # a phone that was sending and hasn't said anything for this long has probably gone to sleep

    def __init__(self, lib: Library, dest_rel: str, port: int = 0, ip: str | None = None):
        why = can_import(lib)
        if why:
            raise CantImport(why)
        ip = ip if ip and ip in lan_ips() else lan_ip()
        if not ip:
            raise CantImport("This computer doesn't seem to be on a Wi-Fi or home network. Connect it to the same "
                             "Wi-Fi as the phone and try again.")
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.dest_rel = dest_rel
        self.ip = ip
        self.token = secrets.token_urlsafe(24)
        self.staging = os.path.join(self.lib.abs_path(dest_rel), STAGING, "wifi")
        self.placers: dict[str, Placer] = {}
        self.stop_event = threading.Event()
        self.ctl = jobs.Job("phone_wifi", "Receiving photos over Wi-Fi", stop=self.stop_event, unit="files",
                            can_pause=False)
        self.started = time.time()
        self.phone_seen: float | None = None
        self.last_phone = time.time()
        self.last_pc = time.time()
        self.active: dict[str, dict] = {}
        self.received: list[dict] = []
        self.added = 0
        self.dupes = 0
        self.errors: list[dict] = []
        self.bad_requests = 0
        self.stopped_reason = ""
        self.closing = False     # Finish pressed: taking no new files, finishing the ones on their way
        self.adding = False      # what came in is being scanned into the library (set by the app)
        self.devices: set[str] = set()
        self.phones: dict[str, dict] = {}   # what each phone page (or Shortcut run) says it is doing, by session
        self.plan: dict | None = None       # the whole years last asked for on a phone page, for the Shortcut
        self.on_stop = None  # called with the folders that got photos, once it stops (the app scans them)
        self.on_quiet = None  # called with the folders that got photos when the phone pauses (the app scans them)
        self.unscanned = 0    # photos placed since the last add to the library
        self.in_library = 0   # photos already added to the library while the import was open
        self.last_upload = 0.0
        self.lock = threading.Lock()
        handler = type("PhoneHandler", (_PhoneHandler,), {"rx": self})
        for p in ([port] if port else [8766, 8767, 8768, 0]):
            try:
                self.server = ThreadingHTTPServer((ip, p), handler)
                break
            except OSError:
                continue
        else:
            raise CantImport("Hand-Down Drive couldn't open a connection for the phone. Close other copies of Hand-Down Drive and try again.")
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.url = f"http://{ip}:{self.port}/{self.token}/"

    # -- life
    def start(self) -> "WifiReceiver":
        os.makedirs(self.staging, exist_ok=True)
        self.lib.hold()  # every upload opens and closes its own connection: keep the -wal file in place meanwhile
        jobs.register(self.ctl)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True).start()
        threading.Thread(target=self._watch, daemon=True).start()
        return self

    @property
    def on(self) -> bool:
        return not self.stop_event.is_set()

    def stop(self, reason: str = "closed", wait: bool = True) -> None:
        """Turn the phone server off. With `wait`, files already on their way are received first (new ones
        are turned away meanwhile), as long as they keep moving."""
        with self.lock:
            if self.stopped_reason or self.closing:
                return
            self.closing = True
        while wait and self.active and time.time() - self.last_phone < 60:
            time.sleep(0.3)
        with self.lock:
            self.stopped_reason = reason
        self.stop_event.set()
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:  # noqa: BLE001
            pass
        self.ctl.finish("done" if reason in ("finished", "closed", "idle") else "stopped",
                        f"Received {self.added:,} photos and videos")
        clean_staging(self.staging)  # half-sent files: the phone still has them
        self.lib.release()
        if self.on_stop is not None:
            try:
                self.on_stop(self.folders())
            except Exception:  # noqa: BLE001
                pass

    def _watch(self) -> None:
        while not self.stop_event.wait(2.0):
            t = time.time()
            if self.active or self.closing:
                continue
            if self.unscanned and t - self.last_upload > self.QUIET_ADD and self.on_quiet is not None:
                self._add_now()
            if t - self.last_phone > self.IDLE_STOP:
                self.stop("idle")
            elif t - self.last_pc > self.PAGE_GONE:
                self.stop("closed")
        # the family pressed Stop in Activity
        if not self.stopped_reason:
            self.stop("stopped")

    def _add_now(self) -> None:
        """The phone paused: add what came in to the library now, so it shows up without pressing Finish."""
        with self.lock:
            n, self.unscanned = self.unscanned, 0
        try:
            started = self.on_quiet(self.folders(), n)
        except Exception:  # noqa: BLE001 - Finish adds them anyway
            started = False
        if not started:
            with self.lock:
                self.unscanned += n  # another scan is running: try again on the next quiet moment

    def library_done(self, n: int) -> None:
        """Called by the app when an add to the library (started by `on_quiet`) is finished."""
        with self.lock:
            self.in_library += n

    def pc_poll(self) -> None:
        self.last_pc = time.time()

    # -- what the phone says it is doing
    PHASES = ("shortcut", "choosing", "preparing", "checking", "sending", "done", "picker_failed", "cancelled", "stopped")
    NUMS = ("total", "bytes_total", "sent", "bytes_sent", "have", "failed", "skipped")

    def phone_state(self, data: dict, device: str) -> dict:
        """The phone page reports where it is (`state`); the answer is the computer's side of it."""
        sid = _sid(data.get("session"))
        t = time.time()
        with self.lock:
            cur = self.phones.get(sid)
            if cur is None:
                if len(self.phones) >= 20:  # forget the oldest
                    self.phones.pop(min(self.phones, key=lambda k: self.phones[k]["at"]), None)
                cur = self.phones[sid] = {"session": sid, "device": device, "phase": "choosing", "since": t,
                                          "rate": 0.0, "_b": 0, "_t": t}
            phase = str(data.get("phase") or cur["phase"])
            if phase in self.PHASES and phase != cur["phase"]:
                cur["phase"], cur["since"] = phase, t
                cur["_b"], cur["_t"] = cur.get("bytes_sent", 0), t
            for k in self.NUMS:
                if k in data:
                    try:
                        cur[k] = max(0, min(int(data[k]), 10 ** 15))
                    except (TypeError, ValueError):
                        pass
            if "label" in data:
                cur["label"] = str(data.get("label") or "")[:80]
            # bytes a second, smoothed (the phone's own count: it knows what it has sent)
            b = cur.get("bytes_sent", 0)
            if cur["phase"] == "sending" and t - cur["_t"] >= 2.0:
                r = max(0.0, (b - cur["_b"]) / (t - cur["_t"]))
                cur["rate"] = r if not cur["rate"] else cur["rate"] * 0.6 + r * 0.4
                cur["_b"], cur["_t"] = b, t
            cur["at"] = t
            self.last_phone = t
        return self.phone_side(sid)

    def phone_side(self, sid: str = "") -> dict:
        """What the phone page shows about the computer (and about the Shortcut it started, if any)."""
        with self.lock:
            sc = self.phones.get(f"{sid}-sc") if sid else None
            return {"shortcut": {k: sc.get(k) for k in ("phase", "total", "sent", "have", "failed", "skipped",
                                                        "bytes_sent", "label")} if sc else None,"on": self.on, "closing": self.closing and self.on, "added": self.added, "dupes": self.dupes,
                    "errors": len(self.errors), "active": len(self.active),
                    "adding": self.adding or self.scanning_now, "library_added": self.in_library,
                    "stopped_reason": self.stopped_reason}

    scanning_now = False  # set by the app while an add to the library (from `on_quiet`) runs

    def _phones_public(self) -> list[dict]:
        t = time.time()
        out = []
        with self.lock:
            items = [dict(v) for v in self.phones.values()]
        for p in sorted(items, key=lambda v: v["at"], reverse=True):
            if p["phase"] in ("done", "cancelled") and t - p["at"] > 120:
                continue  # an old finished pick: the received list says what came of it
            if p.get("shortcut") and p.get("sent"):  # it can't know sizes ahead: guess from what came so far
                todo = max(p["sent"], p.get("total", 0) - p.get("have", 0) - p.get("skipped", 0) - p.get("failed", 0))
                p["bytes_total"] = round(p["bytes_sent"] / p["sent"] * todo)
            left = max(0, p.get("bytes_total", 0) - p.get("bytes_sent", 0))
            secs = round(left / p["rate"]) if p["phase"] == "sending" and p.get("rate", 0) > 1000 else None
            out.append({k: p.get(k, 0) for k in self.NUMS} | {
                "session": p["session"], "device": p["device"], "phase": p["phase"], "label": p.get("label", ""),
                "shortcut": bool(p.get("shortcut")),
                "for_s": round(t - p["since"]), "quiet_s": round(t - p["at"]), "secs_left": secs,
                "rate": round(p.get("rate", 0)),
                "stale": p["phase"] in ("sending", "checking") and t - p["at"] > self.PHONE_STALE})
        return out

    def placer_for(self, device: str) -> Placer:
        p = self.placers.get(device)
        if p is None:
            p = self.placers[device] = Placer(self.lib, self.dest_rel, device)
        return p

    def folders(self) -> list[str]:
        out: set[str] = set()
        for p in self.placers.values():
            out |= p.folders
        return sorted(out)

    def status(self) -> dict:
        t = time.time()
        with self.lock:
            active = [dict(v) for v in self.active.values()]
        folder = next(iter(self.placers.values())).base_rel if len(self.placers) == 1 else self.dest_rel
        return {"on": self.on, "url": self.url, "ip": self.ip, "port": self.port, "added": self.added,
                "dupes": self.dupes, "errors": self.errors[-20:], "received": self.received[-40:][::-1],
                "active": active, "phone_seen": self.phone_seen is not None,
                "devices": sorted(self.devices),
                "firewall_hint": self.phone_seen is None and t - self.started > self.FIREWALL_HINT_AFTER,
                "private": _private(self.ip), "stopped_reason": self.stopped_reason, "closing": self.closing and self.on,
                "adding": self.adding, "ips": lan_ips(),
                "folders": self.folders(), "folder": folder, "phones": self._phones_public(),
                "in_library": self.in_library, "scanning": self.scanning_now,
                "idle_minutes_left": max(0, round((self.IDLE_STOP - (t - self.last_phone)) / 60))}

    # -- uploads
    def check(self, files: list, device: str) -> list[dict]:
        key_dev = f"wifi:{device}"
        items = []
        for n, f in enumerate(files[:20000]):
            if not isinstance(f, dict):
                continue
            name = clean_name(str(f.get("name") or ""))
            try:
                size = int(f.get("size") or 0)
            except (TypeError, ValueError):
                size = 0
            it = Item(self._key(name, size, f.get("modified")), name, size, _iso(f.get("modified")))
            it.ref = n
            items.append(it)
        classify(self.lib, key_dev, items)
        out = []
        for it in items:
            part = self._part(it.key, it.name)
            offset = os.path.getsize(part) if os.path.isfile(part) else 0
            out.append({"i": it.ref, "have": it.status != "new" and it.kind in ("photo", "video"),
                        "offset": offset, "ok": wanted(it.name)})
        self.lib.close()
        return out

    @staticmethod
    def _key(name: str, size: int, modified) -> str:
        return f"{name}|{size}|{_iso(modified) or ''}"

    def _part(self, key: str, name: str) -> str:
        h = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
        return os.path.join(self.staging, f"{h}-{name}.part")

    def receive(self, rfile, length: int, name: str, size: int, offset: int, modified, device: str,
                piece: bool = False) -> dict:
        """One file, or with `piece` one piece of it (the phone page sends big files in pieces of a few MB, so a
        dropped connection costs one piece, not the whole video). A piece that doesn't finish the file is
        answered with {"outcome": "partial", "offset": bytes the computer has}."""
        name = clean_name(name)
        if not wanted(name):
            raise _Reply(415, {"error": "Only photos and videos can be sent."})
        if self.closing or self.stop_event.is_set():
            raise _Reply(503, {"error": "The computer has stopped receiving. Scan the code again to send more."})
        if size <= 0 or size > MAX_UPLOAD or offset < 0 or offset > size or length > size - offset \
                or (length != size - offset and not (piece and length > 0)):
            raise _Reply(400, {"error": "That file's size doesn't add up."})
        key = self._key(name, size, modified)
        part = self._part(key, name)
        have = os.path.getsize(part) if os.path.isfile(part) else 0
        if have != offset:
            raise _Reply(409, {"error": "Start again from here.", "offset": have})
        try:
            free = shutil.disk_usage(self.lib.drive_root).free
        except OSError:
            free = None
        if free is not None and free < length + SPARE_BYTES:
            raise _Reply(507, {"error": "The computer's photo drive is full."})
        token = uuid.uuid4().hex
        with self.lock:
            if self.closing or self.stop_event.is_set():
                raise _Reply(503, {"error": "The computer has stopped receiving. Scan the code again to send more."})
            if any(a["key"] == key for a in self.active.values()):
                raise _Reply(409, {"error": "This file is already being sent.", "offset": have})
            self.active[token] = {"key": key, "name": name, "size": size, "done": offset, "device": device}
        try:
            os.makedirs(self.staging, exist_ok=True)
            left = length
            with open(part, "ab") as out:
                while left > 0:
                    if self.stop_event.is_set():
                        raise _Reply(503, {"error": "The computer stopped receiving."})
                    buf = rfile.read(min(1024 * 1024, left))
                    if not buf:
                        break
                    out.write(buf)
                    left -= len(buf)
                    self.last_phone = self.last_upload = time.time()
                    self.active[token]["done"] = offset + length - left
            if left > 0:
                raise _Reply(400, {"error": "The connection dropped.", "offset": offset + length - left})
            if offset + length < size:  # one piece of a bigger file: more to come
                return {"outcome": "partial", "offset": offset + length}
            staged = part[:-5]
            os.replace(part, staged)
            # each file on its own: a phone's browser may call every photo "image.jpg", so a shared name
            # says nothing about Live Photo pairs here (those come by cable)
            it = Item(key, name, size, _iso(modified), folder=f"wifi-{token}")
            placer = self.placer_for(device)
            try:
                r = placer.place(staged, it, expect_size=size)
            except (OSError, CantImport) as e:
                _rm(staged)
                msg = str(e) if isinstance(e, CantImport) else _os_error(e)
                self.errors.append({"name": name, "error": msg})
                raise _Reply(500, {"error": msg}) from None
            media = it.kind in ("photo", "video")
            remember(self.lib, f"wifi:{device}", it, r.get("path"), r["outcome"])
            with self.lock:
                if r["outcome"] == "dupe":
                    self.dupes += media
                else:
                    self.added += media
                    self.unscanned += 1
                self.received.append({"name": name, "outcome": r["outcome"], "path": r.get("path"), "size": size})
                self.ctl.progress(self.added + self.dupes, detail=name)
            self.last_upload = time.time()
            return r
        finally:
            with self.lock:
                self.active.pop(token, None)
            self.lib.close()


    # -- whole years from an iPhone Shortcut (a web page can't see the photo library; the Shortcuts app can)
    SHORTCUT_NAME = "Send to Hand-Down Drive"

    def make_plan(self, data: dict) -> dict:
        """The phone page asks for whole years. The Shortcut (started by the page with this receiver's address as
        its input) then reads `start` and `end`, and its uploads count towards that page's progress."""
        sid = _sid(data.get("session"))
        years = sorted({int(y) for y in (data.get("years") or []) if str(y).isdigit() and 1900 < int(y) < 2200})
        if not years:
            raise _Reply(400, {"error": "Pick at least one year."})
        with self.lock:
            self.plan = {"years": years, "session": sid, "at": time.time()}
            self.phones.pop(f"{sid}-sc", None)  # a new run of the Shortcut starts its count again
        return {"shortcut": self.SHORTCUT_NAME, "input": self.url, "years": years}

    def plan_date(self, which: str) -> str:
        """`start` / `end`: plain text dates the Shortcut's Find Photos can use ("January 1, 2019")."""
        p = self.plan
        if not p:
            raise _Reply(404, {"error": "Choose the years on the page first."})
        y = p["years"][0] if which == "start" else p["years"][-1] + 1
        return f"January 1, {y}"

    def _sc_sid(self, q: dict) -> str:
        return _sid(q.get("s") or (self.plan or {}).get("session") or "shortcut")

    def _sc(self, sid: str, device: str) -> dict:
        """The progress entry of a Shortcut run (lock held). It shows on the computer like a phone page."""
        key = _sid(sid) + "-sc"
        cur = self.phones.get(key)
        t = time.time()
        if cur is None:
            cur = self.phones[key] = {"session": key, "device": device, "phase": "sending", "since": t, "rate": 0.0,
                                      "_b": 0, "_t": t, "label": "Whole years (Shortcut)", "shortcut": True}
            for k in self.NUMS:
                cur[k] = 0
        cur["at"] = t
        return cur

    def shortcut_note(self, q: dict, device: str) -> str:
        with self.lock:
            cur = self._sc(self._sc_sid(q), device)
            phase = q.get("phase", "")
            if phase in ("sending", "done", "stopped") and phase != cur["phase"]:
                cur["phase"], cur["since"] = phase, time.time()
            if phase == "sending" and q.get("total", "").strip().isdigit():
                cur["total"] = min(int(q["total"].strip()), 10 ** 7)
                for k in ("sent", "bytes_sent", "have", "failed", "skipped", "bytes_total"):
                    cur[k] = 0
            if self.plan:
                y = self.plan["years"]
                cur["label"] = f"Whole years {y[0]}" + (f" to {y[-1]}" if y[-1] != y[0] else "") + " (Shortcut)"
            self.last_phone = time.time()
        return "ok"

    def shortcut_have(self, q: dict, device: str) -> str:
        """"yes" when this photo (name and time taken) came from this phone before or is in the library."""
        name = clean_name(q.get("name", ""))
        taken = _loose_date(q.get("taken"))
        key = _sc_key(name, taken)
        have = key in ledger_keys(self.lib, f"wifi:{device}")
        if not have and taken:
            t = datetime.fromisoformat(taken)
            lo, hi = t.replace(second=0).isoformat(), (t.replace(second=0) + timedelta(minutes=1)).isoformat()
            stem = os.path.splitext(name)[0].lower()
            for (fn,) in self.lib.conn().execute(
                    "SELECT lower(filename) FROM photos WHERE taken_at >= ? AND taken_at < ? AND status != 'missing'",
                    (lo, hi)):
                if os.path.splitext(fn)[0] == stem or re.sub(r" \(\d+\)$", "", os.path.splitext(fn)[0]) == stem:
                    have = True
                    break
        self.lib.close()
        with self.lock:
            cur = self._sc(self._sc_sid(q), device)
            if have:
                cur["have"] += 1
            self.last_phone = time.time()
        return "yes" if have else "no"

    def receive_shortcut(self, chunks, length: int | None, q: dict, device: str) -> dict:
        """One photo from the Shortcut: sent whole (no resume: running the Shortcut again skips what came)."""
        if self.closing or self.stop_event.is_set():
            return {"outcome": "stopped", "error": "The computer has stopped receiving."}
        name = clean_name(q.get("name", ""), "photo")
        taken = _loose_date(q.get("taken"))
        if length is not None and length > MAX_UPLOAD:
            raise _Reply(413, {"error": "That file is too big."})
        try:
            free = shutil.disk_usage(self.lib.drive_root).free
        except OSError:
            free = None
        if free is not None and free < (length or 0) + SPARE_BYTES:
            raise _Reply(507, {"error": "The computer's photo drive is full."})
        token = uuid.uuid4().hex
        os.makedirs(self.staging, exist_ok=True)
        part = os.path.join(self.staging, f"sc-{token}.part")
        sid = self._sc_sid(q)
        with self.lock:
            self.active[token] = {"key": token, "name": name, "size": length or 0, "done": 0, "device": device}
        staged = None
        try:
            got = 0
            head = b""
            with open(part, "wb") as out:
                for buf in chunks:
                    if self.stop_event.is_set():
                        raise _Reply(503, {"error": "The computer stopped receiving."})
                    if len(head) < 32:
                        head += buf[:32]
                    out.write(buf)
                    got += len(buf)
                    if got > MAX_UPLOAD:
                        raise _Reply(413, {"error": "That file is too big."})
                    self.last_phone = self.last_upload = time.time()
                    self.active[token]["done"] = got
            if got == 0 or (length is not None and got != length):
                raise _Reply(400, {"error": "The connection dropped."})
            ext = sniff_ext(head) or os.path.splitext(name)[1].lower()
            if not ext or not wanted("x" + ext):
                with self.lock:
                    self._sc(sid, device)["skipped"] += 1
                return {"outcome": "skipped", "error": "Not a photo or video."}
            stem = os.path.splitext(name)[0] if wanted(name) else name
            item_name = stem + (os.path.splitext(name)[1] if wanted(name) else ext)
            staged = os.path.join(self.staging, f"sc-{token}{ext}")
            os.replace(part, staged)
            it = Item(_sc_key(item_name, taken), item_name, got, taken, folder=f"wifi-{token}")
            try:
                r = self.placer_for(device).place(staged, it)
            except (OSError, CantImport) as e:
                msg = str(e) if isinstance(e, CantImport) else _os_error(e)
                self.errors.append({"name": item_name, "error": msg})
                with self.lock:
                    self._sc(sid, device)["failed"] += 1
                return {"outcome": "failed", "error": msg}
            remember(self.lib, f"wifi:{device}", it, r.get("path"), r["outcome"])
            with self.lock:
                if r["outcome"] == "dupe":
                    self.dupes += 1
                else:
                    self.added += 1
                    self.unscanned += 1
                self.received.append({"name": item_name, "outcome": r["outcome"], "path": r.get("path"), "size": got})
                self.ctl.progress(self.added + self.dupes, detail=item_name)
                cur = self._sc(sid, device)
                cur["sent"] += 1
                cur["bytes_sent"] += got
                cur["bytes_total"] = max(cur["bytes_total"], cur["bytes_sent"])
                t = time.time()
                if t - cur["_t"] >= 2.0:
                    r8 = (cur["bytes_sent"] - cur["_b"]) / (t - cur["_t"])
                    cur["rate"] = r8 if not cur["rate"] else cur["rate"] * 0.6 + r8 * 0.4
                    cur["_b"], cur["_t"] = cur["bytes_sent"], t
            self.last_upload = time.time()
            return r
        finally:
            _rm(part)
            if staged:
                _rm(staged)  # only still there if it wasn't placed
            with self.lock:
                self.active.pop(token, None)
            self.lib.close()


def _sid(v) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "", str(v or ""))[:40] or "phone"


def _sc_key(name: str, taken: str | None) -> str:
    """A Shortcut upload's ledger key: the phone's name for the photo and when it was taken (the Shortcut can't
    tell the size before sending)."""
    return f"sc|{os.path.splitext(name)[0].lower()}|{(taken or '')[:19]}"


_DATE_FORMATS = ("%b %d, %Y at %I:%M:%S %p", "%b %d, %Y at %I:%M %p", "%B %d, %Y at %I:%M:%S %p",
                 "%B %d, %Y at %I:%M %p", "%b %d, %Y, %I:%M:%S %p", "%b %d, %Y, %I:%M %p", "%Y-%m-%d %H:%M:%S",
                 "%d %b %Y at %H:%M:%S", "%d %B %Y at %H:%M:%S", "%d %b %Y at %H:%M", "%m/%d/%y, %I:%M %p",
                 "%m/%d/%Y, %I:%M %p")


def _loose_date(value) -> str | None:
    """The time a photo was taken, as a Shortcut writes it: ISO 8601 (with or without a time zone, which
    stays local time, like EXIF), or the phone's own wording ("Jul 4, 2019 at 3:22:01 PM")."""
    s = re.sub(r"[\u202f\u00a0]", " ", str(value or "")).strip()
    if not s:
        return None
    m = re.match(r"^(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d(:\d\d)?)", s)
    if m:
        return _iso(m.group(1) + "T" + (m.group(2) if m.group(3) else m.group(2) + ":00"))
    for f in _DATE_FORMATS:
        try:
            return datetime.strptime(s, f).isoformat(timespec="seconds")
        except ValueError:
            continue
    return _iso(s)


def sniff_ext(head: bytes) -> str | None:
    """The file type from its first bytes (a Shortcut may send a photo without its file name)."""
    if head[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if head[:4] == b"GIF8":
        return ".gif"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1"):
            return ".heic"
        if brand == b"qt  ":
            return ".mov"
        if brand in (b"avif", b"avis", b"crx "):
            return None
        return ".mp4"
    return None


class _Reply(Exception):
    def __init__(self, status: int, body: dict):
        super().__init__(body.get("error", ""))
        self.status, self.body = status, body


class _PhoneHandler(BaseHTTPRequestHandler):
    rx: WifiReceiver
    protocol_version = "HTTP/1.1"
    server_version = "Hand-Down Drive"
    sys_version = ""
    timeout = 120  # a stalled upload lets go of its thread

    def log_message(self, fmt, *args):
        if os.environ.get("FAMILYPHOTOS_DEBUG"):
            super().log_message(fmt, *args)

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; img-src data:; connect-src 'self'; form-action 'none'; "
                             "base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, data) -> None:
        self._send(status, json.dumps(data).encode("utf-8"), "application/json; charset=utf-8")

    def _nope(self) -> None:
        self.rx.bad_requests += 1
        self.close_connection = True
        self._send(404, b"Not found", "text/plain; charset=utf-8")

    def _route(self) -> str | None:
        """The part after /<token>/, or None (after answering 404) if this request isn't for us."""
        rx = self.rx
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in (f"{rx.ip}:{rx.port}", rx.ip if rx.port == 80 else "\x00"):
            self._nope()
            return None
        raw = urlparse(self.path).path
        if "\\" in raw or "%2f" in raw.lower() or "%5c" in raw.lower() or ".." in raw:
            self._nope()
            return None
        parts = raw.split("/")
        if len(parts) < 2 or not hmac.compare_digest(parts[1].encode(), rx.token.encode()):
            self._nope()
            return None
        rest = "/".join(parts[2:]) if len(parts) > 2 else None
        if rest is None:  # /<token> without the slash
            self.send_response(301)
            self.send_header("Location", f"/{rx.token}/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        if rest not in ("", "check", "upload", "state", "plan", "start", "end", "have", "note"):
            self._nope()
            return None
        rx.last_phone = time.time()
        if rx.phone_seen is None:
            rx.phone_seen = time.time()
        rx.devices.add(device_from_agent(self.headers.get("User-Agent", "")))
        return rest

    def _query(self) -> dict:
        return {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}

    def do_GET(self):
        r = self._route()
        if r is None:
            return
        device = device_from_agent(self.headers.get("User-Agent", ""))
        try:
            if r in ("start", "end"):  # the Shortcut asks which dates to look for
                return self._send(200, self.rx.plan_date(r).encode(), "text/plain; charset=utf-8")
            if r == "have":  # the Shortcut asks, photo by photo, whether to send it (plain yes / no)
                return self._send(200, self.rx.shortcut_have(self._query(), device).encode(), "text/plain; charset=utf-8")
            if r == "note":  # the Shortcut says how many it found, and when it's done
                return self._send(200, self.rx.shortcut_note(self._query(), device).encode(), "text/plain; charset=utf-8")
        except _Reply as e:
            return self._json(e.status, e.body)
        if r != "":
            return self._nope()
        self._send(200, PHONE_PAGE.encode("utf-8"), "text/html; charset=utf-8")

    def _chunks(self, n: int | None):
        """The request body in pieces of up to 1 MB: Content-Length, or chunked (a Shortcut may send that)."""
        if n is not None:
            left = n
            while left > 0:
                buf = self.rfile.read(min(1024 * 1024, left))
                if not buf:
                    return
                left -= len(buf)
                yield buf
            return
        while True:
            line = self.rfile.readline(100)
            try:
                size = int(line.split(b";")[0].strip() or b"x", 16)
            except ValueError:
                raise _Reply(400, {"error": "Bad request."}) from None
            if size == 0:
                while self.rfile.readline(1000) not in (b"\r\n", b"\n", b""):
                    pass
                return
            left = size
            while left > 0:
                buf = self.rfile.read(min(1024 * 1024, left))
                if not buf:
                    return
                left -= len(buf)
                yield buf
            self.rfile.readline(10)

    def do_HEAD(self):
        self._nope()

    def do_PUT(self):
        self._nope()

    def do_DELETE(self):
        self._nope()

    def _shortcut_upload(self, n: int | None, device: str) -> None:
        """A Shortcut stops at the first failed request, so every answer it can carry on from is a 200."""
        try:
            res = self.rx.receive_shortcut(self._chunks(n), n, self._query(), device)
            self._json(200, res)
        except _Reply as e:
            self.close_connection = True
            self._json(e.status, e.body)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            self.close_connection = True
        except Exception as e:  # noqa: BLE001
            from . import diag

            eid = diag.record("Import over Wi-Fi (Shortcut)", e)
            self.rx.errors.append({"name": "", "error": f"{type(e).__name__}: {e}", "error_id": eid})
            self.close_connection = True
            try:
                self._json(500, {"error": "Something went wrong on the computer."})
            except OSError:
                pass

    def do_POST(self):
        r = self._route()
        if r is None:
            return
        device = device_from_agent(self.headers.get("User-Agent", ""))
        try:
            n = int(self.headers.get("Content-Length") or -1)
        except ValueError:
            n = -1
        chunked = "chunked" in (self.headers.get("Transfer-Encoding") or "").lower()
        if r == "upload" and self._query().get("via") == "shortcut" and (n >= 0 or chunked):
            return self._shortcut_upload(None if chunked else n, device)
        if n < 0 or self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return self._json(411, {"error": "Send the file size."})
        try:
            if r == "plan":
                if n > 20_000:
                    raise _Reply(413, {"error": "Too big."})
                try:
                    data = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    raise _Reply(400, {"error": "Bad request."}) from None
                if not isinstance(data, dict):
                    raise _Reply(400, {"error": "Bad request."})
                return self._json(200, self.rx.make_plan(data))
            if r == "state":
                if n > 20_000:
                    raise _Reply(413, {"error": "Too big."})
                try:
                    data = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    raise _Reply(400, {"error": "Bad request."}) from None
                if not isinstance(data, dict):
                    raise _Reply(400, {"error": "Bad request."})
                return self._json(200, self.rx.phone_state(data, device))
            if r == "check":
                if n > 4_000_000:
                    raise _Reply(413, {"error": "Too many files at once."})
                try:
                    files = json.loads(self.rfile.read(n) or b"[]")
                except ValueError:
                    raise _Reply(400, {"error": "Bad request."}) from None
                if not isinstance(files, list):
                    raise _Reply(400, {"error": "Bad request."})
                return self._json(200, {"files": self.rx.check(files, device), "device": device})
            if r == "upload":
                q = parse_qs(urlparse(self.path).query)
                g = lambda k, d="": (q.get(k) or [d])[0]  # noqa: E731
                try:
                    size, offset = int(g("size", "0")), int(g("offset", "0"))
                except ValueError:
                    raise _Reply(400, {"error": "Bad request."}) from None
                res = self.rx.receive(self.rfile, n, unquote(g("name")), size, offset, g("modified") or None, device,
                                      piece=g("piece") == "1")
                return self._json(200, res)
            self._nope()
        except _Reply as e:
            if e.status in (400, 409, 411, 413, 415, 507):
                self.close_connection = True  # the rest of the body wasn't read
            self._json(e.status, e.body)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            self.close_connection = True
        except Exception as e:  # noqa: BLE001
            from . import diag

            eid = diag.record("Import over Wi-Fi", e)
            self.rx.errors.append({"name": "", "error": f"{type(e).__name__}: {e}", "error_id": eid})
            self.close_connection = True
            try:
                self._json(500, {"error": "Something went wrong on the computer."})
            except OSError:
                pass


PHONE_PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex">
<title>Send photos to Hand-Down Drive</title>
<style>
:root { color-scheme: light dark; --bg:#ece2cd; --card:#fbf5e8; --ink:#2a1c12; --muted:#7b6550; --accent:#a8431f; --accent-ink:#fff7ea; --line:#d8c6a4; --bad:#8f2a1d; --ok:#3f6b2a; }
@media (prefers-color-scheme: dark) { :root { --bg:#17110c; --card:#231a13; --ink:#f2e5cd; --muted:#b39c80; --accent:#e47b44; --accent-ink:#1d0f06; --line:#3e3024; --bad:#ec7a68; --ok:#9cc27e; } }
* { box-sizing: border-box; }
body { margin:0; font: 17px/1.45 -apple-system, system-ui, "Segoe UI", Roboto, sans-serif; background:var(--bg); color:var(--ink); padding: 18px 16px calc(28px + env(safe-area-inset-bottom)); }
h1 { font-size: 26px; margin: 2px 0 4px; font-family: Rockwell, "Roboto Slab", Georgia, serif; }
p { margin: 8px 0; }
.muted { color: var(--muted); }
.card { background:var(--card); border:1px solid var(--line); border-radius:14px; padding:14px 16px; margin:14px 0; }
.big { display:block; width:100%; font-size:20px; font-weight:600; padding:18px; border-radius:14px; border:0; background:var(--accent); color:var(--accent-ink); text-align:center; -webkit-tap-highlight-color: transparent; }
.big:active { opacity:.85; }
.big[disabled] { opacity:.5; }
.second { display:block; width:100%; font-size:17px; padding:14px; border-radius:12px; border:1px solid var(--line); background:var(--card); color:var(--ink); margin-top:10px; }
input[type=file] { position:absolute; left:-9999px; width:1px; height:1px; opacity:0; }
ol { padding-left: 22px; margin: 6px 0; }
li { margin: 4px 0; }
.bar { height: 10px; background: var(--line); border-radius: 6px; overflow: hidden; }
.bar i { display:block; height:100%; width:0; background: var(--accent); transition: width .2s; }
.files { list-style:none; padding:0; margin:8px 0 0; }
.files li { display:flex; gap:10px; align-items:center; padding:8px 0; border-top:1px solid var(--line); font-size:15px; }
.files .n { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.files .s { color: var(--muted); white-space:nowrap; }
.files .ok { color: var(--ok); }
.brand { display:flex; align-items:center; gap:8px; color:var(--accent); font-weight:700; letter-spacing:.02em; font-size:14px; text-transform:uppercase; }
.tips-toggle { background:none; border:0; color:var(--accent); font-size:16px; padding:6px 0; text-decoration:underline; }
.files .bad { color: var(--bad); }
.files button { font-size:14px; padding:6px 10px; border-radius:8px; border:1px solid var(--line); background:var(--card); color:var(--ink); }
.done { font-size: 20px; font-weight:600; }
.hide { display:none; }
.small { font-size: 14px; }
.row { display:flex; gap:10px; align-items:center; }
.warn { border-color: var(--bad); }
.warn ul { padding-left: 20px; margin: 6px 0 0; }
.pc { margin: 6px 0 0; font-size: 15px; color: var(--ok); }
.pc:empty { display:none; }
.spin { width:18px; height:18px; border-radius:50%; border:3px solid var(--line); border-top-color: var(--accent); animation: spin 0.9s linear infinite; flex: none; }
@keyframes spin { to { transform: rotate(360deg); } }
</style></head><body>
<div class="brand">Hand-Down Drive</div>
<h1>Send photos to the computer</h1>
<p class="muted">They go straight to the family photo drive. Nothing is deleted from this phone.</p>

<div class="card hide" id="waiting">
  <div class="row"><span class="spin" aria-hidden="true"></span><b id="wait-title">Choose your photos…</b></div>
  <p class="muted" id="wait-detail">After you tap <b>Add</b>, the phone makes a copy of every photo you picked before
    it hands them to this page. With a few hundred photos, or with videos, that can take a few minutes. Keep this
    page open and the screen on.</p>
</div>

<div class="card hide warn" id="pickfail">
  <b>The phone didn't hand over the photos.</b>
  <p>This happens when the phone runs out of space while it copies the photos for sending, or when a photo
    stored in iCloud can't be downloaded. Nothing was sent and nothing was changed.</p>
  <ul>
    <li>Pick fewer at a time: about 100 photos, or a few videos.</li>
    <li>Close this tab and scan the code on the computer again. That gives back the space the phone used for
      its copies.</li>
  </ul>
</div>

<div class="card hide" id="progress">
  <div id="summary">Getting ready…</div>
  <div class="bar" style="margin-top:10px"><i id="overall"></i></div>
  <p class="muted" id="detail"></p>
  <p class="pc" id="pc"></p>
  <button class="second hide" id="retry">Try the failed ones again</button>
  <ul class="files" id="list"></ul>
</div>

<label class="big" id="pick" for="file">Choose photos and videos</label>
<input type="file" id="file" multiple accept="image/*,video/*,image/heic,image/heif,.heic,.heif,.mov,.mp4">
<p class="muted small" id="batch-tip">Tip: about 100 at a time works best. The phone copies what you pick
  before sending it, and needs free space for that.</p>
<button class="tips-toggle hide" id="tips-again">How to pick photos</button>

<div class="card" id="tips-ios" hidden>
  <b>On iPhone</b>
  <ol>
    <li>Tap <b>Choose photos and videos</b>, then <b>Photo Library</b>.</li>
    <li>Tap <b>Options</b> near the top and pick <b>Current</b>. That sends the originals (HEIC photos,
      full-quality videos). <b>Automatic</b> sends smaller JPG copies.</li>
    <li>Tap the photos you want (drag your finger across a row to pick many), then tap <b>Add</b>.</li>
    <li>Wait while the phone gets them ready, then keep this page open and the screen on until it says Done.</li>
  </ol>
  <p class="muted">Videos take longest: the iPhone saves a fresh copy of each one before sending. Send them in a
    smaller batch of their own. Live Photos arrive as the still photo. For the whole Live Photo, use the cable instead.</p>
</div>
<div class="card" id="tips-android" hidden>
  <b>On Android</b>
  <ol>
    <li>Tap <b>Choose photos and videos</b>. If you see a menu, pick <b>Photos</b> or <b>Gallery</b>
      (or <b>Browse</b> › <b>Camera</b> folder).</li>
    <li>Press and hold one photo, then tap the others to pick many. Tap <b>Select</b> / <b>Done</b>.</li>
    <li>Keep this page open and the screen on until it says Done.</li>
  </ol>
</div>

<div class="card" id="years">
  <b>Send whole years</b>
  <div id="years-ios" hidden>
    <p class="muted small">A web page can't look through your photo library, but Apple's <b>Shortcuts</b> app can.
      With a small Shortcut, the phone finds every photo and video taken in the years you choose and sends them one at a
      time, so it never needs extra space and nothing has to be picked by hand. What the computer already has is skipped.</p>
    <div class="row"><label>From <select id="y-from"></select></label><label>to <select id="y-to"></select></label></div>
    <button class="big" id="y-go" style="margin-top:10px">Send these years</button>
    <p class="small" id="y-status"></p>
    <details id="y-setup"><summary>First time: make the Shortcut (about 5 minutes, once)</summary>
      <ol class="small">
        <li>Open the <b>Shortcuts</b> app, tap <b>+</b>, and name the new Shortcut exactly <b>Send to Hand-Down Drive</b>.</li>
        <li>Tap <b>ⓘ</b> (or the name › Details), turn on <b>Show in Share Sheet</b> and set it to receive <b>Text</b> and <b>URLs</b>.
          That gives you the <b>Shortcut Input</b> used below: the computer's address.</li>
        <li>Add <b>Get Contents of URL</b>. URL: <b>Shortcut Input</b> followed by the word <code>start</code>.
          Then add <b>Set Variable</b>: name it <b>From</b>.</li>
        <li>Again: <b>Get Contents of URL</b> with <b>Shortcut Input</b> + <code>end</code>, then <b>Set Variable</b> <b>To</b>.</li>
        <li>Add <b>Find Photos</b>. Add filters: <b>Date Taken</b> <i>is after</i> <b>From</b>, and <b>Date Taken</b> <i>is before</i> <b>To</b>.
          Sort by <b>Date Taken</b>, Oldest First, no limit.</li>
        <li>Add <b>Count</b> (of Photos), then <b>Get Contents of URL</b>: <b>Shortcut Input</b> + <code>note?phase=sending&amp;total=</code> + <b>Count</b>.</li>
        <li>Add <b>Repeat with Each</b> (item in Photos). Inside it:
          <ol>
            <li><b>Get Contents of URL</b>: <b>Shortcut Input</b> + <code>have?name=</code> + <b>Repeat Item</b> › Name +
              <code>&amp;taken=</code> + <b>Repeat Item</b> › Date Taken (tap it and choose Date Format <b>ISO 8601</b>, with time).</li>
            <li><b>If</b> Contents of URL <i>is</i> <code>no</code>:</li>
            <li><b>Get Contents of URL</b>: <b>Shortcut Input</b> + <code>upload?via=shortcut&amp;name=</code> + Name +
              <code>&amp;taken=</code> + Date Taken (ISO 8601) as before. Method <b>POST</b>, Request Body <b>File</b>: <b>Repeat Item</b>.</li>
          </ol></li>
        <li>After <b>End Repeat</b>: <b>Get Contents of URL</b>: <b>Shortcut Input</b> + <code>note?phase=done</code>.</li>
        <li>Done. Come back here, choose the years and tap <b>Send these years</b>.</li>
      </ol>
      <p class="muted small">Keep the phone unlocked with Shortcuts open while it sends. If it stops, run it again from
        here: what already came is skipped. Photos kept only in iCloud are downloaded one at a time as it goes.
        Live Photos arrive as the still photo.</p>
    </details>
  </div>
  <p class="muted small" id="years-android" hidden>A web page can't look through the phone's photos by year. For whole
    years, plug the phone into the computer with a cable and choose <b>File transfer</b>: Hand-Down Drive then shows its photos
    by year and you tick the years you want.</p>
</div>

<script>
'use strict';
const ua = navigator.userAgent;
const ios = /iPhone|iPad|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
document.getElementById(ios ? 'tips-ios' : 'tips-android').hidden = false;
document.getElementById(ios ? 'years-ios' : 'years-android').hidden = false;
const $ = (id) => document.getElementById(id);
const PARALLEL = 3;        // files on their way at once: hides the wait between one file and the next
const PIECE = 8 * 1024 * 1024;  // big files go in pieces of this size
const session = Math.random().toString(36).slice(2) + Date.now().toString(36);
let queue = [];
let workers = 0;
let stopped = false;       // Finish was pressed on the computer
let phase = '';            // what this page tells the computer it is doing
let label = '';
let pickOpened = 0;        // when the photo picker was opened (0: not open)
let pc = null;             // the computer's side, from the last `state` answer
let lastReport = 0;
let reportTimer = null;
let drawQueued = false;
const fmt = (n) => n >= 1e9 ? (n / 1e9).toFixed(1) + ' GB' : n >= 1e6 ? (n / 1e6).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1e3)) + ' KB';
const mmss = (s) => s >= 3600 ? `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min` : s >= 90 ? `${Math.round(s / 60)} min` : `${Math.max(1, Math.round(s))} s`;

function row(f) {
  const li = document.createElement('li');
  const n = document.createElement('span'); n.className = 'n'; n.textContent = f.file.name;
  const s = document.createElement('span'); s.className = 's'; s.textContent = 'Waiting';
  li.append(n, s);
  f.li = li; f.s = s;
  $('list').append(li);
}
function setRow(f, text, cls) {
  if (f.shown === text + (cls || '')) return;
  f.shown = text + (cls || '');
  f.s.textContent = text; f.s.className = 's' + (cls ? ' ' + cls : '');
  const old = f.li.querySelector('button'); if (old) old.remove();
  if (f.state === 'failed') {
    const b = document.createElement('button'); b.textContent = 'Retry';
    b.onclick = () => { f.state = 'waiting'; f.tries = 0; setRow(f, 'Waiting'); pump(); };
    f.li.append(b);
  }
}

function counts() {
  let total = 0, done = 0, sent = 0, have = 0, failed = 0, left = 0, skipped = 0;
  for (const f of queue) {
    if (f.state === 'have') { have++; continue; }
    if (f.state === 'skipped') { skipped++; continue; }
    total += f.file.size;
    if (f.state === 'done') { sent++; done += f.file.size; } else done += f.sent || 0;
    if (f.state === 'failed') failed++;
    if (f.state === 'waiting' || f.state === 'sending') left++;
  }
  return { total, done, sent, have, failed, left, skipped };
}

// ---- the page and the computer tell each other where they are
async function report(now) {
  const t = Date.now();
  if (!now && t - lastReport < 1000) {
    if (!reportTimer) reportTimer = setTimeout(() => { reportTimer = null; report(true); }, 1000 - (t - lastReport));
    return;
  }
  lastReport = t;
  const c = counts();
  const body = { session, phase, label, total: queue.length, bytes_total: c.total, sent: c.sent, bytes_sent: c.done,
    have: c.have, failed: c.failed, skipped: c.skipped };
  try {
    const r = await fetch('state', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (r.ok) { pc = await r.json(); draw(); }
  } catch (e) { /* the computer isn't reachable right now: the uploads say so */ }
}
function setPhase(p) { if (phase !== p) { phase = p; report(true); } }
// keep saying where we are while something is going on, and hear back what the computer did with it
setInterval(() => {
  const busy = phase === 'sending' || phase === 'checking' || phase === 'choosing' || phase === 'preparing';
  const settling = pc && (pc.adding || (pc.added > pc.library_added && pc.on));
  if (busy || (phase === 'done' && settling)) report();
  if (pickOpened) waitingText();
}, 1500);

function waitingText() {
  const s = Math.round((Date.now() - pickOpened) / 1000);
  if (s > 20) {
    if (phase === 'choosing') setPhase('preparing');
    $('wait-title').textContent = `Waiting for the phone to hand over the photos… (${mmss(s)})`;
  }
}

function draw() {
  if (drawQueued) return;
  drawQueued = true;
  requestAnimationFrame(() => { drawQueued = false; drawNow(); });
}
function drawNow() {
  drawShortcut();
  if (!queue.length) return;
  const c = counts();
  const n = queue.length - c.have - c.skipped;
  $('overall').style.width = (!c.left || !c.total ? 100 : Math.min(100, (c.done / c.total) * 100)) + '%';
  $('retry').classList.toggle('hide', !c.failed || c.left > 0);
  if (c.left) {
    $('summary').textContent = `Sending ${Math.min(n, c.sent + 1).toLocaleString()} of ${n.toLocaleString()}…`;
    $('detail').textContent = `${fmt(c.done)} of ${fmt(c.total)}` + (c.have ? ` · ${c.have.toLocaleString()} already on the computer` : '');
  } else {
    $('summary').innerHTML = '';
    const d = document.createElement('div'); d.className = 'done';
    d.textContent = c.failed ? `${c.sent} sent, ${c.failed} didn't make it` : 'Done! ✓';
    $('summary').append(d);
    $('detail').textContent = [c.sent ? `${c.sent.toLocaleString()} sent to the computer` : '', c.have ? `${c.have.toLocaleString()} were already there` : '',
      stopped ? 'The computer stopped receiving. To send more, scan the code on the computer again.'
        : c.failed ? 'Tap Retry on the ones that failed.'
          : ios ? 'You can choose more. When you\'re finished, close this tab: that gives back the space the phone used while sending.'
            : 'You can choose more, or close this page.'].filter(Boolean).join(' · ');
  }
  // the computer's side
  if (pc) {
    const bits = [];
    if (!pc.on) bits.push('The computer has stopped receiving.');
    else {
      if (pc.added || pc.dupes) bits.push(`On the computer: ${pc.added.toLocaleString()} saved` + (pc.dupes ? `, ${pc.dupes.toLocaleString()} it already had` : ''));
      if (pc.adding) bits.push('Adding them to the photo library…');
      else if (pc.library_added) bits.push(`${pc.library_added.toLocaleString()} in the photo library`);
    }
    $('pc').textContent = bits.join(' · ');
  }
}

// ---- picking
$('pick').addEventListener('click', () => {
  pickOpened = Date.now();
  $('pickfail').classList.add('hide');
  $('wait-title').textContent = 'Choose your photos…';
  $('waiting').classList.remove('hide');
  setPhase('choosing');
});
function pickClosed() {
  pickOpened = 0;
  $('waiting').classList.add('hide');
}
$('file').addEventListener('cancel', () => {
  const long = pickOpened && Date.now() - pickOpened > 20000;
  pickClosed();
  // a picker that was open a long time and closed without photos: the phone gave up while copying them
  if (long) { $('pickfail').classList.remove('hide'); setPhase('picker_failed'); }
  else setPhase(queue.some((f) => f.state === 'waiting' || f.state === 'sending') ? 'sending' : queue.length ? 'done' : 'cancelled');
});

async function check(files) {
  const body = JSON.stringify(files.map((f) => ({ name: f.name, size: f.size, modified: f.lastModified })));
  const r = await fetch('check', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body });
  if (!r.ok) throw new Error('check failed');
  return (await r.json()).files;
}

// one piece of a file (the next PIECE bytes from where the computer is): a dropped connection costs one piece
function send(f) {
  return new Promise((resolve) => {
    const x = new XMLHttpRequest();
    const from = f.offset || 0;
    const to = Math.min(f.file.size, from + PIECE);
    const q = new URLSearchParams({ name: f.file.name, size: String(f.file.size), offset: String(from), modified: String(f.file.lastModified || ''), piece: '1' });
    x.open('POST', 'upload?' + q.toString());
    x.setRequestHeader('Content-Type', 'application/octet-stream');
    x.upload.onprogress = (e) => { f.sent = (f.offset || 0) + e.loaded; setRow(f, Math.round((f.sent / f.file.size) * 100) + '%'); draw(); report(); };
    x.onload = () => { let d = {}; try { d = JSON.parse(x.responseText); } catch (e) { /* not JSON */ } resolve({ status: x.status, data: d }); };
    x.onerror = () => resolve({ status: 0, data: {} });
    x.ontimeout = () => resolve({ status: 0, data: {} });
    x.send(from === 0 && to === f.file.size ? f.file : f.file.slice(from, to));
  });
}

async function worker() {
  workers++;
  try {
    for (;;) {
      const f = queue.find((q) => q.state === 'waiting');
      if (!f) break;
      f.state = 'sending'; setRow(f, '0%');
      let r = await send(f);
      while (r.status === 200 && r.data.outcome === 'partial' && typeof r.data.offset === 'number' && !stopped) {
        f.offset = r.data.offset; f.sent = f.offset; f.tries = 0;
        r = await send(f);
      }
      if (r.status === 200) {
        f.state = 'done'; f.sent = f.file.size;
        setRow(f, r.data.outcome === 'dupe' ? 'Already there' : 'Sent ✓', 'ok');
      } else if (r.status === 409 && typeof r.data.offset === 'number') {
        f.offset = r.data.offset; f.sent = f.offset; f.state = 'waiting';
        await new Promise((res) => setTimeout(res, 300));
      } else if (r.status === 415) {
        f.state = 'skipped'; setRow(f, 'Not a photo or video', 'bad');
      } else if (r.status === 503) {
        queue.forEach((q) => { if (q.state === 'waiting' || q === f) { q.state = 'failed'; setRow(q, 'Computer stopped', 'bad'); } });
        stopped = true;
      } else {
        f.tries = (f.tries || 0) + 1;
        try { const c = await check([f.file]); f.offset = c[0].offset || 0; f.sent = f.offset; } catch (e) { /* computer not reachable yet */ }
        if (f.tries < 6 && r.status !== 507) {
          f.state = 'waiting'; setRow(f, 'Trying again…', 'bad');
          await new Promise((res) => setTimeout(res, 1500 * f.tries));
        } else {
          f.state = 'failed';
          setRow(f, r.status === 507 ? 'Computer drive is full' : r.status === 0 ? 'Lost the connection' : (r.data.error || 'Failed'), 'bad');
        }
      }
      draw();
    }
  } finally {
    workers--;
    if (!workers) { setPhase(stopped ? 'stopped' : 'done'); report(true); }
    draw();
  }
}
function pump() {
  if (queue.some((f) => f.state === 'waiting')) setPhase('sending');
  const want = Math.min(PARALLEL, queue.filter((f) => f.state === 'waiting').length);
  while (workers < want) worker();  // worker() counts itself before its first wait
}

// hand files to the queue (the picker below, or another way of choosing them on this page)
async function addFiles(files, why) {
  if (!files.length) return;
  label = why || label;
  $('progress').classList.remove('hide');
  // the steps have done their job: make room for the progress, keep them one tap away
  document.querySelectorAll('[id^=tips-]').forEach((t) => { if (t.id !== 'tips-again') t.hidden = true; });
  $('tips-again').classList.remove('hide');
  $('pick').textContent = 'Choose more';
  window.scrollTo({ top: 0, behavior: 'smooth' });
  $('summary').textContent = `Checking which of ${files.length.toLocaleString()} the computer already has…`;
  setPhase('checking');
  let info = [];
  try { info = await check(files); } catch (err) { info = files.map(() => ({ have: false, offset: 0, ok: true })); }
  const frag = document.createDocumentFragment();
  const list = $('list');
  files.forEach((file, i) => {
    const c = info[i] || {};
    const f = { file, have: !!c.have, offset: c.offset || 0, sent: c.offset || 0, state: c.have ? 'have' : c.ok === false ? 'skipped' : 'waiting' };
    queue.push(f); row(f); frag.append(f.li);
    if (f.have) setRow(f, 'Already there', 'ok');
    else if (f.state === 'skipped') setRow(f, 'Not a photo or video', 'bad');
  });
  list.append(frag);
  draw();
  if (queue.some((f) => f.state === 'waiting')) pump();
  else setPhase('done');
}
window.ksQueue = addFiles;

$('file').addEventListener('change', async (e) => {
  const files = [...e.target.files];
  e.target.value = '';
  pickClosed();
  $('pickfail').classList.add('hide');
  if (!files.length) { setPhase(queue.length ? phase : 'cancelled'); return; }
  await addFiles(files, '');
});
$('tips-again').addEventListener('click', () => { document.getElementById(ios ? 'tips-ios' : 'tips-android').hidden = false; $('tips-again').classList.add('hide'); });
$('retry').addEventListener('click', () => { queue.forEach((f) => { if (f.state === 'failed') { f.state = 'waiting'; f.tries = 0; setRow(f, 'Waiting'); } }); pump(); });
// ---- whole years, sent by the Shortcuts app (it can see the photo library; this page can't)
(function years() {
  const now = new Date().getFullYear();
  for (const id of ['y-from', 'y-to']) {
    const sel = $(id);
    for (let y = now; y >= 1990; y--) { const o = document.createElement('option'); o.value = o.textContent = String(y); sel.append(o); }
    sel.value = String(now);
  }
  $('y-go').addEventListener('click', async () => {
    let a = +$('y-from').value, b = +$('y-to').value;
    if (a > b) [a, b] = [b, a];
    const ys = []; for (let y = a; y <= b; y++) ys.push(y);
    $('y-status').textContent = 'Opening Shortcuts…';
    let r;
    try {
      r = await fetch('plan', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ session, years: ys }) });
    } catch (e) { $('y-status').textContent = 'The computer isn\'t answering. Check it is still on this page.'; return; }
    if (!r.ok) { $('y-status').textContent = 'The computer didn\'t take that. Try again.'; return; }
    const p = await r.json();
    if (!phase || phase === 'cancelled' || phase === 'choosing') phase = 'shortcut';
    scStarted = Date.now();
    location.href = 'shortcuts://run-shortcut?name=' + encodeURIComponent(p.shortcut) + '&input=text&text=' + encodeURIComponent(p.input);
    $('y-status').textContent = `Sending ${a === b ? a : a + ' to ' + b} with the Shortcut. If Shortcuts says it can't find "${p.shortcut}", make it first (below).`;
  });
})();
let scStarted = 0;
function drawShortcut() {
  const sc = pc && pc.shortcut;
  if (!sc) return;
  const n = Math.max(0, (sc.total || 0) - (sc.have || 0) - (sc.skipped || 0));
  const bits = [];
  if (sc.phase === 'done') bits.push(`✓ The Shortcut is done: ${sc.sent.toLocaleString()} sent` + (sc.have ? `, ${sc.have.toLocaleString()} were already on the computer` : '') + (sc.failed ? `, ${sc.failed} didn't make it` : '') + '.');
  else if (sc.total) bits.push(`The Shortcut found ${sc.total.toLocaleString()}. Sent ${sc.sent.toLocaleString()} of ${n.toLocaleString()} new (${fmt(sc.bytes_sent || 0)})` + (sc.have ? `, ${sc.have.toLocaleString()} already there` : '') + '.');
  else bits.push('The Shortcut is looking for the photos…');
  $('y-status').textContent = bits.join(' ');
}
setInterval(() => { if (scStarted && !document.hidden && Date.now() - scStarted < 6 * 3600e3) report(true); }, 3000);

window.addEventListener('beforeunload', (e) => { if (queue.some((f) => f.state === 'sending' || f.state === 'waiting')) { e.preventDefault(); e.returnValue = ''; } });
// the screen went off or the tab was put away: say so when it comes back (sending pauses meanwhile on iPhone)
document.addEventListener('visibilitychange', () => { if (!document.hidden) report(true); });
</script>
</body></html>
"""

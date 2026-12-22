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

import errno
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import selectors
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import diag, jobs, metadata, originals
from .catalog import Library, now

DEFAULT_DEST = "From phones"
STAGING = ".kinshelf-incoming"   # hidden folder inside the destination, on the same drive (renames, not copies)
SIDECARS = {".aae", ".xmp"}      # iPhone edit notes and edit sidecars: copied with their photo
SPARE_BYTES = 300 * 1024 * 1024  # leave this much free on the drive
NO_ROOM = 20 * 1024 * 1024       # less than this and nothing at all fits any more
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


def sniff_ext(head: bytes) -> str:
    """A photo or video's type from its first bytes, for files sent without one (".heic", ".jpg", ...)."""
    if head[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1"):
            return ".heic"
        if brand == b"qt  ":
            return ".mov"
        return ".mp4"
    return ""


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


class Item:
    """One file on a phone or card."""

    __slots__ = ("key", "name", "size", "date", "folder", "ref", "status", "qh", "beside")

    def __init__(self, key: str, name: str, size: int, date: str | None = None, folder: str = "", ref=None):
        self.key, self.name, self.size, self.date, self.folder, self.ref = key, name, int(size or 0), date, folder, ref
        self.status = "new"  # new | ledger | library
        self.qh: str | None = None
        self.beside: str | None = None  # the photo it belongs to, where an earlier import put it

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


def _photos_placed(lib: Library, device: str, items: list[Item]) -> dict[str, str]:
    """group -> path of the photos an earlier import copied from this phone and that are still where it put them."""
    keys = {i.key: i.group for i in items if i.kind == "photo" and i.status == "ledger"}
    out = {}
    for r in lib.conn().execute("SELECT item_key, path FROM phone_imports WHERE device=? AND outcome='added'", (device,)):
        if r[0] in keys and r[1] and os.path.isfile(lib.abs_path(r[1])):
            out[keys[r[0]]] = r[1]
    return out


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
    # ... unless an import was cut off (Stop, card pulled out) between the photo and its clip or edit file
    cut = [i for i in items if i.kind in ("video", "sidecar") and i.key not in known_keys and photo_seen.get(i.group) == "ledger"]
    placed = _photos_placed(lib, device, items) if cut else {}
    for it in cut:
        it.beside = placed.get(it.group)
    for it in items:
        if it.kind == "video" and it.status == "new" and photo_seen.get(it.group, "new") != "new" and not it.beside:
            it.status = photo_seen[it.group]
    # edit files go with their photo: new if any photo or video of the same name is new
    groups_new = {i.group for i in items if i.kind in ("photo", "video") and i.status == "new"}
    for it in items:
        if it.kind == "sidecar":
            it.status = "ledger" if it.key in known_keys else "new" if it.group in groups_new or it.beside else "library"
    new = [i for i in items if i.status == "new"]
    media_new = [i for i in new if i.kind in ("photo", "video")]
    months: dict[str, int] = {}
    for i in media_new:
        m = _month(i.date) or "Date unknown"
        months[m] = months.get(m, 0) + 1
    media = [i for i in items if i.kind in ("photo", "video")]
    return {"total": len(media), "new": len(media_new), "new_files": len(new),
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

    def gone(self) -> bool:
        """Pulled out? (Only where that can be told apart from one unreadable file.)"""
        return False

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

    def gone(self) -> bool:
        return not os.path.isdir(self.dcim)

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
    return "It couldn't be read or copied."


# what the family reads when the photo drive itself can't take anything more (the whole import waits for it)
DRIVE_TROUBLE = {
    "gone": "The photo drive isn't connected to the computer any more. Plug it back in, then try again.",
    "full": "The computer's photo drive is full. Make some room on it (or archive some photos), then try again.",
    "locked": "The computer isn't allowed to save on the photo drive. Check that the drive isn't write-protected, then try again.",
}


def drive_trouble(lib: Library, folder: str) -> str | None:
    """Why nothing at all can be saved in `folder` (the staging folder) now: a key of DRIVE_TROUBLE, or None."""
    if not os.path.isdir(lib.drive_root) or not os.path.isdir(lib.lib_dir):
        return "gone"
    try:
        if shutil.disk_usage(lib.drive_root).free < NO_ROOM:
            return "full"
    except OSError:
        return "gone"
    probe = os.path.join(folder, f"try-{uuid.uuid4().hex[:8]}.part")
    try:
        os.makedirs(folder, exist_ok=True)
        with open(probe, "wb") as f:
            f.write(b"ok")
    except OSError as e:
        return "full" if _is_full(e) else "locked"
    finally:
        _rm(probe)
    return None


def _is_full(e: OSError) -> bool:
    return getattr(e, "errno", None) in (errno.ENOSPC, errno.EDQUOT) or getattr(e, "winerror", None) in (39, 112)


def _save_error(e: Exception) -> str:
    """One file couldn't be saved on the photo drive (the drive itself is fine)."""
    if isinstance(e, CantImport):
        return str(e)
    if isinstance(e, OSError) and _is_full(e):
        return "There isn't enough room on the photo drive for this file."
    if isinstance(e, PermissionError):
        return "Windows wouldn't let Hand-Down Drive save this file."
    return "The computer couldn't save this file. It's still on the phone."


def _remember(lib: Library, device: str, item: Item, path: str | None, outcome: str) -> None:
    """The file is safely on the drive already: a catalog that can't be written now must not fail it (it would
    be sent again)."""
    try:
        remember(lib, device, item, path, outcome)
    except Exception as e:  # noqa: BLE001
        diag.record("Import from phone (remembering a file)", e)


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

# One look for phones. Nothing here is skipped quietly: a phone Windows can't open says why (`error`), and a
# phone that shows no photos yet is asked again a few times, because right after "Trust" (or unlocking) Windows
# often answers with an empty phone for a second or two. Then what Windows' device list says about Apple
# devices on USB (`apple_usb`), so a missing or broken iPhone driver can be told apart from a locked iPhone.
PS_DEVICES = _PS_HEAD + r"""
function Look($dev) {
  $r = @{ storages = @(); error = $null }
  $kids = @()
  try { $f = $dev.GetFolder; if ($f) { $kids = @($f.Items()) } } catch { $r.error = [string]$_.Exception.Message }
  foreach ($s in $kids) {
    # not $s.IsFolder: a phone's storage isn't always marked as a folder, so just try to open it
    $one = @{ name = [string]$s.Name; dcim = $false; items = -1 }
    try {
      $sf = $s.GetFolder
      if ($sf) {
        $inside = @($sf.Items())
        $one.items = $inside.Count
        foreach ($k in $inside) { if ([string]$k.Name -eq 'DCIM') { $one.dcim = $true; break } }
      }
    } catch { $one.error = [string]$_.Exception.Message }
    $r.storages += $one
  }
  return $r
}
foreach ($dev in @($pc.Items())) {
  if ($dev.IsFileSystem) { continue }
  $path = [string]$dev.Path
  $o = @{ t = 'device'; name = [string]$dev.Name; type = [string]$dev.Type; path = $path; tries = 0 }
  $usb = $path -match 'usb#'
  while ($true) {
    $o.tries++
    $r = Look $dev
    $ready = @($r.storages | Where-Object { $_.dcim }).Count -gt 0
    if ($ready -or -not $usb -or $o.tries -ge 3) { break }
    Start-Sleep -Milliseconds 1200
    # a fresh look at This PC: the old one can keep showing the phone as it was before Trust
    $pc = $shell.NameSpace(17)
    $again = $null
    foreach ($i in @($pc.Items())) { if ([string]$i.Path -eq $path) { $again = $i; break } }
    if (-not $again) { break }
    $dev = $again
  }
  $o.storages = $r.storages
  if ($r.error) { $o.error = $r.error }
  Emit $o
}
try {
  $pnp = @(Get-CimInstance -ClassName Win32_PnPEntity -Filter "DeviceID LIKE 'USB\\VID_05AC%' OR (PNPClass = 'WPD' AND ConfigManagerErrorCode <> 0)" -ErrorAction Stop)
  foreach ($p in $pnp) {
    Emit @{ t = 'pnp'; name = [string]$p.Name; id = [string]$p.DeviceID; cls = [string]$p.PNPClass; service = [string]$p.Service; code = [int]$p.ConfigManagerErrorCode }
  }
} catch { Emit @{ t = 'pnp_error'; message = [string]$_.Exception.Message } }
try {
  $svc = @(Get-Service -ErrorAction SilentlyContinue | Where-Object { $_.Name -like 'Apple Mobile Device*' -or $_.DisplayName -like 'Apple Mobile Device*' })
  if ($svc.Count) { Emit @{ t = 'apple_service'; status = [string]$svc[0].Status } } else { Emit @{ t = 'apple_service'; status = 'missing' } }
} catch {}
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
        p = subprocess.Popen(_ps_cmd(script), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **kw)
    except OSError as e:
        raise CantImport("A part of Windows that Hand-Down Drive needs to read phones on a cable (PowerShell) didn't start. "
                         "Restart the computer and try again, or send the photos over Wi-Fi.") from e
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


IPHONE_TRUST = ("Unlock your iPhone. When it asks \"Trust This Computer?\" (or \"Allow this device to access photos "
                "and videos?\"), tap Trust or Allow and type your passcode. Then keep it unlocked.")
IPHONE_LOCKED = ("Your iPhone is connected but locked, so Windows can't see the photos yet. Unlock it and keep it on "
                 "the Home Screen.")
IPHONE_NODRIVER = ("Windows sees an iPhone on the cable but is missing the software to show its photos. "
                   "Install Apple Devices from the Microsoft Store (it's free and made by Apple), then unplug "
                   "the iPhone and plug it in again.")
ANDROID_MTP = ("Unlock the phone, swipe down from the top, tap the USB notice (\"Charging this device via USB\") "
               "and choose File transfer (sometimes called Transfer files / Android Auto, or MTP).")
ANDROID_NODCIM = ("The phone is connected, but there's no camera folder (DCIM) on it. Unlock it and choose File "
                  "transfer in the USB notice. If it's set to Charging only or PTP, photos may not show.")
# shown when a phone stays in the same state for a while although the family did what it said
STUCK_HINT = {
    "trust": "Already did that? Unplug the cable and plug it back in with the iPhone unlocked, then look for the "
             "question again. Windows often only sees the photos after that. If the question never shows up, "
             "open Settings › General › Transfer or Reset iPhone › Reset › Reset Location & Privacy on the iPhone, "
             "then plug it in again.",
    "locked": "Already unlocked? Unplug the cable and plug it back in with the iPhone unlocked. Windows often only "
              "sees the photos after that.",
    "nodriver": "Already installed? Restart the computer once, then plug the iPhone in again.",
    "error": "Unplug the phone, plug it back in and unlock it. If it keeps saying this, restart the computer once.",
}
STATE_TITLES = {"trust": "Waiting for Trust", "locked": "Locked", "nodriver": "Needs Apple's app",
                "error": "Windows can't open it", "nodcim": "No camera folder", "android": "Needs File transfer"}
_IPHONE_PNP = re.compile(r"iphone|ipad|ipod|apple mobile device", re.I)


def _apple_phone_pnp(p: dict) -> bool:
    """An iPhone / iPad entry in Windows' device list (not an Apple keyboard or mouse on USB)."""
    did = str(p.get("id") or "").upper()
    return did.startswith("USB\\VID_05AC") and ("&PID_12" in did or bool(_IPHONE_PNP.search(str(p.get("name") or ""))))


def parse_look(lines: list[str]) -> dict:
    """Everything PS_DEVICES printed: phones (with their state and what to do, in plain words), what Windows'
    device list says about iPhones (`pnp`), the Apple Mobile Device service, and whether the look finished."""
    devices, pnp, service, ended, pnp_error = [], [], None, False, None
    for line in lines:
        o = _loads(line)
        if not o:
            continue
        t = o.get("t")
        if t == "end":
            ended = True
        elif t == "pnp":
            pnp.append({k: o.get(k) for k in ("name", "id", "cls", "service", "code")})
        elif t == "pnp_error":
            pnp_error = str(o.get("message") or "")
        elif t == "apple_service":
            service = str(o.get("status") or "")
        elif t == "device":
            d = _device(o)
            if d:
                devices.append(d)
    apple_pnp = [p for p in pnp if _apple_phone_pnp(p)]
    broken = [p for p in apple_pnp if int(p.get("code") or 0) not in (0, 22)]  # 22: switched off by hand
    if apple_pnp and not any(d["apple"] for d in devices):
        # plugged in, but nothing under This PC: Windows has no working iPhone driver (or is still loading it)
        why = "; ".join(f"{p.get('name')}: code {p.get('code')}" for p in broken)
        pnp_id = next((str(p.get("id") or "") for p in apple_pnp if "&MI_" not in str(p.get("id") or "").upper()), "")
        devices.append({"name": "iPhone", "apple": True, "storages": [], "path": "", "serial": "", "pnp_id": pnp_id,
                        "state": "nodriver", "title": STATE_TITLES["nodriver"], "message": IPHONE_NODRIVER,
                        "detail": why or "The iPhone is on USB, but Windows doesn't show it as a phone."})
    elif broken:
        for d in devices:
            if d["apple"] and d["state"] != "ready":
                d["detail"] = "; ".join(f"{p.get('name')}: code {p.get('code')}" for p in broken)
    return {"devices": devices, "pnp": pnp, "pnp_error": pnp_error, "apple_service": service, "ended": ended}


def parse_devices(lines: list[str]) -> list[dict]:
    """What PS_DEVICES printed → phones (and their state, with what to do about it in plain words)."""
    return parse_look(lines)["devices"]


def _device(o: dict) -> dict | None:
    name = str(o.get("name") or "Phone")
    storages = [s for s in _as_list(o.get("storages")) if isinstance(s, dict)]
    path = str(o.get("path") or "")
    low = path.lower()
    wpd = "usb#" in low or "\\\\?\\" in path  # a portable device (phone, camera) Windows reads over USB
    if not wpd and not PHONEISH.search(name + " " + str(o.get("type") or "")):
        return None  # some other shell item under This PC (network places, media servers, Control Panel)
    m = re.search(r"usb#vid_([0-9a-f]{4})&pid_[0-9a-f]{4}[^#]*#([^#]+)#", low)
    apple = bool(APPLE.search(name)) or bool(m and m.group(1) == "05ac")
    serial = m.group(2) if m and "&" not in m.group(2) else ""  # "6&2a1b..." is a port, not the phone's own number
    dev = {"name": name, "apple": apple, "storages": [], "state": "ready", "title": "", "message": "", "path": path,
           "serial": serial, "detail": ""}
    errors = [str(x) for x in [o.get("error"), *(s.get("error") for s in storages)] if x]
    with_dcim = [s for s in storages if s.get("dcim")]
    if with_dcim:
        dev["storages"] = [str(s.get("name") or "") for s in with_dcim]
        return dev
    if errors and not any((s.get("items") or 0) > 0 for s in storages):
        # Windows answered with an error, not an empty phone: say so instead of guessing "locked"
        dev["state"] = "error"
        dev["message"] = (f"Windows couldn't open the {'iPhone' if apple else 'phone'}. "
                          + ("Unlock it, and if it asks, tap Trust." if apple else "Unlock it and choose File transfer."))
    elif not storages:
        # an iPhone shows no storage at all until it's unlocked and has trusted this computer
        dev["state"] = "trust" if apple else "locked"
        dev["message"] = IPHONE_TRUST if apple else ANDROID_MTP
    else:
        empty = all((s.get("items") or 0) <= 0 for s in storages)
        dev["state"] = "locked" if apple or empty else "nodcim"
        dev["message"] = IPHONE_LOCKED if apple else ANDROID_MTP if empty else ANDROID_NODCIM
    dev["title"] = STATE_TITLES["android" if dev["state"] == "locked" and not apple else dev["state"]]
    dev["detail"] = "; ".join(errors)
    return dev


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
        self.title = device.get("title", "")
        self.stuck = bool(device.get("stuck"))
        self.error_id = device.get("error_id")
        self.iid = instance_id(device)

    def public(self) -> dict:
        return {"id": self.id, "kind": self.kind, "name": self.name, "state": self.state, "message": self.message,
                "apple": self.apple, "title": self.title, "stuck": self.stuck, "error_id": self.error_id,
                "reconnect": bool(self.state != "ready" and self.iid)}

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

    unplugged = False

    def gone(self) -> bool:
        return self.unplugged

    def fetch(self, items, staging, job):
        self.unplugged = False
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
            self.unplugged = gone is not None
            if gone:  # what did arrive first: the import ends at the first one that's missing
                todo.sort(key=lambda t: (results.get(t["i"]) or ("",))[0] != "OK")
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


def instance_id(device: dict) -> str:
    """The Windows device instance id to restart for a phone on the cable ("USB\\VID_05AC&PID_12A8\\<serial>"),
    or "" when it can't be told from what Windows gave us."""
    if device.get("pnp_id"):  # an iPhone This PC doesn't show: Windows' device list already named it
        return str(device["pnp_id"])
    m = re.search(r"usb#(vid_[0-9a-f]{4}&pid_[0-9a-f]{4})(&mi_[0-9a-f]{2})?#([^#]+)#", str(device.get("path") or ""), re.I)
    if not m:
        return ""
    vidpid, mi, serial = m.group(1).upper(), (m.group(2) or "").upper(), m.group(3).upper()
    if "&" in serial and mi:
        # an id Windows made up from the USB port belongs to the interface, not the whole phone: restart that
        return f"USB\\{vidpid}{mi}\\{serial}"
    return f"USB\\{vidpid}\\{serial}"


def reconnect(device: dict) -> str:
    """Restart the phone's USB connection in Windows, the same as unplugging it and plugging it back in: Windows
    asks the phone for its photos again (it only does that when the phone arrives, so a phone that was locked then
    stays empty). Restarting a device needs an administrator, so Windows asks the family member once (the usual
    "allow this app to make changes" question). Returns what happened, in plain words."""
    iid = instance_id(device)
    if not iid or not usb_supported():
        raise CantImport("Hand-Down Drive can't reconnect this phone by itself. Unplug the cable and plug it back in.")
    q = iid.replace("'", "''")
    script = (
        "$ErrorActionPreference = 'Stop'\n"
        "try {\n"
        f"  $p = Start-Process -FilePath pnputil.exe -ArgumentList '/restart-device', '\"{q}\"' -Verb RunAs "
        "-WindowStyle Hidden -Wait -PassThru\n"
        "  [Console]::Out.WriteLine('EXIT ' + $p.ExitCode)\n"
        "} catch { [Console]::Out.WriteLine('NO ' + ($_.Exception.Message -replace '[\\r\\n]+', ' ')) }\n"
    )
    lines = _ps_lines(script, timeout=180)
    out = next((ln for ln in lines if ln.startswith(("EXIT ", "NO "))), "")
    USB.forget(device)
    if out == "EXIT 0":
        return "Reconnected. Keep the phone unlocked: it shows up again in a few seconds (tap Trust if it asks)."
    if out.startswith("NO "):
        if re.search(r"cancel", out, re.I):
            raise CantImport("Windows didn't get permission, so nothing changed. You can unplug the cable and plug "
                             "it back in instead.")
        raise CantImport("Windows couldn't reconnect the phone. "
                         "Unplug the cable and plug it back in instead.")
    if out == "EXIT 3010":
        raise CantImport("Windows says it needs to restart the computer to reconnect the phone. Unplug the cable "
                         "and plug it back in instead.")
    if out.startswith("EXIT "):
        raise CantImport("Windows couldn't reconnect the phone (this needs Windows 10 version 2004 or newer). "
                         "Unplug the cable and plug it back in instead.")
    raise CantImport("Windows didn't answer. Unplug the cable and plug it back in instead.")


class _UsbWatch:
    """Looks for phones on a cable in the background while the import page is open, so the page never waits
    for Windows: `devices()` answers at once from the last look. Checking starts on the first ask and stops
    by itself a little after the page stops asking.

    It also remembers how long each phone has been in the state it's in: a phone still not readable after
    `STUCK` seconds gets the next thing to try added to its message, and its details are kept for
    "Copy error details" (`report()`)."""

    EVERY = 3.0      # seconds between looks while the page is open
    KEEP_ON = 20.0   # stop looking this long after the last ask
    SETTLE = 10.0    # an iPhone on USB that This PC doesn't show yet: Windows may still be loading its driver
    STUCK = 20.0     # seconds in the same not-ready state before the message offers the next thing to try

    def __init__(self):
        self.devices: list[dict] = []
        self.error: str | None = None
        self.looked = False      # at least one look finished
        self.asked = 0.0
        self.busy = 0            # a phone is being listed or copied: don't talk to Windows' phone layer meanwhile
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.since: dict[tuple, float] = {}   # (phone, state) -> first seen in that state
        self.recorded: dict[tuple, str] = {}  # (phone, state) -> error id, once it got stuck
        self.last: dict = {}                  # the last look, for the diagnostics report

    def hold(self, on: bool) -> None:
        with self.lock:
            self.busy += 1 if on else -1

    def forget(self, device: dict) -> None:
        """Start the "still stuck?" clock again for a phone that was just reconnected."""
        who = device.get("path") or device.get("name")
        for key in [k for k in self.since if k[0] == who]:
            self.since.pop(key, None)
            self.recorded.pop(key, None)

    def find(self, source_id: str) -> dict | None:
        """A phone from the last look, by the id the page knows it by."""
        for d in self.devices:
            if any(UsbSource(d, st).id == source_id for st in (d.get("storages") or [""])):
                return d
        return None

    def get(self) -> tuple[list[dict], str | None, bool]:
        self.asked = time.time()
        with self.lock:
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._run, name="phones-usb", daemon=True)
                self.thread.start()
        return self.devices, self.error, self.looked

    def _look(self) -> tuple[list[dict], str | None]:
        started = time.time()
        lines = _ps_lines(_ps_script(PS_DEVICES), timeout=40)
        look = parse_look(lines)
        self.last = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "seconds": round(time.time() - started, 1),
                     "look": look, "raw": lines[-60:]}
        error = None if look["ended"] else ("Hand-Down Drive couldn't finish looking for phones (Windows didn't answer in "
                                            "time). Unplug the phone, plug it back in and unlock it.")
        return self.settle(look["devices"]), error

    def settle(self, devices: list[dict], now: float | None = None) -> list[dict]:
        """Add how long each phone has been waiting, and what to try next once it's stuck."""
        now = time.time() if now is None else now
        seen = set()
        out = []
        for d in devices:
            d = dict(d)
            key = (d.get("path") or d["name"], d["state"])
            seen.add(key)
            first = self.since.setdefault(key, now)
            waited = now - first
            if d["state"] == "nodriver" and waited < self.SETTLE:
                d.update(state="connecting", title="Getting ready",
                         message="Windows is getting the iPhone ready. Unlock it while you wait.")
            elif d["state"] != "ready" and waited >= self.STUCK:
                d["stuck"] = True
                hint = STUCK_HINT.get(d["state"])
                if hint:
                    d["message"] = f"{d['message']} {hint}"
                if key not in self.recorded:
                    self.recorded[key] = diag.record(
                        "phones.usb", message=f"{d['name']} still '{d['state']}' after {round(waited)} s"
                                              + (f": {d['detail']}" if d.get("detail") else ""))
                d["error_id"] = self.recorded[key]
            out.append(d)
        for key in list(self.since):
            if key not in seen:  # unplugged or moved on: start counting afresh next time
                self.since.pop(key, None)
                self.recorded.pop(key, None)
        return out

    def _run(self) -> None:
        while time.time() - self.asked < self.KEEP_ON:
            if self.busy > 0:  # the phone stays as it was last seen while it's being read
                time.sleep(self.EVERY)
                continue
            try:
                devices, error = self._look()
            except CantImport as e:
                devices, error = [], str(e)
            except Exception as e:  # noqa: BLE001 - keep looking; tell the page once
                devices, error = self.devices, "Hand-Down Drive couldn't look for phones just now. It keeps trying by itself."
                self.last = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "failed": diag.record("phones.usb", e)}
            self.devices, self.error, self.looked = devices, error, True
            time.sleep(self.EVERY)

    def report(self) -> list[str]:
        """The last look at phones on a cable, for "Copy error details"."""
        if not usb_supported():
            return ["not on Windows"]
        last = self.last
        if not last:
            return ["no look yet (open Import from phone first)"]
        if last.get("failed"):
            return [f"{last['at']}: the look failed, see error {last['failed']}"]
        look = last["look"]
        out = [f"looked {last['at']}, took {last['seconds']} s, finished: {look['ended']}",
               f"Apple Mobile Device service: {look['apple_service'] or 'not checked'}"]
        for d in self.devices:
            out.append(f"phone: {d['name']} | state {d['state']} | apple {d['apple']} | storages {d['storages']}"
                       + (f" | {d['detail']}" if d.get("detail") else "") + (" | stuck" if d.get("stuck") else ""))
        if not self.devices:
            out.append("phone: none found")
        for p in look["pnp"]:
            out.append(f"windows device: {p['name']} | {p['cls']} | driver {p['service'] or 'none'} | code {p['code']}")
        if look["pnp_error"]:
            out.append(f"windows device list failed: {look['pnp_error']}")
        out.append("raw:")
        out.extend("  " + ln[:400] for ln in last["raw"])
        return out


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
        return ("This drive was set up so nothing on it is ever changed, "
                "so Hand-Down Drive can't copy photos onto it.")
    if not os.access(lib.drive_root, os.W_OK):
        return "The photos' drive is locked against changes, so nothing can be copied onto it."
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

    def _is_dupe(self, qh: str | None, size: int) -> bool:
        if not qh:
            return False
        if qh in self.hashes:
            return True
        if self.known is None:
            self.known = Known(self.lib)
        return self.known.has_hash(qh) or self._placed_before(qh, size)

    def _placed_before(self, qh: str, size: int) -> bool:
        """An earlier import put this very file on the drive, but it isn't in the catalog yet (its scan is waiting
        or was cut off): the phone page was closed and opened again, or another phone has the same photo."""
        from .scanner import quick_hash

        c = self.lib.conn()
        ensure_schema(c, self.lib.db_path)
        rows = c.execute("SELECT DISTINCT path FROM phone_imports WHERE size=? AND outcome='added' AND path IS NOT NULL",
                         (size,)).fetchall()
        return any(quick_hash(self.lib.abs_path(r[0]), size) == qh for r in rows)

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
            raise CantImport(f"{item.name} didn't copy completely. Import it again.")
        if size == 0:
            raise CantImport(f"{item.name} came across empty. Import it again.")
        if not same_type:  # iPhone's "Automatic" transfer sent a JPG for a HEIC: keep the name it really has
            name = os.path.splitext(name)[0] + os.path.splitext(staged)[1]
            ext = os.path.splitext(name)[1]
        media = metadata.kind_for(name) in ("photo", "video")
        qh = quick_hash(staged, size) if media else None
        with self.lock:
            if media and self._is_dupe(qh, size):
                _rm(staged)
                return {"outcome": "dupe"}
            g = self.groups.get(item.group)
            if not g and item.beside:  # its photo came with an earlier import
                g = self.groups[item.group] = (item.beside.rpartition("/")[0], os.path.splitext(item.beside.rpartition("/")[2])[0])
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
            self.state, self.error = "error", (
                f"Hand-Down Drive couldn't read the photos on {self.source.name}. Check that it's still connected, then try again.")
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
        self.ctl.note = "getting the first files"
        self.result = {"added": 0, "dupes": 0, "errors": [], "phase": "copying", "folder": self.placer.base_rel,
                       "folders": [], "files": len(self.items),
                       "media": sum(i.kind in ("photo", "video") for i in self.items), "bytes": total, "source": source.name,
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

    def _record(self, e: Exception) -> None:
        self.result["error_id"] = diag.record("Import from phone", e)

    def _cut_off(self, seen: int | None) -> bool:
        """Is the card or the photo drive gone (or full)? Then the rest can't copy either: one plain message
        instead of an error for each of them. `seen`: how many photos and videos were dealt with before."""
        why = drive_trouble(self.lib, self.staging)
        if why:
            msg = DRIVE_TROUBLE[why]
            self.no_scan = self.no_scan or why == "gone"  # nothing to read there now
        elif self.source.gone():
            msg = f"{self.source.name} was " + ("unplugged or locked before everything was copied. Plug it in and unlock it"
                                                if self.source.kind == "usb" else
                                                "taken out before everything was copied. Put it back in") + ", then try again."
        else:
            return False
        left = 0 if seen is None else sum(1 for i in self.items if i.kind in ("photo", "video")) - seen
        self._fail(None, msg + (f" {left:,} {'is' if left == 1 else 'are'} left to copy." if left else ""))
        return True

    def _run(self) -> None:
        state = "done"
        dev = self.source.device_key
        try:
            clean_staging(self.staging)  # left from an import the app was closed in the middle of
            os.makedirs(self.staging, exist_ok=True)
            done_bytes = seen = 0
            for n, (it, staged, err) in enumerate(self.source.fetch(self.items, self.staging, self.ctl), 1):
                done_bytes += it.size
                self.ctl.note = f"{n:,} of {len(self.items):,} files"
                # a phone copies a whole batch, then hands it over file by file: don't step back to its first file
                self.ctl.progress(max(done_bytes, self.ctl.done), detail=it.name)
                if err or not staged:
                    if self._cut_off(seen):
                        state = "failed"
                        break
                    seen += it.kind in ("photo", "video")
                    self._fail(it, err or "It didn't copy.")
                    continue
                try:
                    r = self.placer.place(staged, it, expect_size=it.size if self.source.kind == "folder" else None)
                except Exception as e:  # noqa: BLE001 - this one file; the rest still copy
                    _rm(staged)
                    if self._cut_off(seen):
                        state = "failed"
                        break
                    seen += it.kind in ("photo", "video")
                    if not isinstance(e, CantImport):
                        self._record(e)
                    self._fail(it, _save_error(e))
                    continue
                seen += it.kind in ("photo", "video")
                if r["outcome"] == "dupe":
                    self.result["dupes"] += it.kind in ("photo", "video")
                    _remember(self.lib, dev, it, None, "dupe")
                else:
                    self.result["added"] += it.kind in ("photo", "video")
                    _remember(self.lib, dev, it, r["path"], "added")
            if self.stop.is_set():
                state = "stopped"
        except Exception as e:  # noqa: BLE001
            self._record(e)
            if not self._cut_off(None):
                self._fail(None, "The import stopped because of a problem on the computer. Press Import again: what was "
                                 "copied is skipped.")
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
            self.ctl.note = "adding them to your library"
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


# What Windows calls the network the phone should join, whether it's Wi-Fi, and whether Windows treats it as Public
# (then the firewall usually keeps phones out). `netsh wlan show interfaces` would name the Wi-Fi too, but Windows 11
# asks for the location permission for that; the connection profile doesn't need it. Windows adds a number to the
# name of a network it has met before ("Home 2"), so that is taken off when a saved Wi-Fi goes by the plain name.
PS_NETWORK = r"""
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = New-Object Text.UTF8Encoding $false } catch {}
$a = Get-NetIPAddress -AddressFamily IPv4 -IPAddress $jobFile | Select-Object -First 1
$p = Get-NetConnectionProfile -InterfaceIndex $a.InterfaceIndex | Select-Object -First 1
$wifi = $null
try { $wifi = ([int](Get-NetAdapter -InterfaceIndex $a.InterfaceIndex).NdisPhysicalMedium -eq 9) } catch {}
$name = [string]$p.Name
if ($wifi -and $name -match '^(.+?) \d+$') {
  $plain = $Matches[1]
  try {
    $saved = @(netsh wlan show profiles | ForEach-Object { $x = $_ -split ' : ', 2; if ($x.Count -eq 2) { $x[1].Trim() } })
    if (($saved -ccontains $plain) -and -not ($saved -ccontains $name)) { $name = $plain }
  } catch {}
}
[Console]::Out.WriteLine((@{ name = $name; category = [string]$p.NetworkCategory; wifi = $wifi } | ConvertTo-Json -Compress))
"""


def parse_network(lines: list[str]) -> dict:
    for line in lines:
        o = _loads(line)
        if o is not None:
            return {"name": str(o.get("name") or "").strip()[:64], "wifi": o.get("wifi"),
                    "public": o.get("category") == "Public"}
    return {}


class _NetLook:
    """The network's name for the import page, looked up in the background (the page never waits for PowerShell)."""

    FRESH = 20

    def __init__(self):
        self.lock = threading.Lock()
        self.ip = ""
        self.info: dict = {}
        self.at = 0.0
        self.looking = False

    def get(self, ip: str) -> dict:
        """What is known now ({} until the first look is done, and off Windows)."""
        if not usb_supported():
            return {}
        with self.lock:
            if ip != self.ip:
                self.ip, self.info, self.at = ip, {}, 0.0
            if not self.looking and time.time() - self.at > self.FRESH:
                self.looking = True
                threading.Thread(target=self._run, args=(ip,), daemon=True).start()
            return dict(self.info)

    def _run(self, ip: str) -> None:
        try:
            info = parse_network(_ps_lines(_ps_script(PS_NETWORK, ip), timeout=20))
        except Exception:  # noqa: BLE001 - only a name for the page: it says "the same Wi-Fi" without it
            info = {}
        with self.lock:
            self.looking = False
            if ip == self.ip:
                self.info, self.at = info, time.time()


NET = _NetLook()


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
    if ua.startswith("Shortcuts/") or ("CFNetwork/" in ua and "Darwin/" in ua):  # the Hand-Down Drive shortcut
        return "iPhone"
    return "Phone"


class _PhoneServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows "reuse" lets two servers share one port, and the phone could reach the wrong one (another copy of
    # the app, or a receiver still closing). Without it a taken port is refused and the next one is tried.
    allow_reuse_address = os.name != "nt"


class WifiReceiver:
    """The Over Wi-Fi import: a second, tiny web server for the phone.

    Safety rules (the main app server stays on 127.0.0.1 and never changes):
    * It runs only while there is something to receive. With the import page open: until 30 minutes pass without
      a phone, or the family presses Cancel, Finish or Stop. After the family leaves the page it carries on in the
      background only if a phone has connected, and stops by itself once the phone says it's finished or nothing
      new has happened for `BACKGROUND_IDLE` (about a minute after leaving if no phone ever connected).
      A phone in the middle of sending is told first (`GOODBYE`, a couple of seconds, no new files taken).
    * It listens on the home-network address only, and answers only on `/<token>/...`, where the token is
      a long random string that is only in the QR code. Every other address gets a plain 404.
    * It answers to its own address only (Host header), so a web page can't reach it by a trick name.
    * It serves the phone page, `check` (which of these files are already here), `looks` (is this the original or a
      smaller copy the iPhone made, see originals.py; nothing is kept), `state` (the phone says
      where it is, the computer answers with its side, so both show the same progress) and `upload` (one file,
      streamed straight to a staging file on the drive in small pieces, never held in memory; the phone
      sends a few at once). A file name
      is reduced to a plain name, only photos, videos and edit files are taken, and nothing is written
      outside the destination's staging folder until it is moved into the phone's folder by the Placer.
    """

    IDLE_STOP = 30 * 60
    PAGE_GONE = 75
    BACKGROUND_IDLE = 10 * 60  # page left, phone connected but not sending: how long to wait for more
    QUIET_PICK = 10 * 60       # a phone choosing or preparing that says nothing for this long closed its page
    FIREWALL_HINT_AFTER = 25
    QUIET_ADD = 6        # seconds without uploads before what came in is added to the library (page still open)
    GOODBYE = 2.5        # when it stops: how long to stay reachable so a phone that is sending hears it
    LAST_FILE = 20       # Finish waits for files on their way, as long as they got something in the last seconds
    SILENT = 120         # an upload that got nothing for this long lets go of its thread
    STALLED = 3          # a file sent again takes over from a connection that has been silent this long
    PHONE_STALE = 25     # a phone that was sending and hasn't said anything for this long has probably gone to sleep

    def __init__(self, lib: Library, dest_rel: str, port: int = 0, ip: str | None = None):
        why = can_import(lib)
        if why:
            raise CantImport(why)
        ip = ip if ip and ip in lan_ips() else lan_ip()
        if not ip:
            raise CantImport("This computer isn't on Wi-Fi or a home network right now. Your phone and computer need "
                             "to be on the same Wi-Fi: connect this computer, then try again.")
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.dest_rel = dest_rel
        self.ip = ip
        self.token = secrets.token_urlsafe(24)
        self.staging = os.path.join(self.lib.abs_path(dest_rel), STAGING, "wifi")
        self.placers: dict[str, Placer] = {}
        self.stop_event = threading.Event()
        self.ctl = jobs.Job("phone_wifi", "Receiving photos over Wi-Fi", stop=self.stop_event, unit="files",
                            can_pause=False)
        self._left: float | None = None  # seconds left, the same number both screens show (`_sync_job`)
        self.ctl.eta = lambda: self._left if self.on else None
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
        self.trouble: dict | None = None      # the photo drive can't take anything now (`_drive_stuck`)
        self._told: set[str] = set()          # phones that heard it stopped
        self._place_lock = threading.Lock()   # two phones with the same photo: one after the other
        self._hashes: set[str] = set()
        self.stopped_reason = ""
        self.closing = False     # Finish pressed: taking no new files, finishing the ones on their way
        self.adding = False      # what came in is being scanned into the library (set by the app)
        self.devices: set[str] = set()
        self.phones: dict[str, dict] = {}   # what each phone page (or Shortcut run) says it is doing, by session
        self.on_stop = None  # called with the folders that got photos, once it stops (the app scans them)
        self.on_quiet = None  # called with the folders that got photos when the phone pauses (the app scans them)
        self.unscanned = 0    # photos placed since the last add to the library
        self.in_library = 0   # photos already added to the library while the import was open
        self.last_upload = 0.0
        self.lock = threading.Lock()
        # whole years (iPhone Shortcut): what the phone counted per year, and the years picked to send
        self.year_counts: dict[str, int] = {}
        self.counted_at: float | None = None
        self.years_plan: dict | None = None
        self.years_asked = 0.0  # a phone page last asked how the whole years are going
        self.shortcut_seen: float | None = None  # the Hand-Down Drive shortcut last asked for its job (so it's installed)
        self.localsend = None  # the same import for the free LocalSend app (localsend.py), once started
        handler = type("PhoneHandler", (_PhoneHandler,), {"rx": self})
        for p in ([port] if port else [8766, 8767, 8768, 0]):
            try:
                self.server = _PhoneServer((ip, p), handler)
                break
            except OSError:
                continue
        else:
            raise CantImport("Hand-Down Drive couldn't open a connection for the phone. Close other copies of Hand-Down Drive and try again.")
        self.port = self.server.server_address[1]
        self.url = f"http://{ip}:{self.port}/{self.token}/"

    # -- life
    def start(self) -> "WifiReceiver":
        try:
            os.makedirs(self.staging, exist_ok=True)
        except OSError:
            self.server.server_close()
            raise CantImport(DRIVE_TROUBLE[drive_trouble(self.lib, self.staging) or "locked"]) from None
        self.lib.hold()  # every upload opens and closes its own connection: keep the -wal file in place meanwhile
        jobs.register(self.ctl)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True).start()
        threading.Thread(target=self._watch, daemon=True).start()
        try:
            from .localsend import LocalSend

            self.localsend = LocalSend(self).start()
        except OSError:
            pass  # the phone page still works
        return self

    def hello(self, device: str) -> None:
        """A phone reached this computer (its page, or LocalSend)."""
        self.last_phone = time.time()
        if self.phone_seen is None:
            self.phone_seen = time.time()
        self.devices.add(device)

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
        while wait and not self.stop_event.is_set() and self._moving(self.LAST_FILE):
            time.sleep(0.3)
        with self.lock:
            self.stopped_reason = reason
        self.stop_event.set()
        self._say_goodbye()
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:  # noqa: BLE001
            pass
        if self.localsend is not None:
            self.localsend.stop()
        clean_staging(self.staging)  # half-sent files: the phone still has them
        with self.lock:  # the finished line in Activity: how many came in all together
            self.ctl.unit, self.ctl.note = "files", ""
            self.ctl.total = self.ctl.done = self.added + self.dupes
        self.ctl.finish("done" if reason in ("finished", "closed", "idle") else "stopped",
                        f"Received {self.added:,} photos and videos")
        self.lib.release()
        if self.on_stop is not None:
            try:
                self.on_stop(self.folders())
            except Exception:  # noqa: BLE001
                pass

    def _moving(self, secs: float) -> bool:
        """Is a file on its way that got bytes in the last `secs` seconds?"""
        with self.lock:
            return any(time.time() - a["at"] < secs for a in self.active.values())

    def _say_goodbye(self) -> None:
        """Files on their way end now (`receive` answers 503), and phones in the middle of something get a moment to
        hear it: otherwise their page only sees a lost connection and waits for the computer to come back."""
        t = time.time()
        with self.lock:
            ears = {k for k, p in self.phones.items() if k != "shortcut" and p["phase"] in self.BUSY + self.STUCK
                    and t - p["at"] < 5}
            if t - self.years_asked < 5 and (self.years_plan or {}).get("phase") == "sending":
                ears.add("years")  # a phone page showing the shortcut's run
        while time.time() - t < self.GOODBYE:
            with self.lock:
                if not self.active and not ears - self._told:
                    return
            time.sleep(0.1)

    def _drive_stuck(self) -> dict | None:
        """The photo drive is gone, full or read-only: kept in `trouble` for both screens until it's fine again."""
        why = drive_trouble(self.lib, self.staging)
        with self.lock:
            if why is None:
                self.trouble = None
            elif not self.trouble or self.trouble["code"] != why:
                eid = diag.record("Import over Wi-Fi", message=f"the photo drive can't take files: {why}")
                self.trouble = {"code": why, "error": DRIVE_TROUBLE[why], "error_id": eid}
                self.errors.append({"name": "", "error": DRIVE_TROUBLE[why], "error_id": eid})
            return dict(self.trouble) if self.trouble else None

    def _cant_save(self, e: Exception, name: str) -> "_Reply":
        """The answer for a file that couldn't be saved: 507 with `all` when no other file can be either."""
        self._plan_step("failed", name)
        stuck = self._drive_stuck()
        if stuck:
            return _Reply(507, {**stuck, "all": True})
        entry = {"name": name, "error": _save_error(e)}
        if not isinstance(e, CantImport):
            entry["error_id"] = diag.record("Import over Wi-Fi", e)
        with self.lock:
            self.errors.append(entry)
        return _Reply(507 if isinstance(e, OSError) and _is_full(e) else 500,
                      {"error": entry["error"], "error_id": entry.get("error_id")})

    def _watch(self) -> None:
        while not self.stop_event.wait(2.0):
            t = time.time()
            if self.trouble:
                self._drive_stuck()  # plugged back in, or room made?
            if self.active or self.closing:
                continue
            if self.unscanned and t - self.last_upload > self.QUIET_ADD and self.on_quiet is not None:
                if os.path.isdir(self.lib.lib_dir):
                    self._add_now()
                else:
                    self._drive_stuck()  # pulled out: say so, and add them once it's back
            if t - self.last_phone > self.IDLE_STOP:
                self.stop("idle")
            elif t - self.last_pc > self.PAGE_GONE and self._background_over(t):
                self.stop("closed")
            self._sync_job()
        # the family pressed Stop in Activity
        if not self.stopped_reason:
            self.stop("stopped")

    BUSY = ("choosing", "preparing", "checking", "held", "sending")
    STUCK = ("picker_failed", "stopped")  # over for now, but not finished: someone has to do something

    def _background_over(self, t: float) -> bool:
        """The import page isn't open any more: is there nothing left to wait for?"""
        if self.phone_seen is None:
            return True
        if self.scanning_now or (self.unscanned and self.on_quiet is not None):
            return False
        with self.lock:
            phones = [dict(p) for p in self.phones.values() if not self._replaced(p, time.time())]
            busy = self._busy_phones(t)
            plan = dict(self.years_plan) if self.years_plan else {}
        if busy:
            return False  # IDLE_STOP ends it if that phone never comes back
        if phones and all(p["phase"] == "finished" for p in phones):
            return True
        last = max([self.phone_seen, self.last_upload, self.counted_at or 0, self.shortcut_seen or 0,
                    plan.get("picked") or 0] + [p["since"] for p in phones])
        return t - last > self.BACKGROUND_IDLE

    def _busy_phones(self, t: float) -> list[dict]:
        """Phones in the middle of something (call with the lock held)."""
        out = []
        for p in self.phones.values():
            quiet = t - p["at"]
            if p["phase"] not in self.BUSY or (p["phase"] != "sending" and quiet > self.QUIET_PICK):
                continue
            if self._replaced(p, t):
                continue
            out.append(dict(p))
        return out

    def _silent(self, p: dict, t: float) -> float:
        """Seconds since anything was heard from this phone: its page, or a long file still coming in
        (call with the lock held)."""
        busy = any(a["device"] == p["device"] for a in self.active.values())
        return t - (max(p["at"], self.last_upload) if busy else p["at"])

    @staticmethod
    def _batch(p: dict) -> tuple[int, int, int, int]:
        """The pick under way: files, files dealt with, bytes, bytes sent. The phone's other numbers cover
        everything since its page was opened; the shortcut (whole years) counts files only."""
        if p.get("batch_total"):
            return p["batch_total"], p.get("batch_done", 0), p.get("batch_bytes", 0), p.get("batch_bytes_sent", 0)
        files = max(0, p.get("total", 0) - p.get("skipped", 0))
        done = p.get("sent", 0) + p.get("failed", 0)
        if not p.get("bytes_total"):
            return files, done + p.get("have", 0), 0, 0  # it finds out what's here already as it goes
        return max(0, files - p.get("have", 0)), done, p["bytes_total"], p.get("bytes_sent", 0)

    def _measure(self, p: dict, t: float) -> None:
        """How far one phone is and how long it still needs, steady enough to show (call with the lock held)."""
        files, done, size, sent = self._batch(p)
        part = sent / size if size else done / files if files else 0.0
        # a file that starts again sends some of it twice: the bar waits there instead of going back
        p["_part"] = max(p.get("_part", 0.0), min(1.0, part))
        dt = t - p["_t"]
        if dt < 2.0:
            return
        b = p.get("bytes_sent", 0)
        if not p["rate"] or dt <= self.PHONE_STALE:  # the time it was asleep says nothing about its speed
            now = max(0.0, (b - p["_b"]) / dt)
            # smoothed over a dozen seconds or so, whatever the time between two reports
            p["rate"] = p["rate"] + (now - p["rate"]) * (1 - math.exp(-dt / 12)) if p["rate"] else now
            p["_seen"] = p.get("_seen", 0.0) + dt
        p["_b"], p["_t"] = b, t
        if not size or p["rate"] <= 1000 or p.get("_seen", 0.0) < 4:
            p["_left"] = None
            return
        left = max(0, size - sent) / p["rate"]
        if p.get("_left") is not None:  # count down, and lean towards the new estimate rather than jump to it
            down = p["_left"] - min(dt, self.PHONE_STALE)
            left = down + (left - down) * 0.25
        p["_left"] = max(1.0, left)

    def _secs_left(self, p: dict, t: float) -> int | None:
        """Seconds left for one phone; None when it isn't known (call with the lock held)."""
        if p["phase"] != "sending" or p.get("_left") is None or self._silent(p, t) > self.PHONE_STALE:
            return None
        return max(1, round(p["_left"] - min(5.0, t - p["_t"])))

    def _replaced(self, p: dict, t: float) -> bool:
        """A page that was closed halfway and opened again (a new session from the same phone) doesn't count twice
        (call with the lock held)."""
        return p["session"] != "shortcut" and t - p["at"] > self.PHONE_STALE and any(
            q["device"] == p["device"] and q["since"] > p["at"] for q in self.phones.values()
            if q["session"] not in (p["session"], "shortcut"))

    def _sync_job(self) -> None:
        """Put what the phones are doing into the job, so the bottom bar shows it on every page."""
        if self.stop_event.is_set():
            return
        t = time.time()
        with self.lock:
            busy = self._busy_phones(t)
            active = len(self.active)
            silent = {p["session"]: self._silent(p, t) for p in busy}
            left = [self._secs_left(p, t) for p in busy if p["phase"] == "sending"]
            stuck = [p for p in self.phones.values() if p["phase"] in self.STUCK and not self._replaced(p, t)]
        names = sorted({p["device"] for p in busy or stuck} or self.devices)
        who = names[0] if len(names) == 1 else f"{len(names)} phones" if names else "the phone"
        sending = [p for p in busy if p["phase"] == "sending"]
        done = total = 0
        unit = "files"
        if sending:
            batches = [self._batch(p) for p in sending]
            files, sent = sum(b[0] for b in batches), sum(b[1] for b in batches)
            k = 2 if all(b[2] for b in batches) else 0  # the shortcut (whole years) counts files only
            unit = "bytes" if k else "files"
            total = sum(b[k] for b in batches)
            done = sum(max(b[k + 1], round(b[k] * p.get("_part", 0.0))) for b, p in zip(batches, sending))
            quiet = all(silent[p["session"]] > self.PHONE_STALE for p in sending)
            note = f"{who} went quiet, unlock it to carry on" if quiet else f"{min(files, sent + 1):,} of {files:,}"
        elif busy:
            phases = {p["phase"] for p in busy}
            note = ("waiting for an answer on the phone (originals or copies)" if "held" in phases else
                    "checking which are new" if "checking" in phases else
                    "the phone is getting the photos ready" if "preparing" in phases else "choosing photos on the phone")
        elif active:
            note = "receiving"
        elif self.scanning_now or (self.unscanned and self.on_quiet is not None):
            note = "adding them to your library"
        elif stuck:
            note = ("the phone couldn't hand over the photos" if all(p["phase"] == "picker_failed" for p in stuck) else
                    "stopped before the end")
        else:
            note = ""
        ask = self.localsend.status()["ask"] if self.localsend else None
        if ask and not sending:
            who, note = ask["device"], "wants to send photos, open the import to let it in"
        if self.trouble and not sending:
            note = {"gone": "the photo drive isn't connected", "full": "the photo drive is full"}.get(
                self.trouble["code"], "the photo drive can't be written to")
        with self.lock:
            if self.stop_event.is_set():
                return
            if self.ctl.unit != unit:
                self.ctl.unit = unit
                self.ctl._samples.clear()  # bytes and files don't make one speed
            self.ctl.label = f"Importing from {who}"
            self.ctl.note = note
            self._left = max(left) if left and None not in left else None
            self.ctl.progress(min(done, total), total)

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
        self._sync_job()

    def pc_poll(self) -> None:
        self.last_pc = time.time()

    # -- what the phone says it is doing
    PHASES = ("choosing", "preparing", "checking", "held", "sending", "done", "picker_failed", "cancelled", "stopped",
              "finished")
    NUMS = ("total", "bytes_total", "sent", "bytes_sent", "have", "failed", "skipped",
            "batch_total", "batch_done", "batch_bytes", "batch_bytes_sent", "unsent")

    def phone_state(self, data: dict, device: str) -> dict:
        """The phone page reports where it is (`state`); the answer is the computer's side of it."""
        sid = re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("session") or ""))[:40] or "phone"
        t = time.time()
        with self.lock:
            cur = self.phones.get(sid)
            if cur is None:
                if len(self.phones) >= 20:  # forget the oldest
                    self.phones.pop(min(self.phones, key=lambda k: self.phones[k]["at"]), None)
                # (a page that is only open says no phase: nothing was picked on it)
                cur = self.phones[sid] = {"session": sid, "device": device, "phase": "cancelled", "since": t,
                                          "rate": 0.0, "_b": 0, "_t": t}
            phase = str(data.get("phase") or cur["phase"])
            if phase in self.PHASES and phase != cur["phase"]:
                cur["phase"], cur["since"] = phase, t
                cur["_part"], cur["_left"], cur["_seen"], cur["_b"] = 0.0, None, 0.0, None  # a new batch, its own bar
            for k in self.NUMS:
                if k in data:
                    try:
                        cur[k] = max(0, min(int(data[k]), 10 ** 15))
                    except (TypeError, ValueError):
                        pass
            if "label" in data:
                cur["label"] = str(data.get("label") or "")[:80]
            cur["at"] = t
            if cur["_b"] is None:  # what it starts with (half-sent files carry on) wasn't sent just now
                cur["_b"], cur["_t"] = cur.get("bytes_sent", 0), t
            if cur["phase"] == "sending":
                self._measure(cur, t)  # from the phone's own count: it knows what it has sent
            left = self._secs_left(cur, t)
            if cur["phase"] not in self.STUCK or cur["since"] == t:  # a page left open like that isn't a reason to stay on
                self.last_phone = t
            if self.stop_event.is_set():
                self._told.add(sid)
        self._sync_job()
        return {**self.phone_side(), "secs_left": left}  # the phone shows the same time left as the computer

    def phone_side(self) -> dict:
        """What the phone page shows about the computer."""
        with self.lock:
            return {"on": self.on, "closing": self.closing and self.on, "added": self.added, "dupes": self.dupes,
                    "errors": len(self.errors), "active": len(self.active),
                    "adding": self.adding or self.scanning_now, "library_added": self.in_library,
                    "stopped_reason": self.stopped_reason, "trouble": self.trouble}

    scanning_now = False  # set by the app while an add to the library (from `on_quiet`) runs

    def _phones_public(self) -> list[dict]:
        t = time.time()
        out = []
        with self.lock:
            items = [{**v, "_quiet": self._silent(v, t), "_secs": self._secs_left(v, t)} for v in self.phones.values()]
        # newest first, by when each began its step: by last report, two phones would keep swapping places
        for p in sorted(items, key=lambda v: v["since"], reverse=True):
            if p["phase"] == "cancelled" and t - p["at"] > 120:
                continue  # finished picks stay: the finish screen counts them, however late the family looks
            files, done, size, sent = self._batch(p)
            out.append({k: p.get(k, 0) for k in self.NUMS} | {
                "session": p["session"], "device": p["device"], "phase": p["phase"], "label": p.get("label", ""),
                "for_s": round(t - p["since"]), "quiet_s": round(p["_quiet"]), "secs_left": p["_secs"],
                "rate": round(p.get("rate", 0)), "pct": round(p.get("_part", 0.0) * 100, 1),
                "batch_total": files, "batch_done": done, "batch_bytes": size, "batch_bytes_sent": sent,
                "stale": p["phase"] in ("sending", "checking") and p["_quiet"] > self.PHONE_STALE})
        return out

    def placer_for(self, device: str) -> Placer:
        p = self.placers.get(device)
        if p is None:
            p = self.placers[device] = Placer(self.lib, self.dest_rel, device)
            p.lock, p.hashes = self._place_lock, self._hashes  # the same photo from two phones is added once
        return p

    def folders(self) -> list[str]:
        out: set[str] = set()
        for p in self.placers.values():
            out |= p.folders
        return sorted(out)

    def net_state(self, ips: list[str] | None = None) -> str:
        """`ok`, `none` (this computer has no network now) or `changed` (it moved to another one: the code is dead)."""
        ips = lan_ips() if ips is None else ips
        return "ok" if self.ip in ips else "changed" if ips else "none"

    def status(self) -> dict:
        t = time.time()
        ips = lan_ips()
        with self.lock:
            active = [dict(v) for v in self.active.values()]
        folder = next(iter(self.placers.values())).base_rel if len(self.placers) == 1 else self.dest_rel
        return {"on": self.on, "url": self.url, "ip": self.ip, "port": self.port, "added": self.added,
                "dupes": self.dupes, "errors": self.errors[-20:], "received": self.received[-40:][::-1],
                "active": active, "phone_seen": self.phone_seen is not None,
                "devices": sorted(self.devices),
                "firewall_hint": self.phone_seen is None and t - self.started > self.FIREWALL_HINT_AFTER,
                "private": _private(self.ip), "stopped_reason": self.stopped_reason, "closing": self.closing and self.on,
                "adding": self.adding, "ips": ips, "net": self.net_state(ips), "network": NET.get(self.ip),
                "folders": self.folders(), "folder": folder, "years": self.years_status(), "phones": self._phones_public(),
                "in_library": self.in_library, "scanning": self.scanning_now, "trouble": self.trouble,
                "localsend": self.localsend.status() if self.localsend else None,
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

    def room(self) -> int | None:
        """Bytes the drive still takes (the phone asks when a file broke off, `check`)."""
        try:
            return max(0, shutil.disk_usage(self.lib.drive_root).free - SPARE_BYTES)
        except OSError:
            return None

    @staticmethod
    def _key(name: str, size: int, modified) -> str:
        return f"{name}|{size}|{_iso(modified) or ''}"

    def _part(self, key: str, name: str) -> str:
        h = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
        return os.path.join(self.staging, f"{h}-{name}.part")

    # -- whole years (the iPhone Shortcut; see docs/phone-shortcut.md)
    # A phone's browser only sees the photos tapped in its picker. The Hand-Down Drive Shortcut can read the whole
    # library: it counts photos per year (`count`), the phone page shows the years, the family ticks some
    # (`years`), and the Shortcut sends each photo of those years (`has` to skip what's here, then `upload`).
    FIRST_YEAR = 1995

    def year_ranges(self, years=None) -> list[dict]:
        this = datetime.now().year
        ys = sorted({int(y) for y in years}, reverse=True) if years is not None else range(this, self.FIRST_YEAR - 1, -1)
        return [{"year": y, "from": f"{y}-01-01 00:00:00", "to": f"{y}-12-31 23:59:59"} for y in ys]

    def shortcut_job(self, device: str) -> dict:
        """What the Shortcut should do now: send the years picked on the phone page, or count every year."""
        with self.lock:
            self.shortcut_seen = time.time()
            plan = self.years_plan
            if plan and plan["phase"] in ("ready", "sending") and not self.closing:
                plan["phase"] = "sending"
                plan["device"] = device
                plan.setdefault("started", time.time())
                job = {"do": "send", "years": self.year_ranges(plan["years"]), "total": plan["total"]}
            else:
                job = None
                self.year_counts = {}
                self.counted_at = None
        if job:
            self._shortcut_card()
            return job
        return {"do": "count", "years": self.year_ranges()}

    def add_count(self, year, n) -> dict:
        try:
            y, k = int(str(year).strip()), int(float(str(n).strip() or 0))
        except (TypeError, ValueError):
            raise _Reply(400, {"error": "Bad request."}) from None
        if not (self.FIRST_YEAR <= y <= datetime.now().year + 1) or k < 0:
            raise _Reply(400, {"error": "Bad request."})
        with self.lock:
            if k:
                self.year_counts[str(y)] = k
            else:
                self.year_counts.pop(str(y), None)
            self.counted_at = time.time()
        return {"ok": True}

    def pick_years(self, years: list, device: str = "iPhone") -> dict:
        """The phone page's choice: these years go next time the Shortcut runs."""
        try:
            ys = sorted({int(y) for y in years}, reverse=True)
        except (TypeError, ValueError):
            raise _Reply(400, {"error": "Bad request."}) from None
        with self.lock:
            ys = [y for y in ys if str(y) in self.year_counts]
            if not ys:
                raise _Reply(400, {"error": "Pick at least one year."})
            if self.closing or self.stop_event.is_set():
                raise _Reply(503, {"error": "The computer has stopped receiving. Scan the code again to send more."})
            self.years_plan = {"years": ys, "total": sum(self.year_counts[str(y)] for y in ys), "sent": 0,
                               "heic": 0, "copies": 0,
                               "have": 0, "failed": 0, "phase": "ready", "picked": time.time(), "current": "",
                               "device": device}
        self._shortcut_card()
        return self.years_status()

    def shortcut_finished(self) -> dict:
        with self.lock:
            if self.years_plan and self.years_plan["phase"] == "sending":
                self.years_plan["phase"] = "done"
                self.years_plan["ended"] = time.time()
        self._shortcut_card()
        return {"ok": True}

    def _plan_step(self, what: str, name: str = "") -> None:
        with self.lock:
            p = self.years_plan
            if not (p and p["phase"] == "sending"):
                return
            p[what] += 1
            p["current"] = name
            p["last"] = time.time()
        self._shortcut_card()

    def _shortcut_card(self) -> None:
        """Show the Shortcut's run on the computer like any phone page's (`phone_state`, session "shortcut")."""
        with self.lock:
            p = dict(self.years_plan) if self.years_plan else None
        if not p:
            return
        phase = "preparing" if p["phase"] == "ready" else p["phase"]  # picked, and the shortcut is about to start
        self.phone_state({"session": "shortcut", "phase": phase, "total": p["total"], "sent": p["sent"],
                          "have": p["have"], "failed": p["failed"],
                          "label": "Years " + ", ".join(str(y) for y in sorted(p["years"]))},
                         p.get("device") or "iPhone")

    def years_status(self) -> dict:
        with self.lock:
            p = dict(self.years_plan) if self.years_plan else None
            counts = dict(self.year_counts)
        if p:
            p["done"] = p["sent"] + p["have"] + p["failed"]
            p["label"] = ", ".join(str(y) for y in sorted(p["years"]))
            if p["heic"]:  # HEIC came through as it is, so the JPGs were JPGs on the phone too
                p["copies"] = 0
            # the Shortcut doesn't say when it's cut off (phone locked, Shortcuts closed): call it paused
            p["quiet"] = p["phase"] == "sending" and \
                time.time() - max(p.get("last", p.get("started", time.time())), self.last_upload) > 90
        seen = self.shortcut_seen
        return {"counts": [{"year": int(y), "count": n} for y, n in sorted(counts.items(), reverse=True)],
                "counted": self.counted_at is not None, "plan": p,
                "shortcut_seen": None if seen is None else round(time.time() - seen, 1)}

    def years_page(self) -> dict:
        """`years` for the phone page, which also hears here that the computer stopped."""
        with self.lock:
            self.years_asked = time.time()
            if self.stop_event.is_set():
                self._told.add("years")
        return {**self.years_status(), "on": self.on, "closing": self.closing, "stopped_reason": self.stopped_reason}

    def _plan_looks(self, path: str) -> None:
        """The phone page checks for smaller copies before sending; the Shortcut can't, so look at what came."""
        look = originals.looks_file(path)
        with self.lock:
            if self.years_plan and look in ("original", "copy"):
                self.years_plan["heic" if look == "original" else "copies"] += 1

    def has(self, name: str, modified, device: str) -> dict:
        """Is this photo (name as the Shortcut gives it, date taken) here already? Asked before each upload,
        so a Shortcut run that was cut off picks up where it stopped without sending anything twice."""
        if self.closing or self.stop_event.is_set():
            return {"have": True, "send": "no", "stopped": True}  # the Shortcut skips the rest quickly
        name = clean_name(name)
        if self.trouble:  # drive full or unplugged: nothing can be saved, so don't send hundreds in vain
            self._plan_step("failed", name)
            return {"have": False, "send": "no", "stopped": True}
        iso = _iso(modified)
        stem = os.path.splitext(name)[0].lower()
        if not stem or not iso:
            return {"have": False, "send": "yes"}
        esc = lambda v: v.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")  # noqa: E731
        c = self.lib.conn()
        ensure_schema(c, self.lib.db_path)
        try:
            have = c.execute("SELECT 1 FROM phone_imports WHERE device=? AND (item_key LIKE ? ESCAPE '\\' OR "
                             "item_key LIKE ? ESCAPE '\\') LIMIT 1",
                             (f"wifi:{device}", f"{esc(stem)}|%|{iso}", f"{esc(stem)}.%|%|{iso}")).fetchone() is not None
            if not have:  # on the drive already (a cable import, a copy from the computer): same name, same minute
                have = c.execute("SELECT 1 FROM photos WHERE status != 'missing' AND (lower(filename) = ? OR "
                                 "lower(filename) LIKE ? ESCAPE '\\') AND substr(taken_at, 1, 16) = ? LIMIT 1",
                                 (name.lower(), esc(stem) + ".%", iso[:16])).fetchone() is not None
        finally:
            self.lib.close()
        if have:
            self._plan_step("have", name)
        return {"have": have, "send": "no" if have else "yes"}  # "send" is easy to test in a Shortcut

    def receive(self, rfile, length: int, name: str, size: int, offset: int, modified, device: str,
                from_page: bool = False) -> dict:
        name = clean_name(name)
        if size <= 0 and offset == 0:  # the Shortcut doesn't know the size in bytes: the request does
            size = length
        head = b""
        sent_name = name
        if not wanted(name) and offset == 0 and not metadata.kind_for(name) and 0 < length <= MAX_UPLOAD:
            # the Shortcut may give a photo's name without its type (IMG_1234): look at the first bytes
            head = rfile.read(min(64, length))
            ext = sniff_ext(head)
            if ext:
                name = clean_name(name + ext)
        if not wanted(name):
            self._plan_step("failed", name)
            raise _Reply(415, {"error": "Only photos and videos can be sent."})
        if self.closing or self.stop_event.is_set():
            raise _Reply(503, {"error": "The computer has stopped receiving. Scan the code again to send more."})
        if size > MAX_UPLOAD:
            raise _Reply(413, {"error": f"This file is bigger than {_gb(MAX_UPLOAD)}. Copy it by cable."})
        if size == 0:
            self._plan_step("failed", name)
            raise _Reply(400, {"error": "The phone sent an empty file."})
        if size < 0 or offset < 0 or offset > size or length != size - offset:
            raise _Reply(400, {"error": "That file didn't arrive whole. Send it again."})
        key = self._key(sent_name, size, modified)
        part = self._part(key, name)
        self._take_over(key)
        busy = {"error": "This file is already being sent.", "busy": True}
        with self.lock:
            if any(a["key"] == key for a in self.active.values()):
                raise _Reply(409, busy)
        have = os.path.getsize(part) if os.path.isfile(part) else 0
        if have != offset:
            raise _Reply(409, {"error": "Start again from here.", "offset": have})
        try:
            free = shutil.disk_usage(self.lib.drive_root).free
        except OSError:
            free = None
        if free is None or not os.path.isdir(self.lib.lib_dir):
            raise self._cant_save(OSError("the photo drive is gone"), name)
        if free < length + SPARE_BYTES:
            raise self._cant_save(OSError(errno.ENOSPC, "no room"), name)
        token = uuid.uuid4().hex
        with self.lock:
            if self.closing or self.stop_event.is_set():
                raise _Reply(503, {"error": "The computer has stopped receiving. Scan the code again to send more."})
            if any(a["key"] == key for a in self.active.values()):
                raise _Reply(409, busy)
            entry = self.active[token] = {"key": key, "name": name, "size": size, "done": offset, "device": device,
                                          "at": time.time(), "over": False}
        try:
            left = length
            try:
                os.makedirs(self.staging, exist_ok=True)
                with open(part, "ab") as out:
                    if head:
                        out.write(head)
                        left -= len(head)
                    while left > 0 and not self.stop_event.is_set() and not entry["over"]:
                        try:
                            if not rfile.wait(0.2):  # look up now and then: Stop, or the phone sending it again
                                if time.time() - entry["at"] > self.SILENT:
                                    break
                                continue
                            buf = rfile.read1(min(CHUNK, left))  # what's there: a cut keeps all that arrived
                        except OSError:  # the phone went away (not the drive)
                            break
                        if not buf:
                            break
                        out.write(buf)
                        left -= len(buf)
                        self.last_phone = self.last_upload = time.time()
                        entry.update(done=size - left, at=self.last_upload)
            except OSError as e:  # the drive
                if _is_full(e):
                    _rm(part)  # half a file helps nobody on a full drive; the phone still has it
                raise self._cant_save(e, name) from None
            if left > 0 and self.stop_event.is_set():
                raise _Reply(503, {"error": "The computer has stopped receiving. Scan the code again to send more."})
            if left > 0:
                raise _Reply(400, {"error": "The connection dropped.", "offset": size - left})
            staged = part[:-5]
            # each file on its own: a phone's browser may call every photo "image.jpg", so a shared name
            # says nothing about Live Photo pairs here (those come by cable)
            it = Item(key, name, size, _iso(modified), folder=f"wifi-{token}")
            placer = self.placer_for(device)
            try:
                os.replace(part, staged)
                r = placer.place(staged, it, expect_size=size)
            except Exception as e:  # noqa: BLE001 - said in plain words, details kept (`_cant_save`)
                _rm(staged)
                raise self._cant_save(e, name) from None
            self.trouble = None
            media = it.kind in ("photo", "video")
            _remember(self.lib, f"wifi:{device}", it, r.get("path"), r["outcome"])
            with self.lock:
                if r["outcome"] == "dupe":
                    self.dupes += media
                else:
                    self.added += media
                    self.unscanned += 1
                self.received.append({"name": name, "outcome": r["outcome"], "path": r.get("path"), "size": size})
                self.ctl.detail = name
            if r["outcome"] == "added" and not from_page and self.years_plan:
                self._plan_looks(self.lib.abs_path(r["path"]))
            self._plan_step("have" if r["outcome"] == "dupe" else "sent", name)
            self.last_upload = time.time()
            return r
        finally:
            with self.lock:
                self.active.pop(token, None)
            self.lib.close()
            self._sync_job()


    def _take_over(self, key: str) -> None:
        """The phone sends a file again after losing the connection, while this side still waits on the old one
        (Wi-Fi gone without a goodbye): let go of the old one if it has been silent, so the new one carries on."""
        end = time.time() + 3
        while time.time() < end:
            with self.lock:
                old = [a for a in self.active.values() if a["key"] == key and time.time() - a["at"] > self.STALLED]
                for a in old:
                    a["over"] = True
            if not old:
                return
            time.sleep(0.05)


# plain select can't take a socket numbered over 1023 where poll exists; Windows has only select, without that limit
_Selector = getattr(selectors, "PollSelector", selectors.SelectSelector)


class _Body:
    """An upload's body: never reads past its end, and knows what is still unread."""

    def __init__(self, rfile, length: int, sock: socket.socket):
        self.rfile, self.left, self.sock = rfile, length, sock
        self.drained = False  # nothing left in rfile's own buffer, where `select` can't see it

    def wait(self, secs: float) -> bool:
        """Is there something to read (or has the phone hung up) within `secs`? Closing a socket from another thread
        doesn't wake a read on Windows, so uploads never sit in one: they wait here and look up in between."""
        if not self.drained:
            before = self.sock.gettimeout()
            self.sock.settimeout(0)
            try:
                if self.rfile.peek(1):
                    return True
            finally:
                self.sock.settimeout(before)
            self.drained = True
        with _Selector() as sel:
            sel.register(self.sock, selectors.EVENT_READ)
            return bool(sel.select(secs))

    def read(self, n: int) -> bytes:
        self.drained = False
        buf = self.rfile.read(min(n, self.left))
        self.left -= len(buf)
        return buf

    def read1(self, n: int) -> bytes:
        n = min(n, self.left)
        buf = self.rfile.read1(n)
        self.drained = len(buf) < n
        self.left -= len(buf)
        return buf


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
        if rest not in ("", "check", "upload", "state", "looks") + self.YEAR_ROUTES:
            self._nope()
            return None
        rx.hello(device_from_agent(self.headers.get("User-Agent", "")))
        if rx.localsend is not None:
            rx.localsend.let_in(self.client_address[0])  # it scanned the code: no need to ask again at the computer
        return rest

    # the whole-years routes (WifiReceiver.shortcut_job and below); the Shortcut asks with GET where it can
    YEAR_ROUTES = ("job", "count", "years", "has", "finished")

    def _query(self) -> dict:
        q = parse_qs(urlparse(self.path).query)
        return {k: v[0] for k, v in q.items() if v}

    def do_GET(self):
        r = self._route()
        if r is None:
            return
        rx = self.rx
        device = device_from_agent(self.headers.get("User-Agent", ""))
        q = self._query()
        try:
            if r == "":
                return self._send(200, phone_page().encode("utf-8"), "text/html; charset=utf-8")
            if r == "job":
                return self._json(200, rx.shortcut_job(device))
            if r == "years":
                return self._json(200, rx.years_page())
            if r == "has":
                return self._json(200, rx.has(q.get("name", ""), q.get("modified"), device))
            if r == "count":
                return self._json(200, rx.add_count(q.get("year"), q.get("n")))
            if r == "finished":
                return self._json(200, rx.shortcut_finished())
        except _Reply as e:
            return self._json(e.status, e.body)
        self._nope()

    def do_HEAD(self):
        self._nope()

    def do_PUT(self):
        self._nope()

    def do_DELETE(self):
        self._nope()

    def do_POST(self):
        r = self._route()
        if r is None:
            return
        device = device_from_agent(self.headers.get("User-Agent", ""))
        try:
            n = int(self.headers.get("Content-Length") or -1)
        except ValueError:
            n = -1
        upload = None
        if n < 0 or self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return self._json(411, {"error": "Send the file size."})
        try:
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
            if r == "looks":  # the start of a picked photo (or a video's description): original or smaller copy?
                if n > originals.MOOV_MAX:
                    raise _Reply(413, {"error": "Too big."})
                return self._json(200, {"looks": originals.looks(self.rfile.read(n))})
            if r == "check":
                if self.rx.closing or self.rx.stop_event.is_set():
                    raise _Reply(503, {"error": "The computer has stopped receiving. Scan the code again to send more."})
                if n > 4_000_000:
                    raise _Reply(413, {"error": "Too many files at once."})
                try:
                    files = json.loads(self.rfile.read(n) or b"[]")
                except ValueError:
                    raise _Reply(400, {"error": "Bad request."}) from None
                if not isinstance(files, list):
                    raise _Reply(400, {"error": "Bad request."})
                return self._json(200, {"files": self.rx.check(files, device), "device": device,
                                        "room": self.rx.room()})
            if r == "years":
                if n > 100_000:
                    raise _Reply(413, {"error": "Too big."})
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    raise _Reply(400, {"error": "Bad request."}) from None
                years = body.get("years") if isinstance(body, dict) else None
                if not isinstance(years, list):
                    raise _Reply(400, {"error": "Bad request."})
                return self._json(200, self.rx.pick_years(years, device))
            if r in ("count", "has", "job", "finished"):
                if n > 100_000:
                    raise _Reply(413, {"error": "Too big."})
                raw = self.rfile.read(n) if n else b""
                try:
                    body = json.loads(raw) if raw.strip() else {}
                except ValueError:
                    body = {}
                q = {**self._query(), **(body if isinstance(body, dict) else {})}
                if r == "count":
                    return self._json(200, self.rx.add_count(q.get("year"), q.get("n")))
                if r == "has":
                    return self._json(200, self.rx.has(str(q.get("name") or ""), q.get("modified"), device))
                if r == "job":
                    return self._json(200, self.rx.shortcut_job(device))
                return self._json(200, self.rx.shortcut_finished())
            if r == "upload":
                q = parse_qs(urlparse(self.path).query)
                g = lambda k, d="": (q.get(k) or [d])[0]  # noqa: E731
                try:
                    size, offset = int(g("size", "0")), int(g("offset", "0"))
                except ValueError:
                    raise _Reply(400, {"error": "Bad request."}) from None
                upload = _Body(self.rfile, n, self.connection)
                res = self.rx.receive(upload, n, unquote(g("name")), size, offset, g("modified") or None, device,
                                      from_page=g("page") == "1")
                return self._json(200, res)
            self._nope()
        except _Reply as e:
            self.close_connection = True  # the rest of the body may not have been read
            try:
                self._json(e.status, e.body)
                self._drain(upload)
            except OSError:
                pass  # the phone is gone
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            self.close_connection = True
        except Exception as e:  # noqa: BLE001
            self.close_connection = True
            stuck = self.rx._drive_stuck()  # a catalog on a drive that was pulled out fails in many ways
            if not stuck:
                eid = diag.record("Import over Wi-Fi", e)
                self.rx.errors.append({"name": "", "error": "Something went wrong on the computer while the phone was "
                                                            "sending. Try again.", "error_id": eid})
            try:
                self._json(507, {**stuck, "all": True}) if stuck else \
                    self._json(500, {"error": "Something went wrong on the computer.", "error_id": eid})
                self._drain(upload)
            except OSError:
                pass

    def _drain(self, body: _Body | None) -> None:
        """Answered before the whole file came: read on for a moment, or closing the connection would throw the
        answer away before the phone has read it."""
        if body is None or body.left <= 0:
            return
        end = time.time() + 2
        self.wfile.flush()
        self.connection.settimeout(0.5)
        while body.left > 0 and time.time() < end:
            if not body.read1(CHUNK):
                return


# The Hand-Down Drive shortcut for iPhone (docs/phone-shortcut.md): its iCloud link, shown on the phone page as
# "Get the Hand-Down Drive shortcut". Empty until one is shared; the page then just says to run it.
SHORTCUT_URL = os.environ.get("FAMILYPHOTOS_SHORTCUT_URL", "")


def phone_page() -> str:
    url = SHORTCUT_URL if SHORTCUT_URL.startswith("https://www.icloud.com/shortcuts/") else ""
    return PHONE_PAGE.replace("__SHORTCUT_URL__", json.dumps(url))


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
.big { display:block; width:100%; font-size:20px; font-weight:600; padding:18px; border-radius:14px; border:0; background:var(--accent); color:var(--accent-ink); text-align:center; text-decoration:none; -webkit-tap-highlight-color: transparent; }
label.second { text-align:center; }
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
.years { list-style:none; padding:0; margin:8px 0; }
.years li { display:flex; gap:10px; align-items:center; padding:10px 0; border-top:1px solid var(--line); }
.years label { flex:1; display:flex; gap:10px; align-items:center; }
.years input { width:22px; height:22px; accent-color: var(--accent); }
.years .s { color: var(--muted); white-space:nowrap; font-size:15px; }
p.warn { color: var(--bad); font-weight:600; }
[hidden] { display:none !important; }
details summary { padding: 6px 0; }
.hide { display:none; }
.small { font-size: 14px; }
.row { display:flex; gap:10px; align-items:center; }
.warn { border-color: var(--bad); }
.warn ul { padding-left: 20px; margin: 6px 0 0; }
.pc { margin: 6px 0 0; font-size: 15px; color: var(--ok); }
.pc:empty { display:none; }
.spin { width:18px; height:18px; border-radius:50%; border:3px solid var(--line); border-top-color: var(--accent); animation: spin 0.9s linear infinite; flex: none; }
@keyframes spin { to { transform: rotate(360deg); } }
/* progress and waiting */
.step { margin: 0 0 6px; font-size: 14px; font-weight: 600; color: var(--accent); }
.step:empty, #paused:empty { display: none; }
#summary, #wait-title { display: block; font-size: 20px; font-weight: 600; line-height: 1.3; }
#detail, #wait-time { font-variant-numeric: tabular-nums; }
#wait-time { margin: 4px 0 0; }
#wait-time:empty { display: none; }
.bar { position: relative; }
.bar.wait i { visibility: hidden; }
.bar i { position: relative; overflow: hidden; }
.bar.wait::after, .bar.moving i::after { content: ""; position: absolute; inset: 0; width: 40%; animation: sweep 1.8s ease-in-out infinite; }
.bar.wait::after { background: linear-gradient(90deg, transparent, var(--accent), transparent); }
.bar.moving i::after { background: linear-gradient(90deg, transparent, rgba(255,255,255,.5), transparent); }
@keyframes sweep { from { transform: translateX(-100%); } to { transform: translateX(250%); } }
.bar.still i { opacity: .5; }
#paused { font-weight: 600; }
@media (prefers-reduced-motion: reduce) {
  .bar i { transition: none; }
  .bar.moving i::after { display: none; }
  .bar.wait::after { animation: none; width: 100%; background: var(--accent); opacity: .35; }
}
/* ---- phone finish: nothing left to send, so nothing else on the page */
body.over { padding: calc(18px + env(safe-area-inset-top)) calc(16px + env(safe-area-inset-right)) calc(28px + env(safe-area-inset-bottom)) calc(16px + env(safe-area-inset-left)); }
body.over > :not(.brand):not(#alldone):not(#fin-say) { display:none !important; }
/* from the first pick to the finish screen: the step it is on, no title, tips or other ways to send */
body.busy > :not(.brand):not(#lost):not(#waiting):not(#progress):not(#copies):not(#file):not(.sr) { display:none; }
/* the iPhone shortcut's run is shown in the years card: only its progress */
body.busy.yrun > #years { display:block !important; }
body.yrun #years > b, body.yrun #years-ios > :not(#years-body) { display:none; }
#wait-again { cursor:pointer; text-align:center; }
#alldone { max-width:440px; margin:0 auto; padding-top:9vh; text-align:center; }
#alldone h2 { font: 700 28px/1.2 Rockwell, "Roboto Slab", Georgia, serif; margin:20px 0 6px; text-wrap:balance; outline:none; }
#alldone .big, #alldone .second { min-height:52px; margin-top:12px; }
.fin-mark { display:block; width:104px; height:104px; margin:0 auto; color:var(--ok); }
.fin-mark circle { fill:currentColor; }
.fin-mark path { fill:none; stroke:var(--bg); stroke-width:7; stroke-linecap:round; stroke-linejoin:round; }
.fin-mark .fin-bang { display:none; }
#alldone.fail .fin-mark { width:72px; height:72px; color:var(--bad); }
#alldone.fail .fin-tick { display:none; }
#alldone.fail .fin-bang { display:inline; }
/* two lines are kept free, so the buttons stay put when the computer's side changes the words */
#fin-line { min-height:2.9em; margin:0 0 10px; color:var(--muted); text-wrap:balance; }
#alldone.fail #fin-line { min-height:0; color:var(--ink); }
#alldone .files { text-align:left; max-height:40vh; overflow-y:auto; margin:16px 0 4px; }
#alldone .files li { flex-wrap:wrap; column-gap:10px; row-gap:0; }
#alldone .files .n { flex:1 1 9em; }
#alldone .files .s { white-space:normal; }
#alldone .files button { display:none; } /* Try again does them all */
#fin-how { text-align:left; margin-top:10px; }
#fin-how summary { min-height:44px; padding:10px 0; text-align:center; color:var(--accent); }
.sr { position:absolute; width:1px; height:1px; margin:0; overflow:hidden; clip-path:inset(50%); white-space:nowrap; }
#alldone :focus-visible { outline:3px solid var(--accent); outline-offset:3px; }
#alldone h2:focus-visible { outline:none; }
@media (prefers-reduced-motion: no-preference) {
  #alldone:not(.hide) .fin-mark { animation: fin-pop .35s ease-out; }
  #alldone:not(.hide) .fin-tick { stroke-dasharray:70; animation: fin-draw .45s .15s ease-out backwards; }
}
@keyframes fin-pop { from { transform:scale(.6); opacity:0; } }
@keyframes fin-draw { from { stroke-dashoffset:70; } to { stroke-dashoffset:0; } }
/* errors and stopping */
.files li { flex-wrap:wrap; gap:2px 10px; }
.files .s.bad { order:1; flex:1 0 100%; white-space:normal; }  /* the reason under the name, all of it */
.stop-send { display:block; margin:10px auto 0; padding:10px 16px; background:none; border:0; color:var(--muted); font-size:15px; text-decoration:underline; }
</style></head><body>
<div class="brand">Hand-Down Drive</div>
<div class="hide" id="alldone">
  <svg class="fin-mark" viewBox="0 0 100 100" aria-hidden="true"><circle cx="50" cy="50" r="48"/><path class="fin-tick" d="M29 52l15 15 28-32"/><path class="fin-bang" d="M50 27v28M50 72v.5"/></svg>
  <h2 id="fin-title" tabindex="-1"></h2>
  <p id="fin-line"></p>
  <button class="big hide" id="retry">Try again</button>
  <div id="fin-list"></div>
  <button class="big" id="finish-btn">Done</button>
  <button class="second" id="fin-more">Send more</button>
  <details class="hide" id="fin-how">
    <summary>How to close this tab</summary>
    <ol>
      <li>Press and hold the <b>tabs</b> button (two squares, bottom right or top right).</li>
      <li>Tap <b>Close This Tab</b>.</li>
    </ol>
    <p class="muted small">Safari keeps copies of the photos you picked at least until this tab is closed. Sometimes it
      holds on to them longer, and a web page can't remove them. For a big import, use the cable: it makes no copies.</p>
  </details>
</div>
<p class="sr" id="fin-say" role="status"></p>
<h1>Send photos to the computer</h1>
<p class="muted">They go straight to the family photo drive. Nothing is deleted from this phone.</p>

<div class="card hide warn" id="lost" role="alert">
  <b>Can't reach the computer</b>
  <p>Your phone and computer need to be on the same Wi-Fi.</p>
  <ul>
    <li>Open <b>Settings › Wi-Fi</b> on this phone and join the network the computer is on (its name is on the
      computer screen). Not a guest network.</li>
    <li>Using a VPN? Turn it off for now.</li>
    <li>Was the import cancelled or finished on the computer? Open <b>Import from phone</b> there and scan the new
      code.</li>
  </ul>
  <button class="second" id="lost-retry">Try again</button>
  <p class="muted small" id="lost-note">This page also keeps trying by itself.</p>
</div>

<div class="card hide" id="waiting">
  <p class="step" id="wait-step"></p>
  <b id="wait-title" role="status">Choose your photos…</b>
  <p class="muted" id="wait-time"></p>
  <div class="bar wait" style="margin-top:12px" aria-hidden="true"><i></i></div>
  <p class="muted" id="wait-detail"></p>
  <label class="stop-send" id="wait-again" for="file">Choose again</label>
</div>

<div class="card hide warn" id="pickfail">
  <b>The phone didn't hand over the photos.</b>
  <p>This happens when the phone runs out of space while it copies the photos for sending, or when a photo
    stored in iCloud can't be downloaded. Nothing was sent and nothing was changed.</p>
  <ul>
    <li>Pick fewer at a time: about 100 photos, or a few videos.</li>
    <li>Close this tab and scan the code on the computer again. That lets the phone remove
      its copies.</li>
  </ul>
</div>

<div class="card hide" id="progress">
  <p class="step" id="step" role="status"></p>
  <div id="summary">Getting ready…</div>
  <div class="bar" id="bar" style="margin-top:10px" role="progressbar" aria-label="Sending" aria-valuemin="0" aria-valuemax="100"><i id="overall"></i></div>
  <p class="muted" id="detail"></p>
  <p id="paused" role="status"></p>
  <p class="muted small hide" id="keepopen">Keep this page open and the screen on.</p>
  <p class="pc" id="pc"></p>
  <button class="stop-send" id="stop-send" type="button" hidden>Stop sending</button>
  <ul class="files" id="list" hidden></ul>
</div>

<div class="card hide warn" id="copies">
  <p class="step" id="copies-step"></p>
  <b id="copies-title"></b>
  <p id="copies-why"></p>
  <div id="copies-steps">
    <p>To send the originals:</p>
    <ol>
      <li>Tap <b>Choose again</b>, then <b>Photo Library</b>.</li>
      <li>Tap <b>Options</b>, pick <b>Current</b>, then go back to the photos.</li>
      <li>Pick the same photos and tap <b>Add</b>.</li>
    </ol>
  </div>
  <button class="big" id="copies-again">Choose again</button>
  <button class="second" id="copies-send">Send these anyway</button>
  <p class="muted small" id="copies-note"></p>
</div>

<div class="card hide" id="ls-card">
  <b>Best on iPhone: the free LocalSend app</b>
  <p>Safari copies every photo you pick and may not give that space back. LocalSend clears its copies when it's done.</p>
  <a class="big" id="ls-get" href="https://apps.apple.com/app/id1661733229" target="_blank" rel="noopener">Get LocalSend</a>
  <ol>
    <li>Open <b>LocalSend</b>. The first time, allow it to use your local network and your photos.</li>
    <li>Tap <b>Send</b>, then <b>Media</b>, and pick your photos.</li>
    <li>Tap <b>Hand-Down Drive</b> under Nearby devices.</li>
  </ol>
  <p class="muted small">This iPhone is let in already. You can close this page now.</p>
</div>
<p class="muted hide" id="ls-or">Or send a few from here, with Safari:</p>

<p class="hide" id="opt-tip">In the photo picker, tap <b>Options</b> and pick <b>Current</b> before you tap Add.
  That sends the originals.</p>
<label class="big" id="pick" for="file">Choose photos and videos</label>
<input type="file" id="file" multiple accept="image/*,video/*,image/heic,image/heif,.heic,.heif,.mov,.mp4">
<p class="muted small" id="batch-tip">Tip: about 100 at a time works best. The phone copies what you pick
  before sending it, and needs free space for that.</p>
<button class="tips-toggle hide" id="tips-again">How to pick photos</button>


<div class="card" id="years">
  <b>Send whole years</b>
  <div id="years-ios" hidden>
    <p class="muted">This page can only see the photos you tap. The free <b>Hand-Down Drive</b> shortcut can look
      through your whole library, so you can send whole years at once. It sends one photo at a time, so it
      doesn't need free space on the phone the way picking hundreds of photos here does.</p>
    <div id="years-body"></div>
    <p class="warn" id="years-missing" hidden></p>
    <a class="big" id="years-add" href="#" hidden>1. Add the Hand-Down Drive shortcut</a>
    <button class="second" id="years-count">Count my photos by year</button>
    <details id="years-first">
      <summary class="muted">First time: what to tap</summary>
      <ol>
        <li id="years-add-step">Tap <b>Add the Hand-Down Drive shortcut</b>, then <b>Add Shortcut</b>, and come back here.</li>
        <li id="years-build-step">Build the <b>Hand-Down Drive</b> shortcut in the Shortcuts app once. The steps are on the
          computer: Import from phone › Over Wi-Fi › <b>Build the iPhone shortcut</b>.</li>
        <li>Tap <b>Count my photos by year</b>. If Safari asks to open Shortcuts, tap <b>Open</b>.</li>
        <li>When asked about Photos, tap <b>Allow Full Access</b> (with limited access the shortcut sees only a few photos).</li>
        <li>When asked about sending to this computer, tap <b>Always Allow</b>.</li>
        <li>Sending a lot? In <b>Settings › Apps › Shortcuts › Advanced</b>, turn on <b>Allow Sharing Large Amounts of Data</b>.</li>
      </ol>
    </details>
  </div>
  <div id="years-folder" hidden>
    <p class="muted">Pick the <b>Camera</b> folder (in <b>DCIM</b>) and choose which years to send.</p>
    <label class="second" for="folder" style="text-align:center">Choose the Camera folder</label>
    <input type="file" id="folder" webkitdirectory multiple>
    <div id="folder-body"></div>
  </div>
  <p class="muted" id="years-none" hidden>This phone's browser can't look through whole folders. Pick photos
    with the button above instead.</p>
</div>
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


<script>
'use strict';
const ua = navigator.userAgent;
const ios = /iPhone|iPad|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
document.getElementById(ios ? 'tips-ios' : 'tips-android').hidden = false;
const $ = (id) => document.getElementById(id);
if (ios) {
  // naming image/heic here makes Safari 17+ turn JPG and PNG pictures into HEIC, so iPhones get the plain list
  $('file').accept = 'image/*,video/*';
  $('opt-tip').classList.remove('hide');
  $('ls-card').classList.remove('hide');  // Safari's copies can outlive the tab, and a page can't delete them
  $('ls-or').classList.remove('hide');
  $('pick').className = 'second';  // the app is the main way
  $('batch-tip').classList.add('hide');
}
const PARALLEL = 3;        // files on their way at once: hides the wait between one file and the next
const session = Math.random().toString(36).slice(2) + Date.now().toString(36);
let queue = [];
let workers = 0;
let stopped = false;       // the computer has stopped receiving (Cancel, Finish or Stop there, the app closed)
let offline = false;       // the computer can't be reached: sending waits and carries on by itself
let problem = '';          // why the whole batch stopped (drive full, connection lost for long), in words
let phase = '';            // what this page tells the computer it is doing
let label = '';
let pickOpened = 0;        // when the photo picker was opened (0: not open)
let pc = null;             // the computer's side, from the last `state` answer
let lastReport = 0;
let reportTimer = null;
let drawQueued = false;
// sizes, times and step names as the computer's page writes them, so both screens read the same
function fmt(n) {
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(n < 10 && i ? 1 : 0)} ${u[i]}`;
}
function mmss(s) {
  const m = Math.round(s / 60);
  if (s < 90) return Math.round(s) === 1 ? '1 second' : `${Math.round(s)} seconds`;
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60} min`;
}
function timeLeft(s) {
  if (s == null) return '';
  const m = Math.round(s / 60);
  if (s < 60) return 'less than a minute left';
  return m < 60 ? `about ${m} min left` : m % 60 ? `about ${Math.floor(m / 60)} h ${m % 60} min left` : `about ${m / 60} h left`;
}
const STEPS = ['Pick on the phone', 'Phone gets them ready', 'Sending', 'Adding to your library', 'Done'];
const stepText = (i) => `Step ${i + 1} of ${STEPS.length} · ${STEPS[i]}`;
const say = (id, text) => { if ($(id).textContent !== text) $(id).textContent = text; };  // read out only when it changes

function row(f) {
  const li = document.createElement('li');
  const n = document.createElement('span'); n.className = 'n'; n.textContent = f.file.name;
  const s = document.createElement('span'); s.className = 's'; s.textContent = 'Waiting';
  li.append(n, s);
  li.hidden = true;
  f.li = li; f.s = s;
  $('list').append(li);
}
function setRow(f, text, cls) {
  if (f.shown === text + (cls || '')) return;
  f.shown = text + (cls || '');
  f.s.textContent = text; f.s.className = 's' + (cls ? ' ' + cls : '');
  // the list only shows the ones that need attention (a few hundred "Sent" rows helped nobody)
  f.li.hidden = cls !== 'bad';
  const old = f.li.querySelector('button'); if (old) old.remove();
  if (f.state === 'failed') {
    const b = document.createElement('button'); b.textContent = 'Retry';
    b.onclick = () => again([f]);
    f.li.append(b);
  }
}

function counts() {
  let total = 0, done = 0, sent = 0, have = 0, failed = 0, left = 0, skipped = 0, unsent = 0;
  for (const f of queue) {
    if (f.state === 'have') { have++; continue; }
    if (f.state === 'skipped') { skipped++; continue; }
    total += f.file.size;
    if (f.state === 'done') { sent++; done += f.file.size; } else done += f.sent || 0;
    if (f.state === 'failed') failed++;
    if (f.state === 'stopped') unsent++;
    if (f.state === 'waiting' || f.state === 'sending') left++;
  }
  return { total, done, sent, have, failed, left, skipped, unsent };
}

// the files picked last (or tried again): each batch has its own bar, however many went before it on this page
let peak = 0;              // how far this batch's bar has been: it waits there while part of a file is sent again
function newBatch() {
  // while others are still being sent, what's waiting joins their batch
  queue.forEach((f) => { if (f.state === 'waiting') f.past = false; else if (!workers) f.past = true; });
  if (!workers) peak = 0;
}
function batch() {
  let files = 0, done = 0, bytes = 0, sent = 0;
  for (const f of queue) {
    if (f.past || f.state === 'have' || f.state === 'skipped') continue;
    files++;
    bytes += f.file.size;
    sent += f.state === 'done' ? f.file.size : f.sent || 0;
    if (f.state === 'done' || f.state === 'failed') done++;
  }
  return { files, done, bytes, sent };
}

// ---- the page and the computer tell each other where they are
// Can't reach the computer (the phone left the Wi-Fi, or the computer did): say how to fix it after two misses in a
// row, and keep trying. What was being sent waits by itself meanwhile (backOnline).
let misses = 0;
let lost = false;
function reached(ok) {
  misses = ok ? 0 : misses + 1;
  const was = lost;
  lost = !finished && !stopped && (ok ? false : lost || misses >= 2);
  if (was === lost) return;
  $('lost').classList.toggle('hide', !lost);
  if (lost) { $('lost-note').textContent = 'This page also keeps trying by itself.'; window.scrollTo({ top: 0 }); }
}
$('lost-retry').addEventListener('click', async () => {
  const b = $('lost-retry');
  b.disabled = true; b.textContent = 'Trying…';
  await report(true);
  if (!lost) wakeAll();  // sending carries on now, not at its next look
  b.disabled = false; b.textContent = 'Try again';
  if (lost) $('lost-note').textContent = 'Still can\'t reach it. Check the Wi-Fi name on both, then try again.';
});
setInterval(() => { if (lost && !stopped && !document.hidden) report(); }, 4000);

async function report(now) {
  const t = Date.now();
  if (!now && t - lastReport < 1000) {
    if (!reportTimer) reportTimer = setTimeout(() => { reportTimer = null; report(true); }, 1000 - (t - lastReport));
    return;
  }
  lastReport = t;
  if (await tell() === 'over') computerStopped(true);
  draw();
}
function stateBody() {
  const c = counts();
  const b = batch();
  return JSON.stringify({ session, phase, label, batch_total: b.files, batch_done: b.done, batch_bytes: b.bytes, batch_bytes_sent: b.sent, total: heldTotal || queue.length, bytes_total: c.total, sent: c.sent, bytes_sent: c.done,
    have: c.have, failed: c.failed, skipped: c.skipped, unsent: c.unsent });
}
// one request with a time limit: on a dead Wi-Fi a phone can wait minutes before it says so
async function ask(path, body, ms, type) {
  const stop = new AbortController();
  const timer = setTimeout(() => stop.abort(), ms);
  try {
    const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': type || 'application/json' }, body, signal: stop.signal });
    const d = await r.json().catch(() => ({}));
    return { status: r.status, data: d };
  } catch (e) { return { status: 0, data: {} }; } finally { clearTimeout(timer); }
}
// say where we are; is the computer there? 'ok', 'over' (it stopped receiving for good) or 'no'
async function tell() {
  const r = await ask('state', stateBody(), 8000);
  reached(r.status !== 0);
  if (r.status === 404) return 'over';  // the same address, but another import: this code is no longer in use
  if (r.status !== 200) return r.status ? 'ok' : 'no';
  pc = r.data;
  return pc.on === false ? 'over' : 'ok';
}
function setPhase(p) { if (phase !== p) { phase = p; drawBusy(); report(true); } }
// something was picked, or is being picked: the page shows that and nothing else
let yearsRun = false;      // the iPhone shortcut is sending whole years (second script)
function drawBusy() {
  const over = document.body.classList.contains('over');
  document.body.classList.toggle('busy', !over && !stopped && (yearsRun || !!pickOpened || ['choosing', 'preparing', 'checking', 'held', 'sending'].includes(phase)));
  document.body.classList.toggle('yrun', !over && yearsRun);
}
// keep saying where we are while something is going on, and hear back what the computer did with it
setInterval(() => {
  const busy = phase === 'sending' || phase === 'checking' || phase === 'choosing' || phase === 'preparing' || phase === 'held';
  // stopped or failed with the page open: keep listening, so a Cancel on the computer is heard here too
  const waits = !stopped && !finished && !document.hidden && (phase === 'stopped' || phase === 'picker_failed');
  const settling = pc && (pc.adding || (pc.added > pc.library_added && pc.on));
  if (!offline && (busy || waits || (phase === 'done' && settling))) report();  // (offline: `backOnline` keeps asking)
  if (pickOpened) waitingText();
}, 1500);

let readySince = 0;        // when the phone began handing over the picked photos (as far as this page can tell)
function waitingText() {
  if (Date.now() - pickOpened > 20000 && phase === 'choosing') { readySince = Date.now(); setPhase('preparing'); }
  const ready = phase === 'preparing';
  say('wait-step', stepText(ready ? 1 : 0));
  say('wait-title', ready ? 'Getting the photos ready to send…' : 'Choose your photos…');
  say('wait-detail', (ready ? 'The phone makes a copy of every photo you picked before it can send any.' : 'After you tap Add, the phone makes a copy of every photo you picked before it can send any.')
    + ' With a few hundred photos, or with videos, that can take a few minutes. Keep this page open and the screen on.');
  say('wait-time', ready ? `${mmss(Math.max(1, (Date.now() - readySince) / 1000))} so far` : '');
}

const hideChoices = () => ['pick', 'finish', 'opt-tip', 'batch-tip', 'ls-card', 'ls-or', 'retry', 'keepopen'].forEach((id) => { if ($(id)) $(id).classList.add('hide'); });
// picked, not sending yet: which of them are new, and are they the originals? Both take a moment with many photos
function drawChecking(text) {
  $('progress').classList.remove('hide');
  hideChoices();
  $('list').hidden = true;
  say('step', stepText(2));
  say('summary', text);
  say('detail', '');
  say('pc', '');
  $('bar').className = 'bar wait';
  $('bar').removeAttribute('aria-valuenow');
}
function drawSending(c) {
  const b = batch();
  const away = offline;
  peak = Math.max(peak, b.bytes ? Math.min(100, (b.sent / b.bytes) * 100) : 0);
  const at = `${Math.min(b.files, b.done + 1).toLocaleString()} of ${b.files.toLocaleString()}`;
  say('step', stepText(2));
  say('summary', away ? `Paused at ${at}` : `Sending ${at}`);
  $('bar').className = 'bar ' + (away ? 'still' : peak ? 'moving' : 'wait');
  $('bar').setAttribute('aria-valuenow', Math.round(peak));
  $('overall').style.width = peak + '%';
  say('detail', [`${Math.round(peak)}%`, `${fmt(b.sent)} of ${fmt(b.bytes)}`, away || !pc ? '' : timeLeft(pc.secs_left),
    c.have ? `${c.have.toLocaleString()} already on the computer` : ''].filter(Boolean).join(' · '));
  say('paused', away ? 'Lost the connection. Carrying on by itself when it\'s back.' : '');
}

// ---- nothing left to send: the finish screen takes over the page (body.over hides everything else).
// The iPhone keeps its own copy of every picked photo for this tab (WebKit removes them only when the tab is
// closed), and a page can't close a tab it didn't open: after Done the page asks for that, and nothing more.
let finished = false;      // Done was tapped
let aside = false;         // "Send other years" was tapped: the page is open again although nothing is on its way
let yearsEnd = null;       // the iPhone shortcut's run is over: its counts, and what the buttons do (second script)
let otherYears = null;     // the last batch came from a whole folder: back to its years
let pickedBytes = 0;       // about how much the iPhone keeps for this tab
let pcBefore = null;       // the computer's answer from before the last file: too old to say "in the library"
const VIDEO = /\.(mp4|mov|m4v|3gp|avi|mkv|webm|mts|m2ts|mpg|mpeg|wmv)$/i;
const many = (n) => n.toLocaleString();
function showFinish(c) {
  if (finished) return;
  const between = phase === 'checking' || phase === 'held';
  const idle = !c.left && (stopped || (!pickOpened && !between
    && (yearsEnd || (queue.length && !aside && (phase === 'done' || phase === 'stopped')))));
  const was = document.body.classList.contains('over');
  document.body.classList.toggle('over', !!idle);
  $('alldone').classList.toggle('hide', !idle);
  drawBusy();
  if (!idle) {
    if (was) { $('fin-say').textContent = ''; $('progress').append($('list')); }
    return;
  }
  if (!was) pcBefore = pc;
  const e = yearsEnd || c;
  const gone = stopped || !!(pc && (!pc.on || pc.closing));  // this page's address has stopped working for good
  const one = queue.find((f) => f.state === 'done');
  // stopped before the end, by the person, the computer or a problem that hit the whole batch
  const cut = yearsEnd ? !!yearsEnd.cut : c.unsent > 0 || !!problem;
  const why = pc && pc.stopped_reason === 'cancelled' ? 'The import was cancelled on the computer.' : 'The computer stopped receiving.';
  const rescan = ' To send the rest, scan the new code on the computer (press Import more there if you don\'t see one)';
  const bad = cut || e.failed > 0 || (stopped && !yearsEnd && !queue.length);
  let title, line = '';
  if (cut) {
    title = `Stopped: ${many(e.sent)} of ${many(yearsEnd ? Math.max(e.sent, e.total - e.have) : queue.length - c.have - c.skipped)} sent`;
    line = gone ? `${why}${rescan} and pick the same ${yearsEnd ? 'years' : 'photos'}. What already arrived is skipped.`
      : problem || (c.sent ? 'What was sent is safe on the computer.' : 'Nothing was sent.');
  } else if (e.failed) {
    title = (e.sent ? `${many(e.sent)} sent, ` : '') + `${many(e.failed)} didn't make it`;
    if (gone) line = `${why}${rescan}.`;
    else if (e.have) line = `${many(e.have)} ${e.have === 1 ? 'was' : 'were'} already there`;
  } else if (e.sent) {
    title = e.sent > 1 ? `${many(e.sent)} photos and videos sent`
      : yearsEnd ? '1 photo or video sent' : VIDEO.test(one.file.name) ? '1 video sent' : '1 photo sent';
    const bits = [];
    if (e.copies) bits.push(`${many(e.copies)} came as smaller copies. The cable gets the originals.`);
    else {
      if (e.have) bits.push(`${many(e.have)} ${e.have === 1 ? 'was' : 'were'} already there`);
      if (e.skipped) bits.push(`${many(e.skipped)} left out (not ${e.skipped === 1 ? 'a photo or video' : 'photos or videos'})`);
      else if (!yearsEnd && pc && pc !== pcBefore && pc.on) {
        if (pc.adding || pc.added > pc.library_added) bits.push('Adding to the photo library');
        else if (pc.library_added) bits.push('In the photo library');
      }
    }
    line = bits.join(' · ');
  } else if (e.have) {
    title = 'Nothing new to send';
    line = 'The computer already has ' + (e.have === 1 ? 'this one.' : 'these.');
  } else if (stopped && !yearsEnd && !queue.length) {
    title = why.slice(0, -1);
    line = 'Nothing was sent.';
  } else {
    title = 'Nothing to send';
    line = yearsEnd ? 'No photos came from the years you picked.' : c.skipped === 1 ? 'That file isn\'t a photo or video.' : 'Those files aren\'t photos or videos.';
  }
  const put = (id, text) => { if ($(id).textContent !== text) $(id).textContent = text; };
  put('fin-title', title);
  put('fin-line', line);
  $('alldone').classList.toggle('fail', bad);
  $('retry').classList.toggle('hide', !bad || gone);
  put('retry', cut && !problem ? 'Send the rest' : 'Try again');
  $('finish-btn').className = bad && !gone ? 'second' : 'big';
  put('fin-more', yearsEnd || otherYears ? 'Send other years' : 'Send more');
  $('fin-more').classList.toggle('hide', gone || (bad && !(cut && !problem)));  // stopped by hand: perhaps to pick others
  if ($('list').parentNode !== $('fin-list')) $('fin-list').append($('list'));
  $('list').hidden = !!yearsEnd || !c.failed || !queue.some((f) => !f.li.hidden);
  if (!was) {
    window.scrollTo({ top: 0 });
    $('fin-say').textContent = title + (line ? '. ' + line : '');  // said once; later changes to the line are quiet
  }
}
// back to the sending view, without the last batch's full bar
function reopen() {
  document.body.classList.remove('over');
  $('alldone').classList.add('hide');
  $('fin-say').textContent = '';
  $('progress').append($('list'));
  $('progress').classList.add('hide');
  $('overall').style.width = '0';
  $('pick').classList.remove('hide');
  drawBusy();
}
function endYears(e) { yearsEnd = e; draw(); }
$('fin-more').addEventListener('click', () => {
  const again = yearsEnd ? yearsEnd.again : otherYears;
  yearsEnd = null;
  reopen();
  if (!again) { $('pick').click(); return; }
  aside = true;
  $('years').classList.remove('hide');
  again();
  $('years').scrollIntoView();
});
$('finish-btn').addEventListener('click', () => {
  finished = true;
  clearTimeout(reportTimer);
  if (queue.length) setPhase('finished');  // tells the computer (with the counts) before the files are let go
  if (yearsEnd) yearsEnd.close();
  queue = [];
  $('list').replaceChildren();
  $('file').value = '';
  ['retry', 'fin-list', 'finish-btn', 'fin-more'].forEach((id) => $(id).classList.add('hide'));
  $('alldone').classList.remove('fail');
  const copies = ios && pickedBytes;
  $('fin-title').textContent = 'All done';
  $('fin-line').textContent = copies ? `Close this tab so this ${/iPhone/.test(ua) ? 'iPhone' : 'iPad'} can remove its copies (about ${fmt(pickedBytes)}). Your photos stay in the Photos app.`
    : 'You can close this page.';
  $('fin-how').classList.toggle('hide', !copies);
  $('fin-say').textContent = '';
  window.scrollTo({ top: 0 });
  $('fin-title').focus();
  try { window.close(); } catch (e) { /* only works for tabs a page opened itself */ }
});

function draw() {
  if (drawQueued) return;
  drawQueued = true;
  requestAnimationFrame(() => { drawQueued = false; drawNow(); });
}
function drawNow() {
  const c = counts();
  $('stop-send').hidden = !c.left;
  showFinish(c);
  if (heldTotal) { hideChoices(); return; }  // checking a new pick, or asking about it: that's what shows, not the last one
  if (!c.left) return;
  $('progress').classList.remove('hide');
  $('keepopen').classList.remove('hide');
  $('pick').classList.add('hide');
  $('batch-tip').classList.add('hide');
  ['ls-card', 'ls-or'].forEach((id) => $(id).classList.add('hide'));
  $('list').hidden = !queue.some((f) => !f.li.hidden);
  drawSending(c);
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
function openPick() {
  pickOpened = Date.now();
  $('pickfail').classList.add('hide');
  $('waiting').classList.remove('hide');
  setPhase('choosing');
  drawBusy();
  waitingText();
}
$('pick').addEventListener('click', openPick);
$('wait-again').addEventListener('click', openPick);  // older iPhones don't say when the picker is closed without a pick
function pickClosed() {
  pickOpened = 0;
  $('waiting').classList.add('hide');
  drawBusy();
  draw();
}
$('file').addEventListener('cancel', () => {
  const long = pickOpened && Date.now() - pickOpened > 20000;
  pickClosed();
  if (stopped) return;
  // a picker that was open a long time and closed without photos: the phone gave up while copying them
  if (long) { $('pickfail').classList.remove('hide'); setPhase('picker_failed'); }
  else setPhase(queue.some((f) => f.state === 'waiting' || f.state === 'sending') ? 'sending' : queue.length ? settled() : 'cancelled');
});

async function check(files, ms) {
  const body = JSON.stringify(files.map((f) => ({ name: f.name, size: f.size, modified: f.lastModified })));
  const r = await ask('check', body, ms || 60000);
  if (r.status !== 200) throw new Error(String(r.status));
  room = r.data.room == null ? Infinity : r.data.room;
  return r.data.files;
}

// ---- sending. A lost connection (phone asleep, Wi-Fi gone, computer asleep) is waited out and costs nothing; only
// errors with the computer in reach count against a file.
let lostLimit = 10 * 60 * 1000;  // this long without the computer (while the page is awake), then give up
let stallLimit = 30 * 1000;      // an upload that stands still this long is dead: start again from where it was
let napMax = 5000;               // longest wait between two tries
let room = Infinity;             // bytes the computer's drive still takes, from the last `check`
let lostAt = 0;
let lostWait = null;
const TRIES = 4;
const naps = new Set();
const nap = (ms) => new Promise((res) => {
  const wake = () => { clearTimeout(t); naps.delete(wake); res(); };
  const t = setTimeout(wake, ms);
  naps.add(wake);
});
const wakeAll = () => [...naps].forEach((w) => w());
const keyOf = (file) => `${file.name}|${file.size}|${file.lastModified}`;
const settled = () => (problem || queue.some((f) => f.state === 'stopped') ? 'stopped' : 'done');

function send(f) {
  return new Promise((resolve) => {
    const x = new XMLHttpRequest();
    f.x = x; f.moved = Date.now(); f.allOut = false;
    const q = new URLSearchParams({ name: f.file.name, size: String(f.file.size), offset: String(f.offset || 0), modified: String(f.file.lastModified || ''), page: '1' });
    x.open('POST', 'upload?' + q.toString());
    x.setRequestHeader('Content-Type', 'application/octet-stream');
    x.upload.onprogress = (e) => {
      f.moved = Date.now(); f.allOut = e.loaded >= e.total;
      if (f.state !== 'sending' || f.x !== x) return;
      f.sent = (f.offset || 0) + e.loaded; setRow(f, Math.round((f.sent / f.file.size) * 100) + '%'); draw(); report();
    };
    const end = (status, data) => { if (f.x === x) f.x = null; resolve({ status, data }); };
    x.onload = () => { let d = {}; try { d = JSON.parse(x.responseText); } catch (e) { /* not JSON */ } end(x.status, d); };
    x.onerror = x.ontimeout = x.onabort = () => end(0, {});
    x.send(f.offset ? f.file.slice(f.offset) : f.file);
  });
}
// an upload that stands still: the phone's side of a dead connection may never say so
let ticked = Date.now();
setInterval(() => {
  const t = Date.now();
  const slept = t - ticked > 10000;  // the phone was asleep: give what was under way a moment first
  ticked = t;
  queue.forEach((f) => {
    if (!f.x) return;
    const limit = f.allOut ? stallLimit * 6 : stallLimit;  // all sent: the computer is filing it
    if (slept) f.moved = Math.max(f.moved, t - limit + 5000);
    else if (t - f.moved > limit) f.x.abort();
  });
}, 1000);

function fail(f, why) { f.state = 'failed'; setRow(f, why, 'bad'); }
function done(f, text) { f.state = 'done'; f.sent = f.file.size; setRow(f, text, 'ok'); }
function later(f, ms) { f.state = 'waiting'; f.after = ms ? Date.now() + ms : 0; }
// the computer had a problem with this one: again in a moment, a few times
function tryAgain(f, why) {
  f.tries = (f.tries || 0) + 1;
  f.recheck = true;
  if (f.tries >= TRIES) { fail(f, why); return; }
  later(f, Math.min(napMax, 1000 * f.tries));
  setRow(f, 'Trying again…', 'bad');
}
const begun = (f) => !!(f.recheck || f.sent || f.state === 'sending');  // ask the computer what it has before sending again
// nothing more can be sent now (drive full, connection lost for good): one message, not one for every photo
function batchProblem(why) {
  problem = why;
  queue.forEach((f) => { if (f.state === 'waiting' || f.state === 'sending') { f.recheck = begun(f); f.state = 'failed'; f.li.hidden = true; if (f.x) f.x.abort(); } });
  wakeAll(); draw();
}
// the computer takes no more files. `now`: it's off, so what is on its way won't arrive either
function computerStopped(now) {
  stopped = true;
  if (pickOpened) pickClosed();
  if (dropCopies) dropCopies();  // asked about smaller copies: there's nothing left to answer
  leaveRest(now);
  if (['choosing', 'preparing', 'picker_failed'].includes(phase)) phase = queue.length ? settled() : 'cancelled';  // (nobody to tell)
  $('pickfail').classList.add('hide');
}
function leaveRest(now) {
  queue.forEach((f) => {
    if (f.state !== 'waiting' && !(now && f.state === 'sending')) return;
    f.recheck = begun(f); f.state = 'stopped'; f.after = 0; setRow(f, 'Not sent');
    if (f.x) f.x.abort();
  });
  wakeAll(); draw();
}
$('stop-send').addEventListener('click', () => {
  leaveRest(true);
  setPhase(settled());
  drawNow();
  $('retry').focus();
});
function again(files) {
  problem = '';
  silent = 0;
  files.forEach((f) => { f.state = 'waiting'; f.tries = 0; f.after = 0; setRow(f, 'Waiting'); });
  pump(); draw();
}

// wait until the computer answers again (shared by all uploads: they lose it together)
function backOnline() {
  if (!lostWait) {
    lostWait = (async () => {
      let gone = 0;
      let wait = 1000;
      offline = true; lostAt = Date.now(); draw();
      try {
        while (counts().left && !stopped) {
          const t = Date.now();
          await nap(Math.min(wait, napMax));
          wait = Date.now() - t < Math.min(wait, napMax) - 50 ? 1000 : wait * 2;  // woken early: quick again
          if (!counts().left) break;
          const r = await tell();
          if (r === 'ok') return;
          if (r === 'over') { computerStopped(true); return; }
          gone += Math.min(Date.now() - t, 15000);  // time asleep doesn't count
          if (gone > lostLimit) { batchProblem('Lost the connection to the computer. Check that it\'s on and this phone is on the home Wi-Fi, then try again. If the import was closed on the computer, scan its code again.'); return; }
          draw();
        }
      } finally { offline = false; lostWait = null; draw(); }
    })();
  }
  return lostWait;
}

// Reading a picked file can take forever: an iPhone that is out of space, or still fetching from iCloud, may never
// answer and never say so. Nothing here waits for a file without a limit.
let readLimit = 15 * 1000;
function inTime(promise, ms) {
  let timer;
  return Promise.race([promise, new Promise((_, no) => { timer = setTimeout(() => no(new Error('too slow')), ms); })])
    .finally(() => clearTimeout(timer));
}
const readPart = (part) => inTime(part.arrayBuffer(), readLimit);

// can the phone still read this file? (a photo only in iCloud, or one removed since it was picked, can't be sent)
async function readable(f) {
  const last = f.file.size - 1;
  try {
    for (const p of new Set([0, Math.min(f.offset || 0, last), Math.min(f.sent || 0, last), last])) await readPart(f.file.slice(p, p + 1));
    return true;
  } catch (e) { if (e.message === 'too slow') silent++; return false; }
}
let silent = 0;            // files in a row the phone never handed over
const SILENT_MAX = 3;      // so many: it's the phone, not the photo, and the rest would each take as long
const PHONE_STUCK = 'The phone has stopped handing over the photos. It may be out of space. Close this tab, scan the code on the computer again and pick fewer, about 100. What already arrived is skipped.';
const UNREADABLE = 'The phone can\'t read it. Open it in Photos so it downloads, then pick it again';

// what does the computer have of this file? False: it isn't a file to send now (or the computer can't say)
async function recheck(f, mine) {
  let c;
  try { c = (await check([f.file], 15000))[0] || {}; } catch (e) {
    if (!mine()) return false;
    if (e.message === '503' || e.message === '404') { later(f); computerStopped(e.message === '404'); return false; }
    if (e.message !== '0') { tryAgain(f, 'The computer couldn\'t take it'); return false; }
    later(f);
    await backOnline();
    return false;
  }
  if (!mine()) return false;
  if (c.have) { done(f, 'Sent ✓'); return false; }  // it did arrive: only the answer got lost
  if ((c.offset || 0) > (f.offset || 0)) f.tries = 0;  // it moves on, however often the connection breaks
  f.offset = f.sent = c.offset || 0;
  if (room < f.file.size - f.offset && room !== Infinity) {
    if (pc && pc.trouble) batchProblem(pc.trouble.error); else fail(f, 'Not enough room on the photo drive');
    return false;
  }
  f.recheck = false;
  return true;
}

async function sendOne(f) {
  const turn = f.turn = (f.turn || 0) + 1;
  const mine = () => f.state === 'sending' && f.turn === turn;  // not stopped (and started again) meanwhile
  if (!f.file.size) { fail(f, 'The phone gave an empty file. Open it in Photos so it downloads, then pick it again'); return; }
  if (f.recheck && !(await recheck(f, mine))) return;
  const r = await send(f);
  if (r.status === 200) { silent = 0; done(f, r.data.outcome === 'dupe' ? 'Already there' : 'Sent ✓'); return; }  // (also right after Stop sending)
  if (!mine()) return;  // stopped meanwhile
  const why = r.data.error || 'The computer couldn\'t take it';
  if (r.status === 0) {
    if (!(await readable(f))) { if (mine()) fail(f, UNREADABLE); if (silent >= SILENT_MAX) batchProblem(PHONE_STUCK); return; }
    const there = await tell();
    if (!mine()) return;
    f.recheck = true;
    if (there === 'over') computerStopped(true);
    else if (there === 'no') { later(f); await backOnline(); } else if (pc && pc.trouble) batchProblem(pc.trouble.error);
    else tryAgain(f, 'The connection keeps breaking off');
  } else if (r.status === 409 && r.data.busy) {  // the computer still holds the broken connection of the last try
    f.recheck = true;
    f.busy = (f.busy || 0) + 1;
    if (f.busy > 20) fail(f, why); else later(f, 1500);
  } else if (r.status === 409 && typeof r.data.offset === 'number') {
    if (r.data.offset > (f.offset || 0)) f.tries = 0;
    tryAgain(f, why);
    f.offset = f.sent = r.data.offset; f.recheck = false;
  } else if (r.status === 415) {
    f.state = 'skipped'; setRow(f, 'Not a photo or video', 'bad');
  } else if (r.status === 503 || r.status === 404) {
    later(f); computerStopped(r.status === 404);
  } else if (r.status === 507 && r.data.all) {
    batchProblem(why);
  } else if ([400, 411, 413, 507].includes(r.status) && typeof r.data.offset !== 'number') {
    fail(f, why);  // sending it again won't help
  } else tryAgain(f, why);
}
function next() {
  const going = queue.filter((q) => q.state === 'sending').map((q) => keyOf(q.file));  // the same photo twice: one after the other
  const t = Date.now();
  return queue.find((q) => q.state === 'waiting' && !(q.after > t) && !going.includes(keyOf(q.file)));
}
async function worker() {
  workers++;
  try {
    for (;;) {
      const f = next();
      if (!f) {
        const soon = queue.filter((q) => q.state === 'waiting' && q.after > Date.now()).map((q) => q.after);
        if (!soon.length) break;
        await nap(Math.min(...soon) - Date.now() + 5);
        continue;
      }
      f.state = 'sending'; setRow(f, '0%');
      await sendOne(f);
      draw();
    }
  } finally {
    workers--;
    if (!workers) { keepAwake(false); if (queue.some((q) => q.state === 'waiting')) pump(); else { setPhase(settled()); report(true); } }
    draw();
  }
}
function pump() {
  if (stopped) leaveRest(true);
  newBatch();
  const waiting = queue.filter((f) => f.state === 'waiting').length;
  if (waiting) setPhase('sending'); else if (!workers) setPhase(settled());
  const want = Math.min(PARALLEL, waiting);
  for (let i = workers; i < want; i++) worker();  // (one with nothing to do ends at once)
  if (workers) keepAwake(true);
}
// keep the screen on where the browser allows it (not over plain http on most phones, so nothing here promises it)
let wake = null;
async function keepAwake(on) {
  if (!navigator.wakeLock) return;
  try {
    if (on && !document.hidden && (!wake || wake.released)) wake = await navigator.wakeLock.request('screen');
    if (wake && !workers) { const w = wake; wake = null; await w.release(); }
  } catch (e) { /* not allowed now */ }
}
function awakeAgain() { wakeAll(); if (workers) keepAwake(true); }
window.addEventListener('online', awakeAgain);
document.addEventListener('visibilitychange', () => { if (!document.hidden) awakeAgain(); });
// the tab is closed or reloaded halfway: tell the computer, so it doesn't wait for this page
window.addEventListener('pagehide', () => {
  if (!counts().left && !['checking', 'held', 'choosing', 'preparing'].includes(phase)) return;
  try { navigator.sendBeacon('state', JSON.stringify({ ...JSON.parse(stateBody()), phase: queue.length ? 'stopped' : 'cancelled', unsent: counts().left + counts().unsent })); } catch (e) { /* it notices by itself */ }
});
window.addEventListener('pageshow', (e) => { if (e.persisted) { report(true); awakeAgain(); } });

// ---- originals or smaller copies? The iPhone's picker converts photos to JPG and squeezes videos unless
// Options > Current is chosen. A page can't see that setting, only what the phone handed over: the computer looks
// at the start of a few files (originals.py) before anything is sent.
const HEAD = 256 * 1024;
const MOOV = 8 * 1024 * 1024;
let looksLimit = 20 * 1000;  // for all of them together
async function lookPart(file) {
  if (/\.jpe?g$/i.test(file.name)) return file.slice(0, HEAD);
  // a video: find the box that says how it was made (often the last one in the file)
  for (let pos = 0, n = 0; pos + 16 <= file.size && n < 50; n++) {
    const v = new DataView(await readPart(file.slice(pos, pos + 16)));
    const type = String.fromCharCode(v.getUint8(4), v.getUint8(5), v.getUint8(6), v.getUint8(7));
    let size = v.getUint32(0);
    if (size === 1) size = v.getUint32(8) * 4294967296 + v.getUint32(12);
    if (type === 'moov') return file.slice(pos, pos + Math.min(size || MOOV, MOOV));
    if (size < 8) return null;
    pos += size;
  }
  return null;
}
function spread(list, n) {
  if (list.length <= n) return list;
  return Array.from({ length: n }, (_, i) => list[Math.floor((i * list.length) / n)]);
}
async function findCopies(files) {
  const none = { photos: 0, videos: 0 };
  // one HEIC photo proves the picker sent things as they are
  if (!ios || files.some((f) => /\.(heic|heif|dng)$/i.test(f.name))) return none;
  const found = { ...none };
  const until = Date.now() + looksLimit;  // a slow phone or computer: better to send than to keep looking
  const some = [...spread(files.filter((f) => /\.jpe?g$/i.test(f.name)), 12).map((f) => ['photos', f]),
    ...spread(files.filter((f) => /\.(mov|mp4|m4v)$/i.test(f.name)), 4).map((f) => ['videos', f])];
  for (const [kind, f] of some) {
    if (Date.now() > until) break;
    try {
      const part = await lookPart(f);
      if (!part) continue;
      const r = await ask('looks', part, 15000, 'application/octet-stream');
      if (r.status === 0) break;  // no connection, or a file the phone doesn't hand over: sending deals with both
      const look = r.data.looks;
      if (look === 'original') return none;
      if (look === 'copy') found[kind]++;
    } catch (e) { /* can't tell: never hold photos back for that */ }
  }
  return found;
}
let timesHeld = 0;
let dropCopies = null;     // lets go of the pick that is held back
let heldTotal = 0;         // picked, but not in the queue yet: being checked, or held back until the family chooses
let copiesOk = false;      // "Send these anyway" was tapped: don't ask again on this page
function askCopies(found) {
  timesHeld++;
  const again = timesHeld > 1;
  const what = found.photos && found.videos ? 'photos and videos' : found.photos ? 'photos' : 'videos';
  $('copies-title').textContent = again ? 'Still the smaller format' : `These ${what} look like smaller copies, not the originals`;
  const fmtName = found.photos && found.videos ? 'JPG photos and H.264 videos' : found.photos ? 'JPG photos' : 'H.264 videos';
  $('copies-why').textContent = again
    ? `They came as ${fmtName} again. If Options was set to Current this time, ${found.photos ? 'your camera is probably set to save JPG, so these are the originals: send them.' : 'the camera may be set to save this format, or Safari converted them. The cable always gets the untouched videos.'}`
    : `They came as ${fmtName}, but the iPhone that took them normally saves a better format. The photo picker's Options are probably not set to Current. Nothing has been sent yet.`;
  $('copies-steps').classList.toggle('hide', again);
  $('copies-send').textContent = again ? 'Send these' : 'Send these anyway';
  $('copies-note').textContent = 'Is Settings › Camera › Formats on this iPhone set to Most Compatible? Then these are the originals and fine to send.';
  $('progress').classList.add('hide');
  ['pick', 'opt-tip', 'batch-tip', 'ls-card', 'ls-or', 'tips-again'].forEach((id) => $(id).classList.add('hide'));
  $('copies-step').textContent = stepText(2);
  $('copies').classList.remove('hide');
  window.scrollTo({ top: 0 });
  return new Promise((resolve) => {
    const close = (send) => {
      dropCopies = null;
      $('copies').classList.add('hide');
      ['pick', 'opt-tip', 'tips-again'].forEach((id) => $(id).classList.remove('hide'));
      if (queue.length || send) $('progress').classList.remove('hide');
      resolve(send);
    };
    dropCopies = () => close(false);
    $('copies-again').onclick = () => { close(false); $('pick').click(); };
    $('copies-send').onclick = () => { copiesOk = true; close(true); };
  });
}

// hand files to the queue (the picker below, or another way of choosing them on this page)
async function addFiles(files, why, again) {
  if (!files.length) return;
  otherYears = again || null;
  aside = false;
  files.forEach((f) => { pickedBytes += f.size; });
  label = why || label;
  $('progress').classList.remove('hide');
  // the steps have done their job: make room for the progress, keep them one tap away
  document.querySelectorAll('[id^=tips-]').forEach((t) => { if (t.id !== 'tips-again') t.hidden = true; });
  $('tips-again').classList.remove('hide');
  window.scrollTo({ top: 0, behavior: 'smooth' });
  heldTotal = files.length;  // the computer hears how many were picked
  drawChecking(`Checking which of ${files.length.toLocaleString()} are new…`);
  setPhase('checking');
  let info = [];
  try { info = await check(files); } catch (err) { info = files.map(() => ({ have: false, offset: 0, ok: true })); }
  if (!copiesOk) {
    const fresh = files.filter((f, i) => !(info[i] || {}).have && (info[i] || {}).ok !== false);
    if (ios && fresh.length) drawChecking('Checking that they\'re the originals…');
    const found = await findCopies(fresh);
    if (found.photos || found.videos) {
      heldTotal = files.length;
      setPhase('held');
      const send = await askCopies(found);
      heldTotal = 0;
      if (!send) return;  // choosing again: these are let go, nothing was sent
    }
  }
  heldTotal = 0;
  if (stopped) { draw(); return; }  // cancelled on the computer meanwhile
  $('pick').textContent = 'Send more';
  $('years').classList.add('hide');
  $('opt-tip').classList.add('hide');
  // a new pick takes the place of what was stopped, and of failed ones picked again
  const picked = new Set(files.map(keyOf));
  queue = queue.filter((f) => { const old = f.state === 'stopped' || (f.state === 'failed' && picked.has(keyOf(f.file))); if (old) f.li.remove(); return !old; });
  problem = '';
  silent = 0;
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
  pump();
}
window.ksQueue = addFiles;

$('file').addEventListener('change', async (e) => {
  const files = [...e.target.files];
  e.target.value = '';
  pickClosed();
  $('pickfail').classList.add('hide');
  if (stopped) return;
  if (!files.length) { setPhase(queue.length ? 'done' : 'cancelled'); return; }
  await addFiles(files, '');
});
$('tips-again').addEventListener('click', () => { document.getElementById(ios ? 'tips-ios' : 'tips-android').hidden = false; $('tips-again').classList.add('hide'); });
$('retry').addEventListener('click', () => { if (yearsEnd) { yearsEnd.retry(); return; } again(queue.filter((f) => f.state === 'failed' || f.state === 'stopped')); });
window.addEventListener('beforeunload', (e) => { if (queue.some((f) => f.state === 'sending' || f.state === 'waiting')) { e.preventDefault(); e.returnValue = ''; } });
// the screen went off or the tab was put away: say so when it comes back (sending pauses meanwhile on iPhone)
document.addEventListener('visibilitychange', () => { if (!document.hidden && !finished) report(true); });
</script>
<script>
'use strict';
// Send whole years. A phone's browser only sees what is tapped in its picker, so:
// * iPhone: the Hand-Down Drive shortcut counts the photo library by year (job/count), this page shows the years,
//   the ticked ones go to the computer (years), and the shortcut sends them (has + upload).
// * Android: the browser can open a whole folder (webkitdirectory); years come from file names and dates.
(() => {
  const $ = (id) => document.getElementById(id);
  const ua = navigator.userAgent;
  const ios = /iPhone|iPad|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const SHORTCUT = __SHORTCUT_URL__;
  const base = location.href.split('#')[0].split('?')[0];
  // when the shortcut was last run from here (Shortcuts may come back in a new tab, so not sessionStorage)
  const store = { get: () => { try { return Number(localStorage.getItem('ks-ran') || 0); } catch (e) { return 0; } },
    set: (v) => { try { localStorage.setItem('ks-ran', String(v)); } catch (e) { /* private mode */ } } };
  let ranAt = store.get();
  if (Date.now() - ranAt > 30 * 60 * 1000) ranAt = 0;
  // the years picked on this phone (their `picked` time): only this phone gets the finish screen, and only once
  let mine = 0;
  let through = 0;
  try { mine = Number(localStorage.getItem('ks-plan') || 0); } catch (e) { /* private mode */ }
  const setMine = (v) => { mine = v; try { localStorage.setItem('ks-plan', String(v)); } catch (e) { /* private mode */ } };
  const back = (why) => encodeURIComponent(base + '#shortcut-' + why);
  const run = () => {
    ranAt = Date.now(); store.set(ranAt);
    location.href = 'shortcuts://x-callback-url/run-shortcut?name=Hand-Down%20Drive&input=text&text=' + encodeURIComponent(base)
      + '&x-success=' + back('ran') + '&x-cancel=' + back('cancel') + '&x-error=' + back('error');
  };
  // what came back from Shortcuts (#shortcut-ran / -cancel / -error), checked against what the computer heard
  let came = (location.hash.match(/^#shortcut-(ran|cancel|error)$/) || [])[1] || '';
  window.addEventListener('hashchange', () => { came = (location.hash.match(/^#shortcut-(ran|cancel|error)$/) || [])[1] || came; });
  const STEPS = 'Open the Shortcuts app, tap ••• on Hand-Down Drive and add the steps from the computer screen (Import from phone › Over Wi-Fi › Build the iPhone shortcut).';
  function problem(y) {
    if (!ranAt) return '';
    const heard = y.shortcut_seen != null && y.shortcut_seen * 1000 < Date.now() - ranAt + 2000;
    if (came === 'cancel') return '';
    if (came === 'error' && !heard) return 'Shortcuts couldn\'t run Hand-Down Drive. If it said there is no shortcut called "Hand-Down Drive", make one with exactly that name. ' + STEPS;
    if (came === 'ran' && !heard) return 'Your Hand-Down Drive shortcut ran but never reached the computer, so it is probably empty or its first steps are missing. ' + STEPS;
    if (came === 'error' && heard) return 'The shortcut started but stopped with an error. Open it in Shortcuts and check the step it stopped on against the steps on the computer screen (press Cancel there first to see them).';
    if (came === 'ran' && heard && !y.counted && !(y.plan && y.plan.phase !== 'ready')) return 'The shortcut reached the computer but sent no counts. Check the "count" steps (5.1 to 5.6) on the computer screen.';
    if (!came && !document.hidden && Date.now() - ranAt > 6000 && !heard) return 'The shortcut didn\'t start. Is there a shortcut called exactly "Hand-Down Drive" in the Shortcuts app? ' + STEPS;
    return '';
  }
  const num = (n) => Number(n).toLocaleString();
  const el = (tag, attrs, ...kids) => {
    const e = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => { if (k.startsWith('on')) e.addEventListener(k.slice(2), v); else if (v !== false && v != null) e.setAttribute(k, v === true ? '' : v); });
    kids.flat().forEach((k) => { if (k != null && k !== false) e.append(k.nodeType ? k : String(k)); });
    return e;
  };
  const put = (box, ...kids) => { box.replaceChildren(); kids.flat().forEach((k) => { if (k) box.append(k); }); };

  function yearList(rows, picked, onchange) {
    return el('ul', { class: 'years' }, rows.map((r) => el('li', {},
      el('label', {}, el('input', { type: 'checkbox', checked: picked.has(r.year), onchange: (e) => { if (e.target.checked) picked.add(r.year); else picked.delete(r.year); onchange(); } }),
        el('b', {}, r.year)),
      el('span', { class: 's' }, r.extra || `${num(r.count)} photos and videos`))));
  }

  // ---------------------------------------------------------------- iPhone: the shortcut
  if (ios) {
    $('years-ios').hidden = false;
    if (SHORTCUT) { $('years-add').href = SHORTCUT; $('years-add').hidden = false; $('years-count').textContent = '2. Count my photos by year'; $('years-build-step').hidden = true; } else $('years-add-step').hidden = true;
    $('years-count').addEventListener('click', run);
    const body = $('years-body');
    const picked = new Set();
    let shown = '';
    let timer = null;
    let last = null;  // the run as last heard
    const setRun = (on) => { if (yearsRun !== on) { yearsRun = on; drawBusy(); if (on) window.scrollTo({ top: 0 }); } };
    async function poll() {
      clearTimeout(timer);
      let y = null;
      let status = 0;
      try { const r = await fetch('years', { cache: 'no-store' }); status = r.status; if (r.ok) y = await r.json(); } catch (e) { /* computer not reachable */ }
      if (stopped || finished) return;
      if (yearsRun) {
        reached(status !== 0);
        if (status === 404 || (y && y.on === false)) {  // cancelled on the computer, or another import there now
          const p = (y && y.plan) || last;
          if (y) pc = { ...(pc || {}), on: false, stopped_reason: y.stopped_reason };
          setRun(false);
          yearsEnd = { sent: p.sent, have: p.have, failed: p.failed, total: p.total, cut: true, close: () => setMine(0) };
          computerStopped(true);
          return;
        }
      }
      if (y) {
        // tapped Count/Send and came back: did the shortcut reach the computer? (missing, empty, half built)
        const why = problem(y);
        $('years-missing').textContent = why;
        $('years-missing').hidden = !why;
        if (why && !$('years-missing').dataset.opened) { $('years-first').open = true; $('years-missing').dataset.opened = '1'; }
        if (y.shortcut_seen != null && y.counted) { $('years-add').hidden = true; $('years-count').textContent = y.counts.length ? 'Count again' : 'Count my photos by year'; $('years-first').hidden = true; }
        draw(y);
      }
      timer = setTimeout(poll, y && y.plan && y.plan.phase === 'sending' ? 1000 : 2500);
    }
    const sendYears = async (years) => {
      const r = await fetch('years', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ years }) });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || 'failed');
      setMine((d.plan || {}).picked || 0);
      run();
    };
    function ended(y, p) {
      const over = () => { through = p.picked; setMine(0); };
      endYears({ sent: p.sent, have: p.have, failed: p.failed, copies: p.copies, close: over,
        again: () => { over(); picked.clear(); shown = ''; draw({ ...y, plan: null }); },
        retry: async () => {
          const b = $('retry');
          b.disabled = true;
          // what already arrived is skipped
          try { await sendYears(p.years); shown = ''; reopen(); endYears(null); } catch (e) { $('fin-line').textContent = 'The computer didn\'t answer. Scan the code on the computer again.'; }
          b.disabled = false;
        } });
    }
    function draw(y) {
      const p = y.plan && y.plan.picked === through ? null : y.plan;
      if (p) last = p;
      setRun(!!p && p.phase === 'sending');
      if (p && p.phase === 'done' && p.picked === mine) { ended(y, p); return; }
      if (p && p.phase !== 'ready' && (p.phase === 'sending' || p.phase === 'done')) {
        const pct = p.total ? Math.min(100, (p.done / p.total) * 100) : 0;
        const head = p.phase === 'done' ? (p.failed ? `Done: ${num(p.sent)} sent, ${num(p.failed)} didn't make it` : 'Done! ✓')
          : p.quiet ? 'Paused' : `Sending ${num(Math.min(p.done + 1, p.total))} of ${num(p.total)}…`;
        const bits = [`${p.label}`, p.sent ? `${num(p.sent)} sent` : '', p.have ? `${num(p.have)} already on the computer` : '',
          p.copies ? `${num(p.copies)} came as smaller JPG or H.264 copies (the cable gets the originals)` : ''].filter(Boolean).join(' · ');
        put(body, p.phase === 'sending' ? el('p', { class: 'step' }, stepText(2)) : null, el('div', { class: p.phase === 'done' ? 'done' : '' }, head),
          el('div', { class: 'bar', style: 'margin-top:10px' }, el('i', { style: `width:${pct}%` })),
          el('p', { class: 'muted' }, bits),
          p.quiet ? el('p', {}, 'The shortcut stopped (the phone may have locked). Tap below to carry on; what already arrived is skipped.') : null,
          p.phase === 'sending' && !p.quiet ? el('p', { class: 'muted' }, 'Keep Shortcuts open and the screen on. You can watch here or on the computer.') : null,
          p.quiet ? el('button', { class: 'big', onclick: run }, 'Carry on sending') : null,
          p.phase === 'done' ? el('button', { class: 'second', onclick: () => { through = p.picked; shown = ''; draw({ ...y, plan: null }); } }, 'Send other years') : null);
        $('years-count').hidden = true;
        return;
      }
      $('years-count').hidden = false;
      if (!y.counts.length) {
        put(body, y.counted ? el('p', {}, 'The shortcut found no photos.') : null);
        return;
      }
      const key = JSON.stringify(y.counts);
      if (key === shown) return;  // don't redraw under the finger
      shown = key;
      $('years-count').textContent = 'Count again';
      const total = () => y.counts.filter((r) => picked.has(r.year)).reduce((a, r) => a + r.count, 0);
      const go = el('button', { class: 'big', disabled: true, onclick: async () => {
        go.disabled = true; go.textContent = 'Getting ready…';
        try {
          await sendYears([...picked]);
        } catch (e) { go.textContent = e.message || 'Something went wrong. Try again.'; go.disabled = false; }
      } }, 'Tick the years to send');
      const upd = () => { const t = total(); go.disabled = !t; go.textContent = t ? `Send ${num(t)} photos and videos` : 'Tick the years to send'; };
      put(body, el('p', {}, 'Your photos by year:'), yearList(y.counts, picked, upd), go,
        el('p', { class: 'muted' }, 'Shortcuts opens and sends them one by one. Photos already on the computer are skipped.'));
      upd();
    }
    poll();
    document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
    return;
  }

  // ---------------------------------------------------------------- Android: a whole folder
  const inp = $('folder');
  if (!('webkitdirectory' in inp)) { $('years-none').hidden = false; return; }
  $('years-folder').hidden = false;
  const MEDIA = /\.(jpe?g|heic|heif|png|gif|webp|dng|mp4|mov|3gp|m4v|webm|avi|mkv)$/i;
  const yearOf = (f) => {
    const m = f.name.match(/(?:^|[^0-9])((?:19|20)\d\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?:[^0-9]|$)/);
    if (m) return Number(m[1]);
    return f.lastModified ? new Date(f.lastModified).getFullYear() : 0;
  };
  inp.addEventListener('change', async () => {
    const all = [...inp.files].filter((f) => MEDIA.test(f.name) && !/(^|\/)\./.test(f.webkitRelativePath || ''));
    inp.value = '';
    const body = $('folder-body');
    if (!all.length) { put(body, el('p', {}, 'No photos or videos in that folder. Try DCIM › Camera.')); return; }
    put(body, el('p', { class: 'muted' }, `Found ${num(all.length)} photos and videos. Checking what the computer already has…`));
    const byYear = new Map();
    all.forEach((f) => { const y = yearOf(f) || 'Date unknown'; if (!byYear.has(y)) byYear.set(y, []); byYear.get(y).push(f); });
    // what's new, a few thousand at a time
    const have = new Set();
    try {
      for (let i = 0; i < all.length; i += 2000) {
        const part = all.slice(i, i + 2000);
        const r = await fetch('check', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(part.map((f) => ({ name: f.name, size: f.size, modified: f.lastModified }))) });
        const d = await r.json();
        (d.files || []).forEach((c, j) => { if (c.have) have.add(part[j]); });
        put(body, el('p', { class: 'muted' }, `Found ${num(all.length)} photos and videos. Checked ${num(Math.min(all.length, i + 2000))}…`));
      }
    } catch (e) { /* the computer skips copies anyway */ }
    const show = () => {
    const rows = [...byYear.entries()].sort((a, b) => (b[0] === 'Date unknown' ? -1 : Number(b[0])) - (a[0] === 'Date unknown' ? -1 : Number(a[0])))
      .map(([year, files]) => { const fresh = files.filter((f) => !have.has(f)); return { year, files: fresh, count: fresh.length, extra: fresh.length ? `${num(fresh.length)} new` + (fresh.length < files.length ? ` · ${num(files.length - fresh.length)} already there` : '') : 'All on the computer' }; });
    const picked = new Set();
    const go = el('button', { class: 'big', disabled: true, onclick: async () => {
      const files = rows.filter((r) => picked.has(r.year)).flatMap((r) => r.files);
      put(body, el('p', { class: 'muted' }, `Sending ${num(files.length)} from ${[...picked].join(', ')}. Progress is at the top.`));
      if (window.ksQueue) await window.ksQueue(files, 'Years ' + [...picked].join(', '), () => {
        queue.forEach((f) => { if (f.state === 'done' || f.state === 'have') have.add(f.file); });
        show();
      });
    } }, 'Tick the years to send');
    const upd = () => { const n = rows.filter((r) => picked.has(r.year)).reduce((a, r) => a + r.count, 0); go.disabled = !n; go.textContent = n ? `Send ${num(n)} photos and videos` : 'Tick the years to send'; };
    put(body, yearList(rows, picked, upd), go);
    };
    show();
  });
})();
</script>
</body></html>
"""

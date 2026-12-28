"""Read dates, camera, GPS and existing tags from photo and video files.

Everything here is read-only: files are opened for reading and never changed.
"""
from __future__ import annotations

import os
import re
import struct
from datetime import datetime, timedelta, timezone

from PIL import Image, ImageOps

try:  # HEIC/HEIF support (iPhone photos) when pi-heif is installed. Not pillow-heif: its files include the GPL
    # encoder x265, which can't be part of this app (docs/open-source.md). Reading only; crop.py saves a JPG.
    from pi_heif import register_heif_opener

    register_heif_opener()
    HEIF_OK = True
except Exception:  # pragma: no cover - optional dependency
    HEIF_OK = False

Image.MAX_IMAGE_PIXELS = 400_000_000  # large panoramas/scans are fine

PHOTO_EXTS = {
    ".jpg", ".jpeg", ".jpe", ".png", ".gif", ".bmp", ".tif", ".tiff", ".webp",
    ".heic", ".heif",
}
VIDEO_EXTS = {
    ".mp4", ".m4v", ".mov", ".avi", ".mpg", ".mpeg", ".wmv", ".3gp", ".3g2", ".mts", ".m2ts", ".mkv", ".webm", ".flv",
    ".vob", ".mod", ".tod", ".dv", ".m2t", ".mpe",  # DVDs and camcorders
}
DOC_EXTS = {
    ".pdf", ".txt", ".rtf", ".doc", ".docx", ".odt", ".xls", ".xlsx", ".ppt", ".pptx", ".md",
    ".ods", ".odp", ".wpd", ".wps", ".pages", ".numbers",
}
BROWSER_DOC_EXTS = {".pdf", ".txt", ".md"}
BROWSER_IMAGE_EXTS = {".jpg", ".jpeg", ".jpe", ".png", ".gif", ".webp", ".bmp"}
BROWSER_VIDEO_EXTS = {".mp4", ".m4v", ".mov", ".webm"}

# the menus of a DVD, and .mod files that are music or a programmer's: named like videos, but nothing anyone filmed
DVD_MENU = re.compile(r"^(video_ts|vts_\d\d_0)\.vob$", re.I)


def not_a_video(abs_path: str) -> bool:
    name = os.path.basename(abs_path)
    if DVD_MENU.match(name):
        return True
    if not name.lower().endswith((".mod", ".tod")):
        return False
    with open(abs_path, "rb") as f:
        head = f.read(4)
    return head != b"\x00\x00\x01\xba" and head[:1] != b"\x47"  # how every camcorder's MPEG file starts


def moi_date(abs_path: str) -> str | None:
    """When a .MOD or .TOD was filmed: the camcorder wrote it in a small .MOI file of the same name."""
    stem = os.path.splitext(abs_path)[0]
    for ext in (".MOI", ".moi"):
        try:
            with open(stem + ext, "rb") as f:
                b = f.read(14)
        except OSError:
            continue
        if len(b) < 12 or b[:2] != b"V6":
            return None
        try:
            return datetime(int.from_bytes(b[6:8], "big"), b[8], b[9], b[10], b[11]).isoformat(timespec="seconds")
        except ValueError:
            return None
    return None


# Where a date came from, best first. Anything at or after "folder" is uncertain.
# "suspect" = a camera date we don't trust: a clock-reset default (1980-01-01) or the date a print was
# scanned/edited. It ranks below a folder date because a folder like "1970s" is usually closer.
# "phone" = the date an imported file had on the phone, for pictures without one of their own (filing.fix_dates)
DATE_SOURCES = ["exif", "xmp", "video", "filename", "claude", "folder", "suspect", "file"]
UNCERTAIN_SOURCES = {"folder", "suspect", "file"}

# Dates cameras fall back to after a battery/clock reset.
CAMERA_DEFAULT_DAYS = {(1970, 1, 1), (1980, 1, 1), (1990, 1, 1), (2000, 1, 1), (2001, 1, 1), (2002, 1, 1),
                       (2003, 1, 1), (2004, 1, 1), (2005, 1, 1)}
SCAN_SOFTWARE = re.compile(
    r"photoshop|lightroom|gimp|paint\.net|picasa|scan|epson|canoscan|hp |hewlett|silverfast|vuescan|"
    r"fujifilm frontier|noritsu|photo ?gallery|acdsee|irfanview|google|snapseed",
    re.I,
)


# Of those, the programs of a scanner or a photo lab: what they write is the day a print was scanned. The others edit photos, and mostly
# keep the date that was in the file.
SCANNER = re.compile(r"scan|epson|hp |hewlett|silverfast|frontier|noritsu", re.I)


def is_camera_default(iso: str) -> bool:
    y, m, d = int(iso[:4]), int(iso[5:7]), int(iso[8:10])
    return (y, m, d) in CAMERA_DEFAULT_DAYS


def kind_for(path: str) -> str | None:
    ext = os.path.splitext(path)[1].lower()
    if ext in PHOTO_EXTS:
        return "photo"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in DOC_EXTS:
        return "document"
    return None


# ---------------------------------------------------------------- dates

_EXIF_DT = re.compile(r"^(\d{4})[:\-](\d{2})[:\-](\d{2})[ T](\d{2}):(\d{2}):(\d{2})")


def parse_exif_datetime(value) -> str | None:
    if not value:
        return None
    if isinstance(value, bytes):
        value = value.decode("ascii", "ignore")
    m = _EXIF_DT.match(str(value).strip())
    if not m:
        return None
    y, mo, d, h, mi, s = (int(x) for x in m.groups())
    if not (1826 <= y <= 2100) or y == 1970 and mo == 1 and d == 1:
        return None
    try:
        return datetime(y, mo, d, h, mi, s).isoformat(timespec="seconds")
    except ValueError:
        return None


# IMG_20090704_153012, 2009-07-04 15.30.12, VID-20090704-WA0001, PXL_20210101_..., 20090704_153012
_FILENAME_DT = re.compile(
    r"(?<!\d)((?:19[7-9]|20[0-4])\d)[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])"
    r"(?:[ _\-T.]?([01]\d|2[0-3])[-_.:]?([0-5]\d)[-_.:]?([0-5]\d))?(?!\d)"
)
_FOLDER_YEAR = re.compile(r"(?<!\d)(19[0-9]\d|20[0-4]\d)(?!\d)")


# "DSC_1959_1024.jpg", a small copy that iPhoto made: photo number 1959, 1024 dots wide. Not October 24, 1959
WIDTH_IN_NAME = re.compile(r"[-_ ]1024(?:x\d{3,4})?(?: ?\(\d+\)| copy)?$", re.I)


def date_from_filename(name: str) -> str | None:
    base = WIDTH_IN_NAME.sub("", os.path.splitext(os.path.basename(name))[0])
    m = _FILENAME_DT.search(base)
    if not m:
        d = named_date(base)  # "07-04-1994.jpg", "July 4 1994 beach.jpg": a whole day, nothing less
        return _iso_day(*d) if d and d[2] else None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    h = int(m.group(4) or 0)
    mi = int(m.group(5) or 0)
    s = int(m.group(6) or 0)
    try:
        return datetime(y, mo, d, h, mi, s).isoformat(timespec="seconds")
    except ValueError:
        return None


_MONTH_NAMES = {m: i for i, m in enumerate(
    "january february march april may june july august september october november december".split(), 1)}
_MONTH_NAMES.update({m[:3]: i for m, i in list(_MONTH_NAMES.items())})
_MONTH_NAMES["sept"] = 9
_MON = r"(?<![a-z])(" + "|".join(sorted(_MONTH_NAMES, key=len, reverse=True)) + r")(?![a-z])\.?"
_Y4 = r"(?<!\d)((?:19\d|20[0-4])\d)"
_YEAR = _Y4 + r"(?![\ds])"  # "1970s" isn't a year
_DAY = r"(?<!\d)(0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?(?![\da-z])"
_S = r"[ ,._-]*"
# (pattern, which group is the year, month and day), the most exact first
_NAMED = [(re.compile(p, re.I), g) for p, g in (
    (_Y4 + r"[-_. ]?(0[1-9]|1[0-2])[-_. ]?(0[1-9]|[12]\d|3[01])(?!\d)", (1, 2, 3)),   # 1994-07-04, 19940704
    (r"(?<!\d)(\d{1,2})[-_./ ](\d{1,2})[-_./ ]((?:19\d|20[0-4])\d)(?!\d)", (3, 1, 2)),     # 7-4-1994
    (_MON + _S + _DAY + _S + _YEAR, (3, 1, 2)),                                             # July 4, 1994
    (_DAY + _S + _MON + _S + _YEAR, (3, 2, 1)),                                             # 4 July 1994
    (_YEAR + _S + _MON + _S + _DAY, (1, 2, 3)),                                             # 1994 July 4
    (_MON + _S + _YEAR, (2, 1, None)),                                                      # July 1994
    (_YEAR + _S + _MON, (1, 2, None)),                                                      # 1994 July
    (_Y4 + r"[-_.](0[1-9]|1[0-2])(?![\d])", (1, 2, None)),                           # 1994-07
    (_YEAR, (1, None, None)),                                                               # 1994
)]
# a date in these names is the day of the download or the scan, not of the photo
_NOT_TAKEN = re.compile(r"download|scan|backup|back up|upload|import|export|transfer|copied|restored", re.I)


_YEARS = re.compile(r"(?<!\d)(?:19|20)\d\d ?(?:-|–|to) ?(?:19|20)\d\d(?!\d)")  # "1994-1996"


def named_date(name: str) -> tuple[int, int | None, int | None] | None:
    """The date someone wrote in a name: (year, month, day), without the parts it doesn't say. "1994-07 Lake" is
    (1994, 7, None). None: no date, or a name that says when it was downloaded or scanned."""
    if _NOT_TAKEN.search(name) or _YEARS.search(name):
        return None
    for rx, (yi, mi, di) in _NAMED:
        for m in rx.finditer(name):
            y = int(m.group(yi))
            mo, d = (m.group(i) if i else None for i in (mi, di))
            mo = _MONTH_NAMES.get(mo.lower()) or int(mo) if mo else None
            d = int(d) if d else None
            if mo and d and mo > 12 >= d:  # 25-12-1994 is the 25th of December
                mo, d = d, mo
            try:
                datetime(y, mo or 1, d or 1)
            except ValueError:
                continue
            return y, mo, d
    return None


def _iso_day(y: int, m: int | None, d: int | None) -> str:
    return datetime(y, m or 1, d or 1).isoformat(timespec="seconds")


# "2020-3-9 PC Data": the day a computer was copied, not the day of any photo in it
WRAPPER = re.compile(r"(?i)\b(?:pc|computer|laptop|desktop|drive|disk|hdd|ssd|usb|data)\b[\s\-_]*(?:data|files?|backup|copy|dump|contents?)\b|\bback[\s-]?ups?\b")
_DECADE = re.compile(r"(?<!\d)(?:19|20)\d0'?s\b", re.I)
_DOUBT = re.compile(r"(?i)(?<![a-z])(?:maybe|perhaps|circa|or so|approx[a-z]*)(?![a-z])|\?")


def vague_date(name: str) -> str | None:
    """What a folder's name says about when, when that isn't one date: "1970-1980" as it was written, "Maybe 2008" for
    "2008 - Maybe - Lake", "1970s". None: it says a date, or nothing."""
    if WRAPPER.search(name) or (_NOT_TAKEN.search(name) and not _YEARS.search(name)):
        return None  # (nobody scans for ten years: "Scans 1970-1980" is about the photos)
    m = _YEARS.search(name)
    said = m.group(0) if m else None
    if not said:
        m = _DECADE.search(name)
        said = m.group(0) if m else None
    if _DOUBT.search(name):
        m = None if said else _FOLDER_YEAR.search(name)
        said = said or (m.group(1) if m else None)
        return f"Maybe {said}" if said else None
    return said


def vague_folder(rel_folder: str) -> tuple[str, str] | None:
    """(what it says, the folder's name) of the nearest folder that says when, if that isn't one date."""
    for part in reversed([p for p in re.split(r"[\\/]", rel_folder) if p]):
        said = vague_date(part)
        if said:
            return said, part
        if WRAPPER.search(part) or _FOLDER_YEAR.search(part):
            return None
    return None


def folder_date(rel_folder: str) -> tuple[int, int | None, int | None] | None:
    """The date the nearest folder with one says a photo is from. None too when that folder is about a download or scan."""
    for part in reversed([p for p in re.split(r"[\\/]", rel_folder) if p]):
        if WRAPPER.search(part):
            return None
        if _DOUBT.search(part) and _FOLDER_YEAR.search(part):
            return None  # "2008 - Maybe - Lake": they weren't sure, so the app isn't either
        d = named_date(part)
        if d:
            return d
        if _NOT_TAKEN.search(part) and _FOLDER_YEAR.search(part):
            return None
    return None


def date_from_folder(rel_folder: str) -> str | None:
    """A date hint from folder names, also from names that may give the day of a download, so it is 'uncertain'."""
    d = folder_date(rel_folder)
    if d:
        return _iso_day(*d)
    parts = [p for p in re.split(r"[\\/]", rel_folder) if p]
    for part in reversed(parts):
        if WRAPPER.search(part):
            break
        m = _FILENAME_DT.search(part)
        if m:
            try:
                return _iso_day(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                pass
        m = _FOLDER_YEAR.search(part)
        if m:
            return _iso_day(int(m.group(1)), None, None)
    return None


# ---------------------------------------------------------------- XMP

_XMP_START = b"<x:xmpmeta"
_XMP_END = b"</x:xmpmeta>"
_BAG = {
    "dc_subject": re.compile(r"<dc:subject>(.*?)</dc:subject>", re.S),
    "hier": re.compile(r"<lr:hierarchicalSubject>(.*?)</lr:hierarchicalSubject>", re.S),
    "digikam": re.compile(r"<digiKam:TagsList>(.*?)</digiKam:TagsList>", re.S),
    "msphoto": re.compile(r"<MicrosoftPhoto:LastKeywordXMP>(.*?)</MicrosoftPhoto:LastKeywordXMP>", re.S),
}
_LI = re.compile(r"<rdf:li[^>]*>(.*?)</rdf:li>", re.S)
_REGION_NAME = re.compile(r"mwg-rs:Name\s*=\s*\"([^\"]+)\"|<mwg-rs:Name>([^<]+)</mwg-rs:Name>")
_MP_PERSON = re.compile(r"MPReg:PersonDisplayName\s*=\s*\"([^\"]+)\"|<MPReg:PersonDisplayName>([^<]+)</MPReg:PersonDisplayName>")
_XMP_DATE = re.compile(
    r"(?:exif:DateTimeOriginal|photoshop:DateCreated|xmp:CreateDate)\s*(?:=\s*\"([^\"]+)\"|>([^<]+)<)"
)


def _unescape(s: str) -> str:
    return (
        s.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
        .replace("&apos;", "'").replace("&amp;", "&").strip()
    )


def find_xmp(data: bytes) -> str | None:
    i = data.find(_XMP_START)
    if i < 0:
        return None
    j = data.find(_XMP_END, i)
    if j < 0:
        return None
    return data[i : j + len(_XMP_END)].decode("utf-8", "replace")


# Top-level keyword groups we understand in hierarchical tags.
KNOWN_GROUPS = {
    "people": "People", "person": "People", "persons": "People", "faces": "People",
    "places": "Places", "place": "Places", "location": "Places", "locations": "Places",
    "events": "Events", "event": "Events",
    "occasions": "Events", "occasion": "Events",  # one kind now (tagkinds.py)
    "activities": "Activities", "activity": "Activities",
    "things": "Things", "objects": "Things",
    "setting": "Setting", "settings": "Setting", "scenes": "Setting",
}


def parse_xmp_tags(xmp: str) -> list[tuple[str, str]]:
    """Return (group, name) pairs from an XMP packet."""
    tags: set[tuple[str, str]] = set()
    hier_leaves: set[str] = set()
    for key in ("hier", "digikam", "msphoto"):
        for block in _BAG[key].findall(xmp):
            for raw in _LI.findall(block):
                val = _unescape(raw)
                sep = "|" if key == "hier" else "/"
                parts = [p.strip() for p in val.replace("|", "/").split("/") if p.strip()] if sep else [val]
                if not parts:
                    continue
                group = KNOWN_GROUPS.get(parts[0].lower())
                if group and len(parts) > 1:
                    tags.add((group, "/".join(parts[1:])))
                    hier_leaves.add(parts[-1].lower())
                elif len(parts) > 1:
                    tags.add(("Keywords", "/".join(parts)))
                    hier_leaves.add(parts[-1].lower())
    for block in _BAG["dc_subject"].findall(xmp):
        for raw in _LI.findall(block):
            val = _unescape(raw)
            if val and val.lower() not in hier_leaves:
                tags.add(("Keywords", val))
    for rx in (_REGION_NAME, _MP_PERSON):
        for a, b in rx.findall(xmp):
            name = _unescape(a or b)
            if name:
                tags.add(("People", name))
    return sorted(tags)


def parse_xmp_date(xmp: str) -> str | None:
    for a, b in _XMP_DATE.findall(xmp):
        val = (a or b).strip()
        dt = parse_exif_datetime(val.replace("T", " ")[:19]) if len(val) >= 19 else None
        if not dt and re.match(r"^\d{4}-\d{2}-\d{2}$", val):
            dt = val + "T00:00:00"
        if dt:
            return dt
    return None


def read_sidecar_xmp(abs_path: str) -> str | None:
    base, _ = os.path.splitext(abs_path)
    for cand in (abs_path + ".xmp", base + ".xmp", abs_path + ".XMP", base + ".XMP"):
        if os.path.isfile(cand):
            try:
                with open(cand, "rb") as f:
                    return find_xmp(f.read(4_000_000))
            except OSError:
                return None
    return None


# ---------------------------------------------------------------- GPS


def _ratio(v) -> float:
    try:
        return float(v)
    except Exception:
        try:
            return v[0] / v[1]
        except Exception:
            return 0.0


def _dms(vals, ref) -> float | None:
    try:
        d, m, s = (_ratio(x) for x in vals)
    except Exception:
        return None
    out = d + m / 60 + s / 3600
    if ref in ("S", "W", b"S", b"W"):
        out = -out
    return out


# ---------------------------------------------------------------- other dates inside a photo


def _from_exif(exif, info: dict, candidates: dict) -> str | None:
    """Date, camera and place from a photo's EXIF block. Returns why its date is in doubt (`embedded`), or None."""
    doubt = None
    info["camera_make"] = (str(exif.get(271) or "").strip("\x00 ") or None)
    info["camera_model"] = (str(exif.get(272) or "").strip("\x00 ") or None)
    info["orientation"] = exif.get(274)
    sub = exif.get_ifd(0x8769)
    dt = next((d for d in map(parse_exif_datetime, (sub.get(36867), sub.get(36868), exif.get(306))) if d), None)
    software = str(exif.get(305) or "")
    if dt:
        no_camera = not info["camera_make"] and not info["camera_model"]
        if is_camera_default(dt):
            candidates["suspect"], doubt = dt, "clock"  # clock was reset
        elif no_camera and (SCAN_SOFTWARE.search(software) or not parse_exif_datetime(sub.get(36867))):
            candidates["suspect"] = dt  # scanned print / edited copy: date is the scan date
            doubt = "scan" if SCANNER.search(software) else "edit"
        else:
            candidates["exif"] = dt
    gps = exif.get_ifd(0x8825)
    if gps and 2 in gps and 4 in gps:
        lat = _dms(gps[2], gps.get(1))
        lon = _dms(gps[4], gps.get(3))
        if lat is not None and lon is not None and (abs(lat) > 1e-6 or abs(lon) > 1e-6):
            info["lat"], info["lon"] = round(lat, 6), round(lon, 6)
    return doubt


def _raw_exif(abs_path: str):
    """The EXIF block of a photo the reader can't open (a newer kind of iPhone photo): its date is readable all the same."""
    with open(abs_path, "rb") as f:
        data = f.read(64_000_000)
    at = -1
    while (at := data.find(b"Exif\x00\x00", at + 1)) >= 0:
        if data[at + 6:at + 10] in (b"II*\x00", b"MM\x00*"):
            exif = Image.Exif()
            exif.load(data[at:at + 200_000])
            return exif
    return None


def _iptc_date(img) -> str | None:
    """The day a photo was taken, as older photo programs wrote it (IPTC)."""
    from PIL import IptcImagePlugin

    try:
        d = (IptcImagePlugin.getiptcinfo(img) or {}).get((2, 55))
        d = (d[0] if isinstance(d, list) else d or b"").decode("ascii", "ignore")
        return parse_exif_datetime(f"{d[:4]}:{d[4:6]}:{d[6:8]} 00:00:00") if re.fullmatch(r"\d{8}", d) else None
    except Exception:  # noqa: BLE001 - a damaged block says nothing
        return None


# ---------------------------------------------------------------- video


def _atoms(b: bytes, at: int = 0, end: int | None = None):
    """(name, start, end) of what is in each part of an MP4/MOV block."""
    end = len(b) if end is None else end
    while at + 8 <= end:
        size, typ = struct.unpack_from(">I4s", b, at)
        if size < 8 or at + size > end:
            return
        yield typ, at + 8, at + size
        at += size


def _day_and_time(raw: bytes) -> str | None:
    """"2014-06-02T10:00:00-0500" as the clock said where it was filmed. A year alone isn't a date."""
    s = raw.decode("utf-8", "ignore").strip("\x00 ")
    return parse_exif_datetime(s[:19]) or (parse_exif_datetime(s + " 00:00:00") if len(s) == 10 else None)


def _filmed(meta: bytes) -> str | None:
    """The date in a 'meta' block's com.apple.quicktime.creationdate."""
    parts = {t: (a, z) for t, a, z in _atoms(meta)} or {t: (a, z) for t, a, z in _atoms(meta, 4)}
    if b"keys" not in parts or b"ilst" not in parts:
        parts = {t: (a, z) for t, a, z in _atoms(meta, 4)}
    if b"keys" not in parts or b"ilst" not in parts:
        return None
    a, z = parts[b"keys"]
    names = [meta[x:y] for _, x, y in _atoms(meta, a + 8, z)]
    for n, x, y in _atoms(meta, *parts[b"ilst"]):
        i = int.from_bytes(n, "big")
        if 1 <= i <= len(names) and names[i - 1] == b"com.apple.quicktime.creationdate":
            for t, u, v in _atoms(meta, x, y):
                if t == b"data":
                    return _day_and_time(meta[u + 8:v])
    return None


def quicktime_date(path: str) -> str | None:
    """When an iPhone filmed this. The other date in the file (`mp4_creation_time`) becomes the day of the export when a video is
    trimmed, shared or saved again; this one stays."""
    try:
        with open(path, "rb") as f:
            total = os.fstat(f.fileno()).st_size

            def find(want: bytes, pos: int, end: int):
                while pos + 8 <= end:
                    f.seek(pos)
                    size, typ = struct.unpack(">I4s", f.read(8))
                    head = 8
                    if size == 1:
                        size, head = struct.unpack(">Q", f.read(8))[0], 16
                    elif size == 0:
                        size = end - pos
                    if size < head:
                        return
                    if typ == want:
                        yield pos + head, min(pos + size, end)
                    pos += size

            for a, z in find(b"moov", 0, total):
                # an iPhone puts it straight into "moov", other programs one level down
                for x, y in [*find(b"meta", a, z), *(m for u, v in find(b"udta", a, z) for m in find(b"meta", u, v))]:
                    f.seek(x)
                    d = _filmed(f.read(min(y - x, 4_000_000)))
                    if d:
                        return d
    except (OSError, struct.error):
        pass
    return None


_MAC_EPOCH = datetime(1904, 1, 1, tzinfo=timezone.utc)


def mp4_creation_time(path: str) -> str | None:
    """Read the creation time from an MP4/MOV 'mvhd' atom without loading the file."""
    try:
        with open(path, "rb") as f:
            size_total = os.fstat(f.fileno()).st_size
            pos = 0
            while pos < size_total:
                f.seek(pos)
                hdr = f.read(8)
                if len(hdr) < 8:
                    return None
                size, typ = struct.unpack(">I4s", hdr)
                header = 8
                if size == 1:
                    size = struct.unpack(">Q", f.read(8))[0]
                    header = 16
                elif size == 0:
                    size = size_total - pos
                if typ == b"moov":
                    return _find_mvhd(f, pos + header, pos + size)
                if size < header:
                    return None
                pos += size
    except OSError:
        return None
    return None


def _find_mvhd(f, start: int, end: int) -> str | None:
    pos = start
    while pos < end:
        f.seek(pos)
        hdr = f.read(8)
        if len(hdr) < 8:
            return None
        size, typ = struct.unpack(">I4s", hdr)
        if size < 8:
            return None
        if typ == b"mvhd":
            version = f.read(1)[0]
            f.read(3)
            if version == 1:
                secs = struct.unpack(">Q", f.read(8))[0]
            else:
                secs = struct.unpack(">I", f.read(4))[0]
            if secs <= 0:
                return None
            dt = _MAC_EPOCH + timedelta(seconds=secs)
            if dt.year < 1980 or dt.year > 2100:
                return None
            return dt.replace(tzinfo=None).isoformat(timespec="seconds")
        pos += size
    return None


def mp4_duration_ms(path: str) -> int | None:
    """How long an MP4/MOV runs, from its 'mvhd' atom (a few small reads, the video itself isn't loaded)."""
    try:
        with open(path, "rb") as f:
            size_total = os.fstat(f.fileno()).st_size
            pos = 0
            while pos + 8 <= size_total:
                f.seek(pos)
                size, typ = struct.unpack(">I4s", f.read(8))
                header = 8
                if size == 1:
                    size = struct.unpack(">Q", f.read(8))[0]
                    header = 16
                elif size == 0:
                    size = size_total - pos
                if size < header:
                    return None
                if typ == b"moov":
                    inner, end = pos + header, pos + size
                    while inner + 8 <= end:
                        f.seek(inner)
                        isize, ityp = struct.unpack(">I4s", f.read(8))
                        if isize < 8:
                            return None
                        if ityp == b"mvhd":
                            version = f.read(4)[0]
                            if version == 1:
                                f.read(16)
                                scale, dur = struct.unpack(">IQ", f.read(12))
                            else:
                                f.read(8)
                                scale, dur = struct.unpack(">II", f.read(8))
                            if not scale or dur in (0, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
                                return None
                            return int(dur * 1000 / scale)
                        inner += isize
                    return None
                pos += size
    except (OSError, struct.error, IndexError):
        return None
    return None


# ---------------------------------------------------------------- main entry


def read_metadata(abs_path: str, rel_path: str) -> dict:
    """Collect everything we can learn about one file without changing it."""
    # by the name it will have: an import reads a file while it still has a made-up one without an ending
    kind = kind_for(rel_path) or kind_for(abs_path)
    info: dict = {
        "kind": kind,
        "width": None,
        "height": None,
        "taken_at": None,
        "date_source": None,
        "camera_make": None,
        "camera_model": None,
        "lat": None,
        "lon": None,
        "orientation": None,
        "tags": [],
        "shot_note": None,  # the phone says it's a screenshot (screenshots.py)
        "embedded": None,   # (date, source, doubt) the file itself carries, whatever its name and folder say. doubt: "clock" (it was
                            # reset), "scan" or "edit" (may be the day it was scanned or edited), None: sure
        "error": None,
    }
    candidates: dict[str, str] = {}
    xmp = comment = doubt = None

    if kind == "photo":
        try:
            with Image.open(abs_path) as img:
                info["width"], info["height"] = img.size
                exif = img.getexif()
                if exif:
                    doubt = _from_exif(exif, info, candidates)
                    if info["orientation"] in (5, 6, 7, 8):
                        info["width"], info["height"] = info["height"], info["width"]
                    comment = exif.get_ifd(0x8769).get(37510)
                raw_xmp = img.info.get("xmp") or img.info.get("XML:com.adobe.xmp")
                if raw_xmp:
                    xmp = raw_xmp.decode("utf-8", "replace") if isinstance(raw_xmp, bytes) else str(raw_xmp)
                if "exif" not in candidates and (dt := _iptc_date(img)):
                    candidates["xmp"] = dt
        except Exception as e:  # unreadable/damaged file
            info["error"] = f"{type(e).__name__}: {e}"[:200]
            if not candidates:
                try:
                    exif = _raw_exif(abs_path)
                    doubt = _from_exif(exif, info, candidates) if exif else None
                except Exception:  # noqa: BLE001 - nothing to be learned from it
                    pass
        if xmp is None:
            try:
                with open(abs_path, "rb") as f:
                    xmp = find_xmp(f.read(2_000_000))
            except OSError:
                pass
        if not info["error"]:
            from .screenshots import note_in

            info["shot_note"] = int(note_in(comment, xmp))
    elif kind == "video":
        dt = None
        if (rel_path if kind_for(rel_path) else abs_path).lower().endswith((".mp4", ".m4v", ".mov", ".3gp", ".3g2")):
            dt = quicktime_date(abs_path) or mp4_creation_time(abs_path)
        if abs_path.lower().endswith((".mod", ".tod")):
            dt = moi_date(abs_path)
            if dt and is_camera_default(dt):  # its clock was never set
                candidates["suspect"], dt, doubt = dt, None, "clock"
        if dt:
            candidates["video"] = dt

    side = read_sidecar_xmp(abs_path)
    for packet in (xmp, side):
        if packet:
            info["tags"].extend(parse_xmp_tags(packet))
            dt = parse_xmp_date(packet)
            if dt and "xmp" not in candidates:
                candidates["xmp"] = dt

    fn = date_from_filename(rel_path)
    if fn:
        candidates["filename"] = fn
    folder_dt = date_from_folder(os.path.dirname(rel_path))
    if folder_dt:
        candidates["folder"] = folder_dt
    try:
        mtime = os.path.getmtime(abs_path)
        candidates["file"] = datetime.fromtimestamp(mtime).isoformat(timespec="seconds")
    except OSError:
        pass

    # a camera whose clock ran ahead: nobody took a photo in 2099 (two days' leeway for time zones)
    latest = (datetime.now() + timedelta(days=2)).isoformat(timespec="seconds")
    candidates = {k: v for k, v in candidates.items() if v <= latest}
    for src in ("exif", "xmp", "video", "suspect"):
        if src in candidates:
            info["embedded"] = (candidates[src], src, doubt if src == "suspect" else None)
            break
    for src in DATE_SOURCES:
        if src in candidates:
            info["taken_at"], info["date_source"] = candidates[src], src
            break
    info["tags"] = sorted(set(info["tags"]))
    return info


def make_thumbnail(abs_path: str, out_path: str, size: int = 512) -> bool:
    """Write a small JPEG preview. Returns False if the image can't be read."""
    try:
        with Image.open(abs_path) as img:
            try:
                # JPEGs decode at 1/2, 1/4 or 1/8 size for free; the smallest that is still at least `size`
                # is plenty for a LANCZOS reduce to `size`, and twice as fast as decoding at 2x
                img.draft("RGB", (size, size))
            except Exception:
                pass
            img = ImageOps.exif_transpose(img)
            if img.mode not in ("RGB", "L"):
                bg = Image.new("RGB", img.size, (255, 255, 255))
                try:
                    bg.paste(img, mask=img.convert("RGBA").split()[-1])
                    img = bg
                except Exception:
                    img = img.convert("RGB")
            img.thumbnail((size, size), Image.Resampling.LANCZOS)
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            img.convert("RGB").save(out_path, "JPEG", quality=82, optimize=True)
        return True
    except Exception:
        return False


def render_jpeg(abs_path: str, max_side: int = 2400) -> bytes | None:
    """For formats a browser can't show (HEIC, TIFF), render a JPEG preview in memory."""
    import io

    try:
        with Image.open(abs_path) as img:
            img = ImageOps.exif_transpose(img).convert("RGB")
            img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=88)
            return buf.getvalue()
    except Exception:
        return None

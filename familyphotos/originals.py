"""Did an iPhone send its originals, or the smaller copies its photo picker makes?

The picker converts HEIC photos to JPG and HEVC videos to H.264 unless Options › Current is chosen, and a web page
can neither set that option nor read it. What arrives does give it away: iPhones from the 7 on (iOS 11 and later)
save HEIC and HEVC unless Settings › Camera › Formats says Most Compatible, so a JPG or H.264 file that such a
phone's own camera signed is most likely a copy. "Most likely" is the limit: with Most Compatible the original is a
JPG too, so the family can always say "send them anyway". Files that don't say (screenshots, saved pictures,
other cameras) are never called copies.
"""
from __future__ import annotations

import io
import os
import re

from PIL import Image

PHOTO_HEAD = 256 * 1024          # EXIF sits at the start of a JPG
MOOV_MAX = 8 * 1024 * 1024       # the part of a video that says how it was made (codec, camera)

HEIC_BRANDS = (b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1")
HEVC = (b"hvc1", b"hev1", b"dvh1", b"dvhe")
PRORES = (b"apch", b"apcn", b"apcs", b"apco", b"ap4h", b"ap4x")


def saves_heic(model: str, software: str) -> bool:
    """Is this an iPhone whose camera saves HEIC/HEVC by default (iPhone 7 or later, iOS 11 or later)?"""
    v = re.match(r"(\d+)\.\d", software or "")
    if not v or int(v.group(1)) < 11:
        return False
    m = re.match(r"iPhone\s+(\S.*)", (model or "").strip())
    if not m:
        return False
    n = re.match(r"\d+", m.group(1))
    if n:
        return int(n.group()) >= 7
    # iPhone X, XR, XS, Air, SE (2nd generation) on; the first SE is plain "iPhone SE"
    return m.group(1).strip() != "SE"


def _video(data: bytes) -> str:
    if any(c in data for c in HEVC + PRORES):
        return "original"
    if b"avc1" not in data:
        return "unknown"
    model = re.search(rb"iPhone [ -~]{1,40}", data)
    # QuickTime metadata values: a "data" box, type 1 (text), 4 bytes of locale, then the text
    soft = re.search(rb"data\x00\x00\x00\x01.{4}(\d{1,2}\.\d[\d.]*)", data, re.S)
    if model and soft and saves_heic(model.group().decode("ascii"), soft.group(1).decode("ascii")):
        return "copy"
    return "unknown"


def looks(data: bytes) -> str:
    """"original", "copy" (most likely) or "unknown", from a photo's first bytes or a video's moov box."""
    if data[4:8] == b"ftyp" and data[8:12] in HEIC_BRANDS:
        return "original"
    if data[4:8] == b"moov":
        return _video(data)
    if data[:3] == b"\xff\xd8\xff":
        try:
            with Image.open(io.BytesIO(data)) as img:
                exif = img.getexif()
                make, model, soft = (str(exif.get(k) or "").strip("\x00 ") for k in (271, 272, 305))
        except Exception:  # noqa: BLE001 - damaged or cut short: it doesn't say
            return "unknown"
        return "copy" if make == "Apple" and saves_heic(model, soft) else "unknown"
    return "unknown"


def looks_file(path: str) -> str:
    """The same for a file on the drive (read only)."""
    try:
        with open(path, "rb") as f:
            head = f.read(PHOTO_HEAD)
            if head[4:8] != b"ftyp" or head[8:12] in HEIC_BRANDS:
                return looks(head)
            pos, end = 0, os.fstat(f.fileno()).st_size
            while pos + 8 <= end:  # walk the top-level boxes to the one that describes the video
                f.seek(pos)
                h = f.read(16)
                size = int.from_bytes(h[:4], "big")
                if size == 1:
                    size = int.from_bytes(h[8:16], "big")
                if h[4:8] == b"moov":
                    f.seek(pos)
                    return looks(f.read(min(size or MOOV_MAX, MOOV_MAX)))
                if size < 8:
                    break
                pos += size
    except OSError:
        pass
    return "unknown"

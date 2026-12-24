"""A made-up drive as it really looks after twenty years: events in folder names, work next to family, saved web pages, discs,
the same photo in three places, and names no program expects. Nothing in it comes from a real family."""
from __future__ import annotations

import hashlib
import os
import random

from familyphotos import drives

from .sample_drive import _img


def _put(root: str, rel: str, data: bytes) -> None:
    p = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)


def build(root: str) -> str:
    def img(rel, color, date=None):
        _img(os.path.join(root, *rel.split("/")), color, size=(320, 240), exif_date=date)

    # family: the event is only in the folder's name
    img("Archive 2020/Pictures/2009 Garden Party/DSC0001.jpg", (10, 90, 60), "2009:06:06 10:00:00")
    img("Archive 2020/Pictures/2009 Garden Party/DSC0002.jpg", (20, 90, 60), "2009:06:06 11:00:00")
    _put(root, "Archive 2020/Pictures/2009 Garden Party/DSC0002.xmp", b"<x/>")
    img("Archive 2020/Pictures/2009-08-02 Boat, day 2/DSC0001.jpg", (30, 90, 160), "2009:08:02 10:00:00")
    img("Archive 2020/Pictures/2012-05-05 5-5-2012/IMG_0001.jpg", (40, 90, 160), "2012:05:05 10:00:00")
    img("Archive 2020/Pictures/Grandma's 80th (scanned)/scan 1.jpg", (50, 90, 160))
    img("Archive 2020/Pictures/Été à Zürich/Übung.jpg", (60, 90, 160), "2013:07:01 09:00:00")
    # the same file in two places, under two names
    img("Archive 2020/Kids/For the calendar/best.jpg", (70, 10, 160), "2009:06:06 12:00:00")
    with open(os.path.join(root, "Archive 2020", "Kids", "For the calendar", "best.jpg"), "rb") as f:
        _put(root, "Archive 2020/Pictures/2009 Garden Party/DSC0003.jpg", f.read())
    # an iPhone Live Photo and a camera's raw file
    img("Archive 2020/Phone/IMG_7.jpg", (80, 10, 160), "2019:01:02 12:00:00")
    _put(root, "Archive 2020/Phone/IMG_7.AAE", b"<plist/>")
    img("Archive 2020/Camera/P100.jpg", (90, 10, 160), "2008:03:02 12:00:00")
    _put(root, "Archive 2020/Camera/P100.nef", b"raw" * 900)
    _put(root, "Archive 2020/Camera/P100.nrw", b"nrw" * 900)
    _put(root, "Archive 2020/Camera/._P100.jpg", b"mac" * 1400)
    # work: photos that belong to a report, a saved web page, a program, a disc
    img("Archive 2020/Acme Radio/Site survey/tower.jpg", (100, 100, 100), "2014:03:03 09:00:00")
    _put(root, "Archive 2020/Acme Radio/Site survey/Report rev B.docx", b"PK" + b"r" * 500)
    _put(root, "Archive 2020/Acme Radio/Site survey/~$Report rev B.docx", b"lock")
    img("Archive 2020/Acme Radio/Manual/images/fig1.jpg", (110, 100, 100), "2014:03:04 09:00:00")
    _put(root, "Archive 2020/Acme Radio/Manual/index.html", b"<img src=images/fig1.jpg>")
    img("Archive 2020/Saved pages/News_files/photo.jpg", (120, 100, 100), "2014:03:05 09:00:00")
    img("Archive 2020/Discs/Tour/VIDEO_TS/cover.jpg", (130, 100, 100), "2014:03:06 09:00:00")
    _put(root, "Archive 2020/Discs/Tour/VIDEO_TS/VTS_01_1.VOB", b"vob" * 800)
    img("Archive 2020/Old Mac/iPhoto Library.photolibrary/Masters/2010/01.jpg", (140, 100, 100), "2010:03:06 09:00:00")
    # paperwork, and files no program here knows
    _put(root, "Archive 2020/Tax/2011/return.pdf", b"%PDF-1.4 x")
    _put(root, "Archive 2020/Tax/2011/no extension", b"?")
    _put(root, "Archive 2020/Mail/old.pst", b"!BDN" + b"m" * 3000)
    _put(root, "Archive 2020/empty file.txt", b"")
    _put(root, "Archive 2020/Pictures/2009 Garden Party/Thumbs.db", b"t" * 100)
    os.makedirs(os.path.join(root, "Archive 2020", "Empty folder"), exist_ok=True)
    # someone's file is where a sorted photo would go
    _put(root, "Photos/2009/June/DSC0001.jpg", b"somebody else's file")
    return root


WORDS = ["Lake", "2009", "2009-06-06", "Party videos", "Misc", "Été", "New folder", "O'Brien & co", "100CANON", "Work", "a.b", "Photos", "(1)", "#5", "50%"]


def scramble(root: str, seed: int, files: int = 28) -> str:
    """A random tree: the same few names over and over in different folders, documents and sidecars strewn about."""
    r = random.Random(seed)
    for n in range(files):
        folder = "/".join(r.choice(WORDS) for _ in range(r.randint(0, 3)))
        name = r.choice(["IMG_1", "img_2", "DSC (2)", "2009-06-06 cake", "x_y%", "photo"])
        kind = r.random()
        rel = f"{folder}/{name}".strip("/")
        if os.path.isdir(os.path.join(root, *(rel + ".jpg").split("/"))) or os.path.exists(os.path.join(root, *(rel + ".jpg").split("/"))):
            rel += f" {n}"
        if kind < 0.7:
            date = f"{r.choice([1998, 2009, 2010])}:0{r.randint(1, 9)}:1{r.randint(0, 9)} 10:00:00" if r.random() < 0.75 else None
            _img(os.path.join(root, *(rel + ".jpg").split("/")), (n * 7 % 255, seed * 31 % 255, 90), size=(320, 240), exif_date=date)
            if r.random() < 0.3:
                _put(root, rel + r.choice([".xmp", ".jpg.xmp", ".AAE", ".cr2"]), b"s%d" % n)
        else:
            _put(root, rel + r.choice([".docx", ".txt", ".html", ".zip", ".dll", ""]), b"d%d" % n)
    return root


def fingerprint(root: str) -> dict[str, str]:
    """Every file outside the library folder with the fingerprint of all its bytes, and every folder."""
    out = {}
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x != drives.LIB_DIR]
        rel = os.path.relpath(d, root).replace(os.sep, "/")
        out[rel + "/"] = ""
        for f in files:
            with open(os.path.join(d, f), "rb") as fh:
                out[f"{rel}/{f}"] = hashlib.sha1(fh.read()).hexdigest()
    return out


def files_only(fp: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in fp.items() if not k.endswith("/")}

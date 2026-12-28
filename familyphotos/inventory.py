"""Import full-file SHA1 hashes from the survey's inventory.csv into the catalog.

The survey (survey.ps1) writes one row per file with its full Windows path, size and, for files it
hashed, a SHA1. Rows are matched to catalog entries by path relative to the drive root and size,
so it works whatever letter the drive had when the survey ran.
"""
from __future__ import annotations

import csv
import re

from .catalog import Library

_DRIVE = re.compile(r"^(?:[A-Za-z]:[\\/]+|\\\\[^\\]+\\[^\\]+\\)")


def rel_from_windows(path: str) -> str:
    return _DRIVE.sub("", path or "").replace("\\", "/").strip("/")


def import_inventory(lib: Library, csv_path: str) -> dict:
    c = lib.conn()
    known = {r["path"].lower(): (r["id"], r["size"]) for r in c.execute("SELECT id, path, size FROM photos")}
    report = {"rows": 0, "with_sha1": 0, "matched": 0, "size_mismatch": 0, "not_in_catalog": 0}
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        cols = {k.lower(): k for k in (reader.fieldnames or [])}
        pcol, scol, hcol = cols.get("path"), cols.get("size"), cols.get("sha1")
        if not pcol or not hcol:
            raise ValueError("That file isn't a list Hand-Down Drive can read (it needs Path and Sha1 columns).")
        for row in reader:
            report["rows"] += 1
            sha = (row.get(hcol) or "").strip().lower()
            if not re.fullmatch(r"[0-9a-f]{40}", sha):
                continue
            report["with_sha1"] += 1
            hit = known.get(rel_from_windows(row.get(pcol, "")).lower())
            if not hit:
                report["not_in_catalog"] += 1
                continue
            try:
                size = int(float(row.get(scol) or -1)) if scol else hit[1]
            except ValueError:
                size = hit[1]
            if hit[1] is not None and size != hit[1]:
                report["size_mismatch"] += 1  # file changed since the survey
                continue
            c.execute("UPDATE photos SET sha1=? WHERE id=? AND sha1 IS NULL", (sha, hit[0]))
            report["matched"] += 1
    c.commit()
    return report


def candidate_files(lib: Library) -> list[str]:
    """Places a drive survey's inventory.csv is usually found."""
    import os

    home = os.path.expanduser("~")
    cands = [
        os.path.join(lib.lib_dir, "inventory.csv"),
        os.path.join(lib.drive_root, "inventory.csv"),
        os.path.join(home, "Documents", "PhotoCatalog", "survey-output", "inventory.csv"),
        os.path.join(home, "Documents", "PhotoCatalog", "inventory.csv"),
    ]
    return [p for p in cands if os.path.isfile(p)]


def auto_import(lib: Library) -> dict | None:
    """After a scan, pick up a survey inventory if one is lying around. Only sets fingerprints."""
    for p in candidate_files(lib):
        try:
            r = import_inventory(lib, p)
        except (OSError, ValueError, csv.Error):
            continue
        if r["matched"]:
            r["file"] = p
            return r
    return None

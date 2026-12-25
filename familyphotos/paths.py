"""Small helpers for app folders and JSON files."""
from __future__ import annotations

import json
import os
import sys
import tempfile


def app_data_dir() -> str:
    override = os.environ.get("FAMILYPHOTOS_DATA")
    if override:
        base = override
    elif sys.platform == "win32":
        base = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "FamilyPhotos")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support/FamilyPhotos")
    else:
        base = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "FamilyPhotos")
    os.makedirs(base, exist_ok=True)
    return base


def web_dir() -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    cand = os.path.join(base, "web")
    if os.path.isdir(cand):
        return cand
    return os.path.join(base, "familyphotos", "web")


def read_json(path: str, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path: str, data) -> None:
    """Write atomically so a pulled-out drive never leaves a half-written file."""
    from . import platforms

    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            platforms.to_drive(f.fileno())  # or the new name can be there after a cut without what is in it
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def settings() -> dict:
    return read_json(os.path.join(app_data_dir(), "settings.json"), {}) or {}


def save_settings(s: dict) -> None:
    write_json(os.path.join(app_data_dir(), "settings.json"), s)

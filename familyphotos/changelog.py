"""CHANGELOG.md: one '## version — date' section per release, a summary paragraph, then details."""
from __future__ import annotations

import os
import re
import sys

HEAD = re.compile(r"^##\s+v?(\d+\.\d+\.\d+)\s*(?:[—–-]\s*(.+))?$")


def parse(text: str) -> list[dict]:
    out, cur = [], None
    for line in text.splitlines():
        m = HEAD.match(line.strip())
        if m:
            cur = {"version": m.group(1), "date": (m.group(2) or "").strip(), "lines": []}
            out.append(cur)
        elif cur is not None:
            cur["lines"].append(line)
    for sec in out:
        body = "\n".join(sec.pop("lines")).strip()
        parts = re.split(r"\n\s*\n", body, maxsplit=1)
        sec["summary"] = parts[0].strip() if parts and not parts[0].lstrip().startswith("-") else ""
        sec["details"] = (parts[1] if sec["summary"] and len(parts) > 1 else body if not sec["summary"] else "").strip()
    return out


# The last lines of the release text on GitHub, for people who find the download there (tools/release_notes.py).
# The app shows that text as What's new before an update, without them.
DOWNLOAD_FOOTER = ("New here? Start at https://handdowndrive.com/?ref=github",
                   "HandDownDrive.exe is for Windows. HandDownDrive-linux.AppImage is for Linux. For a Mac, take "
                   "HandDownDrive-mac-apple.dmg, or HandDownDrive-mac-intel.dmg if it has an Intel chip. "
                   "The Mac ones can arrive a little after the others.",
                   "Your computer may warn you because the app is new. Windows: choose More info, then Run anyway. "
                   "Mac: open System Settings, Privacy & Security, and press Open Anyway.")


def without_footer(notes: str) -> str:
    return notes.split(DOWNLOAD_FOOTER[0])[0].rstrip()


def bundled_text(name: str) -> str:
    """A text file that comes with the app (next to the code when run from source); empty when it isn't there."""
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        with open(os.path.join(base, name), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def bundled() -> list[dict]:
    return parse(bundled_text("CHANGELOG.md"))

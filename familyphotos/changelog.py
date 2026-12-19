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


def bundled() -> list[dict]:
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(base, "CHANGELOG.md")
    try:
        with open(path, encoding="utf-8") as f:
            return parse(f.read())
    except OSError:
        return []

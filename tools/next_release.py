"""Turn the notes waiting in changes/ into the next release (see changes/README.md).

    python tools/next_release.py --released 2.13.3

Picks the next version, writes its CHANGELOG.md section and __version__, and deletes the notes it used.
Does nothing when no notes are waiting. --released is the newest published version: if __version__ is already
ahead of it (the last build failed before publishing), the notes join that version instead of skipping it.
Run by .github/workflows/build.yml on main, never in a pull request.
"""
from __future__ import annotations

import argparse
import datetime
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from familyphotos.changelog import HEAD  # noqa: E402

LEVELS = ("major", "minor", "patch")
VERSION = re.compile(r'^__version__ = "(\d+\.\d+\.\d+)"$', re.M)


def read_note(path: Path) -> tuple[str, str]:
    """(level, text) of one note, or ValueError saying what to fix."""
    level, _, text = path.read_text(encoding="utf-8").strip().partition("\n")
    level, text = level.strip().lower(), text.strip()
    if level not in LEVELS:
        raise ValueError(f"{path.name}: the first line must be patch, minor or major")
    summary, _, details = text.partition("\n\n")
    sentences = [x for x in summary.replace("!", ".").split(". ") if x.strip()]
    if summary.startswith(("-", "#")) or not 2 <= len(sentences) <= 5:
        raise ValueError(f"{path.name}: open with a summary of 3-4 sentences")
    if not details.lstrip().startswith("- "):
        raise ValueError(f"{path.name}: add at least one '- ' detail after the summary and a blank line")
    if any(HEAD.match(line.strip()) for line in text.splitlines()):
        raise ValueError(f"{path.name}: leave out the version heading, it is added at release time")
    return level, text


def waiting(root: Path) -> list[Path]:
    return sorted(p for p in (root / "changes").glob("*.md") if p.name != "README.md")


def as_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in version.split("."))


def bump(version: str, level: str) -> str:
    parts = list(as_tuple(version))
    i = LEVELS.index(level)
    return ".".join(str(x) for x in parts[:i] + [parts[i] + 1] + [0] * (2 - i))


def release(root: Path, released: str, today: str) -> str | None:
    """Write the next release into the files under root. Returns its version, or None with no notes waiting."""
    files = waiting(root)
    if not files:
        return None
    # the biggest change opens the section
    notes = sorted((read_note(p) for p in files), key=lambda n: LEVELS.index(n[0]))
    body = "\n\n".join(text for _, text in notes)

    init, log = root / "familyphotos" / "__init__.py", root / "CHANGELOG.md"
    code, lines = init.read_text(encoding="utf-8"), log.read_text(encoding="utf-8").splitlines()
    current = VERSION.search(code).group(1)
    heads = [i for i, line in enumerate(lines) if HEAD.match(line)]
    version = bump(max(current, released, key=as_tuple), notes[0][0])
    top = heads[0]
    if as_tuple(current) > as_tuple(released) and HEAD.match(lines[top]).group(1) == current:
        version = max(current, bump(released, notes[0][0]), key=as_tuple)
        end = heads[1] if len(heads) > 1 else len(lines)
        body = "\n".join(lines[top + 1:end]).strip() + "\n\n" + body
        del lines[top:end]
    lines[top:top] = [f"## {version} — {today}", "", *body.splitlines(), ""]

    log.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8", newline="\n")
    init.write_text(VERSION.sub(f'__version__ = "{version}"', code), encoding="utf-8", newline="\n")
    for p in files:
        p.unlink()
    return version


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--released", required=True, help="newest published version, such as 2.13.3")
    args = ap.parse_args()
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    print(release(ROOT, args.released.lstrip("v"), today) or "No notes waiting: the version stays as it is.")

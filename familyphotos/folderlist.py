"""The first folders as pages on the drive that any browser opens, also on a computer without the app (Manage › Original folders).

`_PhotoLibrary/Original folders/Original folders.html` lists every folder as it was when the app first saw it (oldfolders.py); the pages
beside it list the photos in them, each a link to where the file is now. Made when somebody asks, and from then on made again after
every sort. The pages name files, so they go the moment a photo is hidden or its folder leaves the library (`drop`), and are made again
without it. A copy handed down doesn't take them along: they speak of this drive (clone.LIB_SKIP).
"""
from __future__ import annotations

import datetime
import glob
import os
from html import escape
from urllib.parse import quote

from . import diag, oldfolders
from .catalog import Library, now
from .reorganize import can_apply

FOLDER = "Original folders"
FIRST = "Original folders.html"
WANTED = "folder_list"  # meta: somebody asked for the list, so it is kept up to date
PER_PAGE = 3000  # photos on a page: a browser opens it at once

HEAD = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>%s</title>
<style>
:root { color-scheme: light dark; }
body { font: 16px/1.5 Georgia, serif; max-width: 860px; margin: 32px auto; padding: 0 18px; }
h1 { font-size: 28px; } h2 { font-size: 20px; margin: 34px 0 6px; overflow-wrap: anywhere; }
ul { list-style: none; margin: 0; padding: 0; } li { padding: 3px 0; overflow-wrap: anywhere; }
small { opacity: .75; } input { font: inherit; width: 100%%; box-sizing: border-box; padding: 8px 10px; margin: 8px 0 16px; }
</style></head><body>
"""
FIND = """<script>
document.getElementById('find').addEventListener('input', function () {
  var words = this.value.toLowerCase().split(/\\s+/);
  document.querySelectorAll('#folders li').forEach(function (li) {
    var t = li.textContent.toLowerCase();
    li.hidden = !words.every(function (w) { return t.indexOf(w) >= 0; });
  });
});
</script>
"""


def folder(lib: Library) -> str:
    return os.path.join(lib.lib_dir, FOLDER)


def files(lib: Library) -> list[str]:
    return sorted(glob.glob(os.path.join(glob.escape(folder(lib)), "*.html")))


def status(lib: Library) -> dict:
    first = os.path.join(folder(lib), FIRST)
    try:
        at = os.path.getmtime(first)
    except OSError:
        at = None
    return {"made": datetime.datetime.fromtimestamp(at).isoformat(timespec="seconds") if at else None,
            "where": os.path.relpath(first, lib.drive_root).replace(os.sep, "/") if can_apply(lib) is None else None}


def drop(lib: Library) -> None:
    """Nothing it says may stay readable: overwritten, then deleted."""
    from . import vault

    for p in files(lib):
        vault.wipe(p)


def _count(n: int) -> str:
    return "1 photo or video" if n == 1 else f"{n:,} photos and videos"


def make(lib: Library) -> dict:
    """Write the pages. The first page comes last, so it never leads to pages that aren't there."""
    sets = {f: rows for f, rows in oldfolders.folders(lib).items() if rows}
    order = sorted(sets, key=lambda f: [p.lower() for p in f.split("/")])
    at = {i: p for i, p in lib.conn().execute("SELECT id, path FROM photos")}
    out = folder(lib)
    drop(lib)
    os.makedirs(out, exist_ok=True)

    def write(name: str, title: str, parts: list[str]) -> None:
        with open(os.path.join(out, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(HEAD % escape(title))
            f.writelines(parts)
            f.write("</body></html>\n")

    def link(path: str) -> str:
        return quote(os.path.relpath(lib.abs_path(path), out).replace(os.sep, "/"))

    pages: list[list[str]] = [[]]
    on = 0
    index = []
    for n, f in enumerate(order):
        rows = sets[f]
        if on and on + len(rows) > PER_PAGE:
            pages.append([])
            on = 0
        on += len(rows)
        name = escape(f.replace("/", " › ")) or "Not in a folder"
        index.append(f'<li><a href="{quote(f"Photos {len(pages)}.html")}#f{n}">{name}</a> <small>{_count(len(rows))}</small></li>\n')
        page = pages[-1]
        page.append(f'<h2 id="f{n}">{name}</h2>\n<ul>\n')
        for first, pid, _moved in rows:
            path = at[pid]
            old = f"{f}/{first}" if f else first
            now_in = f" <small>now in {escape(path.replace('/', ' › '))}</small>" if path != old else ""
            page.append(f'<li><a href="{link(path)}">{escape(first)}</a>{now_in}</li>\n')
        page.append("</ul>\n")
    for k, page in enumerate(pages, 1):
        write(f"Photos {k}.html", "Photos by their first folder", [f'<p><a href="{quote(FIRST)}">All folders</a></p>\n', *page])
    write(FIRST, "Original folders", [
        "<h1>Original folders</h1>\n",
        "<p>These are the folders on this drive as they were before anything was sorted. Pick one to see what was in it. Each name opens the "
        "photo where it is now.</p>\n",
        f"<p><small>Written by Hand-Down Drive on {now()[:10]}. Photos moved after that day may not open from here.</small></p>\n",
        '<input id="find" type="search" placeholder="Find a folder by name" aria-label="Find a folder by name">\n<ul id="folders">\n',
        *index, "</ul>\n", FIND])
    lib.meta_set(WANTED, "1")
    return {**status(lib), "folders": len(order)}


def refresh(lib: Library) -> None:
    """After a sort, new photos or a hidden photo: the list says what's true now, if there is one. Never in the way of what it follows."""
    if lib.meta_get(WANTED, "0") != "1":
        return
    try:
        make(lib)
    except Exception as e:  # noqa: BLE001 - the photos are fine: the list can be made again by hand
        diag.record("Writing the list of first folders", e)

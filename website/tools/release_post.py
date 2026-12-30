"""Publish a post that was written ahead: from its folder into blog/, then every page the blog is made of.

  python website/tools/release_post.py /path/to/queue/<slug>              published today (US Eastern)
  python website/tools/release_post.py /path/to/queue/<slug> 2027-01-05   published on that day

Posts that wait stay outside this public repo. A folder has body.html, picture.html, picture.jpg and post.json: a line for posts.json,
"linked_from", the published posts that list it under "Read next", and "edits", links to it in the text of older pages:
[{"file": "site/guide-x.html" or "blog/y.html", "old": "...", "new": "..."}], where old has to be there exactly once. Look at `git diff`, run the tests and commit what it wrote.
"""
from __future__ import annotations

import json
import shutil
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import make_blog  # noqa: E402


def release(folder: Path, day: str) -> str:
    post = json.loads((folder / "post.json").read_text("utf-8"))
    slug, linked_from = post["slug"], post.pop("linked_from", [])
    edits = post.pop("edits", [])
    known = json.loads((make_blog.BLOG / "posts.json").read_text("utf-8"))
    if any(p["slug"] == slug for p in known):
        raise SystemExit(f"{slug} is published already")
    # everything is checked before the first file is written
    out = {p["slug"] for p in known}
    missing = [s for s in linked_from if s not in out]
    missing += [r for r in post["related"] if not (r[5:] in out if r.startswith("blog-") else (make_blog.SITE / f"{r}.html").is_file())]
    if missing:
        raise SystemExit(f"{slug} needs these to be published first: {', '.join(missing)}")
    pages: dict[Path, str] = {}
    for e in edits:
        page = make_blog.BLOG.parent / e["file"]
        text = pages.get(page) or page.read_text("utf-8")
        if text.count(e["old"]) != 1:
            raise SystemExit(f"{e['file']} changed: {e['old'][:60]!r} is there {text.count(e['old'])} times")
        pages[page] = text.replace(e["old"], e["new"])
    post["published"] = date.fromisoformat(day).isoformat()
    for other in known:
        if other["slug"] in linked_from and f"blog-{slug}" not in other["related"]:
            other["related"].append(f"blog-{slug}")
    for name, to in (("body.html", make_blog.BLOG / f"{slug}.html"), ("picture.html", make_blog.BLOG / "pictures" / f"{slug}.html"),
                     ("picture.jpg", make_blog.SITE / make_blog.picture(post))):
        shutil.copyfile(folder / name, to)
    for page, text in pages.items():
        page.write_text(text, "utf-8", newline="\n")
    text = json.dumps([post, *known], indent=2, ensure_ascii=False) + "\n"
    (make_blog.BLOG / "posts.json").write_text(text, "utf-8", newline="\n")
    make_blog.write(make_blog.build())
    return slug


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        raise SystemExit(__doc__)
    today = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    print("published", release(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) == 3 else today))

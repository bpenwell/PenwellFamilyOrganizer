"""The website's pages: everything they show or link to on this site is really there."""
import re
import subprocess
from pathlib import Path

import pytest

SITE = Path(__file__).resolve().parents[1] / "site"
PAGES = sorted(SITE.glob("*.html"))


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.name)
def test_every_file_a_page_uses_exists(page):
    html = page.read_text(encoding="utf-8")
    ids = {}
    for ref in re.findall(r'\b(?:src|href|poster)="([^"]+)"', html):
        if re.match(r"[a-z]+:", ref) or "${" in ref:   # another site, mail, or filled in by a script
            continue
        path, _, anchor = ref.partition("#")
        target = page if not path else SITE / (path.split("?")[0].lstrip("/") or "index.html")
        assert target.is_file(), f"{page.name} uses {ref}, which isn't in website/site"
        if anchor:
            ids.setdefault(target, set(re.findall(r'\bid="([^"]+)"', target.read_text(encoding="utf-8"))))
            assert anchor in ids[target], f"{page.name} links to {ref}, but nothing there has that id"


def test_page_files_are_not_ignored_by_git():
    """The demo video was once left out of the repo by .gitignore, so the live page showed an empty box."""
    files = [str(f) for f in SITE.rglob("*") if f.is_file()]
    r = subprocess.run(["git", "check-ignore", "--no-index", *files], cwd=SITE, capture_output=True, text=True)
    if r.returncode == 128:
        pytest.skip("not a git checkout")
    assert not r.stdout, f"git leaves these out, so they never reach the live site:\n{r.stdout}"

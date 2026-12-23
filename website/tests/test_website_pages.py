"""The pages themselves: every local file they use exists and is in git, downloads wait for sales to open, help is easy to find."""
import json
import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
SITE, ROOT = HERE / "site", HERE.parent
DEPLOY_MAKES = {"index.html", "robots.txt", "sitemap.xml"}   # infra/handdowndrive_infra/site_stack.py writes these itself
PAGES = sorted(p.name for p in SITE.glob("*.html"))


def text(name):
    return (SITE / name).read_text("utf-8")


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = []

    def handle_starttag(self, tag, attrs):
        for k, v in attrs:
            if v and (k in ("src", "href", "poster") or (tag == "meta" and k == "content" and v.startswith("/"))):
                self.found.append(v)
            elif v and k == "srcset":
                self.found += [part.split()[0] for part in v.split(",")]
            elif v and k == "style":
                self.found += css_urls(v)


def css_urls(css):
    css = re.sub(r"""url\("data:[^"]*"\)""", "", css)   # pictures written into the CSS itself
    return re.findall(r"""url\(\s*["']?([^"')]+)""", css)


def local_files():
    """(where it's used, file in site/) for every address that isn't another website, a #part or the API."""
    for f in sorted(SITE.rglob("*")):
        if f.suffix == ".html":
            p = Links()
            p.feed(f.read_text("utf-8"))
            found = p.found
        elif f.suffix == ".css":
            found = css_urls(f.read_text("utf-8"))
        else:
            continue
        for url in found:
            path = re.split(r"[?#]", url)[0]
            if re.match(r"[a-z]+:|//", url) or not path or path.startswith("/api/"):
                continue
            base = SITE if path.startswith("/") else f.parent
            target = (base / path.lstrip("/")).resolve()
            yield f.name, (target / "index.html" if path.endswith("/") else target).relative_to(SITE).as_posix()


def test_every_file_a_page_uses_is_there_and_in_git():
    used = sorted(set(local_files()))
    assert ("index.html", "demo.mp4") in used and ("index.html", "demo.jpg") in used
    missing = [u for u in used if u[1] not in DEPLOY_MAKES and not (SITE / u[1]).is_file()]
    assert not missing
    if not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    tracked = set(subprocess.run(["git", "ls-files", "."], cwd=SITE, capture_output=True, text=True, check=True).stdout.split("\n"))
    # a file .gitignore hides works on this computer and is missing on the real site
    assert not [u for u in used if u[1] not in tracked | DEPLOY_MAKES]


def test_downloads_go_through_the_download_page_only_when_on_sale():
    exe = json.loads((HERE / "backend" / "tiers.json").read_text("utf-8"))["viewer"]["download_url"].rsplit("/", 1)[1]
    for f in [*SITE.glob("*.html"), *SITE.glob("*.js")]:
        assert not re.search(rf'href="[^"]*{re.escape(exe)}', f.read_text("utf-8")), f.name
        if f.name not in ("download.html", "numbers.js"):   # the owner's page counts downloads
            assert "download_url" not in f.read_text("utf-8"), f.name
    page = text("download.html")
    assert '<a class="btn" id="dl" data-track="download_clicked"' in page   # no address until /api/tiers says sales are open
    assert re.search(r"if \(data\.sales_open === true[^\n]*\n\s*document\.getElementById\(\"dl\"\)\.href", page)
    for words in ("Run anyway", "S mode", "Smart App Control", "MB"):
        assert words in page


@pytest.mark.parametrize("page", ["index.html", "download.html", "thanks.html", "account.html", "404.html"])
def test_help_is_on_the_page(page):
    support = json.loads((ROOT / "infra" / "cdk.json").read_text("utf-8"))["context"]["supportEmail"]
    assert f"mailto:{support}" in text(page)


@pytest.mark.parametrize("page", [p for p in PAGES if p not in ("dev-inbox.html", "mock-checkout.html", "numbers.html")])
def test_footers_link_the_policies(page):
    assert all(p in text(page) for p in ("terms.html", "privacy.html", "refunds.html"))


def test_readme_prices_match():
    """The repo's front page names the prices in words; tiers.json is where they are set."""
    readme = (ROOT / "README.md").read_text("utf-8")
    for t in json.loads((HERE / "backend" / "tiers.json").read_text("utf-8"))["tiers"]:
        assert f"${t['price_cents'] // 100} for you" in readme
    assert "https://handdowndrive.com/?ref=github" in readme and "Run anyway" in readme


def test_drives_say_what_they_are():
    for d in json.loads((HERE / "backend" / "tiers.json").read_text("utf-8"))["drives"]["options"]:
        said = " ".join(d["features"])
        page = (HERE / "site" / "index.html").read_text("utf-8")
        assert f"{d['model']}, model {d['model_number']}" in page   # the exact drive, also where the page is read without scripts
        assert "amazon." not in page   # named, not linked to a store
        assert "not an SSD" in said and "5 MB a photo" in d["holds"]

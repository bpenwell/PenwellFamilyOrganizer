"""The pages themselves: every local file they use exists and is in git, downloads wait for sales to open, help is easy to find."""
import ast
import importlib.util
import json
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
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
            target = target / "index.html" if path.endswith("/") else target
            assert target.suffix != ".html" or target.name in ("index.html", "dev-inbox.html"), f"{f.name}: {path} without .html"
            if not target.suffix:
                target = target.with_name(target.name + ".html")   # addresses go without it (site_stack.PAGE_ADDRESS_JS)
            yield f.name, target.relative_to(SITE).as_posix()


def test_every_file_a_page_uses_is_there_and_in_git():
    used = sorted(set(local_files()))
    assert ("index.html", "demo.mp4") in used and ("index.html", "demo.jpg") in used
    for page in ("phone-photos.html", "guide-phone-photos-to-pc-without-cable.html"):
        assert (page, "assets/phone-import.mp4") in used and (page, "assets/phone-import.jpg") in used
    missing = [u for u in used if u[1] not in DEPLOY_MAKES and not (SITE / u[1]).is_file()]
    assert not missing
    if not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    tracked = set(subprocess.run(["git", "ls-files", "."], cwd=SITE, capture_output=True, text=True, check=True).stdout.split("\n"))
    # a file .gitignore hides works on this computer and is missing on the real site
    assert not [u for u in used if u[1] not in tracked | DEPLOY_MAKES]


def test_videos_wait_until_they_are_looked_at():
    """Nothing of a video but its picture loads with the page, and it has words for people who can't see it."""
    for page in PAGES:
        tags = re.findall(r"<video[^>]*>", text(page))
        for tag in tags:
            assert all(w in tag for w in ('preload="none"', "poster=", "muted", "controls", "playsinline", "aria-label=", "width=")), page
            assert "autoplay" not in tag, page   # demo.js plays it once it's in view
        assert not tags or '<script src="demo.js">' in text(page), page


def test_downloads_go_through_the_download_page_only_when_on_sale():
    viewer = json.loads((HERE / "backend" / "tiers.json").read_text("utf-8"))["viewer"]
    downloads, exe = viewer["downloads"], viewer["download_url"].rsplit("/", 1)[1]
    assert downloads["windows"] == viewer["download_url"]
    assert {u.rsplit("/", 1)[1] for u in downloads.values()} == {
        "HandDownDrive.exe", "HandDownDrive-mac-apple.dmg", "HandDownDrive-mac-intel.dmg", "HandDownDrive-linux.AppImage"}
    # the newest release often has no Mac files yet, so those name one that has: "latest" would be a dead link
    assert all(("/releases/latest/" in u) == (not name.startswith("mac_")) for name, u in downloads.items())
    for f in [*SITE.glob("*.html"), *SITE.glob("*.js")]:
        assert not re.search(rf'href="[^"]*{re.escape(exe)}', f.read_text("utf-8")), f.name
        if f.name not in ("download.html", "numbers.js"):   # the owner's page counts downloads
            assert "download_url" not in f.read_text("utf-8"), f.name
    page = text("download.html")
    links = re.findall(r'<a [^>]*data-file="(\w+)"[^>]*>', page)
    assert sorted(links) == sorted(downloads) == ["linux", "mac_apple", "mac_intel", "windows"]
    assert not any("href" in a for a in re.findall(r"<a [^>]*data-file=[^>]*>", page))   # no address until /api/tiers says sales are open
    assert re.search(r"if \(data\.sales_open === true[^\n]*\n\s*files = data\.viewer\.downloads", page)
    for words in ("Run anyway", "S mode", "Smart App Control", "MB", "Open Anyway", "macOS 15", "exFAT"):
        assert words in page


def test_the_pages_say_which_pcs_cant_open_the_app_before_people_pay():
    for words in (re.search(r'data-ask="warning">.*?</details>', text("index.html"), re.S).group(), text("download.html")):
        assert "S mode" in words and "Smart App Control" in words
    page = text("prices.html")
    hint = re.search(r'<p class="hint try-first when-sale" id="free">.*?</p>', page, re.S)
    assert hint.start() < page.index('id="pricing"') < page.index('id="drives"') and "can't open it" in hint.group()
    warning = re.search(r"<summary>Why does Windows say.*?</details>", page, re.S)
    assert "S mode" in warning.group() and "Smart App Control" in warning.group()
    assert 'href="download#start"' in hint.group()


@pytest.mark.parametrize("page", ["index.html", "phone-photos.html", "prices.html", "download.html", "thanks.html", "account.html", "404.html"])
def test_help_is_on_the_page(page):
    support = json.loads((ROOT / "infra" / "cdk.json").read_text("utf-8"))["context"]["supportEmail"]
    assert f"mailto:{support}" in text(page)


@pytest.mark.parametrize("page", [p for p in PAGES if p not in ("dev-inbox.html", "mock-checkout.html", "numbers.html")])
def test_footers_link_the_policies(page):
    assert all(re.search(f'href="/?{p}"', text(page)) for p in ("terms", "privacy", "refunds"))


def test_readme_prices_match():
    """The repo's front page names the prices in words; tiers.json is where they are set."""
    readme = (ROOT / "README.md").read_text("utf-8")
    for t in json.loads((HERE / "backend" / "tiers.json").read_text("utf-8"))["tiers"]:
        assert f"${t['price_cents'] // 100} for you" in readme
    assert "https://handdowndrive.com/?ref=github" in readme and "Run anyway" in readme


def test_drives_say_what_they_are():
    for d in json.loads((HERE / "backend" / "tiers.json").read_text("utf-8"))["drives"]["options"]:
        said = " ".join(d["features"])
        page = text("prices.html")
        assert f"{d['model']}, model {d['model_number']}" in page   # the exact drive, also where the page is read without scripts
        assert "amazon." not in page   # named, not linked to a store
        assert "not an SSD" in said and "5 MB a photo" in d["holds"]


GUIDES = [p for p in PAGES if p.startswith("guide-")]
ADDRESS = "https://handdowndrive.com/"


def sitemap_guides():
    """The guides the sitemap lists, read from the stack's source: aws-cdk-lib isn't installed everywhere."""
    source = (ROOT / "infra" / "handdowndrive_infra" / "site_stack.py").read_text("utf-8")
    values = {n.targets[0].id: n.value for n in ast.parse(source).body
              if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)}
    assert any(isinstance(e, ast.Starred) and e.value.id == "GUIDES" for e in values["PUBLIC_PAGES"].elts)
    return ast.literal_eval(values["GUIDES"])


def test_every_guide_is_in_the_sitemap_and_on_the_blog_page():
    assert len(GUIDES) >= 4 and sorted(sitemap_guides()) == GUIDES
    assert all(f'href="{g[:-5]}"' in text("blog.html") for g in GUIDES)


@pytest.mark.parametrize("page", GUIDES)
def test_guides_keep_their_address_and_say_who_wrote_them(page):
    html, address = text(page), ADDRESS + page.removesuffix(".html")
    assert re.findall(r'<link rel="canonical" href="([^"]+)">', html) == [address]
    assert f'<meta property="og:url" content="{address}">' in html
    article, crumbs = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)[1])["@graph"]
    assert article["url"] == article["mainEntityOfPage"] == crumbs["itemListElement"][-1]["item"] == address
    assert article["author"]["@type"] == "Organization"
    assert "Hand-Down Drive is made by Ben Penwell, in Seattle, and Ben's dad" in html and "drafted with AI help" in html
    # prices live in tiers.json, and these pages don't load it: they link to the prices and don't say whether it's on sale
    assert "when-sale" not in html and "when-wait" not in html and "on sale yet" not in html and 'href="/#prices"' in html
    assert "ooking is free" not in html and "<style" not in html


BLOG_PAGES = [p for p in PAGES if p.startswith("blog")]
OUR_PRICES = sorted({str(int(c) // 100) for c in re.findall(r'price_cents": (\d+)', (HERE / "backend" / "tiers.json").read_text("utf-8")) if int(c)})


def blog_tool():
    spec = importlib.util.spec_from_file_location("make_blog", HERE / "tools" / "make_blog.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    return tool


def test_the_blog_pages_are_as_new_as_the_posts():
    made = blog_tool().build()
    assert sorted(n for n in made if n.startswith("blog") and n.endswith(".html")) == BLOG_PAGES
    old = [name for name, html in made.items() if text(name) != html]
    assert not old, "run python website/tools/make_blog.py and commit what it writes"


def test_blog_posts_have_what_they_need():
    posts = blog_tool().posts()
    assert len({p["slug"] for p in posts}) == len(posts) >= 1
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()
    for p in posts:
        assert re.fullmatch(r"[a-z0-9-]+", p["slug"]) and p["picture_alt"] and p["summary"] and len(p["related"]) >= 2, p["slug"]
        assert p["published"] <= p.get("updated", p["published"]) <= tomorrow, p["slug"]
        assert (SITE / "assets" / "blog" / f"{p['slug']}.jpg").stat().st_size < 250_000, p["slug"]
        body = (HERE / "blog" / f"{p['slug']}.html").read_text("utf-8")
        # prices live in tiers.json; docs/wording.md: no em dashes
        assert 'href="/#prices"' in body and "\u2014" not in body, p["slug"]
        # a post that compares what others charge ("others_prices") may have amounts, with the day they were read, but never one of ours
        ours = r"\$(%s)(?!\.?\d)" % "|".join(OUR_PRICES) if p.get("others_prices") else r"\$\d"
        assert not re.search(ours, body) and ("others_prices" not in p or "Prices read on" in body), p["slug"]
        assert f'href="blog-{p["slug"]}"' in text("blog.html") and "drafted with AI help" in text(f"blog-{p['slug']}.html")
    ET.fromstring(text("blog.xml"))


def test_a_waiting_post_is_released_whole_or_not_at_all(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(HERE / "tools"))
    import make_blog
    import release_post

    shutil.copytree(HERE / "blog", tmp_path / "blog")
    (tmp_path / "site" / "assets" / "blog").mkdir(parents=True)
    for page in (*GUIDES, *BLOG_PAGES):
        shutil.copyfile(SITE / page, tmp_path / "site" / page)
    monkeypatch.setattr(make_blog, "BLOG", tmp_path / "blog")
    monkeypatch.setattr(make_blog, "SITE", tmp_path / "site")
    folder = tmp_path / "waiting"
    folder.mkdir()
    old = make_blog.posts()[0]["slug"]
    post = {"slug": "a-new-one", "title": "Boxes & albums", "description": "d", "summary": "s", "picture_alt": "p",
            "related": [GUIDES[0].removesuffix(".html"), f"blog-{old}"], "linked_from": [old],
            "edits": [{"file": f"site/{GUIDES[0]}", "old": "</h1>", "new": "</h1><!-- blog-a-new-one -->"}]}
    (folder / "body.html").write_text("<p>Hello</p>", "utf-8")
    (folder / "picture.html").write_text("x", "utf-8")
    (folder / "picture.jpg").write_bytes(b"x")

    before = (tmp_path / "blog" / "posts.json").read_text("utf-8")
    (folder / "post.json").write_text(json.dumps({**post, "linked_from": ["not-out-yet"]}), "utf-8")
    with pytest.raises(SystemExit, match="not-out-yet"):
        release_post.release(folder, "2099-01-05")
    assert (tmp_path / "blog" / "posts.json").read_text("utf-8") == before and not (tmp_path / "blog" / "a-new-one.html").exists()

    (folder / "post.json").write_text(json.dumps({**post, "edits": [{**post["edits"][0], "old": "not on the page"}]}), "utf-8")
    with pytest.raises(SystemExit, match="is there 0 times"):
        release_post.release(folder, "2099-01-05")
    assert (tmp_path / "blog" / "posts.json").read_text("utf-8") == before and not (tmp_path / "blog" / "a-new-one.html").exists()

    (folder / "post.json").write_text(json.dumps(post), "utf-8")
    assert release_post.release(folder, "2099-01-05") == "a-new-one"
    site = tmp_path / "site"
    assert "<p>Hello</p>" in (site / "blog-a-new-one.html").read_text("utf-8")
    assert '<a href="blog-a-new-one">Boxes &amp; albums</a>' in (site / f"blog-{old}.html").read_text("utf-8")
    assert 'href="blog-a-new-one"' in (site / "blog.html").read_text("utf-8") and "linked_from" not in (tmp_path / "blog" / "posts.json").read_text("utf-8")
    assert "blog-a-new-one" in (site / GUIDES[0]).read_text("utf-8")
    with pytest.raises(SystemExit, match="published already"):
        release_post.release(folder, "2099-01-05")


MOVED = re.search(r"/\^#\(([a-z|]+)\)\$/", text("index.html"))[1].split("|")   # parts that were on the home page once: it sends them on to /prices


@pytest.mark.parametrize("page", ["index.html", "phone-photos.html", "prices.html", "download.html", "privacy.html", "404.html", *GUIDES, *BLOG_PAGES])
def test_links_to_our_own_pages_land_somewhere(page):
    """The page exists, and so does the #part it points to."""
    p = Links()
    p.feed(text(page))
    for url in (u for u in p.found if not re.match(r"[a-z]+:|//|/api/", u)):
        path, _, part = url.partition("#")
        if path == "/" and part in MOVED:
            path = "prices"
        path = path.split("?")[0].lstrip("/")
        target = path or ("index.html" if url.startswith("/") else page)
        target += "" if "." in target else ".html"
        assert (SITE / target).is_file(), url
        if part:
            assert f'id="{part}"' in text(target), url


def test_the_numbers_page_takes_no_looks_from_the_shop_by_accident():
    """Its small print was called "hint", which is a yellow note on the shop's pages, and could not be read on a dark screen."""
    import re
    text = (SITE / "numbers.html").read_text("utf-8") + (SITE / "numbers.js").read_text("utf-8")
    used = {c for group in re.findall(r'class(?:=|: )"([^"]+)"', text) for c in group.split()}
    shop = set(re.findall(r"\.([a-z][\w-]*)", re.sub(r"/\*.*?\*/|\{[^{}]*\}", " ", (SITE / "styles.css").read_text("utf-8"), flags=re.S)))
    meant = {"bar", "brand", "wrap", "skip", "btn", "panel", "narrow", "msg", "bad", "good", "hidden"}   # the site's own, on purpose
    reset = {"row", "label"}   # numbers.css says everything about these itself
    assert used & shop <= meant | reset


def test_the_price_in_the_pages_is_the_lowest_one_we_have():
    """The home, phone and download pages don't ask for the prices, so the one they name is written there (data-price)."""
    lowest = min(t["price_cents"] for t in json.loads((HERE / "backend" / "tiers.json").read_text("utf-8"))["tiers"])
    for page in ("index.html", "phone-photos.html", "download.html"):
        said = re.findall(r"<span data-price>([^<]*)</span>", text(page))
        assert said and set(said) == {f"${lowest // 100}"}, page
        assert len(re.findall(r"\$\d", text(page))) == len(said), f"{page}: a price without data-price"
    assert not re.search(r"\$\d", text("prices.html"))   # this one asks


def test_everything_the_pages_count_has_a_name_the_server_knows():
    import sys
    sys.path.insert(0, str(HERE / "backend"))
    from kinshelf_web import numbers
    for page in [p for p in PAGES if p not in ("numbers.html", "dev-inbox.html", "mock-checkout.html")]:
        html = text(page)
        assert set(re.findall(r'data-part="([^"]+)"', html)) <= set(numbers.PARTS), page
        assert set(re.findall(r'data-ask="([^"]+)"', html)) <= set(numbers.QUESTIONS), page
        ctas = {re.sub("^guide_.*", "page-how", re.sub("^blog_.*", "page-download", c)).replace("_", "-") for c in re.findall(r'data-track-cta="([^"]+)"', html)}
        assert ctas - {"download-waitlist"} <= set(numbers.BUTTONS), page   # only there while nothing is on sale


def test_the_phone_page_says_what_it_needs_before_the_price_page():
    page = text("phone-photos.html")
    top = page[:page.index('id="how"')]
    assert "needs the full app and Immich" in top and "haven't tried a real Android phone" in page and "deletes it there" in page

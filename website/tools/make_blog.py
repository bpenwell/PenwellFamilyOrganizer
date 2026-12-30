"""Write the blog's pages into site/ from blog/posts.json and the text of each post, blog/<slug>.html.

  python website/tools/make_blog.py              site/blog.html (the list), site/blog-<slug>.html, site/blog.xml (the feed)
                                                 and the newest post on the home page (between the blog:newest marks)
  python website/tools/make_blog.py --pictures   first redraws site/assets/blog/<slug>.jpg from blog/pictures/<slug>.html

Run it after changing a post and commit what it writes: the deploy has no build step, and a test fails when the pages are older
than the posts. The pictures need Playwright with Chromium (CHROMIUM_PATH for another one) and Pillow; the rest needs nothing.
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
from datetime import date, datetime, timezone
from email.utils import format_datetime
from html import escape
from pathlib import Path

WEBSITE = Path(__file__).resolve().parents[1]
BLOG, SITE = WEBSITE / "blog", WEBSITE / "site"
URL = "https://handdowndrive.com"
NAME, ABOUT = "Photo tips", "Short, practical help with family photos: scans, phones, drives and names. A new post or two a week."
MARKS = re.compile(r"(<!-- blog:newest -->\n).*?([ \t]*<!-- /blog:newest -->)", re.S)
MAKER = {"@type": "Organization", "name": "Hand-Down Drive", "url": URL + "/"}


def posts() -> list[dict]:
    """Newest first; on the same day, in the order of the file."""
    found = json.loads((BLOG / "posts.json").read_text("utf-8"))
    return sorted(found, key=lambda p: p["published"], reverse=True)


def address(post: dict) -> str:
    return f"{URL}/blog-{post['slug']}"


def picture(post: dict) -> str:
    return f"assets/blog/{post['slug']}.jpg"


def day(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d:%B} {d.day}, {d.year}"


def time_tag(iso: str) -> str:
    return f'<time datetime="{iso}">{day(iso)}</time>'


def page(title: str, description: str, url: str, image: str, kind: str, data: list[dict], main: str) -> str:
    title, description = escape(title), escape(description)
    graph = json.dumps({"@context": "https://schema.org", "@graph": data}, indent=1, ensure_ascii=False).replace("</", "<\\/")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} | Hand-Down Drive</title>
<meta name="description" content="{description}">
<link rel="canonical" href="{url}">
<link rel="alternate" type="application/rss+xml" title="Hand-Down Drive: {NAME}" href="/blog.xml">
<meta property="og:type" content="{kind}">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{description}">
<meta property="og:site_name" content="Hand-Down Drive">
<meta property="og:url" content="{url}">
<meta property="og:image" content="{image}">
<meta name="twitter:card" content="summary_large_image">
<meta name="theme-color" content="#fffaf0">
<link rel="icon" href="/favicon.ico" sizes="48x48">
<link rel="icon" href="assets/favicon.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="assets/apple-touch-icon.png">
<link rel="stylesheet" href="styles.css">
<script type="application/ld+json">
{graph}
</script>
</head>
<body>
<!-- written by website/tools/make_blog.py: change website/blog/ instead -->
<a class="skip" href="#main">Skip to content</a>
<header class="bar"><div class="wrap"><a class="brand" href="/"><img src="assets/logo.svg" alt="">Hand-Down Drive</a>
<nav><a class="keep" href="/#prices">Prices</a><a href="account">Your keys</a></nav></div></header>
<main id="main" class="page">
{main}
</main>
<footer><div class="wrap"><span>© Hand-Down Drive</span><span><a href="/">Home</a> · <a href="/#faq">Help</a> · <a href="/#guides">Guides</a> · <a href="blog">Blog</a> · <a href="contact">Contact</a> · <a href="terms">Terms</a> · <a href="privacy">Privacy</a> · <a href="refunds">Refunds &amp; shipping</a></span></div></footer>
<script src="analytics.js"></script>
</body></html>
"""


def crumbs(*steps: tuple[str, str]) -> dict:
    return {"@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": i, "name": name, "item": url}
        for i, (name, url) in enumerate([("Hand-Down Drive", URL + "/"), ("Blog", URL + "/blog"), *steps], 1)]}


def heading(name: str) -> str:
    """The title of a guide or another post, for the links to it."""
    for post in posts():
        if name == f"blog-{post['slug']}":
            return escape(post["title"])
    return re.search(r"<h1>(.*?)</h1>", (SITE / f"{name}.html").read_text("utf-8"))[1]


def post_page(post: dict) -> str:
    url, image = address(post), f"{URL}/{picture(post)}"
    changed = post.get("updated", post["published"])
    article = {
        "@type": "BlogPosting", "headline": post["title"], "description": post["description"], "mainEntityOfPage": url, "url": url,
        "image": image, "inLanguage": "en-US", "datePublished": post["published"], "dateModified": changed, "author": MAKER,
        "publisher": {**MAKER, "logo": {"@type": "ImageObject", "url": f"{URL}/assets/icon-512.png"}}}
    when = time_tag(post["published"]) + (f", updated {time_tag(changed)}" if changed != post["published"] else "")
    links = "".join(f'<li><a href="{name}">{heading(name)}</a></li>\n' for name in post["related"])
    main = f"""<article class="narrow legal guide">
<span class="kicker"><a href="blog">Blog</a></span>
<h1>{escape(post["title"])}</h1>
<p class="fine">{when}</p>
<figure><img src="{picture(post)}" width="1200" height="675" alt="{escape(post["picture_alt"])}"></figure>
{(BLOG / f"{post['slug']}.html").read_text("utf-8").strip()}
<p><a class="btn" href="download" data-track="cta_clicked" data-track-cta="blog_{post["slug"]}">Try Hand-Down Drive free</a></p>

<h2>Read next</h2>
<ul>
{links}<li><a href="blog">All blog posts</a></li>
</ul>
<p class="promise"><strong>Who is writing:</strong> Hand-Down Drive is made by one person, Ben Penwell, in Seattle. This post was drafted with AI help and checked against the pages linked in it. Is something wrong or unclear? <a href="contact">Tell Ben</a>.</p>
</article>"""
    return page(post["title"], post["description"], url, image, "article", [article, crumbs((post["title"], url))], main)


def list_page(all_posts: list[dict]) -> str:
    items = "".join(f"""<li><a href="blog-{p["slug"]}"><img src="{picture(p)}" width="1200" height="675" alt=""{' loading="lazy"' if i else ''}>
<h2>{escape(p["title"])}</h2></a>
<p class="fine">{time_tag(p["published"])}</p>
<p>{escape(p["summary"])}</p></li>
""" for i, p in enumerate(all_posts))
    guides = "".join(f'<li><a href="{g.stem}">{heading(g.stem)}</a></li>\n' for g in sorted(SITE.glob("guide-*.html")))
    main = f"""<div class="narrow legal guide">
<span class="kicker">Blog</span>
<h1>{NAME}</h1>
<p>{ABOUT}</p>
<ul class="posts">
{items}</ul>
<h2>Longer guides</h2>
<ul>
{guides}</ul>
<p class="fine"><a href="/blog.xml">RSS feed</a></p>
</div>"""
    data = {"@type": "Blog", "name": f"Hand-Down Drive: {NAME}", "description": ABOUT, "url": URL + "/blog", "publisher": MAKER,
            "blogPost": [{"@type": "BlogPosting", "headline": p["title"], "url": address(p), "datePublished": p["published"]} for p in all_posts]}
    return page(NAME, ABOUT, URL + "/blog", URL + "/assets/og.png", "website", [data, crumbs()], main)


def feed(all_posts: list[dict]) -> str:
    def stamp(iso):   # noon, so it's the same day everywhere in the US
        return format_datetime(datetime.fromisoformat(iso).replace(hour=17, tzinfo=timezone.utc))
    items = "".join(f"""<item><title>{escape(p["title"], False)}</title><link>{address(p)}</link><guid>{address(p)}</guid>
<pubDate>{stamp(p["published"])}</pubDate><description>{escape(p["description"], False)}</description></item>
""" for p in all_posts[:20])
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Hand-Down Drive: {NAME}</title><link>{URL}/blog</link>
<description>{ABOUT}</description><language>en-us</language>
{items}</channel></rss>
"""


def home(html: str, newest: dict) -> str:
    card = f"""    <p><b>New on the blog:</b> <a href="blog-{newest["slug"]}">{escape(newest["title"])}</a>. {escape(newest["summary"])} <a href="blog">See all posts</a></p>
"""
    out, n = MARKS.subn(lambda m: m[1] + card + m[2], html)
    assert n == 1, "index.html lost its blog:newest marks"
    return out


def build() -> dict[str, str]:
    """Every file this writes, by its name in site/."""
    found = posts()
    return {"blog.html": list_page(found), "blog.xml": feed(found),
            "index.html": home((SITE / "index.html").read_text("utf-8"), found[0]),
            **{f"blog-{p['slug']}.html": post_page(p) for p in found}}


def draw() -> None:
    from PIL import Image
    from playwright.sync_api import sync_playwright

    (SITE / "assets" / "blog").mkdir(exist_ok=True)
    with sync_playwright() as p:
        exe = os.environ.get("CHROMIUM_PATH")
        b = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()
        tab = b.new_page(viewport={"width": 1200, "height": 675})
        for post in posts():
            tab.goto((BLOG / "pictures" / f"{post['slug']}.html").as_uri())
            tab.evaluate("document.fonts.ready.then(() => null)")
            shot = Image.open(io.BytesIO(tab.screenshot())).convert("RGB")
            shot.save(SITE / picture(post), quality=84, optimize=True, progressive=True)
        b.close()


def write(made: dict[str, str]) -> None:
    for old in SITE.glob("blog-*.html"):   # a post taken out of posts.json
        if old.name not in made:
            old.unlink()
    for name, text in made.items():
        (SITE / name).write_text(text, "utf-8", newline="\n")


def main() -> None:
    if "--pictures" in sys.argv[1:]:
        draw()
    made = build()
    write(made)
    print("wrote", ", ".join(made))


if __name__ == "__main__":
    main()

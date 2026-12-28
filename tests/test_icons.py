"""The app draws its own icons (web/icons.js, made by tools/make_app_icons.py): no emoji or signs from a font, which look different on every computer."""
import glob
import os
import re

from tools import make_app_icons

from .test_app import env  # noqa: F401  (fixture)
from .test_ui import app_url, page  # noqa: F401

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "familyphotos", "web")
SIGNS = re.compile("[\u2300-\u27bf\u2900-\u297f\u2b00-\u2bff\U0001f000-\U0001faff\u24d8\u2139]")
# words about a star, and the turn buttons' arrows are no picture of their own
WORDS = ("Keep the suggested photo (★)", "1–9 or Enter (★) keeps one")


def _files(*ends):
    for path in sorted(p for e in ends for p in glob.glob(os.path.join(WEB, "*" + e))):
        with open(path, encoding="utf-8") as f:
            yield os.path.basename(path), f.read()


def test_no_emoji_or_signs_in_place_of_an_icon():
    found = []
    for name, text in _files(".js", ".css", ".html"):
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        for line in text.splitlines():
            code = re.sub(r"(^|\s)//.*", "", line)
            for words in WORDS:
                code = code.replace(words, "")
            if SIGNS.search(code):
                found.append(f"{name}: {code.strip()[:120]}")
    assert not found, "use icon('…') from icons.js instead:\n" + "\n".join(found)


def test_every_icon_that_is_asked_for_is_there():
    drawn = set(re.findall(r"^  (\w+): '", dict(_files(".js"))["icons.js"], re.M))
    assert drawn == set(make_app_icons.ICONS), "run python tools/make_app_icons.py"
    for name, text in _files(".js"):
        asked = {i for call in re.findall(r"\bicon\(([^()]*)\)", text) for i in re.findall(r"'(\w+)'", re.sub(r"=== '\w+'", "", call))}
        asked |= set(re.findall(r"\bwithIcon\('(\w+)'", text))
        assert not asked - drawn - {"lead", "size"}, name


def test_everything_on_manage_has_its_icon(page):  # noqa: F811
    missing = page.evaluate("""() => [...TOOLS.map((t) => t.icon), ...PLACES.map((p) => p[1]), ...BOXES.flatMap((b) => [b.icon, ...boxItems(b).map((i) => i.icon)]),
        ...STEPS.map((s) => s.key), ...THEMES.map(([k]) => k)].filter((k) => k && !ICONS[k])""")
    assert missing == []
    page.click("[data-tab=manage]")
    page.click(".box-card[data-box=import]")
    page.wait_for_selector(".box-row[data-tool=drive] .tool-icon svg path")
    assert not page.errors

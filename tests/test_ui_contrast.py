"""Browser test: every piece of text is readable in the light and the dark look.

Walks the main pages (and one dialog) in both looks and works out each text's contrast against what is really
behind it. Text on a gradient or a picture is left out (the colour behind it isn't one value), and so are disabled
buttons. Catches things like the Videos cards in dark mode, whose cream card kept the dark mode's light ink.
Skipped when Playwright or a Chromium build isn't installed.
"""
import os

import pytest

from .test_app import env  # noqa: F401  (fixture)
from .test_ui import app_url  # noqa: F401  (fixture)

if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api as playwright
else:
    playwright = pytest.importorskip("playwright.sync_api")

MIN_RATIO = 3.0

ROUTES = [
    ("#/photos", None),
    ("#/photos?mode=gallery", None),
    ("#/photos?mode=gallery", ("fill", "header.top input[type=search]", "Al")),
    ("#/photos?mode=gallery&photo=2", ("click", "text=Add tag")),
    ("#/videos", None),
    ("#/documents", None),
    ("#/manage", None),
    ("#/manage?tool=box-checklist", None),
    ("#/manage?tool=dupes", None),
    ("#/manage?tool=phones", None),
    ("#/events", None),
    ("#/people", None),
    ("#/people?sub=places", None),
    ("#/review", None),
    ("#/vault", ("click", "text=Set a passcode")),
]

LOW_CONTRAST = r"""() => {
  const parse = (c) => {
    let m = c.match(/color\(srgb ([^)]+)\)/);
    if (m) { const p = m[1].split(/[ \/]+/).filter(Boolean).map(Number); return { r: p[0] * 255, g: p[1] * 255, b: p[2] * 255, a: p.length > 3 ? p[3] : 1 }; }
    m = c.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(/[ ,\/]+/).filter(Boolean).map(Number);
    return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 };
  };
  const lum = ({ r, g, b }) => { const f = (v) => { v /= 255; return v <= .03928 ? v / 12.92 : Math.pow((v + .055) / 1.055, 2.4); }; return .2126 * f(r) + .7152 * f(g) + .0722 * f(b); };
  const over = (top, bot) => ({ r: top.r * top.a + bot.r * (1 - top.a), g: top.g * top.a + bot.g * (1 - top.a), b: top.b * top.a + bot.b * (1 - top.a), a: 1 });
  const behind = (el) => {
    const layers = [];
    for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
      const cs = getComputedStyle(e);
      if (cs.backgroundImage !== 'none' && e !== document.body && e !== document.documentElement) return null;
      const c = parse(cs.backgroundColor);
      if (c && c.a > 0) { layers.push(c); if (c.a >= 1) break; }
    }
    let base = (!layers.length || layers[layers.length - 1].a < 1) ? parse(getComputedStyle(document.documentElement).backgroundColor) : { r: 0, g: 0, b: 0, a: 1 };
    for (let i = layers.length - 1; i >= 0; i--) base = over(layers[i], base);
    return base;
  };
  const bad = [];
  const seen = new Set();
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n; (n = walker.nextNode());) {
    const el = n.parentElement;
    if (!n.textContent.trim() || !el || seen.has(el)) continue;
    seen.add(el);
    if (el.closest('[hidden], button:disabled, .viewer .stage')) continue;
    const cs = getComputedStyle(el);
    const box = el.getBoundingClientRect();
    if (cs.visibility === 'hidden' || !box.width || !box.height) continue;
    let opacity = 1;
    for (let e = el; e; e = e.parentElement) opacity *= Number(getComputedStyle(e).opacity);
    const fg0 = parse(cs.color);
    if (opacity < .05 || !fg0 || fg0.a === 0) continue;
    const bg = behind(el);
    if (!bg) continue;
    const fg = over({ ...fg0, a: fg0.a * opacity }, bg);
    const a = lum(fg), b = lum(bg);
    const ratio = (Math.max(a, b) + .05) / (Math.min(a, b) + .05);
    if (ratio < %s) {
      const path = [];
      for (let e = el; e && e !== document.body && path.length < 3; e = e.parentElement) path.unshift(e.tagName.toLowerCase() + (typeof e.className === 'string' && e.className.trim() ? '.' + e.className.trim().split(/\s+/).join('.') : ''));
      bad.push(`${ratio.toFixed(2)} "${n.textContent.trim().slice(0, 30)}" ${path.join(' > ')}`);
    }
  }
  return bad;
}""" % MIN_RATIO


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_text_is_readable(app_url, theme):  # noqa: F811
    with playwright.sync_playwright() as p:
        exe = next((x for x in ("/usr/bin/google-chrome", "/opt/pw-browsers/chromium") if os.path.exists(x)), None)
        try:
            browser = p.chromium.launch(executable_path=exe) if exe and exe.endswith("chrome") else p.chromium.launch()
        except Exception as e:
            if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                raise
            pytest.skip(f"no browser: {e}")
        pg = browser.new_page(viewport={"width": 1300, "height": 850})
        pg.add_init_script(f"localStorage.setItem('fp.theme', '\"{theme}\"'); localStorage.setItem('fp.side', 'true')")
        problems = []
        for route, act in ROUTES:
            pg.goto("about:blank")
            pg.goto(app_url + route)
            pg.wait_for_load_state("networkidle")
            pg.wait_for_timeout(300)
            if act:
                # a "What's new" note can pop up on its own: it's checked like any page, then closed
                problems += [f"{route} (note): {x}" for x in pg.evaluate(LOW_CONTRAST)]
                while pg.locator(".modal-bg").count():
                    pg.keyboard.press("Escape")
                    pg.wait_for_timeout(100)
                if act[0] == "fill":
                    pg.fill(act[1], act[2])
                else:
                    pg.click(act[1])
                pg.wait_for_timeout(400)
            problems += [f"{route} {act or ''}: {x}" for x in pg.evaluate(LOW_CONTRAST)]
        browser.close()
        assert not problems, f"hard to read in the {theme} look:\n" + "\n".join(problems)

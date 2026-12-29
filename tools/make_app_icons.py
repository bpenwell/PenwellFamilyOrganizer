"""Draw the app's own icons into familyphotos/web/icons.js.

One family of bold, solid shapes, like the hand and the photo in the logo: rounded corners, details cut out of the shape,
and at most one part in a lighter tone (the sleeve in the logo). Each icon is a list of steps on a 24 x 24 sheet, drawn in order:

  fill(shape)   a solid part            line(shape, w)   a solid line, w thick, with round ends
  cut(shape)    a part taken out        score(shape, w)  a line taken out
  tone(shape)   a part in the lighter tone
  over(shape)   a solid part in front of what is there, with a gap around it

A shape is SVG path data, or made by box(), dot(), turned() and star(). Everything is worked out here into one plain path for the solid
parts and one for the lighter ones, so the page draws an icon without masks (cheap, also with hundreds of tiles on screen).

Run after changing one:  python tools/make_app_icons.py            (needs: pip install skia-pathops picosvg)
To look at all of them:  python tools/make_app_icons.py --sheet icons.html
"""
from __future__ import annotations

import math
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(HERE, "familyphotos", "web", "icons.js")
GAP = 1.5  # what stays free around a part in front of another


def box(x, y, w, h, r=0):
    r = min(r, w / 2, h / 2)
    a = f"a{r} {r} 0 0 1 "
    return f"M{x + r} {y}h{w - 2 * r}{a}{r} {r}v{h - 2 * r}{a}{-r} {r}h{2 * r - w}{a}{-r} {-r}v{2 * r - h}{a}{r} {-r}Z"


def dot(x, y, r):
    return f"M{x - r} {y}a{r} {r} 0 1 1 {2 * r} 0a{r} {r} 0 1 1 {-2 * r} 0Z"


def star(x, y, r, inner=0.5, points=5):
    at = [(x + math.sin(math.pi * i / points) * (r if i % 2 == 0 else r * inner), y - math.cos(math.pi * i / points) * (r if i % 2 == 0 else r * inner))
          for i in range(2 * points)]
    return "M" + "L".join(f"{a:.3f} {b:.3f}" for a, b in at) + "Z"


def sparkle(x, y, r):
    c = r * 0.36
    return (f"M{x} {y - r}Q{x + c} {y - c} {x + r} {y}Q{x + c} {y + c} {x} {y + r}Q{x - c} {y + c} {x - r} {y}Q{x - c} {y - c} {x} {y - r}Z")


def turned(steps, degrees, x=12, y=12):
    return [(*s[:3], (degrees, x, y)) for s in steps]


def fill(d, round_=0): return ("fill", d, round_, None)
def line(d, w=3): return ("line", d, w, None)
def cut(d, round_=0): return ("cut", d, round_, None)
def score(d, w=2): return ("score", d, w, None)
def tone(d, round_=0): return ("tone", d, round_, None)
def over(d, round_=0): return ("over", d, round_, None)


FOLDER = "M2 6.5a2.5 2.5 0 0 1 2.5-2.5h4.3a2.5 2.5 0 0 1 1.9.9L12.2 6.7h7.3A2.5 2.5 0 0 1 22 9.2v8.8a2.5 2.5 0 0 1-2.5 2.5h-15A2.5 2.5 0 0 1 2 18Z"
TAG = "M2.5 4.5a2 2 0 0 1 2-2h7a3 3 0 0 1 2.1.9l7.4 7.4a3 3 0 0 1 0 4.2l-6 6a3 3 0 0 1-4.2 0l-7.4-7.4a3 3 0 0 1-.9-2.1Z"
BUBBLE = "M5 2.5h14a3 3 0 0 1 3 3v9a3 3 0 0 1-3 3h-6.3l-4.8 4a1.1 1.1 0 0 1-1.8-.8v-3.2H5a3 3 0 0 1-3-3v-9a3 3 0 0 1 3-3Z"
PAGE = "M4 4.3a2.8 2.8 0 0 1 2.8-2.8h6.2v5a2.8 2.8 0 0 0 2.8 2.8H20v10.4a2.8 2.8 0 0 1-2.8 2.8H6.8A2.8 2.8 0 0 1 4 19.7Z"
FOLD = "M14.8 1.9 19.6 6.7a.5.5 0 0 1-.3.8h-3.5a1 1 0 0 1-1-1Z"
HEART = "M12 18.2c-2.6-1.9-4.7-3.7-4.7-5.9a2.5 2.5 0 0 1 4.7-1.2 2.5 2.5 0 0 1 4.7 1.2c0 2.2-2.1 4-4.7 5.9Z"
ASK = "M9.1 9.2a2.9 2.9 0 1 1 4.5 2.5c-1.1.7-1.6 1.3-1.6 2.3"
PERSON = [fill(dot(9, 7.3, 4.3)), fill("M1.5 20.3a7.5 7.5 0 0 1 15 0 1.2 1.2 0 0 1-1.2 1.2H2.7a1.2 1.2 0 0 1-1.2-1.2Z")]


def clock(x, y, r):
    return [over(dot(x, y, r)), score(f"M{x} {y - r * .5}V{y + r * .08}l{r * .36} {r * .26}", max(1.5, r * .24))]


def picture(x, y, w, h, r, front=False):
    """A print with a sun and hills cut out of it, like the photo in the logo."""
    sun = min(w, h) * .115
    return [(over if front else fill)(box(x, y, w, h, r)), cut(dot(x + w * .68, y + h * .32, sun)),
            cut(f"M{x + w * .17} {y + h * .8}L{x + w * .38} {y + h * .48}L{x + w * .55} {y + h * .66}L{x + w * .66} {y + h * .55}L{x + w * .83} {y + h * .8}Z", 1)]


def pencil(x, y, size, degrees=45):
    """Point down at the middle before it is turned."""
    w = size * .3
    return turned([over(f"M{x - w / 2} {y - size / 2 + 1}a1 1 0 0 1 1-1h{w - 2}a1 1 0 0 1 1 1v{size * .68}L{x} {y + size / 2}L{x - w / 2} {y - size / 2 + 1 + size * .68}Z"),
                   score(f"M{x - w} {y - size * .27}h{2 * w}", 1.2)], degrees, x, y)


def drive(y=0, front=fill):
    return [fill(f"M7.3 {4 + y}h9.4a2.5 2.5 0 0 1 2.3 1.5l2.3 5.3a1 1 0 0 1-.9 1.4H3.6a1 1 0 0 1-.9-1.4L5 {5.5 + y}a2.5 2.5 0 0 1 2.3-1.5Z"),
            front(box(2, 13.6 + y, 20, 7, 2.4)), cut(dot(17.8, 17.1 + y, 1.35)), score(f"M6 {17.1 + y}h5.5")]


ICONS = {
    # the boxes and the tools on Manage
    "checklist": [fill(box(3.5, 3.2, 17, 19, 3.2)), over(box(8, 1.2, 8, 4.4, 1.7)), score("m7 11 1.6 1.6 2.7-3.2M14 11.2h3M7 17l1.6 1.6 2.7-3.2M14 17.2h3")],
    "import": [line("M12 2.8v10.5"), line("m7.1 9 4.9 4.9L16.9 9"), line("M3.3 15.5v2.3a3 3 0 0 0 3 3h11.4a3 3 0 0 0 3-3v-2.3")],
    "clean": [*turned([fill(box(10.6, -1.5, 2.8, 12, 1.4)), fill(box(7.6, 9.3, 8.8, 3.2, 1.3)),
                       fill("M7.9 14h8.2l1.8 7.6a1.1 1.1 0 0 1-1.1 1.4H7.2a1.1 1.1 0 0 1-1.1-1.4Z"), score("M10.3 18.5v5M13.7 18.5v5", 1.4)], 42, 12.5, 11.5),
              tone(sparkle(5.6, 5.8, 4.4)), tone(sparkle(19.6, 18.6, 3.2))],
    "folder": [tone("M2 6.5a2.5 2.5 0 0 1 2.5-2.5h4.3a2.5 2.5 0 0 1 1.9.9L12.2 6.7h6.6a2 2 0 0 1 2 2v3H2Z"), over(box(2, 10, 20, 10.6, 2.5))],
    "share": [fill(box(2, 7.2, 20, 5, 1.5)), fill("M3.5 13.7h17v5.8a2.5 2.5 0 0 1-2.5 2.5H6a2.5 2.5 0 0 1-2.5-2.5Z"), score("M12 7v16", 2),
              line("M12 6.5C8.5 6.5 6.9 5.5 6.9 4S9.9 1.5 12 6.5c2.1-5 5.1-4 5.1-2.5S15.5 6.5 12 6.5Z", 2.2)],
    "settings": [fill(dot(12, 12, 7.4)), *[s for i in range(8) for s in turned([fill(box(9.9, 1.3, 4.2, 5, 1.3))], i * 45)], cut(dot(12, 12, 3.3))],
    "phone": [fill(box(5, 1.2, 14, 21.6, 3.4)), cut(box(7.5, 4.4, 9, 12.2, 1)), fill(dot(13.9, 7.9, 1.35)),
              fill("M8.3 15.8v-2.6l2.2-2.5 2 2.2 1.2-1.2 2 2v2.1Z", .6), score("M11 19.7h2", 1.9)],
    "drive": drive(),
    "card": [fill("M4 4.5A2.8 2.8 0 0 1 6.8 1.7h7.6a2.8 2.8 0 0 1 2 .8l2.8 2.8a2.8 2.8 0 0 1 .8 2v12.2a2.8 2.8 0 0 1-2.8 2.8H6.8A2.8 2.8 0 0 1 4 19.5Z"),
             score("M8 5v3.2M11.5 5v3.2M15 5.5v2.7", 1.9)],
    "merge": [tone("M7 1.8h6.2a3 3 0 0 1 2.1.9l6.6 6.6a3 3 0 0 1 0 4.2l-5.8 5.8a3 3 0 0 1-4.2 0L7 14.5Z"),
              over("M1.8 8.5a2 2 0 0 1 2-2h4.7a3 3 0 0 1 2.1.9l4.9 4.900a3 3 0 0 1 0 4.2l-4.5 4.5a3 3 0 0 1-4.200 0l-4.1-4.1a3 3 0 0 1-.9-2.1Z"), cut(dot(6.1, 10.8, 1.6))],
    "longtasks": [fill(box(4.2, 1.5, 15.6, 3.4, 1.7)), fill(box(4.2, 19.1, 15.6, 3.4, 1.7)),
                  fill("M6.3 6.3h11.4v1c0 2.1-1.3 3.7-3.3 4.7 2 1 3.3 2.6 3.3 4.7v1H6.3v-1c0-2.1 1.3-3.7 3.3-4.7-2-1-3.3-2.6-3.3-4.7Z"),
                  cut("M8.9 6.2h6.2c0 1.5-.9 2.6-3.1 3.4-2.2-.8-3.1-1.9-3.1-3.4Z")],
    "screenshots": [line("M3 7.5V5.2a2.2 2.2 0 0 1 2.2-2.2h2.3M16.5 3h2.3A2.2 2.2 0 0 1 21 5.2v2.3M21 16.5v2.3a2.2 2.2 0 0 1-2.2 2.2h-2.3M7.5 21H5.2A2.2 2.2 0 0 1 3 18.8v-2.3", 2.7),
                    fill(box(7.8, 5.8, 8.4, 12.4, 2)), score("M11.3 15.8h1.4", 1.5)],
    "dupes": [tone(box(8, 2, 14, 14, 3)), *picture(2, 7.5, 14.5, 14.5, 3, True)],
    "blurry": [fill("M12 1.9c.5 0 .9.2 1.2.6 2.5 3 6.3 8 6.3 12a7.5 7.5 0 0 1-15 0c0-4 3.8-9 6.3-12 .3-.4.7-.6 1.2-.6Z"), score("M8.3 14.8a3.7 3.7 0 0 0 3.4 3.7", 2)],
    "thumbs": [fill(box(1.8, 3, 20.4, 18, 3.6)), cut(box(4.6, 5.8, 14.8, 12.4, 1.2)), fill(box(10.6, 10.8, 7.4, 6, 1.3))],
    "dates": [fill(dot(12, 12, 10)), score("M12 6.5v6l4 2.4", 2.5)],
    "organize": [fill(FOLDER), score("M6.5 11h11M6.5 14h7M6.5 17h3.5", 1.9)],
    "deleted": [fill(box(2.8, 4.6, 18.4, 3.3, 1.65)), line("M8.9 5V4a1.3 1.3 0 0 1 1.3-1.3h3.6A1.3 1.3 0 0 1 15.1 4v1", 2.2),
                fill("M4.8 9.4h14.4l-.9 10.3a2.7 2.7 0 0 1-2.7 2.5H8.4a2.7 2.7 0 0 1-2.7-2.5Z"), score("M9.9 12.8l.3 5.8M14.1 12.8l-.3 5.8", 1.9)],
    "clone": [tone(box(9.5, 1.5, 12.5, 16, 2.8)), over(box(2, 6, 12.5, 16.5, 2.8)), cut(dot(11, 19, 1.25)), score("M5.7 10h5.1M5.7 13.3h5.1", 1.8)],
    "secondcheck": [fill("M11.1 1.7a2.6 2.6 0 0 1 1.8 0l6.2 2.3a2.3 2.3 0 0 1 1.5 2.2v5.2c0 5-3.2 8.7-7.7 10.7a2.2 2.2 0 0 1-1.8 0c-4.5-2-7.7-5.7-7.7-10.7V6.2A2.3 2.3 0 0 1 4.9 4Z"),
                    score("m7.7 12 3.1 3.1 5.6-6.1", 2.6)],
    "scan": [line("M19.6 14.8A8.2 8.2 0 1 1 18.3 6.6"), fill("M20.6 2.6v6.9h-6.9Z", 1.6)],
    "original": [fill(FOLDER), *clock(17, 16.5, 6)],
    "samefolders": [tone("M7 4.2a2.2 2.2 0 0 1 2.2-2.2h3.2a2.2 2.2 0 0 1 1.7.8L15.3 4.2h4.7a2.2 2.2 0 0 1 2.2 2.2v7a2.2 2.2 0 0 1-2.2 2.2H9.2A2.2 2.2 0 0 1 7 13.4Z"),
                    over("M1.8 10.2a2.2 2.2 0 0 1 2.2-2.2h3.2a2.2 2.2 0 0 1 1.7.8l1.2 1.4h4.7a2.2 2.2 0 0 1 2.2 2.2v7.4a2.2 2.2 0 0 1-2.2 2.2H4a2.2 2.2 0 0 1-2.2-2.2Z")],
    "labels": [fill(FOLDER), cut(HEART, .5)],
    "tagging": [fill(sparkle(9.8, 13.4, 9)), tone(sparkle(19, 5.2, 4.4))],
    "transcribe": [fill(BUBBLE), score("M6.7 8.8v2.4M10.2 6.5v7M13.8 7.8v4.4M17.3 9.2v1.6", 2)],
    "jobs": [line("M2.5 12.5h3.7L9.3 4.3l5.2 15.4 3-7.2h4", 3)],
    "videos": [fill(box(1.8, 4, 20.4, 16, 3.6)), cut("M10 8.8v6.4l5.3-3.2Z", 1.2)],
    "tidy": [fill(TAG), cut(dot(7.4, 7.4, 1.7)), over(dot(17.3, 17.3, 5.9)), score("m14.7 17.4 1.9 1.9 3.3-3.6", 1.9)],
    "info": [fill(dot(12, 12, 10)), cut(dot(12, 7.3, 1.6)), score("M12 11.5v5.5", 2.8)],
    "carry": [fill(box(5.2, 9.4, 13.6, 13, 3.2)), fill("M7.4 8.1V3.2a1.6 1.6 0 0 1 1.6-1.6h6a1.6 1.6 0 0 1 1.6 1.6v4.9Z"), cut(box(9.3, 3.9, 1.8, 2.2, .4)), cut(box(12.9, 3.9, 1.8, 2.2, .4)), cut(HEART.replace("M12 18.2", "M12 20.2"), .4)],
    "progress": [fill("M6.8 3.2a1.2 1.2 0 0 1 1.2-1.2h8a1.2 1.2 0 0 1 1.2 1.2v6.3a5.2 5.2 0 0 1-10.4 0Z"),
                 line("M7 4.7H3.4v1.1a4.3 4.3 0 0 0 4 4.3M17 4.7h3.6v1.1a4.3 4.3 0 0 1-4 4.3", 2.3), line("M12 13.5v5", 3.2), fill(box(6.5, 18.2, 11, 3.8, 1.6))],
    "help": [fill(dot(12, 12, 10)), score(ASK, 2.5), cut(dot(12, 17.3, 1.55))],
    "desktop": [fill(box(1.8, 2.5, 20.4, 14.2, 3)), cut(box(5.2, 5.9, 5.6, 5.6, 1.5)), line("M12 16v4", 3.4), fill(box(6.8, 18.9, 10.4, 3, 1.5))],
    "quit": [line("M12 2.7v8.8", 3.2), line("M6.9 6a8.2 8.2 0 1 0 10.2 0", 3.2)],
    "updates": [fill(dot(12, 12, 10)), score("M12 16.9V8M7.9 11.3 12 7.2l4.1 4.1", 2.6)],
    "licence": turned([fill(dot(12, 6.3, 6)), cut(dot(12, 5, 1.9)), fill(box(10.2, 10, 3.6, 13.6, 1.5)), fill(box(11.5, 15.6, 6, 3, 1)), fill(box(11.5, 20, 4.8, 3, 1))], 42, 12, 12),
    "diagnostics": [fill(BUBBLE), score("M12 6.3v4.2", 2.7), cut(dot(12, 14.1, 1.5))],
    "opensource": [fill(box(2, 2, 20, 20, 4.4)), score("m9 8-4 4 4 4M15 8l4 4-4 4", 2.4)],
    "drives": [fill("M12 4.3 20 13H4Z", 2.6), fill(box(2.7, 16.6, 18.6, 4.4, 1.9))],
    "events": [fill(box(2, 3.6, 20, 18.4, 3.4)), score("M2 9.3h20", 1.5), over(box(6, 1.3, 3, 5.2, 1.5)), over(box(15, 1.3, 3, 5.2, 1.5)), cut(star(12, 15.7, 4), .7)],
    "people": [tone(dot(17, 8, 3.7)), tone("M13 14.5a6.5 6.5 0 0 1 10 5.5 1.5 1.5 0 0 1-1.5 1.5H13Z"), *[("over", *s[1:]) for s in PERSON]],
    "naming": [*PERSON, *pencil(17.6, 14.6, 14)],
    "review": [fill(BUBBLE), score("M9.8 7.8a2.3 2.3 0 1 1 3.5 2c-.9.5-1.3.9-1.3 1.7", 2.1), cut(dot(12, 14.4, 1.3))],
    "archive": [fill(box(1.8, 2.8, 20.4, 5.8, 1.9)), fill("M3.3 10.2h17.4v8.6a2.7 2.7 0 0 1-2.7 2.7H6a2.7 2.7 0 0 1-2.7-2.7Z"), score("M9.5 13.8h5", 2.3)],
    "lock": [line("M7.3 11V7.6a4.7 4.7 0 0 1 9.4 0V11", 3), fill(box(3.6, 9.8, 16.8, 12.4, 3.2)), cut(dot(12, 14.8, 1.9)), score("M12 15v3.2", 1.9)],
    # what stands in buttons, on photos and beside words
    "document": [fill(PAGE), tone(FOLD), score("M8 13h8M8 17h8", 2)],
    "photo": picture(2, 3, 20, 18, 3.6),
    "tag": [fill(TAG), cut(dot(7.6, 7.6, 1.9))],
    "pin": [fill("M12 1.4a8 8 0 0 1 8 8c0 5.2-4.8 10-6.8 12.2a1.6 1.6 0 0 1-2.4 0C8.8 19.4 4 14.6 4 9.4a8 8 0 0 1 8-8Z"), cut(dot(12, 9.4, 3.1))],
    "wifi": [line("M2.7 9.7a13.5 13.5 0 0 1 18.6 0", 3), line("M6.7 14.2a7.7 7.7 0 0 1 10.6 0", 3), fill(dot(12, 18.8, 2.3))],
    "hand": [line("M8 12V5.3M11.5 11V3.2M15 11V4.3M18.5 12.5V7.3", 2.6), fill("M6.7 11.5h13.1v4a6.8 6.8 0 0 1-6.8 6.8c-2.6 0-4.4-1-5.7-2.9L2.9 14.6a1.6 1.6 0 0 1 2.4-2l1.4 1.3Z")],
    "dice": turned([fill(box(2.8, 2.8, 18.4, 18.4, 4.6)), *[cut(dot(x, y, 1.75)) for x, y in ((7.6, 7.6), (16.4, 7.6), (12, 12), (7.6, 16.4), (16.4, 16.4))]], -12),
    "shuffle": [line("M2.5 6.5h2.7c2 0 3.3.9 4.4 2.6l3.6 5.8c1.1 1.7 2.4 2.6 4.4 2.6h2.9M2.5 17.5h2.7c1.5 0 2.6-.5 3.5-1.5M14.4 8c.9-1 1.9-1.5 3.2-1.5h2.9", 2.8),
                line("m18 3.2 3.3 3.3L18 9.8M18 14.2l3.3 3.3-3.3 3.3", 2.8)],
    "search": [line(dot(10.3, 10.3, 7), 3), line("m15.7 15.7 5.3 5.3", 3.8)],
    "recent": [line("M4.3 8.2A8.5 8.5 0 1 1 3.5 12.5", 2.8), fill("M2.6 3.2v6.3h6.3Z", 1.2), line("M12 7.8v4.7l3 1.9", 2.5)],
    "expand": [line("M14.5 3.5h6v6M20.5 3.5 14 10M9.5 20.5h-6v-6M3.5 20.5 10 14", 2.9)],
    "filter": [fill("M3.5 4.5h17L14.2 12v5.6L9.8 20v-8Z", 2.4)],
    "play": [fill("M7.5 5v14l11.5-7Z", 3)],
    "pause": [fill(box(4.6, 3.5, 5.6, 17, 1.9)), fill(box(13.8, 3.5, 5.6, 17, 1.9))],
    "star": [fill(star(12, 12.8, 9.6), 1.8)],
    "starline": [fill(star(12, 12.8, 9.6), 1.8), cut(star(12, 12.8, 6), .8)],
    "check": [line("m4 12.9 5.3 5.3L20 6.6", 3.9)],
    "plus": [line("M12 4v16M4 12h16", 3.6)],
    "minus": [line("M4 12h16", 3.6)],
    "close": [line("m5.5 5.5 13 13M18.5 5.5l-13 13", 3.6)],
    "plus": [line("M12 4.5v15M4.5 12h15", 3.6)],
    "minus": [line("M4.5 12h15", 3.6)],
    "left": [line("m15.2 4.8-7.2 7.2 7.2 7.2", 3.6)],
    "right": [line("m8.8 4.8 7.2 7.2-7.2 7.2", 3.6)],
    "down": [line("m4.8 8.8 7.2 7.2 7.2-7.2", 3.6)],
    "arrowright": [line("M3.5 12h16M13 5.3l6.7 6.7-6.7 6.7", 3.3)],
    "arrowup": [line("M12 20.5v-16M5.3 11 12 4.3l6.7 6.7", 3.3)],
    "arrowdown": [line("M12 3.5v16M5.3 13l6.7 6.7 6.7-6.7", 3.3)],
    "undo": [line("M4.5 8.8h9.7a5.7 5.7 0 0 1 0 11.4H9M8.9 3.8l-5 5 5 5", 3.1)],
    "turnleft": [line("M4.4 14.8A8.2 8.2 0 1 0 5.7 6.6"), fill("M3.4 2.6v6.9h6.9Z", 1.6)],
    "turnright": [line("M19.6 14.8A8.2 8.2 0 1 1 18.3 6.6"), fill("M20.6 2.6v6.9h-6.9Z", 1.6)],
    "crop": [line("M6.7 2.2v12.6a2.5 2.5 0 0 0 2.5 2.5h12.6"), line("M2.2 6.7h2M10.6 6.7h4.2a2.5 2.5 0 0 1 2.5 2.5v4.2M17.3 19.8v2")],
    "light": [fill(dot(12, 12, 5)), *[line(f"M{12 + 8.6 * math.cos(a):.3f} {12 + 8.6 * math.sin(a):.3f}L{12 + 9.9 * math.cos(a):.3f} {12 + 9.9 * math.sin(a):.3f}", 2.6) for a in (math.pi * i / 4 for i in range(8))]],
    "auto": [fill(box(1.8, 2.5, 20.4, 14.2, 3)), cut(box(4.6, 5.3, 14.8, 8.6, .8)), line("M12 16v4", 3.4), fill(box(6.8, 18.9, 10.4, 3, 1.5))],
    "dark": [fill("M20.9 14.7A9.6 9.6 0 1 1 9.3 3.1a1 1 0 0 1 1.2 1.3A7.3 7.3 0 0 0 19.6 13.5a1 1 0 0 1 1.3 1.2Z")],
    "warn": [fill("M12 4.5 20.5 19h-17Z", 3.4), score("M12 9.3v4", 2.5), cut(dot(12, 17, 1.4))],
}


def bake(steps) -> tuple[str, str]:
    import pathops
    from picosvg.svg_transform import Affine2D
    from picosvg.svg_types import SVGPath

    def shape(d, width=0, solid=True, at=None):
        p = SVGPath(d=d)
        if at:
            p = p.apply_transform(Affine2D.identity().rotate(math.radians(at[0]), at[1], at[2]))
        path = pathops.Path()
        for cmd, a in p.explicit_lines().expand_shorthand().absolute().arcs_to_cubics():
            {"M": path.moveTo, "L": path.lineTo, "C": path.cubicTo, "Q": path.quadTo, "Z": path.close}[cmd](*a)
        out = pathops.Path()
        if solid:
            out = pathops.op(path, pathops.Path(), pathops.PathOp.UNION)
        if width:
            path.stroke(width, pathops.LineCap.ROUND_CAP, pathops.LineJoin.ROUND_JOIN, 4)
            path.convertConicsToQuads()
            out = pathops.op(out, path, pathops.PathOp.UNION)
        return out

    U, D = pathops.PathOp.UNION, pathops.PathOp.DIFFERENCE
    solid, soft = pathops.Path(), pathops.Path()
    for kind, d, w, at in steps:
        s = shape(d, w, kind not in ("line", "score"), at)
        if kind in ("fill", "line"):
            solid = pathops.op(solid, s, U)
        elif kind == "tone":
            soft = pathops.op(soft, s, U)
        else:
            gone = shape(d, 2 * GAP + (w or 0), True, at) if kind == "over" else s
            solid, soft = pathops.op(solid, gone, D), pathops.op(soft, gone, D)
            if kind == "over":
                solid = pathops.op(solid, s, U)

    def words(path):
        path.convertConicsToQuads()
        n = lambda v: f"{round(v, 2):g}".replace("0.", ".", 1) if abs(v) < 1 else f"{round(v, 2):g}"
        name = {"MOVE": "M", "LINE": "L", "QUAD": "Q", "CUBIC": "C", "CLOSE": "Z"}
        return "".join(name[verb.name] + " ".join(f"{n(x)} {n(y)}" for x, y in pts) for verb, pts in path)

    return words(solid), words(soft)


HEAD = """'use strict';
/* The app's own icons: icon('lock'). Made by tools/make_app_icons.py, which has the drawings; change them there, not here.
   Each is one path for the solid parts and, after a |, one for the parts in a lighter tone. They take the colour of the words around them,
   and their size too (1.15em) where a style sheet doesn't say otherwise (icons.css). Never an emoji or a sign from a font in their place:
   those look different on every computer (tests/test_icons.py). */
const ICONS = {
"""
TAIL = """};
function icon(name, cls = '') {
  const s = h('span', { class: 'icon' + (cls ? ' ' + cls : ''), 'aria-hidden': 'true' });
  const [solid, soft] = ICONS[name].split('|');
  s.innerHTML = `<svg viewBox="0 0 24 24" fill="currentColor">${soft ? `<path opacity=".5" d="${soft}"/>` : ''}<path d="${solid}"/></svg>`;
  return s;
}
// An icon and the words after it, for a button or a line: withIcon('check', 'Keep')
const withIcon = (name, ...words) => [icon(name, 'lead'), ...words];
"""


def main() -> int:
    baked = {k: bake(v) for k, v in ICONS.items()}
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write(HEAD + "".join(f"  {k}: '{'|'.join(filter(None, v))}',\n" for k, v in baked.items()) + TAIL)
    print(f"{len(baked)} icons, {os.path.getsize(OUT) / 1024:.0f} KB: {os.path.relpath(OUT, HERE)}")
    if "--sheet" in sys.argv:
        svg = lambda v, s: f'<svg width="{s}" height="{s}" viewBox="0 0 24 24" fill="currentColor"><path opacity=".5" d="{v[1]}"/><path d="{v[0]}"/></svg>'
        cells = "".join(f'<div>{svg(v, 56)}<p>{svg(v, 24)} {svg(v, 16)}</p>{k}</div>' for k, v in baked.items())
        with open(sys.argv[sys.argv.index("--sheet") + 1], "w", encoding="utf-8") as f:
            f.write("<meta charset=utf-8><style>body{background:#fbf5e8;color:#a8431f;font:12px sans-serif;display:grid;grid-template-columns:repeat(10,1fr);gap:18px 6px;text-align:center}p{margin:4px}</style>" + cells)
    return 0


if __name__ == "__main__":
    sys.exit(main())

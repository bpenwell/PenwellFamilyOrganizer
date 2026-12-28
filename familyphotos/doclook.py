"""Pictures of documents for the Documents tab, and the page that shows one that a browser can't open by itself.

* `thumbnail(path)` is the first page as a small picture: a PDF is drawn by PDFium, everything else is painted from what docread.py reads.
* `page(path)` is a Word file, spreadsheet or slide show as one plain web page: no scripts, nothing loaded from anywhere.
* `Looks` is the background job. It works like posters.py and writes only inside the library folder: the picture goes in `photos.thumb`, so
  hiding, archiving, copying and leaving a folder out take it along like the preview of a photo. AI tags and "On this day" leave documents out by kind.
  Documents on the screen come first (`first`). One that can't be shown is remembered in `document_looks`, and so is one that was begun twice and
  never finished: a file that takes the app down with it isn't tried forever.
"""
from __future__ import annotations

import base64
import hashlib
import html
import io
import os
import sqlite3
import threading

from PIL import Image, ImageDraw, ImageFont

from . import docread, drives, jobs
from .catalog import Library
from .docread import Break, Doc, Para, Picture, Table, Unreadable

RULE = 1             # goes up when thumbnails get better: the ones made before are made again
LONG_SIDE = 800      # words need more dots than a photo of the same size
PAGE = (816, 1056)   # a letter page as it is painted, before it is made smaller
MARGIN = 64
PX = 96 / 72         # dots of that page in a point
BIGGER = 1.22        # words a little bigger than on paper: the page is looked at small
INK, FAINT = (34, 34, 34), (214, 214, 214)
TRIES = 2
MAX_PDF_SIDE = 20000

_pdf = threading.Lock()  # PDFium does one thing at a time


# ------------------------------------------------------------------ the first page as a picture
def thumbnail(path: str) -> bytes | None:
    """A JPEG of the first page. None when the file can't be shown; OSError when the drive didn't give it."""
    with open(path, "rb") as f:
        head = f.read(1024)
    if b"%PDF-" in head:
        im = _pdf_page(path)
    else:
        try:
            doc = docread.read(path, first=True)
        except Unreadable:
            return None
        im = _paint(doc)
    if im is None:
        return None
    im.thumbnail((LONG_SIDE, LONG_SIDE), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    im.convert("RGB").save(out, "JPEG", quality=80, optimize=True)
    return out.getvalue()


def _pdf_page(source) -> Image.Image | None:
    import pypdfium2

    with _pdf:
        try:
            doc = pypdfium2.PdfDocument(source)
        except (pypdfium2.PdfiumError, ValueError):  # damaged, or with a password
            return None
        try:
            page = doc[0]
            try:
                w, h = page.get_size()
                if not (0 < w < MAX_PDF_SIDE and 0 < h < MAX_PDF_SIDE):
                    return None
                return page.render(scale=2 * LONG_SIDE / max(w, h)).to_pil().convert("RGB")
            finally:
                page.close()
        except (pypdfium2.PdfiumError, IndexError, ValueError):
            return None
        finally:
            doc.close()


def _picture(data: bytes, w: int, h: int) -> Image.Image | None:
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.width * im.height > 60_000_000:
                return None
            im.draft("RGB", (w, h))
            return im.convert("RGBA").resize((max(1, w), max(1, h)), Image.Resampling.LANCZOS)
    except Exception:  # noqa: BLE001 - a damaged picture in a document that is fine
        return None


_FONTS = {False: ("calibri.ttf", "segoeui.ttf", "arial.ttf", "/System/Library/Fonts/Helvetica.ttc", "/System/Library/Fonts/Supplemental/Arial.ttf",
                  "LiberationSans-Regular.ttf", "NotoSans-Regular.ttf", "DejaVuSans.ttf"),
          True: ("calibrib.ttf", "segoeuib.ttf", "arialbd.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf", "LiberationSans-Bold.ttf",
                 "NotoSans-Bold.ttf", "DejaVuSans-Bold.ttf")}
_found: dict[bool, str | None] = {}


class _Brush:
    """Writes on one picture. Its fonts are its own: they can't be shared between threads."""

    def __init__(self, im: Image.Image):
        self.im, self.d, self.fonts = im, ImageDraw.Draw(im), {}

    def font(self, px: float, bold: bool = False):
        key = (max(5, min(200, round(px))), bold)
        if key not in self.fonts:
            if bold not in _found:
                _found[bold] = next((n for n in _FONTS[bold] if self._opens(n)), None)
            name = _found[bold]
            self.fonts[key] = ImageFont.truetype(name, key[0]) if name else ImageFont.load_default(size=key[0])
        return self.fonts[key]

    @staticmethod
    def _opens(name: str) -> bool:
        try:
            ImageFont.truetype(name, 12)
            return True
        except OSError:
            return False

    def lines(self, para: Para, width: float, plain: float) -> list[tuple[float, float, list]]:
        """The paragraph broken into lines: (height, width, [(text, font, color, x)])."""
        big = {"h1": 1.7, "h2": 1.35, "h3": 1.15}.get(para.style, 1.0)
        out, now, x, tall = [], [], 0.0, 0.0

        def end():
            nonlocal now, x, tall
            out.append((tall or plain * big * 1.3, x, now))
            now, x, tall = [], 0.0, 0.0

        for r in para.runs:
            px = r.size * PX * self.zoom if r.size else plain * big
            font = self.font(px, r.bold or para.style != "p")
            color = tuple(int(r.color[i:i + 2], 16) for i in (0, 2, 4)) if r.color else INK
            for k, piece in enumerate(r.text[:6000].split("\n")):
                if k:
                    end()
                word = ""
                for word in _words(piece):
                    w = font.getlength(word)
                    if x and x + w > width and word.strip():
                        end()
                    while w > width and len(word) > 1:  # one long word
                        cut = max(1, int(len(word) * width / w))
                        now.append((word[:cut], font, color, x))
                        tall = max(tall, px * 1.3)
                        end()
                        word = word[cut:]
                        w = font.getlength(word)
                    now.append((word, font, color, x))
                    x += w
                    tall = max(tall, px * 1.3)
                if len(out) > 200:
                    return out
        if now or not out:
            end()
        return out

    zoom = 1.0

    def para(self, p: Para, x: float, y: float, width: float, bottom: float, plain: float) -> float:
        indent = 22 * self.zoom * p.bullet
        first = True
        for tall, wide, bits in self.lines(p, max(20, width - indent), plain):
            if y > bottom:
                break
            left = x + indent + {"center": (width - indent - wide) / 2, "right": width - indent - wide}.get(p.align, 0)
            if first and p.bullet:
                r = max(1.5, plain / 7)
                self.d.ellipse((left - 13 * self.zoom - r, y + tall / 2 - r, left - 13 * self.zoom + r, y + tall / 2 + r), fill=INK)
            first = False
            for words, font, color, at in bits:
                self.d.text((left + at, y + tall * 0.8), words, font=font, fill=color, anchor="ls")
            y += tall
        return y

    def blocks(self, blocks: list, x: float, y: float, width: float, bottom: float, plain: float, gap: float) -> float:
        for b in blocks:
            if y >= bottom:
                break
            if isinstance(b, Break):
                if y > MARGIN + 4:  # the first page ends here (a cover that starts with one is no page)
                    return bottom
            elif isinstance(b, Para):
                y = self.para(b, x, y + (gap * 1.5 if b.style != "p" else 0), width, bottom, plain) + gap
            elif isinstance(b, Picture):
                w, h = b.width * PX, b.height * PX
                if not (w and h):
                    try:
                        with Image.open(io.BytesIO(b.data)) as im:
                            w, h = im.size
                    except Exception:  # noqa: BLE001
                        continue
                k = min(1, width / w, (PAGE[1] - 2 * MARGIN) / h)
                im = _picture(b.data, round(w * k), round(h * k))
                if im:
                    self.im.paste(im, (round(x), round(y)), im)
                    y += im.height + gap
            elif isinstance(b, Table):
                y = self.table(b, x, y, width, bottom, plain) + gap
        return y

    def table(self, t: Table, x: float, y: float, width: float, bottom: float, plain: float) -> float:
        cols = max((len(r) for r in t.rows), default=0)
        for row in t.rows if cols else ():
            if y >= bottom:
                break
            wide = width / max(1, len(row))
            under = max((self.blocks(c, x + i * wide + 6, y + 4, wide - 12, bottom, plain, 2) for i, c in enumerate(row)), default=y) + 2
            for i in range(len(row)):
                self.d.rectangle((x + i * wide, y, x + (i + 1) * wide, under), outline=FAINT)
            y = under
        return y


def _words(s: str) -> list[str]:
    out, word = [], ""
    for ch in s:
        word += ch
        if ch == " " or ord(ch) > 0x2E80:  # Chinese and Japanese break anywhere
            out.append(word)
            word = ""
    return out + ([word] if word else [])


def _paint(doc: Doc) -> Image.Image | None:
    if doc.pdf:
        return _pdf_page(doc.pdf)
    if doc.picture:
        try:
            with Image.open(io.BytesIO(doc.picture)) as im:
                im.draft("RGB", (LONG_SIDE * 2, LONG_SIDE * 2))
                return im.convert("RGB")
        except Exception:  # noqa: BLE001
            return None
    if doc.slides:
        return _paint_slide(doc.slides[0])
    im = Image.new("RGB", PAGE, "white")
    brush = _Brush(im)
    if doc.sheets:
        _paint_sheet(brush, doc.sheets[0])
    else:
        brush.zoom = BIGGER
        brush.blocks(doc.blocks or [], MARGIN, MARGIN, PAGE[0] - 2 * MARGIN, PAGE[1] - MARGIN / 2, doc.points * PX * BIGGER, 8)
    return im


def _paint_sheet(brush: _Brush, sheet) -> None:
    font, bold = brush.font(20), brush.font(20, True)
    tall, x, d = 32, 0.0, brush.d
    rows = sheet.rows[:PAGE[1] // tall + 1]
    for c in range(max((len(r) for r in rows), default=0)):
        cells = [r[c] if c < len(r) else None for r in rows]
        wide = min(330, max([64] + [(bold if q.bold else font).getlength(q.text[:60]) + 16 for q in cells if q]))
        d.rectangle((x, 0, PAGE[0], PAGE[1]), fill="white")  # what ran over from the column before ends here
        for i, q in enumerate(cells):
            if q and q.text:
                f, y = bold if q.bold else font, i * tall + tall / 2
                words = q.text.replace("\n", " ")[:80]
                d.text((x + wide - 7 if q.right else x + 7, y), words, font=f, fill=INK, anchor="rm" if q.right else "lm")
        x += wide
        if x > PAGE[0]:
            break
        d.line((x, 0, x, PAGE[1]), fill=FAINT)
    for i in range(1, PAGE[1] // tall + 1):
        d.line((0, i * tall, PAGE[0], i * tall), fill=(228, 228, 228))


def _paint_slide(s) -> Image.Image:
    w = 1200
    h = max(300, min(2400, round(w / s.ratio)))
    im = Image.new("RGB", (w, h), f"#{s.back}")
    brush = _Brush(im)
    brush.zoom = h / PX / 540  # a slide is 540 points high
    for it in s.items:
        box = [round(v) for v in (it.x * w, it.y * h, (it.x + it.w) * w, (it.y + it.h) * h)]
        if it.fill and box[2] > box[0] and box[3] > box[1]:
            brush.d.rectangle(box, fill=f"#{it.fill}")
        if it.picture and 0 < it.w <= 3 and 0 < it.h <= 3:
            pic = _picture(it.picture, box[2] - box[0], box[3] - box[1])
            if pic:
                im.paste(pic, (box[0], box[1]), pic)
        if it.paras:
            pad, plain = 10, 18 * PX * brush.zoom
            wide = max(30, box[2] - box[0] - 2 * pad)
            tall = sum(t for p in it.paras for t, _, _ in brush.lines(p, max(20, wide - 22 * brush.zoom * p.bullet), plain))
            y = box[1] + pad + (max(0, box[3] - box[1] - 2 * pad - tall) / 2 if it.middle else 0)
            for p in it.paras:
                y = brush.para(p, box[0] + pad, y, wide, h, plain)
    return im


# ------------------------------------------------------------------ the whole document as a page
_STYLE = """
:root{color-scheme:light}*{box-sizing:border-box}
body{margin:0;background:#e9e4db;color:#222;font:15px/1.5 Calibri,Carlito,"Segoe UI",Helvetica,Arial,sans-serif;overflow-wrap:anywhere}
.page{background:#fff;max-width:820px;min-height:100vh;margin:0 auto;padding:clamp(20px,8vw,76px);box-shadow:0 1px 12px rgba(0,0,0,.18)}
.wide{padding:0 0 24px}
p{margin:0 0 .55em;white-space:pre-wrap;min-height:.7em}h1,h2,h3{line-height:1.25;margin:1em 0 .4em;white-space:pre-wrap}h1{font-size:26px}h2{font-size:20px}h3{font-size:17px}
img{max-width:100%;height:auto;display:block;margin:.6em 0}
hr{border:0;border-top:1px dashed #bbb;margin:2em 0}
.page table{border-collapse:collapse;width:100%;margin:.5em 0 1em}.page td{border:1px solid #d6d6d6;padding:4px 8px;vertical-align:top}
.page td p:last-child{margin:0}
.b{position:relative}.b::before{content:"•";position:absolute;margin-left:-1.1em}
.sheet{overflow-x:auto}.sheet table{border-collapse:collapse;background:#fff;font-size:14px}
.sheet td{border:1px solid #dcdcdc;padding:3px 8px;white-space:pre-wrap;max-width:420px;min-width:56px;height:26px;vertical-align:bottom;overflow-wrap:normal}
.r{text-align:right;white-space:nowrap!important}.name{font-size:16px;margin:0;padding:18px 14px 8px;background:#fff}
.note{color:#6a6258;font-size:13px;padding:12px 14px;margin:0}
.slides{max-width:1000px;margin:0 auto;padding:18px;display:grid;gap:18px}
.slide{position:relative;overflow:hidden;width:100%;box-shadow:0 1px 12px rgba(0,0,0,.22);container-type:inline-size}
.slide>div{position:absolute;overflow:visible;padding:.8cqw;display:flex;flex-direction:column}
.slide>div.m{justify-content:center}.slide p{margin:0;line-height:1.25;min-height:0}.slide img{position:absolute;inset:0;width:100%;height:100%;margin:0}
"""


def page(path: str) -> bytes:
    """Raises docread.Unreadable when there's nothing to show."""
    doc = docread.read(path)
    body: list[str] = []
    if doc.picture:
        body = [f'<div class="page">{_img(doc.picture)}</div>']
    elif doc.pdf:
        im = _pdf_page(doc.pdf)
        if im is None:
            raise Unreadable()
        out = io.BytesIO()
        im.save(out, "JPEG", quality=85)
        body = [f'<div class="page">{_img(out.getvalue())}</div>']
    elif doc.slides:
        body = ['<div class="slides">', *(_slide(s) for s in doc.slides), "</div>"]
    elif doc.sheets:
        for s in doc.sheets:
            body.append(f'<h2 class="name">{html.escape(s.name)}</h2><div class="sheet"><table>')
            wide = max((len(r) for r in s.rows), default=0)
            for row in s.rows:
                body.append("<tr>" + "".join(f'<td{" class=r" if q.right else ""}>{_strong(html.escape(q.text), q.bold)}</td>' for q in row) + "<td></td>" * (wide - len(row)) + "</tr>")
            body.append("</table></div>")
            if s.more:
                body.append('<p class="note">This sheet goes on. Open it on this computer to see the rest.</p>')
    else:
        body = ['<div class="page">', *_flow(doc.blocks or []), "</div>"]
        if doc.more:
            body.append('<p class="note">This document goes on. Open it on this computer to see the rest.</p>')
    return ('<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src data:; style-src \'unsafe-inline\'">'
            f'<meta name="viewport" content="width=device-width"><style>{_STYLE}</style>' + "".join(body)).encode("utf-8", "replace")


def _img(data: bytes, style: str = "") -> str:
    kind = docread.picture_type(data)
    return f'<img alt="" src="data:{kind};base64,{base64.b64encode(data).decode()}"{f" style={chr(34)}{style}{chr(34)}" if style else ""}>' if kind else ""


def _strong(s: str, bold: bool) -> str:
    return f"<b>{s}</b>" if bold and s else s


def _runs(p: Para, unit: str = "pt", scale: float = 1.0) -> str:
    out = []
    for r in p.runs:
        s = html.escape(r.text)
        look = (f"font-size:{min(r.size, 200) * scale:.4g}{unit};" if r.size else "") + (f"color:#{r.color}" if r.color else "")
        s = f"<i>{s}</i>" if r.italic else s
        out.append(f'<span style="{look}">{_strong(s, r.bold)}</span>' if look else _strong(s, r.bold))
    return "".join(out)


def _flow(blocks: list) -> list[str]:
    out = []
    for i, b in enumerate(blocks):
        if isinstance(b, Break):
            if i:
                out.append("<hr>")
        elif isinstance(b, Para):
            tag = b.style if b.style in ("h1", "h2", "h3") else "p"
            look = (f"text-align:{b.align};" if b.align != "left" else "") + (f"margin-left:{1.6 * b.bullet:.1f}em" if b.bullet else "")
            out.append(f'<{tag}{" class=b" if b.bullet else ""}{f" style={chr(34)}{look}{chr(34)}" if look else ""}>{_runs(b)}</{tag}>')
        elif isinstance(b, Picture):
            out.append(_img(b.data, f"width:{b.width:.0f}pt" if b.width else ""))
        elif isinstance(b, Table):
            out.append("<table>" + "".join("<tr>" + "".join(f"<td>{''.join(_flow(c))}</td>" for c in r) + "</tr>" for r in b.rows) + "</table>")
    return out


def _slide(s) -> str:
    out = [f'<div class="slide" style="aspect-ratio:{s.ratio:.4f};background:#{s.back}">']
    for it in s.items:
        look = ";".join(f"{k}:{100 * v:.2f}%" for k, v in (("left", it.x), ("top", it.y), ("width", it.w), ("height", it.h)))
        # words as big as they are beside the slide, however wide the window is (540 points high)
        words = "".join(f'<p{" class=b" if p.bullet else ""} style="text-align:{p.align}{f";margin-left:{2.2 * p.bullet:.1f}cqw" if p.bullet else ""}">'
                        f'{_runs(p, "cqw", 100 / (540 * s.ratio))}</p>' for p in it.paras)
        out.append(f'<div{" class=m" if it.middle else ""} style="{look}{f";background:#{it.fill}" if it.fill else ""}">{_img(it.picture) if it.picture else ""}{words}</div>')
    return "".join(out) + "</div>"


# ------------------------------------------------------------------ the background job
def ensure_schema(c: sqlite3.Connection) -> None:
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='document_looks'").fetchone():
        c.execute("CREATE TABLE IF NOT EXISTS document_looks (photo_id INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE,"
                  " quick_hash TEXT, rule INTEGER, made INTEGER NOT NULL DEFAULT 0, tries INTEGER NOT NULL DEFAULT 0)")
        c.commit()


# (kind='document' as it stands, or SQLite reads through every photo: see documents.py)
_DONE = "l.quick_hash IS p.quick_hash AND l.rule=:rule"
_TODO = (" FROM photos p LEFT JOIN document_looks l ON l.photo_id=p.id WHERE p.kind='document' AND p.status NOT IN ('missing','archived')"
         f" AND ((p.thumb IS NULL AND (l.photo_id IS NULL OR NOT ({_DONE}) OR (l.made=0 AND l.tries<{TRIES}))) OR (l.made=1 AND l.rule!=:rule))")


def waiting(lib: Library) -> int:
    c = lib.conn()
    ensure_schema(c)
    return c.execute("SELECT COUNT(*)" + _TODO, {"rule": RULE}).fetchone()[0]


def state_of(lib: Library, ids: list[int]) -> dict[int, str | None]:
    """The thumbnail of each document: its name, "" when there won't be one, None while it's still to be made."""
    c = lib.conn()
    ensure_schema(c)
    out: dict[int, str | None] = {}
    for r in c.execute(f"SELECT p.id, p.thumb, ({_DONE}) AND l.made=0 AND l.tries>={TRIES} AS never FROM photos p LEFT JOIN document_looks l ON l.photo_id=p.id"
                       f" WHERE p.id IN ({','.join(str(int(i)) for i in ids)}) AND p.kind='document'", {"rule": RULE}):
        out[r["id"]] = r["thumb"] or ("" if r["never"] else None)
    return out


class Looks:
    def __init__(self, lib: Library, busy=lambda: False, urgent=None):
        """`urgent` is what it waits for while somebody looks at the Documents tab: less than otherwise."""
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.stop = threading.Event()
        self.state = "starting"
        self.total = self.done = self.failed = 0
        self.again = False
        self._first: list[int] = []
        urgent = urgent or busy
        self.ctl = jobs.Job("documents", "Making Document Thumbnails", stop=self.stop, busy=lambda: urgent() if self._first else busy())
        self.thread = threading.Thread(target=self._run, name="document-looks", daemon=True)

    def start(self) -> "Looks":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def alive(self) -> bool:
        return self.thread.is_alive()

    def first(self, ids: list[int]) -> None:
        """These are on the screen."""
        self._first = list(ids)

    def _run(self) -> None:
        try:
            while True:
                self.again = False
                self._work()
                if self.stop.is_set() or not self.again:
                    break
            self.state = "stopped" if self.stop.is_set() else "done"
        except Exception as e:  # noqa: BLE001
            self.state = "failed"
            if os.path.isdir(self.lib.drive_root):
                from . import diag

                diag.record("Making document thumbnails", e)
        finally:
            from . import thumbcache

            self.ctl.finish(self.state)
            self.lib.close()
            thumbcache.close_thread()

    def _work(self) -> None:
        c = self.lib.conn()
        ensure_schema(c)
        todo = {r["id"]: r for r in c.execute("SELECT p.id, p.path, p.quick_hash, l.made" + _TODO + " ORDER BY p.taken_at IS NULL, p.taken_at DESC", {"rule": RULE})}
        self.total = self.done + self.failed + len(todo)
        while todo and self.ctl.checkpoint():
            wanted = next((i for i in self._first if i in todo), None)
            if wanted is None:
                self._first = []
            r = todo.pop(wanted if wanted is not None else next(iter(todo)))
            self.state = "working"
            try:
                made = self._one(c, r)
            except OSError as e:
                if drives.is_trouble(e) or not os.path.isdir(self.lib.drive_root):
                    raise
                made = False
            except MemoryError:
                made = False
            self.done += made
            self.failed += not made
            self.ctl.progress(self.done + self.failed, self.total)

    def _one(self, c, r) -> bool:
        path = self.lib.abs_path(r["path"])
        if not os.path.isfile(path):
            return False
        # said first: a file that takes the app down isn't tried again and again
        c.execute("INSERT INTO document_looks(photo_id, quick_hash, rule, made, tries) SELECT id, quick_hash, ?, 0, 1 FROM photos WHERE id=?"
                  " ON CONFLICT(photo_id) DO UPDATE SET made=0,"
                  " tries=CASE WHEN document_looks.quick_hash IS excluded.quick_hash AND document_looks.rule=excluded.rule THEN tries+1 ELSE 1 END,"
                  " quick_hash=excluded.quick_hash, rule=excluded.rule", (RULE, r["id"]))
        c.commit()
        data = thumbnail(path)
        if data is None:
            c.execute("UPDATE document_looks SET made=0, tries=? WHERE photo_id=?", (TRIES, r["id"]))
            c.commit()
            return False
        # named after its number, not its place: the picture of a document that changed or moved is written over, never left behind
        key = hashlib.sha1(f"document|{r['id']}".encode()).hexdigest()[:16]
        rel = f"thumbs/{key[:2]}/{key}.jpg"
        from .thumbcache import drive_store, forget, local_store, make_tile

        try:
            # The row first, which holds everybody else back until the file is there: a document that was hidden meanwhile has no row any
            # more, and its picture must not come back (vault.hide_one looks for it in the same way).
            if not c.execute("UPDATE photos SET thumb=? WHERE id=? AND quick_hash IS ? AND status NOT IN ('missing','archived')", (rel, r["id"], r["quick_hash"])).rowcount:
                c.rollback()
                return False
            c.execute("UPDATE document_looks SET made=1 WHERE photo_id=?", (r["id"],))
            to = os.path.join(self.lib.lib_dir, *rel.split("/"))
            os.makedirs(os.path.dirname(to), exist_ok=True)
            with open(to, "wb") as f:
                f.write(data)
            c.commit()
        except BaseException:
            c.rollback()
            raise
        tile = make_tile(data)
        for store in (drive_store(self.lib), local_store(self.lib)):
            if store and tile:
                store.put(rel, tile, self.lib)
        forget(self.lib, rel)
        return True

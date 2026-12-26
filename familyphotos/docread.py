"""What is written in a document, so the app can show it: Word, Excel, PowerPoint, OpenDocument, RTF and text files, old and new.

`read(path)` gives a `Doc` in one of four shapes, and doclook.py paints it (the thumbnail) or writes it as a page (the preview):
  * `blocks`  words that flow down a page (paragraphs, tables, pictures)
  * `sheets`  a spreadsheet's sheets, their cells as they look in Excel (a date as a date, money as money)
  * `slides`  slides with things at a place
  * `picture` a ready-made picture of the first page that the program put in the file

It goes by what is in the file, not by its ending: plenty of old .doc files are RTF. It only reads, never runs or loads anything, and stops at
the limits below, so a huge or broken file costs a moment and not the app. Anything it can't read is `Unreadable`.
"""
from __future__ import annotations

import codecs
import io
import os
import posixpath
import re
import struct
import zipfile
from dataclasses import dataclass, field
from xml.etree import ElementTree as ET

MAX_PART = 60 << 20      # the most that is unpacked of one part of a file
MAX_OLD = 80 << 20       # an old .doc, .xls or .ppt is read whole
MAX_PICTURES = 24 << 20  # all pictures of one document together
MAX_BLOCKS = 4000
MAX_ROWS, MAX_COLS = 1000, 60
MAX_SLIDES = 200
MAX_TEXT = 1 << 20
MAX_DEPTH = 6            # a table in a table in a table ...


class Unreadable(Exception):
    """This file can't be shown. `why` is for the family, "" when there's nothing to add."""

    def __init__(self, why: str = ""):
        super().__init__(why)
        self.why = why


LOCKED = "This document has a password, so it can only be opened in its own program."


@dataclass
class Run:
    text: str
    bold: bool = False
    italic: bool = False
    size: float | None = None   # points
    color: str | None = None    # "rrggbb"


@dataclass
class Para:
    runs: list[Run]
    style: str = "p"            # p, h1, h2, h3
    align: str = "left"         # left, center, right
    bullet: int = 0             # 0: none, 1: a list, 2: a list in it ...

    @property
    def text(self) -> str:
        return "".join(r.text for r in self.runs)


@dataclass
class Table:
    rows: list[list[list]]      # rows > cells > blocks


@dataclass
class Picture:
    data: bytes
    width: float = 0            # points, 0 when nobody said
    height: float = 0


@dataclass
class Break:
    """A new page."""


@dataclass
class Cell:
    text: str = ""
    right: bool = False         # numbers and dates stand to the right
    bold: bool = False


@dataclass
class Sheet:
    name: str
    rows: list[list[Cell]]
    more: bool = False          # there is more than what is shown


@dataclass
class Item:
    """Something on a slide, at a place given in parts of the slide (0 to 1)."""
    x: float
    y: float
    w: float
    h: float
    paras: list[Para] = field(default_factory=list)
    picture: bytes | None = None
    fill: str | None = None
    middle: bool = False


@dataclass
class Slide:
    items: list[Item]
    back: str = "ffffff"
    ratio: float = 4 / 3


@dataclass
class Doc:
    blocks: list | None = None
    sheets: list[Sheet] | None = None
    slides: list[Slide] | None = None
    picture: bytes | None = None
    pdf: bytes | None = None    # (old Pages and Numbers files carry one)
    more: bool = False
    points: float = 11          # how big ordinary words are


# ------------------------------------------------------------------ which kind of file it really is
def read(path: str, first: bool = False) -> Doc:
    """`first`: only what the first page needs (the thumbnail)."""
    ext = os.path.splitext(path)[1].lower()
    with open(path, "rb") as f:
        head = f.read(4096)
    if not head.strip(b"\0 \r\n\t"):
        raise Unreadable()
    try:
        if head[:4] == b"PK\x03\x04":
            return _zip(path, ext, first)
        if head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            return _old_office(path, first)
        if head.lstrip()[:5] == b"{\\rtf":
            with open(path, "rb") as f:
                return _some(Doc(blocks=rtf(f.read(MAX_OLD))))
        if ext in (".txt", ".md") or (ext in (".doc", ".rtf") and _is_text(head)):
            return text(path, first)
    except (Unreadable, OSError, MemoryError):
        raise
    except Exception as e:  # noqa: BLE001 - a damaged file can break a reader anywhere
        raise Unreadable() from e
    raise Unreadable()


def _some(doc: Doc) -> Doc:
    """An empty page helps nobody: then the file is shown by its name."""
    def anything(blocks) -> bool:
        return any(isinstance(b, Picture) or (isinstance(b, Para) and b.text.strip()) or
                   (isinstance(b, Table) and any(anything(c) for r in b.rows for c in r)) for b in blocks)

    if doc.picture or doc.pdf or (doc.blocks is not None and anything(doc.blocks)) or any(s.rows for s in doc.sheets or []) \
            or any(s.items for s in doc.slides or []):
        return doc
    raise Unreadable()


def _is_text(head: bytes) -> bool:
    return b"\0" not in head and not re.match(rb"\s*<(?:!doctype|html|\?xml)", head, re.I) and \
        sum(b < 32 and b not in (9, 10, 12, 13) for b in head) == 0


def decode(data: bytes) -> str:
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", "replace")
    try:
        return codecs.getincrementaldecoder("utf-8-sig")().decode(data)  # (a letter cut in two at the end is fine)
    except UnicodeDecodeError:
        return data.decode("windows-1252", "replace")


def text(path: str, first: bool = False) -> Doc:
    with open(path, "rb") as f:
        data = f.read(16384 if first else MAX_TEXT)
    lines = decode(data).replace("\f", "\n").splitlines()
    return _some(Doc(blocks=[Para([Run(x.expandtabs(4))]) for x in lines[:MAX_BLOCKS]], more=len(lines) > MAX_BLOCKS or len(data) == MAX_TEXT))


# ------------------------------------------------------------------ files that are a zip: .docx .xlsx .pptx .odt .ods .odp .pages .numbers
class _Zip:
    def __init__(self, path: str):
        self.z = zipfile.ZipFile(path)
        self.names = set(self.z.namelist())
        self.pictures = MAX_PICTURES

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.z.close()

    def bytes(self, name: str, most: int = MAX_PART) -> bytes:
        with self.z.open(name) as f:
            data = f.read(most + 1)
        if len(data) > most:
            raise Unreadable()
        return data

    def xml(self, name: str):
        """Without the namespaces: `w:p` and `a:p` are told apart by where they stand."""
        root = ET.fromstring(self.bytes(name))
        for e in root.iter():
            if isinstance(e.tag, str):
                e.tag = e.tag.rpartition("}")[2]
        return root

    def rels(self, name: str) -> dict[str, tuple[str, str]]:
        """What a part points to: id -> (its kind, its name in the file)."""
        folder, base = posixpath.split(name)
        rel = posixpath.join(folder, "_rels", base + ".rels")
        out = {}
        if rel in self.names:
            for r in self.xml(rel):
                if r.get("TargetMode") != "External":
                    t = r.get("Target") or ""
                    out[r.get("Id")] = ((r.get("Type") or "").rpartition("/")[2],
                                        t.lstrip("/") if t.startswith("/") else posixpath.normpath(posixpath.join(folder, t)))
        return out

    def picture(self, name: str | None) -> bytes | None:
        """A picture a web page can show (not the drawing formats of Windows)."""
        if not name or name not in self.names or self.z.getinfo(name).file_size > self.pictures:
            return None
        data = self.bytes(name, self.pictures)
        if not picture_type(data):
            return None
        self.pictures -= len(data)
        return data


def picture_type(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:2] == b"BM":
        return "image/bmp"
    return None


def _attr(e, name: str, default=None):
    """An attribute by its name, whichever namespace it's in."""
    if e is None:
        return default
    for k, v in e.attrib.items():
        if k.rpartition("}")[2] == name:
            return v
    return default


def _rid(e) -> str:
    """`r:id`, which stands beside a plain `id` that means something else."""
    return next((v for k, v in e.attrib.items() if k.startswith("{") and k.endswith("}id")), "") or e.get("id") or ""


def _num(s, default: float = 0.0) -> float:
    try:
        return float(s)
    except (TypeError, ValueError):
        return default


def _zip(path: str, ext: str, first: bool) -> Doc:
    try:
        z = _Zip(path)
    except (zipfile.BadZipFile, ValueError) as e:
        raise Unreadable() from e
    with z:
        if "word/document.xml" in z.names:
            return _some(Doc(blocks=_Docx(z).blocks(), points=11))
        if "xl/workbook.xml" in z.names:
            return _some(Doc(sheets=_xlsx(z, first)))
        if "ppt/presentation.xml" in z.names:
            return _some(Doc(slides=_Pptx(z).slides(1 if first else MAX_SLIDES)))
        if "content.xml" in z.names:
            return _some(_odf(z, first))
        for name in ("QuickLook/Preview.pdf",):  # Pages and Numbers up to 2012
            if name in z.names:
                return Doc(pdf=z.bytes(name))
        for name in ("preview.jpg", "QuickLook/Thumbnail.jpg", "preview-web.jpg"):
            pic = z.picture(name)
            if pic:
                return Doc(picture=pic)
    raise Unreadable()


# -- Word
class _Docx:
    def __init__(self, z: _Zip):
        self.z = z
        self.rel = z.rels("word/document.xml")
        self.n = 0
        self.styles: dict[str, dict] = {}
        if "word/styles.xml" in z.names:
            for s in z.xml("word/styles.xml").iter("style"):
                name = (_attr(s.find("name"), "val") or "").lower()
                m = re.match(r"heading (\d)", name)
                self.styles[_attr(s, "styleId") or ""] = {
                    "style": f"h{min(3, int(m[1]))}" if m and m[1] != "0" else "h1" if name == "title" else "h3" if name == "subtitle" else "p",
                    "base": _attr(s.find("basedOn"), "val"), **self._look(s.find("rPr")),
                    "align": self._align(s.find("pPr")), "list": s.find("pPr/numPr") is not None}

    @staticmethod
    def _look(rpr) -> dict:
        out: dict = {}
        if rpr is None:
            return out
        for tag, key in (("b", "bold"), ("i", "italic")):
            e = rpr.find(tag)
            if e is not None:
                out[key] = _attr(e, "val", "1") not in ("0", "false", "off")
        size = _attr(rpr.find("sz"), "val")
        if size:
            out["size"] = _num(size) / 2 or None
        color = _attr(rpr.find("color"), "val") or ""
        if re.fullmatch(r"[0-9A-Fa-f]{6}", color):
            out["color"] = color.lower()
        return out

    @staticmethod
    def _align(ppr) -> str | None:
        v = _attr(ppr.find("jc"), "val") if ppr is not None else None
        return {"center": "center", "right": "right", "end": "right", None: None}.get(v, "left")

    def _of_style(self, sid: str | None) -> dict:
        """A style with what it takes from the one it is based on."""
        chain, seen = [], set()
        while sid and sid in self.styles and sid not in seen:
            seen.add(sid)
            chain.append(self.styles[sid])
            sid = self.styles[sid]["base"]
        out = {"style": "p"}
        for s in reversed(chain):
            out.update({k: v for k, v in s.items() if v is not None and k != "base" and not (k == "style" and v == "p")})
        return out

    def blocks(self) -> list:
        body = self.z.xml("word/document.xml").find("body")
        return self._blocks(body, 0) if body is not None else []

    def _blocks(self, el, depth: int) -> list:
        out: list = []
        for e in el:
            if self.n >= MAX_BLOCKS:
                break
            if e.tag == "p":
                out += self._para(e)
            elif e.tag == "tbl" and depth < MAX_DEPTH:
                rows = [[self._blocks(tc, depth + 1) for tc in tr.iter("tc") if tc in set(self._cells(tr))] for tr in e.findall("tr")]
                out.append(Table([r for r in rows if r]))
            elif e.tag in ("sdt", "sdtContent", "customXml", "smartTag", "ins"):
                out += self._blocks(e, depth)
        return out

    def _cells(self, tr):
        for e in tr:
            if e.tag == "tc":
                yield e
            elif e.tag in ("sdt", "sdtContent", "customXml"):
                yield from self._cells(e)

    def _para(self, p) -> list:
        self.n += 1
        ppr = p.find("pPr")
        st = self._of_style(_attr(ppr.find("pStyle"), "val") if ppr is not None else None)
        num = ppr.find("numPr") if ppr is not None else None
        level = int(_num(_attr(num.find("ilvl"), "val"))) if num is not None and num.find("ilvl") is not None else 0
        off = num is not None and _attr(num.find("numId"), "val") == "0"
        bullet = 0 if off or (num is None and not st.get("list")) or st["style"] != "p" else min(level, 5) + 1
        para = Para([], st["style"], self._align(ppr) or st.get("align") or "left", bullet)
        out: list = [para]
        base = {k: st[k] for k in ("bold", "italic", "size", "color") if k in st}
        if ppr is not None and ppr.find("pageBreakBefore") is not None:
            out.insert(0, Break())

        def walk(el, look):
            nonlocal para
            for e in el:
                if e.tag == "r":
                    walk(e, {**look, **self._look(e.find("rPr"))})
                elif e.tag == "t":
                    para.runs.append(Run(e.text or "", **look))
                elif e.tag == "tab":
                    para.runs.append(Run("    ", **look))
                elif e.tag in ("noBreakHyphen", "softHyphen"):
                    para.runs.append(Run("-" if e.tag == "noBreakHyphen" else "", **look))
                elif e.tag in ("br", "cr"):
                    if _attr(e, "type") == "page":
                        para = Para([], para.style, para.align, para.bullet)
                        out.extend((Break(), para))
                    else:
                        para.runs.append(Run("\n", **look))
                elif e.tag in ("drawing", "pict", "object"):
                    pic = self._picture(e)
                    if pic:
                        out.append(pic)
                        para = Para([], para.style, para.align, 0)
                        out.append(para)
                    for box in list(e.iter("txbxContent"))[:1]:  # words in a box
                        out.extend(self._blocks(box, MAX_DEPTH))
                elif e.tag == "AlternateContent":  # the same thing twice, for newer and older programs
                    walk(e[:1][0] if len(e) else [], look)
                elif e.tag in ("hyperlink", "ins", "smartTag", "sdt", "sdtContent", "fldSimple", "Choice", "Fallback", "customXml", "dir", "bdo"):
                    walk(e, look)

        walk(p, base)
        return [b for i, b in enumerate(out) if not isinstance(b, Para) or b.runs or len(out) == 1]

    def _picture(self, e) -> Picture | None:
        for tag, key in (("blip", lambda x: _attr(x, "embed")), ("imagedata", _rid)):
            for x in e.iter(tag):
                data = self.z.picture(self.rel.get(key(x), ("", None))[1])
                if data:
                    ext = next(e.iter("extent"), None)
                    return Picture(data, _num(_attr(ext, "cx")) / 12700, _num(_attr(ext, "cy")) / 12700)
        return None


# -- spreadsheets
BUILTIN = {1: "0", 2: "0.00", 3: "#,##0", 4: "#,##0.00", 5: "$#,##0", 6: "$#,##0", 7: "$#,##0.00", 8: "$#,##0.00", 9: "0%", 10: "0.00%",
           14: "m/d/yyyy", 15: "d-mmm-yy", 16: "d-mmm", 17: "mmm-yy", 18: "h:mm AM/PM", 19: "h:mm:ss AM/PM", 20: "h:mm", 21: "h:mm:ss",
           22: "m/d/yyyy h:mm", 37: "#,##0", 38: "#,##0", 39: "#,##0.00", 40: "#,##0.00", 41: "#,##0", 42: "$#,##0", 43: "#,##0.00", 44: "$#,##0.00",
           45: "mm:ss", 46: "h:mm:ss", 47: "mm:ss"}
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def cell_text(v: float, code: str, from_1904: bool = False) -> str:
    """A number the way the spreadsheet shows it, for the ways people use: dates, times, money, percent, decimals."""
    code = (code or "").split(";")[0]
    bare = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]|_.|\*.', "", code)
    if re.search(r"[ymdhs]", bare, re.I) and not re.search(r"[#0?]", bare):
        return _date_text(v, re.sub(r'\[\$[^\]]*\]|\[(?![hms]+\])[^\]]*\]|_.|\*.|[;@]', "", code, flags=re.I), from_1904)
    if not re.search(r"[#0?]", bare):
        return f"{v:.10g}"
    money = re.search(r"[$£€¥]", re.sub(r"\[\$([^\-\]]*)[^\]]*\]", r"\1", code))
    decimals = len(re.search(r"\.([0#?]*)", bare)[1]) if "." in bare else 0
    if "%" in bare:
        v *= 100
    s = f"{abs(v):{',' if ',' in bare else ''}.{min(decimals, 10)}f}"
    return ("-" if v < 0 and s.strip("0.,") else "") + (money[0] if money else "") + s + ("%" if "%" in bare else "")


def _date_text(v: float, code: str, from_1904: bool) -> str:
    from datetime import datetime, timedelta

    try:
        t = datetime(1904, 1, 1) + timedelta(days=v) if from_1904 else datetime(1899, 12, 31 if v < 60 else 30) + timedelta(days=v)
    except (OverflowError, ValueError):
        return f"{v:.10g}"
    t = (t + timedelta(milliseconds=500)).replace(microsecond=0)
    parts = re.findall(r'"[^"]*"|\\.|AM/PM|A/P|\[?[hH]+\]?|y+|m+|d+|s+|.', code, re.I)
    kinds = [p.strip("[]").lower()[:1] if re.fullmatch(r"\[?([ymdhs])\1*\]?", p, re.I) else "" for p in parts]
    noon = any(re.fullmatch("AM/PM|A/P", p, re.I) for p in parts)
    out = []
    for i, (p, k) in enumerate(zip(parts, kinds)):
        n = len(p.strip("[]"))
        if not k:
            out.append(("AM" if t.hour < 12 else "PM") if re.fullmatch("AM/PM|A/P", p, re.I) else p.strip('"') if p[0] == '"' else p.lstrip("\\"))
        elif k == "m" and (next((x for x in reversed(kinds[:i]) if x), "") == "h" or next((x for x in kinds[i + 1:] if x), "") == "s"):
            out.append(f"{t.minute:02d}" if n > 1 else str(t.minute))
        elif k == "m":
            out.append(_MONTHS[t.month - 1] if n == 4 else _MONTHS[t.month - 1][:3] if n >= 3 else f"{t.month:0{n}d}")
        elif k == "y":
            out.append(str(t.year) if n > 2 else f"{t.year % 100:02d}")
        elif k == "d":
            out.append(_DAYS[t.weekday()] if n >= 4 else _DAYS[t.weekday()][:3] if n == 3 else f"{t.day:0{n}d}")
        elif k == "h":
            hour = int(v * 24 + 1e-6) if p[0] == "[" else (t.hour % 12 or 12) if noon else t.hour
            out.append(f"{hour:0{min(n, 2)}d}")
        else:
            out.append(f"{t.second:0{min(n, 2)}d}")
    return "".join(out).strip()


def _tidy(cells: dict[int, dict[int, Cell]]) -> list[list[Cell]]:
    """Rows without the empty ones around them."""
    cells = {r: {c: x for c, x in row.items() if x.text.strip()} for r, row in cells.items()}
    cells = {r: row for r, row in cells.items() if row}
    if not cells:
        return []
    left, right = min(min(row) for row in cells.values()), max(max(row) for row in cells.values())
    out, last = [], min(cells) - 1
    for r in sorted(cells):
        out += [[]] * min(r - last - 1, 3)  # a gap in the sheet stays one, not a hundred empty rows
        out.append([cells[r].get(c, Cell()) for c in range(left, right + 1)])
        last = r
    return out


def _xlsx(z: _Zip, first: bool) -> list[Sheet]:
    book = z.xml("xl/workbook.xml")
    rel = z.rels("xl/workbook.xml")
    from_1904 = _attr(book.find("workbookPr"), "date1904") in ("1", "true")
    shared: list[str] = []
    if "xl/sharedStrings.xml" in z.names:
        shared = ["".join(t.text or "" for r in ([si] + si.findall("r")) for t in r.findall("t")) for si in z.xml("xl/sharedStrings.xml").findall("si")]
    formats: list[tuple[str, bool]] = []
    if "xl/styles.xml" in z.names:
        st = z.xml("xl/styles.xml")
        own = {int(_num(_attr(n, "numFmtId"))): _attr(n, "formatCode") or "" for n in st.iter("numFmt")}
        fonts = [f.find("b") is not None and _attr(f.find("b"), "val", "1") not in ("0", "false") for f in st.findall("fonts/font")]
        for xf in st.findall("cellXfs/xf"):
            n, f = int(_num(_attr(xf, "numFmtId"))), int(_num(_attr(xf, "fontId")))
            formats.append((own.get(n, BUILTIN.get(n, "")), fonts[f] if 0 <= f < len(fonts) else False))
    rows_most = 60 if first else MAX_ROWS
    out: list[Sheet] = []
    for s in book.findall("sheets/sheet"):
        kind, name = rel.get(_rid(s), ("", ""))
        if kind != "worksheet" or name not in z.names or _attr(s, "state") in ("hidden", "veryHidden"):
            continue
        cells: dict[int, dict[int, Cell]] = {}
        more, r = False, 0
        with z.z.open(name) as f:
            for _, e in ET.iterparse(_Capped(f)):
                tag = e.tag.rpartition("}")[2]
                if tag != "row":
                    continue
                r = int(_num(e.get("r"), r + 1))
                if len(cells) >= rows_most:
                    more = True
                    break
                row: dict[int, Cell] = {}
                c = -1
                for x in e:
                    if x.tag.rpartition("}")[2] != "c":
                        continue
                    c = _column(x.get("r")) if x.get("r") else c + 1
                    if c >= MAX_COLS + 200:
                        more = True
                        break
                    row[c] = _cell(x, shared, formats, from_1904)
                e.clear()
                if any(x.text for x in row.values()):
                    cells[r] = row
        rows, wide = _tidy(cells), False
        wide = any(len(x) > MAX_COLS for x in rows)
        out.append(Sheet(_attr(s, "name") or "", [x[:MAX_COLS] for x in rows], more or wide))
        if first and rows:
            return [out[-1]]
        if len(out) >= 40:
            break
    return [s for s in out if s.rows] or out[:1]


class _Capped:
    """A part of a zip file that is read as it goes, up to a limit."""

    def __init__(self, f, most: int = 4 * MAX_PART):
        self.f, self.left = f, most

    def read(self, n: int = -1) -> bytes:
        data = self.f.read(n if n >= 0 else 1 << 16)
        self.left -= len(data)
        if self.left < 0:
            raise Unreadable()
        return data


def _column(ref: str) -> int:
    n = 0
    for ch in ref:
        if not ch.isalpha():
            break
        n = n * 26 + ord(ch.upper()) - 64
    return n - 1


def _cell(x, shared, formats, from_1904) -> Cell:
    kind, s = x.get("t") or "n", int(_num(x.get("s")))
    code, bold = formats[s] if 0 <= s < len(formats) else ("", False)
    v = next((e.text for e in x if e.tag.rpartition("}")[2] == "v"), None)
    if kind == "inlineStr":
        return Cell("".join(e.text or "" for e in x.iter() if e.tag.rpartition("}")[2] == "t"), bold=bold)
    if v is None:
        return Cell()
    if kind == "s":
        i = int(_num(v, -1))
        return Cell(shared[i] if 0 <= i < len(shared) else "", bold=bold)
    if kind == "b":
        return Cell("TRUE" if v == "1" else "FALSE", bold=bold)
    if kind in ("str", "e", "d"):
        return Cell(v, bold=bold)
    try:
        return Cell(cell_text(float(v), code, from_1904), True, bold)
    except ValueError:
        return Cell(v, bold=bold)


# -- slides
_PH_TITLE = ("title", "ctrTitle")


class _Pptx:
    def __init__(self, z: _Zip):
        self.z = z
        self.pres = z.xml("ppt/presentation.xml")
        size = self.pres.find("sldSz")
        self.w, self.h = _num(_attr(size, "cx"), 9144000) or 9144000, _num(_attr(size, "cy"), 6858000) or 6858000
        self.parts: dict[str, tuple] = {}

    def _part(self, name: str):
        if name not in self.parts:
            self.parts[name] = (self.z.xml(name), self.z.rels(name))
        return self.parts[name]

    def _up(self, rels: dict, kind: str) -> str | None:
        return next((n for k, n in rels.values() if k == kind and n in self.z.names), None)

    def slides(self, most: int) -> list[Slide]:
        rel = self.z.rels("ppt/presentation.xml")
        names = [rel.get(_rid(s), ("", ""))[1] for s in self.pres.findall("sldIdLst/sldId")]
        out = []
        for name in [n for n in names if n in self.z.names][:most]:
            out.append(self._slide(name))
            self.parts = {k: v for k, v in self.parts.items() if "/slides/" not in k}
        return out

    def _slide(self, name: str) -> Slide:
        slide, rels = self._part(name)
        chain = [(slide, rels)]
        for kind in ("slideLayout", "slideMaster"):
            up = self._up(chain[-1][1], kind)
            if up:
                chain.append(self._part(up))
        theme = self._up(chain[-1][1], "theme")
        self.colors = {}
        if theme:
            for c in self._part(theme)[0].iter("clrScheme"):
                self.colors = {x.tag: _attr(x[0], "lastClr") or _attr(x[0], "val") for x in c if len(x)}
        clr = chain[-1][0].find("clrMap")
        self.map = dict(clr.attrib) if clr is not None else {}
        back, behind = "ffffff", None
        for el, r in chain:
            bg = el.find("cSld/bg")
            if bg is not None:
                back = self._color(bg) or back
                blip = next(bg.iter("blip"), None)
                behind = self.z.picture(r.get(_attr(blip, "embed"), ("", None))[1]) if blip is not None else None
                break
        items = [Item(0, 0, 1, 1, picture=behind)] if behind else []
        # what the master and the layout put on every slide (a bar, a logo), but not their "Click to add title"
        for el, r in reversed(chain[1:]):
            if el.tag == "sldMaster" and len(chain) > 1 and _attr(chain[1][0], "showMasterSp") == "0":
                continue
            items += self._tree(el.find("cSld/spTree"), r, [], back, own=False)
        items += self._tree(slide.find("cSld/spTree"), rels, [x[0] for x in chain[1:]], back)
        return Slide(items[:200], back, self.w / self.h)

    def _color(self, el) -> str | None:
        for e in el.iter():
            v = _attr(e, "val")
            if e.tag == "srgbClr" and re.fullmatch(r"[0-9A-Fa-f]{6}", v or ""):
                return v.lower()
            if e.tag in ("schemeClr", "sysClr"):
                got = self.colors.get(self.map.get(v, v)) if e.tag == "schemeClr" else _attr(e, "lastClr")
                if re.fullmatch(r"[0-9A-Fa-f]{6}", got or ""):
                    return got.lower()
        return None

    def _tree(self, tree, rels, above, back, own: bool = True, to=(0.0, 0.0, 1.0, 1.0), depth: int = 0) -> list[Item]:
        out: list[Item] = []
        for e in tree if tree is not None and depth < MAX_DEPTH else ():
            if e.tag == "grpSp":
                x = e.find("grpSpPr/xfrm")
                off, ext, co, ce = (x.find(k) if x is not None else None for k in ("off", "ext", "chOff", "chExt"))
                if ce is None or not _num(_attr(ce, "cx")) or not _num(_attr(ce, "cy")):
                    inner = to
                else:
                    sx, sy = _num(_attr(ext, "cx")) / _num(_attr(ce, "cx")), _num(_attr(ext, "cy")) / _num(_attr(ce, "cy"))
                    inner = (to[0] + to[2] * (_num(_attr(off, "x")) - sx * _num(_attr(co, "x"))),
                             to[1] + to[3] * (_num(_attr(off, "y")) - sy * _num(_attr(co, "y"))), to[2] * sx, to[3] * sy)
                out += self._tree(e, rels, above, back, own, inner, depth + 1)
                continue
            if e.tag == "AlternateContent":
                out += self._tree(e[:1][0] if len(e) else None, rels, above, back, own, to, depth + 1)
                continue
            if e.tag not in ("sp", "pic", "graphicFrame"):
                continue
            ph = next(e.iter("ph"), None)
            if ph is not None and (not own or _attr(ph, "type") in ("dt", "ftr", "sldNum")):
                continue
            place = self._place(e, ph, above)
            if place is None:
                continue
            x, y, w, h = ((to[0] + to[2] * place[0]) / self.w, (to[1] + to[3] * place[1]) / self.h, to[2] * place[2] / self.w, to[3] * place[3] / self.h)
            item = Item(x, y, w, h)
            pr = e.find("spPr")
            solid = pr.find("solidFill") if pr is not None else None
            if solid is not None:
                item.fill = self._color(solid)
            blip = next(e.iter("blip"), None)
            if blip is not None:
                item.picture = self.z.picture(rels.get(_attr(blip, "embed"), ("", None))[1])
            kind = (_attr(ph, "type") or "body") if ph is not None else ""
            if e.tag == "graphicFrame":
                rows = [["".join(t.text or "" for t in tc.iter("t")) for tc in tr.findall("tc")] for tr in e.iter("tr")]
                item.paras = [Para([Run("   ".join(r), size=14, color=self._ink(back))]) for r in rows[:60]]
            else:
                body = e.find("txBody")
                if body is not None:
                    item.paras = self._paras(body, kind, item.fill or back)
                    anchor = _attr(body.find("bodyPr"), "anchor")
                    item.middle = anchor == "ctr" or (anchor is None and (kind in _PH_TITLE or (ph is None and bool(item.fill))))
            if item.picture or item.fill or any(p.text.strip() for p in item.paras):
                out.append(item)
        return out

    @staticmethod
    def _ink(back: str) -> str:
        r, g, b = (int(back[i:i + 2], 16) for i in (0, 2, 4))
        return "ffffff" if 0.299 * r + 0.587 * g + 0.114 * b < 120 else "222222"

    def _place(self, e, ph, above):
        """Where it is on the slide: its own place, or that of the box in the layout it fills."""
        def own(x):
            f = x.find("spPr/xfrm") if x.tag != "graphicFrame" else x.find("xfrm")
            if f is None or f.find("off") is None or f.find("ext") is None:
                return None
            return tuple(_num(_attr(f.find(t), k)) for t, k in (("off", "x"), ("off", "y"), ("ext", "cx"), ("ext", "cy")))

        got = own(e)
        if got or ph is None:
            return got
        kind, idx = _attr(ph, "type") or "body", _attr(ph, "idx")
        same = lambda k: k == kind or (k in _PH_TITLE and kind in _PH_TITLE) or (k == "body" and kind in ("obj", "subTitle"))  # noqa: E731
        for el in above:
            boxes = [(q, s) for s in el.iter("sp") for q in [next(s.iter("ph"), None)] if q is not None]
            for test in (lambda q: idx is not None and _attr(q, "idx") == idx, lambda q: same(_attr(q, "type") or "body")):
                for q, s in boxes:
                    if test(q) and own(s):
                        return own(s)
        return None

    def _paras(self, body, kind: str, back: str) -> list[Para]:
        title = kind in _PH_TITLE
        shrink = _num(_attr(body.find("bodyPr/normAutofit"), "fontScale"), 100000) / 100000 or 1
        out = []
        for p in body.findall("p")[:200]:
            ppr = p.find("pPr")
            level = int(_num(_attr(ppr, "lvl")))
            size = 40 if title else max(14, 26 - 3 * level) if kind in ("body", "obj") else 22 if kind == "subTitle" else 18
            align = {"ctr": "center", "r": "right"}.get(_attr(ppr, "algn") or ("ctr" if kind in ("ctrTitle", "subTitle") else ""), "left")
            runs = []
            for e in p:
                if e.tag == "br":
                    runs.append(Run("\n", size=size * shrink))
                elif e.tag in ("r", "fld"):
                    rpr = e.find("rPr")
                    fill = rpr.find("solidFill") if rpr is not None else None
                    runs.append(Run("".join(t.text or "" for t in e.findall("t")), _attr(rpr, "b") == "1", _attr(rpr, "i") == "1",
                                    (_num(_attr(rpr, "sz")) / 100 or size) * shrink, (self._color(fill) if fill is not None else None) or self._ink(back)))
            plain = ppr is not None and ppr.find("buNone") is not None
            out.append(Para(runs, "p", align, level + 1 if kind in ("body", "obj") and runs and not plain and align == "left" else 0))
        return out


# -- OpenDocument (LibreOffice)
def _odf(z: _Zip, first: bool) -> Doc:
    if "META-INF/manifest.xml" in z.names and b"encryption-data" in z.bytes("META-INF/manifest.xml"):
        raise Unreadable(LOCKED)
    root = z.xml("content.xml")
    looks: dict[str, dict] = {}
    for s in root.iter("style"):
        t, p = s.find("text-properties"), s.find("paragraph-properties")
        look: dict = {}
        if _attr(t, "font-weight") == "bold":
            look["bold"] = True
        if _attr(t, "font-style") == "italic":
            look["italic"] = True
        if (_attr(t, "font-size") or "").endswith("pt"):
            look["size"] = _num(_attr(t, "font-size")[:-2]) or None
        looks[_attr(s, "name") or ""] = {"run": look, "align": {"center": "center", "end": "right", "right": "right"}.get(_attr(p, "text-align") or "", "left")}
    n = [0]

    def runs(el, look: dict, pics: list) -> list[Run]:
        out = [Run(el.text or "", **look)] if el.text else []
        for e in el:
            if e.tag in ("span", "a"):
                out += runs(e, {**look, **looks.get(_attr(e, "style-name") or "", {}).get("run", {})}, pics)
            elif e.tag == "s":
                out.append(Run(" " * int(min(_num(_attr(e, "c"), 1), 80)), **look))
            elif e.tag == "tab":
                out.append(Run("    ", **look))
            elif e.tag == "line-break":
                out.append(Run("\n", **look))
            elif e.tag == "frame":
                pics += picture(e)
            if e.tail:
                out.append(Run(e.tail, **look))
        return out

    def picture(frame) -> list[Picture]:
        img = frame.find("image")
        data = z.picture((_attr(img, "href") or "").removeprefix("./")) if img is not None else None
        return [Picture(data, points(_attr(frame, "width")), points(_attr(frame, "height")))] if data else []

    def blocks(el, bullet: int = 0, depth: int = 0) -> list:
        out: list = []
        for e in el:
            if n[0] >= MAX_BLOCKS or depth > 4 * MAX_DEPTH:
                break
            if e.tag in ("p", "h"):
                n[0] += 1
                st, pics = looks.get(_attr(e, "style-name") or "", {}), []
                r = runs(e, st.get("run", {}), pics)
                level = f"h{int(max(1, min(3, _num(_attr(e, 'outline-level'), 1))))}" if e.tag == "h" else "p"
                out += ([Para(r, level, st.get("align", "left"), bullet)] if r or not pics else []) + pics
            elif e.tag == "list":
                for li in e:
                    out += blocks(li, bullet + 1, depth + 1)
            elif e.tag == "table":
                out.append(Table([[blocks(c, 0, depth + 1) for c in r.findall("table-cell")] for r in e.iter("table-row")]))
            elif e.tag in ("section", "text-box", "frame", "list-item"):
                out += picture(e) if e.tag == "frame" and e.find("image") is not None else blocks(e, bullet, depth + 1)
        return out

    body = root.find("body")
    for part in body if body is not None else ():
        if part.tag == "text":
            return Doc(blocks=blocks(part), points=12)
        if part.tag == "spreadsheet":
            sheets = []
            for t in part.findall("table"):
                sheets.append(_ods_sheet(t, 60 if first else MAX_ROWS))
                if first and sheets[-1].rows:
                    return Doc(sheets=[sheets[-1]])
            return Doc(sheets=[s for s in sheets if s.rows][:40])
        if part.tag == "presentation":
            w, h = 28.0 / 2.54 * 72, 21.0 / 2.54 * 72
            if "styles.xml" in z.names:
                page = next(z.xml("styles.xml").iter("page-layout-properties"), None)
                w, h = points(_attr(page, "page-width")) or w, points(_attr(page, "page-height")) or h
            slides = []
            for p in part.findall("page")[:1 if first else MAX_SLIDES]:
                items = []
                for f in p.findall("frame"):
                    it = Item(points(_attr(f, "x")) / w, points(_attr(f, "y")) / h, points(_attr(f, "width")) / w, points(_attr(f, "height")) / h)
                    pic = picture(f)
                    if pic:
                        it.picture = pic[0].data
                    else:
                        title = _attr(f, "class") == "title"
                        it.paras = [b for b in blocks(f) if isinstance(b, Para)]
                        for q in it.paras:
                            for r in q.runs:
                                r.size = r.size or (36 if title else 22)
                    if it.picture or any(q.text.strip() for q in it.paras):
                        items.append(it)
                slides.append(Slide(items, ratio=w / h))
            return Doc(slides=slides)
    raise Unreadable()


def points(s: str | None) -> float:
    m = re.fullmatch(r"(-?[\d.]+)(cm|mm|in|pt|px)?", s or "")
    return _num(m[1]) * {"cm": 72 / 2.54, "mm": 72 / 25.4, "in": 72, "px": 0.75}.get(m[2] or "pt", 1) if m else 0.0


def _ods_sheet(t, most: int) -> Sheet:
    cells: dict[int, dict[int, Cell]] = {}
    r, more = 0, False
    for tr in t.iter("table-row"):
        again = int(_num(_attr(tr, "number-rows-repeated"), 1))
        row, c = {}, 0
        for x in tr:
            if x.tag not in ("table-cell", "covered-table-cell"):
                continue
            n = int(_num(_attr(x, "number-columns-repeated"), 1))
            words = "\n".join("".join(p.itertext()) for p in x.findall("p"))
            if words:
                for k in range(min(n, MAX_COLS)):
                    row[c + k] = Cell(words, _attr(x, "value-type") not in ("string", None))
            c += n
        if row:
            if len(cells) >= most:
                more = True
                break
            cells[r] = row
        r += again
    rows = _tidy(cells)
    return Sheet(_attr(t, "name") or "", [x[:MAX_COLS] for x in rows], more or any(len(x) > MAX_COLS for x in rows))


# ------------------------------------------------------------------ RTF
_RTF = re.compile(rb"\\([a-zA-Z]{1,32})(-?\d{1,9})? ?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|([^\\{}\r\n]+)|[\r\n]+", re.S)
_SKIP = {b"fonttbl", b"colortbl", b"stylesheet", b"info", b"pict", b"header", b"footer", b"headerl", b"headerr", b"headerf", b"footerl", b"footerr",
         b"footerf", b"object", b"themedata", b"colorschememapping", b"latentstyles", b"datastore", b"listtable", b"listoverridetable", b"rsidtbl",
         b"generator", b"filetbl", b"revtbl", b"fldinst", b"xmlnstbl", b"footnote", b"mmathPr", b"wgrffmtfilter", b"pntext", b"bkmkstart", b"bkmkend"}
_SIGNS = {b"tab": "    ", b"line": "\n", b"emdash": "\u2014", b"endash": "\u2013", b"lquote": "\u2018", b"rquote": "\u2019", b"ldblquote": "\u201c",
          b"rdblquote": "\u201d", b"bullet": "\u2022", b"cell": "    ", b"nestcell": "    ", b"emspace": " ", b"enspace": " "}


def rtf(data: bytes) -> list:
    m = re.search(rb"\\ansicpg(\d+)", data[:2000])
    page = f"cp{m[1].decode()}" if m else "cp1252"
    try:
        codecs.lookup(page)
    except LookupError:
        page = "cp1252"
    out: list = []
    runs: list[Run] = []
    look = {"skip": False, "bold": False, "italic": False, "size": None, "uc": 1}
    align, stack, after_u, waiting = "left", [], 0, bytearray()

    def say(s: str) -> None:
        if look["skip"] or not s:
            return
        now = (look["bold"], look["italic"], look["size"])
        if runs and (runs[-1].bold, runs[-1].italic, runs[-1].size) == now:
            runs[-1].text += s
        else:
            runs.append(Run(s, *now))

    def flush() -> None:  # letters of two bytes come as two \'xx
        if waiting:
            say(bytes(waiting).decode(page, "replace"))
            waiting.clear()

    def end() -> None:
        nonlocal runs
        out.append(Para(runs, "p", align))
        runs = []

    for m in _RTF.finditer(data):
        word, num, hexa, sign, brace, plain = m.groups()
        if hexa is not None:
            if after_u:
                after_u -= 1
            elif not look["skip"]:
                waiting += bytes.fromhex(hexa.decode())
            continue
        flush()
        if brace == b"{":
            stack.append((dict(look), align))
            after_u = 0
        elif brace == b"}":
            if stack:
                look, _ = stack.pop()
            after_u = 0
        elif plain is not None:
            s = plain.decode(page, "replace")
            say(s[after_u:])
            after_u = max(0, after_u - len(s))
        elif sign is not None:
            if sign == b"*":
                look["skip"] = True
            elif sign in b"\\{}":
                say(sign.decode())
            elif sign == b"~":
                say("\u00a0")
            elif sign in (b"\r", b"\n"):
                end()
        elif word is not None:
            n = int(num) if num else None
            if word in _SKIP:
                look["skip"] = True
            elif look["skip"]:
                pass
            elif word in (b"par", b"row", b"sect"):
                end()
            elif word == b"page":
                end()
                out.append(Break())
            elif word in _SIGNS:
                say(_SIGNS[word])
            elif word == b"b":
                look["bold"] = n != 0
            elif word == b"i":
                look["italic"] = n != 0
            elif word == b"fs":
                look["size"] = n / 2 if n else None
            elif word == b"plain":
                look.update(bold=False, italic=False, size=None)
            elif word == b"pard":
                align = "left"
            elif word in (b"qc", b"qr", b"ql", b"qj"):
                align = {b"qc": "center", b"qr": "right"}.get(word, "left")
            elif word == b"uc":
                look["uc"] = max(0, min(n or 0, 8))
            elif word == b"u" and n is not None:
                code = n + 65536 if n < 0 else n
                if not 0xD800 <= code < 0xE000 and code < 0x110000:
                    say(chr(code))
                after_u = look["uc"]
        if len(out) >= MAX_BLOCKS:
            break
    flush()
    if runs:
        end()
    return out


# ------------------------------------------------------------------ Word, Excel and PowerPoint up to 2003
def _old_office(path: str, first: bool) -> Doc:
    from xlrd import compdoc

    if os.path.getsize(path) > MAX_OLD:
        raise Unreadable()
    with open(path, "rb") as f:
        data = f.read()
    box = compdoc.CompDoc(data, logfile=io.StringIO(), ignore_workbook_corruption=True)

    def stream(name: str) -> bytes | None:
        mem, base, size = box.locate_named_stream(name)
        return bytes(mem[base:base + size]) if mem is not None else None

    if stream("EncryptedPackage") is not None:
        raise Unreadable(LOCKED)
    if stream("Workbook") or stream("Book"):
        return _some(Doc(sheets=_xls(data, first)))
    slides = stream("PowerPoint Document")
    if slides:
        return _some(Doc(slides=_ppt(slides, 1 if first else MAX_SLIDES)))
    main = stream("WordDocument")
    if main:
        return _some(Doc(blocks=_doc(main, stream)))
    raise Unreadable()


def _doc(main: bytes, stream) -> list:
    """The words of an old .doc: Word keeps them in pieces, and a table that says in which order (MS-DOC 2.4.1)."""
    if len(main) < 0x1AA or main[:2] != b"\xec\xa5":
        raise Unreadable()
    flags = struct.unpack_from("<H", main, 0x0A)[0]
    if flags & 0x0100:
        raise Unreadable(LOCKED)
    if struct.unpack_from("<H", main, 2)[0] < 0xC0:  # Word 95 and before: one piece
        start, end = struct.unpack_from("<II", main, 0x18)
        words = main[start:end].decode("cp1252", "replace")
    else:
        table = stream("1Table" if flags & 0x0200 else "0Table") or b""
        at, size = struct.unpack_from("<II", main, 0x1A2)
        most = struct.unpack_from("<I", main, 0x4C)[0]  # only the letter itself, not its notes and headers
        clx, i = table[at:at + size], 0
        while i < len(clx) and clx[i] == 1:
            i += 3 + struct.unpack_from("<H", clx, i + 1)[0]
        if i >= len(clx) or clx[i] != 2:
            raise Unreadable()
        plc = clx[i + 5:i + 5 + struct.unpack_from("<I", clx, i + 1)[0]]
        n = (len(plc) - 4) // 12
        ends = struct.unpack_from(f"<{n + 1}I", plc)
        parts = []
        for k in range(n):
            fc = struct.unpack_from("<I", plc, 4 * (n + 1) + 8 * k + 2)[0]
            count = min(ends[k + 1], most) - ends[k]
            if count <= 0:
                break
            if fc & 0x40000000:
                start = (fc & 0x3FFFFFFF) // 2
                parts.append(main[start:start + count].decode("cp1252", "replace"))
            else:
                parts.append(main[fc:fc + 2 * count].decode("utf-16-le", "replace"))
        words = "".join(parts)
    words = re.sub("\x13[^\x13\x14\x15]*\x14([^\x13\x15]*)\x15", r"\1", words)  # a field (a link, a date): only what it shows
    words = re.sub("\x13[^\x15]*\x15", "", words)
    words = words.replace("\x07\x07", "\r").replace("\x07", "    ").replace("\x0b", "\n").replace("\t", "    ").replace("\x1e", "-").replace("\x1f", "")
    out: list = []
    for page, chunk in enumerate(words.split("\x0c")):
        if page:
            out.append(Break())
        for line in chunk.split("\r"):
            out.append(Para([Run(re.sub("[\x00-\x08\x0e-\x1f]", "", line))]))
            if len(out) >= MAX_BLOCKS:
                return out
    return out


def _xls(data: bytes, first: bool) -> list[Sheet]:
    import xlrd

    try:
        book = xlrd.open_workbook(file_contents=data, logfile=io.StringIO(), on_demand=True, formatting_info=True, ignore_workbook_corruption=True)
    except xlrd.XLRDError as e:
        raise Unreadable(LOCKED if "encrypt" in str(e).lower() else "") from e
    out: list[Sheet] = []
    for i in range(min(book.nsheets, 40)):
        s = book.sheet_by_index(i)
        if s.visibility:
            continue
        cells: dict[int, dict[int, Cell]] = {}
        most = 60 if first else MAX_ROWS
        for r in range(s.nrows):
            if len(cells) > most:
                break
            row = {}
            for c, x in enumerate(s.row(r)[:MAX_COLS + 200]):
                if x.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    continue
                xf = book.xf_list[x.xf_index] if x.xf_index is not None and x.xf_index < len(book.xf_list) else None
                bold = bool(xf and xf.font_index < len(book.font_list) and book.font_list[xf.font_index].bold)
                if x.ctype in (xlrd.XL_CELL_NUMBER, xlrd.XL_CELL_DATE):
                    fmt = book.format_map.get(xf.format_key) if xf else None
                    code = fmt.format_str if fmt else ""
                    row[c] = Cell(cell_text(x.value, "" if code == "General" else code, bool(book.datemode)), True, bold)
                elif x.ctype == xlrd.XL_CELL_BOOLEAN:
                    row[c] = Cell("TRUE" if x.value else "FALSE", bold=bold)
                elif x.ctype == xlrd.XL_CELL_ERROR:
                    row[c] = Cell(xlrd.error_text_from_code.get(x.value, ""), bold=bold)
                else:
                    row[c] = Cell(str(x.value), bold=bold)
            if any(x.text for x in row.values()):
                cells[r] = row
        book.unload_sheet(i)
        more = len(cells) > most
        rows = _tidy(cells)[:most]
        out.append(Sheet(s.name, [x[:MAX_COLS] for x in rows], more or any(len(x) > MAX_COLS for x in rows)))
        if first and rows:
            return [out[-1]]
    return [s for s in out if s.rows]


def _ppt(data: bytes, most: int) -> list[Slide]:
    """The words on each slide of an old .ppt (MS-PPT): the list of slides holds them, one after the other."""
    slides: list[list[tuple[int, str]]] = []

    def walk(at: int, end: int, depth: int, inside: bool) -> None:
        kind = 1
        while at + 8 <= end:
            ver, rec, size = struct.unpack_from("<HHI", data, at)
            at += 8
            stop = min(at + size, end)
            if rec == 0x0FF0:  # the slides' words (instance 0); the others are the master's and the notes'
                if ver >> 4 == 0 and depth < 12:
                    walk(at, stop, depth + 1, True)
            elif inside and rec == 0x03F3:
                slides.append([])
            elif inside and rec == 0x0F9F and stop - at >= 4:
                kind = struct.unpack_from("<I", data, at)[0]
            elif inside and slides and rec in (0x0FA0, 0x0FA8):
                raw = data[at:stop]
                slides[-1].append((kind, raw.decode("utf-16-le" if rec == 0x0FA0 else "cp1252", "replace")))
            elif ver & 0xF == 0xF and depth < 12:
                walk(at, stop, depth + 1, inside)
            at = stop

    walk(0, len(data), 0, False)
    out = []
    for words in slides[:most]:
        items, y = [], 0.24
        for kind, said in words:
            lines = [x for x in re.split("[\r\x0b]", said) if x.strip()]
            if not lines:
                continue
            if kind in (0, 6) and not any(i.y < 0.2 for i in items):
                items.append(Item(0.06, 0.06, 0.88, 0.16, [Para([Run(x, True, size=36)], align="center") for x in lines], middle=True))
            else:
                tall = min(0.94 - y, 0.075 * len(lines) + 0.03)
                if tall > 0.04:
                    items.append(Item(0.08, y, 0.84, tall, [Para([Run(x, size=24 if len(lines) < 9 else 17)], bullet=int(kind != 5)) for x in lines]))
                    y += tall
        out.append(Slide(items))
    return out

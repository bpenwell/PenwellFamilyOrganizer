"""Documents for tests and pictures, made here (no real family papers): the kinds the Documents tab shows. Standard library and Pillow only."""
from __future__ import annotations

import io
import os
import struct
import zipfile
from xml.sax.saxutils import escape


def zipped(path: str, parts: dict) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts.items():
            z.writestr(name, data)
    return path


def pdf(path: str, lines: list[str], size=(612, 792)) -> str:
    """A PDF with words on one page."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    safe = [x.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for x in lines]
    words = "BT /F1 26 Tf 60 %d Td (%s) Tj /F2 13 Tf 0 -20 Td %s ET" % (size[1] - 90, safe[0], " ".join(f"0 -20 Td ({x}) Tj" for x in safe[1:]))
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {size[0]} {size[1]}] /Contents 4 0 R /Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> >>",
            f"<< /Length {len(words)} >>\nstream\n{words}\nendstream", "<< /Type /Font /Subtype /Type1 /BaseFont /Times-Bold >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman >>"]
    out, at = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        at.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode("latin-1")
    start = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + b"".join(b"%010d 00000 n \n" % a for a in at)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode()
    with open(path, "wb") as f:
        f.write(out)
    return path


W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" ' \
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"'


def docx(path: str, title: str, paras: list[str], table: list[list[str]] = (), picture: bytes | None = None) -> str:
    """`- ` starts a list line, `*...*` a bold one."""
    def p(s, style=""):
        look = "<w:b/>" if s.startswith("*") else ""
        ppr = f'<w:pStyle w:val="{style}"/>' if style else '<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>' if s.startswith("- ") else ""
        s = s.removeprefix("- ").strip("*")
        return f'<w:p><w:pPr>{ppr}</w:pPr><w:r><w:rPr>{look}</w:rPr><w:t xml:space="preserve">{escape(s)}</w:t></w:r></w:p>'

    body = p(title, "Title") + "".join(p(x) for x in paras)
    parts = {"[Content_Types].xml": "<Types/>"}
    if picture:
        body += ('<w:p><w:r><w:drawing><wp:inline><wp:extent cx="3429000" cy="2286000"/><a:graphic><a:blip r:embed="rId9"/></a:graphic></wp:inline></w:drawing></w:r></w:p>')
        parts["word/media/image1.jpg"] = picture
        parts["word/_rels/document.xml.rels"] = '<Relationships><Relationship Id="rId9" Type="x/image" Target="media/image1.jpg"/></Relationships>'
    if table:
        body += "<w:tbl>" + "".join("<w:tr>" + "".join(f"<w:tc>{p(c)}</w:tc>" for c in r) + "</w:tr>" for r in table) + "</w:tbl>"
    parts["word/document.xml"] = f'<w:document {W}><w:body>{body}</w:body></w:document>'
    parts["word/styles.xml"] = f'<w:styles {W}><w:style w:styleId="Title"><w:name w:val="Title"/></w:style></w:styles>'
    return zipped(path, parts)


def xlsx(path: str, rows: list[list], name: str = "Sheet1") -> str:
    """Numbers are money, `("date", 39814)` a date, the first row is bold."""
    def cell(r, c, v):
        ref = f"{chr(65 + c)}{r + 1}"
        if isinstance(v, tuple):
            return f'<c r="{ref}" s="2"><v>{v[1]}</v></c>'
        if isinstance(v, str):
            return f'<c r="{ref}" t="inlineStr" s="{1 if r == 0 else 0}"><is><t>{escape(v)}</t></is></c>'
        return f'<c r="{ref}" s="3"><v>{v}</v></c>'

    m = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    data = "".join(f'<row r="{i + 1}">' + "".join(cell(i, c, v) for c, v in enumerate(r)) + "</row>" for i, r in enumerate(rows))
    return zipped(path, {
        "xl/workbook.xml": f'<workbook {m} xmlns:r="x"><sheets><sheet name="{escape(name)}" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<Relationships><Relationship Id="rId1" Type="x/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml": f"<worksheet {m}><sheetData>{data}</sheetData></worksheet>",
        "xl/styles.xml": f'<styleSheet {m}><fonts><font/><font><b/></font></fonts><cellXfs><xf numFmtId="0" fontId="0"/><xf numFmtId="0" fontId="1"/>'
                         '<xf numFmtId="14" fontId="0"/><xf numFmtId="7" fontId="0"/></cellXfs></styleSheet>'})


def pptx(path: str, slides: list[tuple[str, list[str]]], back: str = "2F4858", picture: bytes | None = None) -> str:
    ns = 'xmlns:p="p" xmlns:a="a" xmlns:r="r"'
    parts = {"ppt/presentation.xml": f'<p:presentation {ns}><p:sldIdLst>' + "".join(f'<p:sldId id="{i}" r:id="rId{i}"/>' for i in range(1, len(slides) + 1))
             + '</p:sldIdLst><p:sldSz cx="12192000" cy="6858000"/></p:presentation>',
             "ppt/_rels/presentation.xml.rels": "<Relationships>" + "".join(
                 f'<Relationship Id="rId{i}" Type="x/slide" Target="slides/slide{i}.xml"/>' for i in range(1, len(slides) + 1)) + "</Relationships>",
             "ppt/slideLayouts/slideLayout1.xml": f'<p:sldLayout {ns}><p:cSld><p:spTree>'
             '<p:sp><p:nvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="700000" y="500000"/><a:ext cx="10700000" cy="1200000"/></a:xfrm></p:spPr>'
             '<p:txBody><a:p><a:r><a:t>Click to add title</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sldLayout>'}
    for i, (title, lines) in enumerate(slides, 1):
        def words(xs):
            return "<p:txBody><a:bodyPr/>" + "".join(f"<a:p><a:r><a:t>{escape(x)}</a:t></a:r></a:p>" for x in xs) + "</p:txBody>"

        pic = ('<p:pic><p:blipFill><a:blip r:embed="rId5"/></p:blipFill><p:spPr><a:xfrm><a:off x="7400000" y="2100000"/><a:ext cx="4000000" cy="3000000"/></a:xfrm></p:spPr></p:pic>'
               if picture and i == 1 else "")
        parts[f"ppt/slides/slide{i}.xml"] = (
            f'<p:sld {ns}><p:cSld><p:bg><p:bgPr><a:solidFill><a:srgbClr val="{back}"/></a:solidFill></p:bgPr></p:bg><p:spTree>'
            f'<p:sp><p:nvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr><p:spPr/>{words([title])}</p:sp>'
            f'<p:sp><p:spPr><a:xfrm><a:off x="700000" y="2100000"/><a:ext cx="6300000" cy="3800000"/></a:xfrm></p:spPr>{words(lines)}</p:sp>{pic}</p:spTree></p:cSld></p:sld>')
        parts[f"ppt/slides/_rels/slide{i}.xml.rels"] = ('<Relationships><Relationship Id="rId1" Type="x/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
                                                       + ('<Relationship Id="rId5" Type="x/image" Target="../media/image1.jpg"/>' if pic else "") + "</Relationships>")
    if picture:
        parts["ppt/media/image1.jpg"] = picture
    return zipped(path, parts)


def odt(path: str, title: str, paras: list[str]) -> str:
    ns = 'xmlns:office="o" xmlns:text="t" xmlns:table="b"'
    return zipped(path, {"content.xml": f'<office:document-content {ns}><office:body><office:text><text:h text:outline-level="1">{escape(title)}</text:h>'
                         + "".join(f"<text:p>{escape(x)}</text:p>" for x in paras) + "</office:text></office:body></office:document-content>"})


def ods(path: str, rows: list[list[str]]) -> str:
    ns = 'xmlns:office="o" xmlns:text="t" xmlns:table="b"'
    data = "".join("<table:table-row>" + "".join(f'<table:table-cell office:value-type="string"><text:p>{escape(x)}</text:p></table:table-cell>' for x in r)
                   + '<table:table-cell table:number-columns-repeated="16000"/></table:table-row>' for r in rows)
    return zipped(path, {"content.xml": f'<office:document-content {ns}><office:body><office:spreadsheet><table:table table:name="Sheet1">{data}'
                         '<table:table-row table:number-rows-repeated="1048000"><table:table-cell/></table:table-row></table:table></office:spreadsheet></office:body></office:document-content>'})


# -- the box old Word, Excel and PowerPoint files come in (MS-CFB), just big enough for one
def ole(path: str, streams: dict[str, bytes]) -> str:
    free, end, fat_sect = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD
    data, starts, fat = b"", {}, []
    for name, d in streams.items():
        d = d + b"\0" * (max(4096, -(-len(d) // 512) * 512) - len(d))  # (from 4096 bytes on a stream has its own sectors)
        starts[name] = (len(fat), len(d))
        n = len(d) // 512
        fat += [len(fat) + k + 1 for k in range(n - 1)] + [end]
        data += d

    def entry(name, kind, child=free, right=free, start=0, size=0):
        u = name.encode("utf-16-le") + b"\0\0"
        return u.ljust(64, b"\0") + struct.pack("<HBBIII", len(u), kind, 1, free, right, child) + b"\0" * 36 + struct.pack("<IQ", start, size)

    names = list(streams)
    folder = entry("Root Entry", 5, child=1, start=end) + b"".join(entry(n, 2, right=i + 2 if i + 1 < len(names) else free, start=starts[n][0], size=starts[n][1])
                                                                  for i, n in enumerate(names))
    folder = folder.ljust(-(-len(folder) // 512) * 512, b"\0")
    dir_at = len(fat)
    fat += [dir_at + k + 1 for k in range(len(folder) // 512 - 1)] + [end]
    data += folder
    fat_at = len(fat)
    n_fat = 1
    while n_fat * 128 < len(fat) + n_fat:
        n_fat += 1
    fat += [fat_sect] * n_fat
    fat += [free] * (n_fat * 128 - len(fat))
    head = (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 16 + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + b"\0" * 10
            + struct.pack("<IIIIIIII", n_fat, dir_at, 0, 4096, end, 0, end, 0) + b"")
    head += b"".join(struct.pack("<I", fat_at + k if k < n_fat else free) for k in range(109))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(head.ljust(512, b"\0") + data + struct.pack(f"<{len(fat)}I", *fat))
    return path


def doc(path: str, words: str, flags: int = 0) -> str:
    """Word 97: half of the words in one-byte letters, half in two-byte ones."""
    half = len(words) // 2
    one, two = words[:half].encode("cp1252"), words[half:].encode("utf-16-le")
    at1, at2 = 0x400, 0x400 + len(one) + len(one) % 2
    main = bytearray(at2 + len(two))
    struct.pack_into("<HH", main, 0, 0xA5EC, 0xC1)
    struct.pack_into("<H", main, 0x0A, 0x0200 | flags)
    struct.pack_into("<I", main, 0x4C, len(words))
    main[at1:at1 + len(one)], main[at2:] = one, two
    plc = struct.pack("<III", 0, half, len(words)) + struct.pack("<HIH", 0, at1 * 2 | 0x40000000, 0) + struct.pack("<HIH", 0, at2, 0)
    clx = b"\x01" + struct.pack("<H", 4) + b"abcd" + b"\x02" + struct.pack("<I", len(plc)) + plc
    struct.pack_into("<II", main, 0x1A2, 16, len(clx))
    return ole(path, {"WordDocument": bytes(main), "1Table": b"\0" * 16 + clx})


def xls(path: str, rows: list[list]) -> str:
    """Excel 97: words and numbers."""
    def rec(kind, d=b""):
        return struct.pack("<HH", kind, len(d)) + d

    font = rec(0x31, struct.pack("<HHHHHBBBB", 200, 0, 0x7FFF, 400, 0, 0, 0, 0, 0) + b"\x05\x00Arial")
    fmt = rec(0x41E, struct.pack("<HHB", 164, 8, 0) + b"$#,##0.0")
    xf = lambda n: rec(0xE0, struct.pack("<HHH", 0, n, 1) + b"\0" * 14)  # noqa: E731
    sheet = rec(0x809, struct.pack("<HHHHII", 0x600, 0x10, 0, 0, 0, 0))
    for r, row in enumerate(rows):
        for c, v in enumerate(row):
            if isinstance(v, str):
                sheet += rec(0x204, struct.pack("<HHHHB", r, c, 0, len(v), 0) + v.encode("latin-1"))
            else:
                sheet += rec(0x203, struct.pack("<HHHd", r, c, 2 if v > 30000 else 1, v))
    sheet += rec(0x0A)
    start = rec(0x809, struct.pack("<HHHHII", 0x600, 5, 0, 0, 0, 0)) + rec(0x42, struct.pack("<H", 1200)) + font * 4 + fmt + xf(0) + xf(164) + xf(14)
    size = len(start) + 4 + 8 + 5 + 4
    book = start + rec(0x85, struct.pack("<IBB", size, 0, 0) + b"\x05\x00Trips") + rec(0x0A)
    assert len(book) == size, (len(book), size)
    return ole(path, {"Workbook": book + sheet})


def ppt(path: str, slides: list[tuple[str, str]]) -> str:
    def rec(kind, d, ver=0):
        return struct.pack("<HHI", ver, kind, len(d)) + d

    words = b"".join(rec(0x3F3, b"\0" * 20) + rec(0xF9F, struct.pack("<I", 0)) + rec(0xFA8, t.encode("cp1252"))
                     + rec(0xF9F, struct.pack("<I", 1)) + rec(0xFA0, b.encode("utf-16-le")) for t, b in slides)
    return ole(path, {"PowerPoint Document": rec(0x3E8, rec(0xFF0, words, 0xF) + rec(0xFF0, rec(0x3F3, b"\0" * 20) + rec(0xFA8, b"a note"), 0x1F), 0xF)})


def rtf(path: str) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(rb"{\rtf1\ansi\ansicpg1252{\fonttbl{\f0 Hidden Font;}}{\*\generator Hidden;}\qc\b\fs36 Christmas letter 1998\b0\fs24\par\pard Dear all,\par "
                rb"The caf\'e9 was full\u8212? and {\i everybody} sang.\par{\pict\pngblip 89504e47}}")
    return path


def picture(w: int = 600, h: int = 400) -> bytes:
    from PIL import Image, ImageDraw

    im = Image.new("RGB", (w, h), (156, 196, 222))
    d = ImageDraw.Draw(im)
    d.rectangle((0, h * 0.62, w, h), fill=(64, 110, 140))
    d.polygon([(0, h * .62), (w * .25, h * .3), (w * .5, h * .62)], fill=(70, 100, 72))
    d.polygon([(w * .3, h * .62), (w * .65, h * .2), (w, h * .62)], fill=(92, 124, 90))
    d.ellipse((w * .78, h * .08, w * .9, h * .26), fill=(250, 224, 150))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=85)
    return out.getvalue()


def family_papers(root: str) -> None:
    """A folder of papers like a family has them, for the pictures and the browser tests."""
    p = lambda *x: os.path.join(root, "Documents", *x)  # noqa: E731
    docx(p("Recipes", "2004-11-20 Grandma Jo's apple pie.docx"), "Grandma Jo's apple pie",
         ["*What you need*", "- 6 tart apples, peeled and sliced", "- 3/4 cup sugar", "- 1 teaspoon cinnamon", "- Two rounds of pie dough", "- A little butter",
          "*How to make it*", "Heat the oven to 425 degrees. Mix the apples with the sugar and cinnamon and let them sit for ten minutes.",
          "Line the dish with dough, fill it high with apples and put butter on top. Close it, cut four slits and bake for 45 minutes.",
          "Let it cool on the windowsill. Theo will try to eat it before it's ready. Don't let him."], picture=picture())
    docx(p("Letters", "2011-06-02 letter to Sam.docx"), "Dear Sam,", ["Congratulations on your graduation! Your grandfather would have been so proud. He always said you'd be the one to fix the old tractor.",
         "I'm sending the photos from the lake with this letter. The one on the dock is from 1974, the summer we built the boathouse.", "Come and see us soon. The garden is full of beans.",
         "With all my love,", "Grandma Jo"])
    docx(p("Family", "2015-08-09 family reunion list.docx"), "Family reunion", ["Lake house, second weekend of August."],
         [["*Who*", "*Brings*", "*Arrives*"], ["Sam and Alex", "Salads", "Friday"], ["Theo", "Drinks and ice", "Friday"], ["Grandma Jo", "Pies", "Saturday"], ["Ruth", "Tents", "Saturday"]])
    xlsx(p("Money", "2009-01-31 household budget.xlsx"), [["Date", "What", "Paid by", "Amount"]] + [
        [("date", 39814 + 3 * i), w, who, a] for i, (w, who, a) in enumerate([("Groceries", "Alex", 84.2), ("Heating oil", "Sam", 310), ("Piano lessons", "Alex", 60),
         ("School trip", "Sam", 45), ("Groceries", "Sam", 92.75), ("Dentist", "Alex", 120), ("New tires", "Sam", 418.5), ("Birthday cake", "Alex", 32), ("Phone", "Sam", 49.99)])], "January")
    pptx(p("Family", "2012-05-20 Grandma turns 80.pptx"), [("Grandma Jo turns 80", ["Eighty years in thirty photos", "Sunday, May 20, at the lake house", "Bring a story to tell"]), ("1932 to 1950", ["Born in the blue farmhouse", "Two brothers, one pony"])], picture=picture())
    pdf(p("House", "1998-04-14 house deed.pdf"), ["Warranty Deed", "This deed, made the 14th day of April, 1998, between the sellers", "and the buyers, for the property at 12 Orchard Lane:", "", "Lot 7 of the Orchard Hill plan, with the house, the barn",
        "and the right of way to the lake.", "", "Signed, sealed and delivered in the presence of two witnesses."])
    pdf(p("School", "2006-06-16 report card.pdf"), ["Report card", "Student: Theo     Grade 4", "", "Reading            A", "Mathematics        B+", "Science            A-", "Music              A", "", "Theo is a pleasure to have in class.", "He asks a great many questions."])
    pdf(p("School", "2010-02-11 swimming certificate.pdf"), ["Certificate of achievement", "Awarded to Alex", "for swimming 200 yards without stopping"], (792, 560))
    rtf(p("Letters", "1998-12-20 Christmas letter.rtf"))
    doc(p("Letters", "2001-03-04 summer plans.doc"), "Summer plans\r\rWe leave on the first Saturday in July and drive up the coast.\rRuth has found a cabin with room for all of us, and a canoe.\r\rTo bring:\rsleeping bags, the good flashlight, cards\r")
    xls(p("Money", "1999-09-01 car trips.xls"), [["Date", "Where", "Miles"], [36404.0, "Lake house", 212.0], [36420.0, "Grandma Jo", 48.0], [36431.0, "Pumpkin farm", 31.0]])
    ppt(p("School", "2002-10-01 volcano project.ppt"), [("Volcanoes", "How a volcano works\rWhy it needs so much vinegar\rBy Theo"), ("Lava", "It is hot")])
    ods(p("Money", "2013-10-10 seed list.ods"), [["Seed", "Row", "Sown"], ["Beans", "1", "May"], ["Carrots", "2", "April"], ["Sunflowers", "3", "May"]])
    odt(p("Family", "2008-02-02 stories Grandpa told.odt"), "Stories Grandpa told", ["The winter the lake froze so hard that they drove the truck across it.", "The dog that took the bus by itself."])
    with open(p("Family", "passwords in here.docx"), "wb") as f:
        f.write(b"not really a Word file" * 9)

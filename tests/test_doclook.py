"""Pictures of documents (doclook.py) and what is read from them (docread.py)."""
import io
import json
import os
import time

import pytest
from PIL import Image

from familyphotos import docread, doclook, documents, vault

from . import sample_documents as papers
from .test_app import call, env, lib, scan, server  # noqa: F401  (fixtures and helpers)
from .test_documents import pid
from .test_vault import _drive_bytes


@pytest.fixture(scope="module")
def folder(tmp_path_factory):
    root = str(tmp_path_factory.mktemp("papers"))
    papers.family_papers(root)
    return os.path.join(root, "Documents")


def words(path) -> str:
    return doclook.page(path).decode("utf-8")


@pytest.mark.parametrize("name, said", [
    ("Recipes/2004-11-20 Grandma Jo's apple pie.docx", ["Grandma Jo&#x27;s apple pie</h1>", "<b>What you need</b>", "class=b", "data:image/jpeg"]),
    ("Family/2015-08-09 family reunion list.docx", ["<td><p>Theo</p></td>"]),
    ("Money/2009-01-31 household budget.xlsx", ["January", "1/1/2009", "$84.20", "<b>Amount</b>"]),
    ("Family/2012-05-20 Grandma turns 80.pptx", ["Grandma Jo turns 80", "background:#2f4858", "color:#ffffff", "data:image/jpeg", "1932 to 1950"]),
    ("Letters/1998-12-20 Christmas letter.rtf", ["Christmas letter 1998", "café was full\u2014 and", "<i>everybody</i>"]),
    ("Letters/2001-03-04 summer plans.doc", ["Summer plans", "a canoe.", "flashlight"]),
    ("Money/1999-09-01 car trips.xls", ["Trips", "9/1/99", "Lake house", "$212.0"]),
    ("School/2002-10-01 volcano project.ppt", ["Volcanoes", "How a volcano works", "It is hot"]),
    ("Money/2013-10-10 seed list.ods", ["Sunflowers"]),
    ("Family/2008-02-02 stories Grandpa told.odt", ["Stories Grandpa told</h1>", "took the bus"]),
])
def test_every_kind_is_read_and_pictured(folder, name, said):
    path = os.path.join(folder, name)
    page = words(path)
    for s in said:
        assert s in page, s
    assert "Hidden" not in page and "a note" not in page and "Click to add" not in page and "<script" not in page
    im = Image.open(io.BytesIO(doclook.thumbnail(path))).convert("L")
    assert max(im.size) == doclook.LONG_SIDE and im.getextrema()[1] - im.getextrema()[0] > 100  # there's something on it


def test_a_pdf_is_drawn_and_a_broken_file_is_no_picture(folder, tmp_path):
    im = Image.open(io.BytesIO(doclook.thumbnail(os.path.join(folder, "House/1998-04-14 house deed.pdf")))).convert("L")
    assert im.size[1] == doclook.LONG_SIDE and im.getextrema() == (0, 255)
    with open(os.path.join(folder, "Recipes/2004-11-20 Grandma Jo's apple pie.docx"), "rb") as f:
        good = f.read()
    for name, data in (("a.pdf", b"%PDF-1.4 nothing"), ("b.docx", good[:900]), ("c.docx", b"PK\x03\x04" + b"x" * 90), ("d.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\1" * 2000),
                       ("e.xls", b""), ("f.txt", b"\0" * 500), ("g.doc", b"<html><script>x</script></html>"), ("h.rtf", b"{\\rtf1 {{{{}")):
        p = str(tmp_path / name)
        with open(p, "wb") as f:
            f.write(data)
        assert doclook.thumbnail(p) is None, name
        with pytest.raises(docread.Unreadable):
            doclook.page(p)


def test_it_goes_by_what_is_in_the_file(folder, tmp_path):
    p = str(tmp_path / "letter.doc")
    with open(os.path.join(folder, "Letters/1998-12-20 Christmas letter.rtf"), "rb") as a, open(p, "wb") as b:
        b.write(a.read())
    assert "Christmas letter" in words(p)


def test_a_password_is_said(tmp_path):
    for path in (papers.ole(str(tmp_path / "a.docx"), {"EncryptedPackage": b"x" * 5000}), papers.doc(str(tmp_path / "b.doc"), "secret words", 0x0100)):
        with pytest.raises(docread.Unreadable, match="password"):
            doclook.page(path)


def test_a_document_cannot_run_or_load_anything(tmp_path):
    p = papers.docx(str(tmp_path / "x.docx"), "<script>alert(1)</script>", ['"><img src=http://evil.example/x>'])
    page = words(p)
    assert "<script" not in page and "<img" not in page and "default-src 'none'" in page


def test_a_huge_file_stops_at_the_limits(tmp_path, monkeypatch):
    p = papers.xlsx(str(tmp_path / "big.xlsx"), [["a", "b"]] + [["x", i + 1] for i in range(3000)])
    t = time.time()
    page = words(p)
    assert page.count("<tr>") == docread.MAX_ROWS and "This sheet goes on" in page and time.time() - t < 20
    monkeypatch.setattr(docread, "MAX_PART", 1000)
    q = papers.zipped(str(tmp_path / "bomb.docx"), {"word/document.xml": "<a>" + " " * 5000 + "</a>"})
    assert doclook.thumbnail(q) is None


@pytest.mark.parametrize("v, code, said", [
    (39814, "m/d/yyyy", "1/1/2009"), (39814.75, "m/d/yyyy h:mm", "1/1/2009 18:00"), (39814, "mmm-yy", "Jan-09"), (0.5, "h:mm AM/PM", "12:00 PM"), (39814, "dddd, mmmm d", "Thursday, January 1"),
    (1234.5, '"$"#,##0.00_);[Red]\\("$"#,##0.00\\)', "1,234.50"), (1234.5, "$#,##0.00", "$1,234.50"), (-5, "$0.00", "-$5.00"), (0.256, "0%", "26%"), (3.0, "", "3"), (0.1 + 0.2, "", "0.3"), (1e300, "m/d/yy", "1e+300")])
def test_numbers_look_as_in_the_spreadsheet(v, code, said):
    assert docread.cell_text(v, code).lstrip("$") == said.lstrip("$")


# ------------------------------------------------------------------ the job
def work(lib, **k):  # noqa: F811
    job = doclook.Looks(lib, **k).start()
    job.thread.join(60)
    assert not job.alive()
    return job


def test_the_job_fills_in_what_is_missing_once(lib, monkeypatch):  # noqa: F811
    papers.docx(lib.abs_path("Documents/pie.docx"), "Apple pie", ["6 apples"])
    with open(lib.abs_path("Documents/broken.docx"), "wb") as f:
        f.write(b"PK" + b"x" * 90)
    scan(lib)
    assert doclook.waiting(lib) == 4
    job = work(lib)
    assert (job.state, job.done, job.failed, job.total) == ("done", 3, 1, 4) and doclook.waiting(lib) == 0
    c = lib.conn()
    i, broken = pid(lib, "Documents/pie.docx"), pid(lib, "Documents/broken.docx")
    state = doclook.state_of(lib, [i, broken])
    assert os.path.isfile(os.path.join(lib.lib_dir, state[i])) and state[broken] == ""
    assert not c.execute("SELECT 1 FROM photos WHERE kind='document' AND (dhash IS NOT NULL OR width IS NOT NULL)").fetchone()
    scan(lib)
    assert doclook.waiting(lib) == 0  # nothing changed
    # a document somebody wrote in gets a new picture, in the same place
    with open(os.path.join(lib.lib_dir, state[i]), "rb") as f:
        before = f.read()
    papers.docx(lib.abs_path("Documents/pie.docx"), "Cherry pie", ["A pound of cherries", "and nothing else"])
    scan(lib)
    assert doclook.waiting(lib) == 1
    work(lib)
    assert doclook.state_of(lib, [i])[i] == state[i]
    with open(os.path.join(lib.lib_dir, state[i]), "rb") as f:
        assert f.read() != before
    # better thumbnails later: the ones made before are made again, the ones that never worked too
    monkeypatch.setattr(doclook, "RULE", doclook.RULE + 1)
    assert doclook.waiting(lib) == 4


def test_a_file_that_ends_the_app_is_not_tried_forever(lib, monkeypatch):  # noqa: F811
    class Crash(BaseException):
        pass

    def crash(path):
        raise Crash

    monkeypatch.setattr(doclook, "thumbnail", crash)
    c = lib.conn()
    doclook.ensure_schema(c)
    r = c.execute("SELECT id, path, quick_hash FROM photos WHERE kind='document' LIMIT 1").fetchone()
    n = doclook.waiting(lib)
    job = doclook.Looks(lib)
    for left in (n, n - 1):
        with pytest.raises(Crash):
            job._one(c, r)
        assert doclook.waiting(lib) == left


def test_the_ones_on_the_screen_come_first(lib, monkeypatch):  # noqa: F811
    for k in range(6):
        papers.docx(lib.abs_path(f"Documents/{k}.docx"), f"Page {k}", ["words"])
    scan(lib)
    order, real = [], doclook.thumbnail
    monkeypatch.setattr(doclook, "thumbnail", lambda p: (order.append(os.path.basename(p)), real(p))[1])
    job = doclook.Looks(lib)
    job.first([pid(lib, "Documents/4.docx"), pid(lib, "Documents/2.docx")])
    job.start().thread.join(60)
    assert order[:2] == ["4.docx", "2.docx"] and len(order) == 8


def test_hiding_takes_the_picture_along(lib, monkeypatch):  # noqa: F811
    """Also one that is made while the document is being hidden."""
    from familyphotos import thumbcache

    path = "Documents/zeppelin will.docx"
    for late in (False, True):
        papers.docx(lib.abs_path(path), "Will", ["quokkaride"])
        scan(lib)
        i = pid(lib, path)
        real = vault.seal_file
        if late:
            def seal(*a, **k):
                if doclook.waiting(lib):
                    work(lib)
                return real(*a, **k)

            monkeypatch.setattr(vault, "seal_file", seal)
        else:
            work(lib)
            assert doclook.state_of(lib, [i])[i]
        rel = doclook.state_of(lib, [i])[i]
        key = key if late else vault.set_up(lib, "blue canoe summer")[0]  # noqa: F821
        made = {}
        if not late:
            with open(os.path.join(lib.lib_dir, rel), "rb") as f:
                made["file"] = f.read()
            made["tile"] = thumbcache.drive_store(lib).get(rel)
        vault.hide_one(lib, key, i)
        monkeypatch.setattr(vault, "seal_file", real)
        import hashlib

        name = hashlib.sha1(f"document|{i}".encode()).hexdigest()[:16]
        assert not os.path.exists(os.path.join(lib.lib_dir, "thumbs", name[:2], name + ".jpg"))
        assert thumbcache.drive_store(lib).get(f"thumbs/{name[:2]}/{name}.jpg") is None
        left = _drive_bytes(lib.drive_root)
        assert all(x not in left for x in made.values())
        if not late:
            vault.put_back(lib, key, vault.listing(lib, key)["items"][0]["entry"])
            assert doclook.state_of(lib, [pid(lib, path)])  # it's back, with its picture
            vault.hide_one(lib, key, pid(lib, path))


def test_photos_pages_never_show_a_document(lib, server):  # noqa: F811
    from familyphotos import server as srv_mod

    work(lib)
    srv_mod.STATE.lib = lib
    r = srv_mod.on_this_day(lib, {"date": ["2020-08-02"], "month": ["8"], "day": ["2"], "window": ["3"]})
    assert "grandma" not in json.dumps(r)


def test_the_page_asks_and_gets_them(lib, server):  # noqa: F811
    from familyphotos import server as srv_mod

    papers.docx(lib.abs_path("Documents/pie.docx"), "Apple pie", ["6 apples"])
    scan(lib)
    srv_mod.STATE.lib = lib
    ids = [i["id"] for i in documents.find(lib, {})["items"]]
    end = time.time() + 30
    while time.time() < end:
        r = json.loads(call(server, "/api/documents/looks?ids=" + ",".join(map(str, ids)))[1])
        if all(r["items"].values()):
            break
        time.sleep(0.1)
    assert len(r["items"]) == 3 and all(r["items"].values()) and not r["going"], r
    i = pid(lib, "Documents/pie.docx")
    st, data, h = call(server, f"/thumb/{i}?s=l")
    assert st == 200 and data[:3] == b"\xff\xd8\xff"
    st, data, h = call(server, f"/media/{i}/page")
    assert st == 200 and b"6 apples" in data and "sandbox" in h["Content-Security-Policy"] and "allow-scripts" not in h["Content-Security-Policy"]
    photo = pid(lib, "Pictures/Maine/IMG_1001.jpg")
    assert call(server, f"/media/{photo}/page")[0] == 404 and call(server, f"/media/{pid(lib, 'Documents/recipe card.pdf')}/page")[0] == 415
    assert json.loads(call(server, f"/api/documents/looks?ids={photo},x,")[1]) == {"items": {}, "going": False}

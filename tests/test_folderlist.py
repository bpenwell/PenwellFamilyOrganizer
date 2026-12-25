"""Folders that are never touched, at any depth, and the list of first folders that opens without the app."""
import json
import os
import re
import urllib.parse

from familyphotos import dupes, folderlist, labels, oldfolders, reorganize, vault

from .test_app import call, env, server  # noqa: F401  (fixtures)
from .test_drive_safety import copies, open_lib, paths_in, ready, sort  # noqa: F401
from .test_ui_organize import page  # noqa: F401  (fixture)

DEEP = "Archive 2020/Pictures"
PARTY = DEEP + "/2009 Garden Party"


def pages(lib):
    return {os.path.basename(p): open(p, encoding="utf-8").read() for p in folderlist.files(lib)}


def test_a_folder_at_any_depth_is_never_touched_by_any_sort(copies):  # noqa: F811
    lib = open_lib(copies())
    was = paths_in(lib)
    assert any(p.startswith(PARTY + "/") for p in was.values())
    reorganize.set_never(lib, [PARTY], [])
    assert not (reorganize.saved_options(lib) or {}).get("applied")  # marking isn't sorting
    for layout in reorganize.LAYOUTS:
        sort(lib, **{**reorganize.saved_options(lib), "layout": layout, "work": "move"})
        after = paths_in(lib)
        assert {i: p for i, p in after.items() if was[i].startswith(PARTY + "/")} == {i: p for i, p in was.items() if p.startswith(PARTY + "/")}
        assert after != was
    ids = {i for i, p in was.items() if p.startswith(PARTY + "/")}
    assert not reorganize.plan(lib, reorganize.saved_options(lib), ids=ids)["moves"]  # sorting by itself


def test_one_inside_can_be_let_go_and_nothing_is_sorted_into_one(copies):  # noqa: F811
    lib = open_lib(copies())
    p = reorganize.plan(lib, {"keep": [DEEP], "loose": [PARTY], "work": "move"}, write=False)
    froms = {m["from"] for m in p["moves"]}
    assert any(f.startswith(PARTY + "/") for f in froms) and all(f.startswith(PARTY + "/") for f in froms if f.startswith(DEEP + "/"))
    target = next(m["to"] for m in p["moves"] if m["from"].startswith(PARTY + "/")).rpartition("/")[0]
    p = reorganize.plan(lib, {"keep": [target], "work": "move"}, write=False)
    assert not any(m["to"].startswith(target + "/") for m in p["moves"]) and p["left_kept"]


def test_the_list_opens_every_photo_from_its_first_folder_after_a_sort(copies):  # noqa: F811
    lib = open_lib(copies())
    folderlist.refresh(lib)
    assert not folderlist.files(lib)  # nobody asked for it
    first = {f: [r[0] for r in rows] for f, rows in oldfolders.folders(lib).items()}
    folderlist.make(lib)
    sort(lib, work="move")  # written again by the sort
    got = pages(lib)
    assert "now in Photos" in "".join(got.values())
    index = got.pop(folderlist.FIRST)
    assert len(re.findall(r"<li>", index)) == len([f for f in first if first[f]])
    links = [h for t in got.values() for h in re.findall(r'<li><a href="([^"]+)"', t)]
    assert len(links) == sum(map(len, first.values()))
    assert all(os.path.isfile(os.path.join(folderlist.folder(lib), urllib.parse.unquote(h))) for h in links)
    for page_name, anchor in re.findall(r'<a href="([^"#]+)#(f\d+)"', index):
        assert f'id="{anchor}"' in got[urllib.parse.unquote(page_name)]


def test_the_list_forgets_a_hidden_photo_and_a_private_folder(copies, monkeypatch):  # noqa: F811
    lib = open_lib(copies())
    folderlist.make(lib)
    pid, path = next((i, p) for i, p in paths_in(lib).items() if p.startswith(PARTY + "/"))
    name = path.rpartition("/")[2]
    n = "".join(pages(lib).values()).count(f"{name}</a>")
    key = os.urandom(32)
    monkeypatch.setattr(folderlist, "refresh", lambda lib: None)
    os.makedirs(vault.vault_dir(lib), exist_ok=True)
    vault.hide_one(lib, key, pid)
    assert not folderlist.files(lib)  # gone with the photo, before anything else happens
    folderlist.make(lib)
    assert "".join(pages(lib).values()).count(f"{name}</a>") == n - 1
    rows = lib.conn().execute("SELECT id, path, thumb FROM photos WHERE path LIKE ?", (PARTY + "/%",)).fetchall()
    labels.leave(lib, rows, for_good=True)
    assert not folderlist.files(lib)
    folderlist.make(lib)
    assert "Garden Party" not in "".join(pages(lib).values())


def test_odd_names_and_many_photos(copies, monkeypatch):  # noqa: F811
    lib = open_lib(copies())
    monkeypatch.setattr(folderlist, "PER_PAGE", 3)
    c = lib.conn()
    r = c.execute("SELECT id, path FROM photos WHERE path LIKE ?", (PARTY + "/%",)).fetchone()
    c.execute("UPDATE photos SET path=?, folder=?, filename=? WHERE id=?", ("A & <b> #1 100%/x\"y?.jpg", "A & <b> #1 100%", "x\"y?.jpg", r["id"]))
    c.commit()
    folderlist.make(lib)
    got = pages(lib)
    assert len(got) > 3 and "A &amp; &lt;b&gt; #1 100%" in got[folderlist.FIRST]
    assert any("A%20%26%20%3Cb%3E%20%231%20100%25/x%22y%3F.jpg" in t for t in got.values())


def test_in_the_page(page, env):  # noqa: F811
    shots = os.environ.get("SHOTS_DIR")

    def shot(name, sel):
        if shots:
            for scheme, width in (("light", 1280), ("dark", 1280), ("light", 390)):
                page.emulate_media(color_scheme=scheme)
                page.set_viewport_size({"width": width, "height": 900})
                page.locator(sel).scroll_into_view_if_needed()
                page.wait_for_timeout(250)
                page.screenshot(path=f"{shots}/{name}-{scheme}-{width}.png")
            page.set_viewport_size({"width": 1280, "height": 900})

    from familyphotos import server as srv

    lib = srv.STATE.lib
    kid = sorted("/".join(p.split("/")[:2]) for p in paths_in(lib).values() if p.count("/") >= 2 and p.endswith(".jpg"))[0]
    top = kid.split("/")[0]
    page.evaluate("openTool('organize')")
    page.click(".org-keep-row summary")
    page.click(f".org-keeps li:has(input[value='{top}']) >> .tree-turn")
    page.check(f".org-keeps input[value='{kid}']")
    page.wait_for_selector(".org-keep-row:has-text('Saved.')")
    assert reorganize.never_move(lib) == [kid]
    shot("never", ".org-keep-row")
    page.click(".org-go")
    page.wait_for_selector(".org-left-kept, .org-preview:has-text('never touched')", state="attached", timeout=8000)
    page.reload()
    page.evaluate("openTool('organize')")
    page.wait_for_selector(f".org-keeps input[value='{top}']")
    assert page.locator(f".org-keeps input[value='{top}']").evaluate("(b) => b.indeterminate")

    page.evaluate("openOriginal('')")
    page.click(".orig-list button")
    page.wait_for_selector(".orig-list:has-text('Original folders.html')")
    shot("list", ".orig-list")
    page.emulate_media(color_scheme="light")
    page.goto("file://" + os.path.join(folderlist.folder(lib), folderlist.FIRST))
    n = page.locator("#folders li:visible").count()
    if shots:
        page.screenshot(path=f"{shots}/file.png")
    page.fill("#find", page.locator("#folders a").last.inner_text().split(" › ")[-1])
    assert 1 <= page.locator("#folders li:visible").count() < n
    page.locator("#folders li:visible a").first.click()
    page.wait_for_selector("h2")
    if shots:
        page.screenshot(path=f"{shots}/file2.png")
    assert not page.errors

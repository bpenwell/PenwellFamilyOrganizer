"""Browser test for People › Share people: make the locked file, then open one a relative sent."""
import os
import shutil
from urllib.parse import unquote

from familyphotos import drives, faces, licensing, sharefile
from familyphotos.catalog import Library

from .test_app import scan
from .test_faces import FakeEngine, run_faces
from .test_merge_faces import name, tagged
from .test_ui_manage import env, page  # noqa: F401
from .manage_boxes import open_tool


def test_share_people_and_open_what_somebody_sent(page, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    shots = os.environ.get("MERGE_SHOT_DIR", str(tmp_path))
    monkeypatch.setenv("FAMILYPHOTOS_DOWNLOADS", str(tmp_path / "Downloads"))
    shown = []
    monkeypatch.setattr(sharefile, "show", shown.append)
    lib = Library(srv_mod.STATE.lib.drive_root, srv_mod.STATE.lib.lib_dir)
    run_faces(lib, FakeEngine())
    name(lib, "old print.png", 0, "Grandma Jo")
    lib.conn().execute("UPDATE people SET birth_date='1941-05-06' WHERE name='Grandma Jo'")
    lib.conn().commit()
    real = sharefile.choices  # somebody a relative named, and somebody who is only in work photos
    monkeypatch.setattr(sharefile, "choices", lambda lib: {**real(lib), "people": real(lib)["people"] + [{"name": "Theo", "photos": 3, "faces": 0, "face_id": None, "from": "Mia"}],
                                                           "kept_back": 1, "kept_labels": ["Work"]})

    # it's also where somebody looks who wants to share something
    page.evaluate("openTool('box-share')")
    page.click(".box-row[data-tool=sharepeople]")
    page.wait_for_selector(".share-who label")
    assert page.is_disabled(".share-make")  # not before they say the people are fine with it
    assert page.inner_text(".share-why") == "Tick the box above to go on."
    assert page.input_value(".share-from") == ""  # never the library's name in the box for theirs
    assert not page.is_checked(".share-who input[value='Theo']") and "from Mia" in page.inner_text(".share-whose")
    assert "only in photos labelled Work" in page.inner_text(".share-back") and not page.is_checked(".share-details")
    page.check(".share-details")
    page.screenshot(path=shots + "/s0-share.png")
    page.click(".share-people .link:has-text('Select everyone')")
    page.click(".share-people .link:has-text('Select nobody')")
    page.check(".share-who input[value='Grandma Jo']")
    page.fill(".share-from", "Theo")
    page.check(".share-agreed")
    page.screenshot(path=shots + "/s1-share.png")
    assert page.inner_text(".share-make") == "Share 1 name" and not page.is_visible(".share-why")
    page.click(".share-make")
    page.wait_for_selector(".share-code")
    code = page.inner_text(".share-code")
    page.fill(".share-to", "dad@example.com")
    page.screenshot(path=shots + "/s2-made.png")
    where = {"gmail": "https://mail.google.com/mail/?view=cm&fs=1&to=dad%40example.com&su=", "outlook": "https://outlook.live.com/mail/0/deeplink/compose?to=dad%40example.com&subject=",
             "yahoo": "https://compose.mail.yahoo.com/?to=dad%40example.com&subject=", "program": "mailto:dad@example.com?subject="}
    for via, start in where.items():
        mail = page.get_attribute(f".share-via-{via}", "href")
        words = unquote(mail)
        assert mail.startswith(start) and code not in words and "Grandma" not in words and len(mail) < 2000  # (Windows opens no longer ones)
        assert "Manage › Family, events and tags › Family and friends" in words and "Shared names.hdpeople" in words
        assert "https://handdowndrive.com/download" in words and "needs a product key" in words
    assert page.locator(".share-too-big").count() == 0
    assert "product key" in page.inner_text(".share-needs")
    asked = []
    monkeypatch.setattr(sharefile, "_key", lambda: "KEY")
    monkeypatch.setattr(licensing, "_site_post", lambda path, body: asked.append((path, body)) or {"ok": True})
    page.evaluate("document.querySelectorAll('.share-via a').forEach((a) => a.addEventListener('click', (e) => e.preventDefault()))")  # no email program here
    page.click(".share-via-gmail")
    page.wait_for_selector(".share-told:has-text('Their app will also say')")
    assert asked == [("/api/shares", {"key": "KEY", "to": "dad@example.com", "people": 1, "from": "Theo"})]  # who is in it stays here
    page.screenshot(path=shots + "/s2-made.png")
    page.press(".share-to", "Enter")  # the one used last, and never Done: the code is shown once
    assert page.is_visible(".share-code") and page.locator(".share-via a:not(.other)").inner_text() == "Gmail" and len(asked) == 1
    page.click(".share-show")
    page.wait_for_function("true")
    made = sharefile.found()[0]["file"]
    data = sharefile.open_file(sharefile.read_file(made), code)
    assert data["from"] == "Theo" and [(p["name"], p["born"]) for p in data["people"]] == [("Grandma Jo", "1941-05-06")]
    page.click(".modal button:has-text('Done')")
    assert shown == [made]
    os.unlink(tmp_path / "Downloads" / made)

    # Mia has the same photos on a drive of her own, and sends hers
    root = str(tmp_path / "mias")
    shutil.copytree(os.path.join(env, "Pictures"), os.path.join(root, "Pictures"))
    mia = Library.create(root, os.path.join(root, drives.LIB_DIR), "Mia's photos", "mia", "drive")
    scan(mia)
    run_faces(mia, FakeEngine())
    name(mia, "IMG_20090704_153012.jpg", 0, "Sam")
    name(mia, "old print.png", 0, "Nora")
    sent = sharefile.make(mia, ["Sam", "Nora"], True, "Mia")
    monkeypatch.setattr(faces, "Engine", FakeEngine)  # (sees nobody on the pictures: the names go on the photos both have)
    monkeypatch.setattr(faces, "support", lambda: {"ok": True, "models_ready": True})
    # the website said so: accepted with their own email, then the file is opened
    monkeypatch.setattr(sharefile, "_told", {})

    answered = []
    monkeypatch.setattr(licensing, "read_key", lambda key, *a: {"email": "dad@example.com"})

    def site(path, body):
        if path == "/api/shares/waiting":
            return {"shares": [{"id": "s1", "from": "Mia", "email": "mia@example.com", "people": 2}]}
        answered.append(body)
        return {"ok": True}
    monkeypatch.setattr(licensing, "_site_post", site)
    page.click(".logo-btn")
    page.wait_for_selector(".share-note:has-text('Mia shared 2 names with you')")
    page.screenshot(path=shots + "/s6-home.png")
    page.click(".share-accept")
    page.fill(".share-email", "x@example.com")
    page.click(".share-accept-go")
    page.wait_for_selector(".share-open .bad:has-text('key was sent to')")
    page.screenshot(path=shots + "/s7-accept.png")
    page.fill(".share-email", "dad@example.com")
    page.click(".share-accept-go")
    page.wait_for_selector("input[name=share-file]")
    page.click(".modal button:has-text('Cancel')")  # no code yet: the note waits, and doesn't ask for the email again
    page.wait_for_selector(".modal", state="detached")
    assert page.is_visible(".share-note") and not answered
    page.click(".share-accept")
    page.wait_for_selector("input[name=share-file]")
    page.fill(".share-code-in", "AAAA-BBBB-CCCC")
    page.click(".share-go")
    page.wait_for_selector(".share-open .bad:has-text('code')")
    page.screenshot(path=shots + "/s3-open.png")
    page.fill(".share-code-in", sent["code"].lower())
    page.click(".share-go")
    page.wait_for_selector(".merge-go", timeout=20000)
    assert answered == [{"key": "KEY", "id": "s1", "yes": True, "email": "dad@example.com"}]
    page.screenshot(path=shots + "/s4-who.png", full_page=True)
    assert "you both have" in page.inner_text(".merge-both") and not page.is_visible(".merge-key")
    assert "Add the names Mia gave" in page.inner_text(".merge-intro") and page.inner_text(".merge-go") == "Add the names"  # only names are in a file
    for b in page.query_selector_all(".merge-ask:visible button[data-as=new]"):
        b.click()
    page.click(".merge-go")
    page.wait_for_selector(".merge-done", timeout=30000)
    page.screenshot(path=shots + "/s5-done.png", full_page=True)
    assert tagged(lib, "Sam") == tagged(mia, "Sam")
    assert tagged(lib, "Grandma Jo") == ["old print.png"] and not tagged(lib, "Nora")  # what was named here stays
    page.wait_for_selector(".merge-compare")
    page.click(".merge-undo")
    page.click(".modal button.primary")
    page.wait_for_selector("text=Your library is as it was before", timeout=30000)
    assert not tagged(lib, "Sam") and tagged(lib, "Grandma Jo") == ["old print.png"]
    assert not page.errors


def test_a_file_too_big_for_email_says_so(page, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    monkeypatch.setenv("FAMILYPHOTOS_DOWNLOADS", str(tmp_path / "Downloads"))
    lib = Library(srv_mod.STATE.lib.drive_root, srv_mod.STATE.lib.lib_dir)
    run_faces(lib, FakeEngine())
    name(lib, "old print.png", 0, "Grandma Jo")
    real = sharefile.make
    monkeypatch.setattr(sharefile, "make", lambda *a, **k: {**real(*a, **k), "size": 31_000_000})
    open_tool(page, "people")
    page.click(".share-people-btn")
    page.wait_for_selector(".share-who label")
    page.check(".share-agreed")
    page.click(".share-make")
    page.wait_for_selector(".share-too-big:has-text('too big for most email')")
    page.screenshot(path=os.environ.get("MERGE_SHOT_DIR", str(tmp_path)) + "/s8-big.png")
    page.fill(".share-to", "dad@example.com")
    page.evaluate("document.querySelectorAll('.share-via a').forEach((a) => a.addEventListener('click', (e) => e.preventDefault()))")
    page.press(".share-to", "Enter")  # nothing used before: the computer's own email program
    assert page.is_visible(".share-code") and page.locator(".share-via a:not(.other)").inner_text() == "Email program"
    assert not page.errors


def test_a_file_that_fits_nothing_here_says_what_to_do(page, env, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FAMILYPHOTOS_DOWNLOADS", str(tmp_path / "Downloads"))
    os.makedirs(tmp_path / "Downloads")
    code = "ABCD-EFGH-JKLM"
    nobody_here = {"v": 1, "id": "other", "from": "Mia", "people": [{"name": "Nora", "pictures": []}], "photos": [["f" * 32, None, [[0]]]]}
    (tmp_path / "Downloads" / "Shared names.hdpeople").write_bytes(sharefile.seal(nobody_here, code))
    page.evaluate("openShared()")
    page.fill(".share-code-in", code)
    page.click(".share-go")
    page.wait_for_selector(".warn:has-text('Ask Mia for a file with face pictures')", timeout=20000)
    assert not page.query_selector(".merge-go") and page.is_visible("text=Open another file")
    assert not page.errors


def test_nobody_named_yet_leads_to_naming(page):  # noqa: F811
    page.evaluate("openTool('box-share')")
    page.click(".box-row[data-tool=sharepeople]")
    page.click(".share-name-first")
    page.wait_for_function("S.view === 'people' && !document.querySelector('.modal')")
    assert not page.errors


def test_without_a_key_it_is_said_before_the_questions(page, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    monkeypatch.setenv("FAMILYPHOTOS_DOWNLOADS", str(tmp_path / "Downloads"))
    lib = Library(srv_mod.STATE.lib.drive_root, srv_mod.STATE.lib.lib_dir)
    run_faces(lib, FakeEngine())
    name(lib, "old print.png", 0, "Nora")
    made = sharefile.make(lib, ["Nora"], False, "Mia")
    page.route("**/api/licence", lambda r: r.fulfill(json={"unlocked": False, "level": "viewer", "why": ""}))
    page.evaluate("openShared()")
    page.fill(".share-code-in", made["code"])
    page.click(".share-go")
    page.wait_for_selector(".merge-key:has-text('Adding the names needs a product key')", timeout=20000)
    page.click(".merge-key button")
    page.wait_for_function("S.tool === 'licence'")
    assert not page.errors


def test_send_it_to_the_family_plan_with_one_button(page, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    shots = os.environ.get("MERGE_SHOT_DIR", str(tmp_path))
    monkeypatch.setenv("FAMILYPHOTOS_DOWNLOADS", str(tmp_path / "Downloads"))
    lib = Library(srv_mod.STATE.lib.drive_root, srv_mod.STATE.lib.lib_dir)
    run_faces(lib, FakeEngine())
    name(lib, "old print.png", 0, "Grandma Jo")
    monkeypatch.setattr(sharefile, "relatives", lambda: {"emails": ["dad@example.com", "mia@example.com", "sam@example.com"], "max_file": 4_000_000})
    asked, answers = [], [{"sent": ["dad@example.com"], "failed": [{"email": "mia@example.com", "why": "The email didn't go out. Wait a minute, then try again."}]},
                          {"sent": ["mia@example.com"], "failed": []}]
    monkeypatch.setattr(sharefile, "send", lambda *a: asked.append(a) or answers.pop(0))

    def make():
        page.evaluate("sharePeople()")
        page.wait_for_selector(".share-who label")
        page.fill(".share-from", "Theo")
        page.check(".share-agreed")
        page.click(".share-make")
    make()
    page.wait_for_selector(".share-send")
    assert page.is_disabled(".share-send") and not page.query_selector(".share-family input:checked")  # nobody by itself
    assert page.is_visible(".share-code") and not page.is_visible(".share-via")
    page.check(".share-family input[value='dad@example.com']")
    page.check(".share-family input[value='mia@example.com']")
    assert page.inner_text(".share-send") == "Send to 2 relatives" and page.inner_text(".share-goes") == "Goes to dad@example.com, mia@example.com."
    page.screenshot(path=shots + "/s9-send.png")
    page.click(".share-send")
    page.wait_for_selector(".share-family label:has-text('dad@') :text('Sent')")
    assert asked[0][1:] == (["dad@example.com", "mia@example.com"], 1, "Theo") and page.is_visible(".share-family .bad:has-text('go out')")
    assert page.inner_text(".share-send") == "Send to 1 relative"  # only the one that failed is tried again
    page.screenshot(path=shots + "/s10-sent.png")
    page.click(".share-send")
    page.wait_for_selector(".share-family label:has-text('mia@') :text('Sent')")
    assert asked[1][1] == ["mia@example.com"] and "give them the code" in page.inner_text(".share-goes")
    page.click(".share-by-hand summary")
    assert page.is_visible(".share-via-gmail")  # somebody who isn't on the plan
    page.click(".share-finish")
    monkeypatch.setattr(sharefile, "relatives", lambda: {"emails": ["dad@example.com"], "max_file": 10})
    make()
    page.wait_for_selector(".share-by-hand-why:has-text('too big')")
    assert page.is_visible(".share-via-gmail") and page.is_visible(".share-code") and not page.query_selector(".share-send")
    assert not page.errors

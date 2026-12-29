"""Browser test for Manage › Names and tags: pick the drive, answer who is who, bring it in, undo."""
import os
import shutil
import threading

from PIL import Image

from familyphotos import drives
from familyphotos.catalog import Library

from .sample_drive import _img
from .test_app import scan
from .test_faces import CAST, FakeEngine, run_faces
from .test_merge_faces import name, tagged
from .test_ui_manage import env, page  # noqa: F401
from .manage_boxes import open_tool


def test_names_come_from_another_drive(page, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    shots = os.environ.get("MERGE_SHOT_DIR", str(tmp_path))
    root = str(tmp_path / "mias")
    shutil.copytree(os.path.join(env, "Pictures"), os.path.join(root, "Pictures"))
    os.makedirs(os.path.join(root, "Phone"))
    with Image.open(os.path.join(env, "Pictures", "2005 Lake Trip", "DSC0004.jpg")) as im:  # the size a message sends
        im.resize((im.width // 2, im.height // 2)).save(os.path.join(root, "Phone", "sent.jpg"), quality=70, exif=im.getexif())
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([env, root]))
    d = next(x for x in drives.list_drives() if x["root"] == os.path.abspath(root))
    mia = Library.create(root, os.path.join(root, drives.LIB_DIR), "Mia's photos", d["volume_id"], "drive")
    scan(mia)
    run_faces(mia, FakeEngine())
    name(mia, "IMG_20090704_153012.jpg", 0, "Sam")
    name(mia, "old print.png", 0, "Dad")
    lib = Library(srv_mod.STATE.lib.drive_root, srv_mod.STATE.lib.lib_dir)
    run_faces(lib, FakeEngine())
    name(lib, "DSC0003.jpg", 1, "Dad")
    mine = tagged(lib, "Dad")
    mia.close()

    open_tool(page, "merge")
    page.wait_for_selector(".merge-drive")
    page.screenshot(path=shots + "/1-pick.png")
    page.check(".merge-what[data-photos=true] input")
    assert page.inner_text(".merge-look") == "Select folders to copy"
    page.check(".merge-what[data-photos=false] input")
    page.click(".merge-look")
    page.wait_for_selector(".merge-ask[data-name=Dad]", timeout=20000)
    gets = int(page.inner_text(".merge-toadd b"))
    assert 0 < gets < 20 and "of the 51 photos on both drives" in page.inner_text(".merge-both")  # the rest has nothing new
    assert page.is_disabled(".merge-go")
    page.wait_for_timeout(300)
    page.click(".merge-ask[data-name=Dad] button[data-as=new]")
    page.wait_for_timeout(400)
    page.screenshot(path=shots + "/2-people.png", full_page=True)
    assert page.input_value(".merge-ask[data-name=Dad] input").startswith("Dad (")
    page.fill(".merge-ask[data-name=Dad] input", "Grandpa Joe")
    from familyphotos import merge
    real, held = merge._Writer.photo, threading.Event()
    monkeypatch.setattr(merge._Writer, "photo", lambda self, *a: (held.wait(20), real(self, *a))[1])
    page.click(".merge-go")
    page.wait_for_selector(".merge-progress >> text=No photos are copied.", timeout=20000)
    page.wait_for_selector(f".merge-far:has-text('of {gets} photos')")
    page.evaluate("document.querySelector('.ph-flow li.done').dataset.mine = '1'")
    page.wait_for_timeout(1800)  # the page looks at the task every 0.7 seconds
    assert page.locator(".ph-flow li.done[data-mine]").count() == 1, "drawn again: the check marks would pulse"
    page.screenshot(path=shots + "/7-running.png", full_page=True)
    held.set()
    page.wait_for_selector(".merge-done", timeout=30000)
    page.screenshot(path=shots + "/3-done.png", full_page=True)
    assert tagged(lib, "Sam") == tagged(mia, "Sam") and tagged(lib, "Grandpa Joe") == ["old print.png"] and tagged(lib, "Dad") == mine
    page.click(".merge-undo")
    page.click(".modal button.primary")
    page.wait_for_selector("text=Your library is as it was before", timeout=30000)
    page.screenshot(path=shots + "/4-undone.png", full_page=True)
    assert not tagged(lib, "Sam") and tagged(lib, "Dad") == mine
    assert not page.errors


def test_where_the_drives_disagree_each_one_is_compared(page, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    shots = os.environ.get("MERGE_SHOT_DIR", str(tmp_path))
    root = str(tmp_path / "mias")
    shutil.copytree(os.path.join(env, "Pictures"), os.path.join(root, "Pictures"))
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([env, root]))
    d = next(x for x in drives.list_drives() if x["root"] == os.path.abspath(root))
    mia = Library.create(root, os.path.join(root, drives.LIB_DIR), "Mia's photos", d["volume_id"], "drive")
    scan(mia)
    run_faces(mia, FakeEngine())
    lib = Library(srv_mod.STATE.lib.drive_root, srv_mod.STATE.lib.lib_dir)
    run_faces(lib, FakeEngine())
    for f, there, here in (("IMG_20090704_153012.jpg", "Sam", "Robert"), ("DSC0003.jpg", "Nora", "Jo")):
        name(mia, f, 0, there)
        name(lib, f, 0, here)
    mia.close()
    open_tool(page, "merge")
    page.click(".merge-look")
    page.wait_for_selector(".merge-go", timeout=20000)
    for b in page.query_selector_all(".merge-ask:visible button[data-as=new]"):
        b.click()
    page.click(".merge-go")
    page.wait_for_selector(".merge-done", timeout=30000)
    page.screenshot(path=shots + "/8-done-differs.png", full_page=True)
    page.click(".merge-compare")
    page.wait_for_selector(".merge-differ")
    page.wait_for_function("[...document.querySelectorAll('.merge-differ img')].every((i) => i.complete)")
    page.screenshot(path=shots + "/9-differs.png", full_page=True)
    assert page.locator(".merge-differ").count() == 2
    page.click(".merge-differ:has-text('Robert') .merge-mine")
    page.wait_for_selector(".merge-differ:has-text('Robert')", state="detached")
    page.click(".merge-differ:has-text('Nora') .merge-theirs")
    page.wait_for_selector("text=Nothing left to compare", timeout=20000)
    assert tagged(lib, "Robert") == ["IMG_20090704_153012.jpg"] and "DSC0003.jpg" in tagged(lib, "Nora") and "DSC0003.jpg" not in tagged(lib, "Jo")
    page.click(".merge-actions button")
    page.wait_for_selector(".merge-done")
    assert not page.query_selector(".merge-compare") and not page.errors


def test_folders_at_any_depth_come_in_and_their_names_follow(page, env, tmp_path, monkeypatch):  # noqa: F811
    """The whole way: photos only the other drive has are picked folder by folder, imported and sorted, then get their names."""
    from familyphotos import server as srv_mod

    shots = os.environ.get("MERGE_SHOT_DIR", str(tmp_path))
    root = str(tmp_path / "mias")
    for rel, color, day in (("Photos/Trips/Lake/one.jpg", (10, 20, 200), "2014:06:02"), ("Photos/Trips/Island/two.jpg", (90, 20, 20), "2015:06:02"),
                            ("Photos/Trips/Work/three.jpg", (10, 200, 20), "2016:06:02"), ("Old/Deep/Deeper/four.jpg", (10, 200, 200), "2017:06:02")):
        _img(os.path.join(root, *rel.split("/")), color, exif_date=day + " 10:00:00")
    shutil.copytree(os.path.join(env, "Pictures", "Maine"), os.path.join(root, "Maine"))
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([env, root]))
    d = next(x for x in drives.list_drives() if x["root"] == os.path.abspath(root))
    mia = Library.create(root, os.path.join(root, drives.LIB_DIR), "Mia's photos", d["volume_id"], "drive")
    scan(mia)
    for rel, who in (("Photos/Trips/Lake/one.jpg", "alex"), ("Photos/Trips/Island/two.jpg", "sam"), ("Photos/Trips/Work/three.jpg", "sam"), ("Old/Deep/Deeper/four.jpg", "sam")):
        monkeypatch.setitem(CAST, rel, [who])
    run_faces(mia, FakeEngine())
    name(mia, "one.jpg", 0, "Nora")
    name(mia, "four.jpg", 0, "Sam")
    mia.close()
    open_tool(page, "merge")
    page.check(".merge-what[data-photos=true] input")
    page.click(".merge-look")
    page.click("[aria-label='Folders in Photos']")
    page.click("[aria-label='Folders in Trips']")
    page.check(".tree input[value='Photos/Trips/Lake']")
    page.check(".tree input[value='Photos/Trips/Island']")
    page.click("[aria-label='Folders in Old']")
    page.click("[aria-label='Folders in Deep']")
    page.check(".tree input[value='Old/Deep/Deeper']")
    page.screenshot(path=shots + "/5-folders.png", full_page=True)
    page.click(".ph-pick-go")
    page.click(".ph-go", timeout=20000)
    page.wait_for_selector(".merge-offer-go", timeout=60000)
    page.wait_for_selector(".ph-adding", state="hidden", timeout=60000)
    page.screenshot(path=shots + "/6-offer.png", full_page=True)
    page.click(".merge-offer-go")
    page.click(".merge-go", timeout=20000)
    page.wait_for_selector(".merge-done", timeout=30000)
    lib = Library(srv_mod.STATE.lib.drive_root, srv_mod.STATE.lib.lib_dir)
    assert tagged(lib, "Nora") == ["one.jpg"] and tagged(lib, "Sam") == ["four.jpg", "two.jpg"]  # not three.jpg: its folder wasn't picked
    assert lib.conn().execute("SELECT path FROM photos WHERE filename='one.jpg'").fetchone()[0].startswith("Photos/2014/")  # sorted here, matched all the same
    assert not page.errors


def test_pets_and_what_was_said_can_be_left_out(page, env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    from .test_leave_out import _tell, _with_video

    shots = os.environ.get("MERGE_SHOT_DIR", str(tmp_path))
    root = str(tmp_path / "mias")
    _with_video(srv_mod.STATE.lib)
    for x in ("Pictures", "Videos"):
        shutil.copytree(os.path.join(env, x), os.path.join(root, x))
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([env, root]))
    d = next(x for x in drives.list_drives() if x["root"] == os.path.abspath(root))
    mia = Library.create(root, os.path.join(root, drives.LIB_DIR), "Mia's photos", d["volume_id"], "drive")
    scan(mia)
    _tell(mia)
    mia.close()
    open_tool(page, "merge")
    page.click(".merge-look")
    page.wait_for_selector(".merge-keep", timeout=20000)
    gets = int(page.inner_text(".merge-toadd b"))
    page.wait_for_timeout(300)
    page.screenshot(path=shots + "/keep-merge.png")
    page.click(".merge-keep [data-keep=speech] input")
    page.click(".merge-keep [data-keep=pets] input")
    assert int(page.inner_text(".merge-toadd b")) < gets
    page.click(".merge-go")
    page.wait_for_selector(".merge-done", timeout=30000)
    lib = Library(srv_mod.STATE.lib.drive_root, srv_mod.STATE.lib.lib_dir)
    c = lib.conn()
    assert not c.execute("SELECT 1 FROM tags WHERE grp='Pets'").fetchone() and not c.execute("SELECT 1 FROM transcript_segments").fetchone()
    lib.close()
    assert not page.errors

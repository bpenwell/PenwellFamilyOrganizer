"""The icon on this computer's desktop: what it opens, what is copied for it, and that only the app's own files ever go."""
import json
import os
import subprocess
import sys

import pytest

from familyphotos import __version__, desktopicon, licensing, paths, portable

from .test_app import call
from .test_manage import _start, _stop
from .test_ui_first_photos import shot, web  # noqa: F401


@pytest.fixture()
def pc(tmp_path, monkeypatch):
    """A Windows computer with a Desktop and Downloads. run(where) starts the app from there."""
    places = {k: tmp_path / k for k in ("Desktop", "Downloads", "usb", "Tools", "Local", "Temp")}
    for p in places.values():
        p.mkdir()
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("LOCALAPPDATA", str(places["Local"]))
    monkeypatch.setattr(desktopicon, "supported", lambda: True)
    monkeypatch.setattr(desktopicon, "known_folder",
                        lambda g: str(places["Desktop" if g == desktopicon.DESKTOP else "Downloads"]))
    monkeypatch.setattr(desktopicon.tempfile, "gettempdir", lambda: str(places["Temp"]))  # the test itself runs in the real one
    monkeypatch.setattr(desktopicon, "write_link", lambda link, target: open(link, "w").write(target) and None)
    monkeypatch.setattr(portable, "runs_from_removable", lambda: portable._inside(portable.running_exe(), str(places["usb"])))

    def run(where, content=b"MZ this version"):
        exe = places[where] / "HandDownDrive.exe"
        exe.write_bytes(content)
        monkeypatch.setenv("FAMILYPHOTOS_EXE", str(exe))
        return str(exe)

    places["run"] = run
    places["link"] = places["Desktop"] / "Hand-Down Drive.lnk"
    return places


@pytest.mark.parametrize("where", ["usb", "Downloads", "Temp"])
def test_from_a_place_that_goes_away_the_icon_opens_a_copy(pc, where):
    exe = pc["run"](where)
    st = desktopicon.status()
    assert st["offer"] and st["copies"] and not st["on_desktop"]
    st = desktopicon.add()
    assert st["on_desktop"] and not st["offer"]
    own = desktopicon.installed_exe()
    assert pc["link"].read_text() == own and open(own, "rb").read() == open(exe, "rb").read()
    os.remove(exe)  # Downloads tidied, the drive unplugged
    assert desktopicon.status()["on_desktop"]


def test_from_a_lasting_place_only_the_icon_is_made_and_the_app_stays(pc):
    exe = pc["run"]("Tools")
    assert not desktopicon.status()["copies"]
    desktopicon.add()
    assert pc["link"].read_text() == exe and not os.path.exists(desktopicon.installed_exe())
    desktopicon.remove()
    assert not pc["link"].exists() and os.path.isfile(exe)


def test_an_app_that_lies_on_the_desktop_is_there_already(pc):
    pc["run"]("Desktop")
    st = desktopicon.status()
    assert st["itself"] and st["on_desktop"] and not st["offer"]
    desktopicon.add()
    assert not pc["link"].exists()


def test_taking_it_off(pc, monkeypatch):
    exe = pc["run"]("usb")
    desktopicon.add()
    st = desktopicon.remove()
    assert not st["on_desktop"] and not st["offer"]  # not asked again
    assert not pc["link"].exists() and not os.path.exists(desktopicon.installed_exe()) and os.path.isfile(exe)
    desktopicon.add()  # Manage still can
    monkeypatch.setenv("FAMILYPHOTOS_EXE", desktopicon.installed_exe())
    desktopicon.remove()  # opened from the icon: the app that is open stays
    assert not pc["link"].exists() and os.path.isfile(desktopicon.installed_exe())


def test_an_icon_somebody_deleted_is_not_there_and_nothing_else_is_removed(pc):
    pc["run"]("usb")
    desktopicon.add()
    pc["link"].unlink()
    assert not desktopicon.status()["on_desktop"]
    desktopicon.remove()
    assert os.path.isfile(desktopicon.installed_exe())


def test_a_newer_app_renews_the_copy_and_an_older_one_never_does(pc, monkeypatch):
    pc["run"]("usb")
    desktopicon.add()
    own = desktopicon.installed_exe()

    def version(v):
        s = paths.settings()
        s[desktopicon.KEY]["version"] = v
        paths.save_settings(s)

    pc["run"]("usb", b"MZ from the drive")
    assert not desktopicon.keep_up()  # the same version
    version("999.0.0")
    assert not desktopicon.keep_up()
    version("0.1.0")
    assert desktopicon.keep_up() and open(own, "rb").read() == b"MZ from the drive"
    assert paths.settings()[desktopicon.KEY]["version"] == __version__
    version("0.1.0")  # the copy updated itself: it writes down its version
    monkeypatch.setenv("FAMILYPHOTOS_EXE", own)
    assert desktopicon.keep_up() and paths.settings()[desktopicon.KEY]["version"] == __version__
    pc["link"].unlink()
    version("0.1.0")
    assert not desktopicon.keep_up()  # taken off by hand


def test_it_works_without_a_key_and_says_what_went_wrong(pc, monkeypatch):
    from familyphotos import server as srv_mod

    assert "/api/desktop-icon" in licensing.FREE_POSTS
    pc["run"]("usb")
    srv_mod.STATE.__init__()
    srv, url = _start(srv_mod)
    try:
        assert json.loads(call(url, "/api/desktop-icon")[1])["offer"]
        assert call(url, "/api/desktop-icon", {"do": "anything"})[0] == 400

        def blocked(link, target):
            raise OSError("0x80070005")

        with monkeypatch.context() as m:
            m.setattr(desktopicon, "write_link", blocked)
            st, body, _ = call(url, "/api/desktop-icon", {"do": "add"})
        assert st == 409 and "Security software" in json.loads(body)["error"] and "0x" not in json.loads(body)["error"]
        assert json.loads(call(url, "/api/desktop-icon", {"do": "add"})[1])["on_desktop"]
    finally:
        _stop(srv_mod, srv)


def test_from_source_or_off_windows_it_is_not_offered(pc, monkeypatch):
    monkeypatch.delenv("FAMILYPHOTOS_EXE", raising=False)
    st = desktopicon.status()
    assert not st["can"] and not st["offer"] and st["blocker"]
    pc["run"]("usb")
    monkeypatch.setattr(desktopicon, "supported", lambda: False)
    assert not desktopicon.status()["offer"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shortcuts")
def test_windows_reads_the_shortcut_back(tmp_path):
    folder = tmp_path / "Zoë's photos"
    folder.mkdir()
    exe, link = folder / "HandDownDrive.exe", folder / "Hand-Down Drive.lnk"
    exe.write_bytes(b"MZ")
    for _ in range(2):  # and again over the one that is there
        desktopicon.write_link(str(link), str(exe))
    ps = "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LINK); [IO.File]::WriteAllText($env:OUT, $s.TargetPath + '|' + $s.WorkingDirectory)"
    out = tmp_path / "out.txt"
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, env={**os.environ, "LINK": str(link), "OUT": str(out)})
    target, work = out.read_text("utf-8").split("|")
    assert os.path.samefile(target, exe) and os.path.samefile(work, folder)
    assert os.path.isdir(desktopicon.known_folder(desktopicon.DESKTOP))
    with pytest.raises(OSError):
        desktopicon.write_link(str(tmp_path / "no such folder" / "x.lnk"), str(exe))


def test_offered_under_the_drives_and_on_manage(pc, web, tmp_path, monkeypatch):  # noqa: F811
    from .manage_boxes import open_tool

    srv_mod, url, pg = web
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", str(pc["usb"]))
    pc["run"]("Downloads")
    pg.goto(url)
    pg.wait_for_selector(".desktop-offer .desktop-add")
    shot(pg, "desktop-offer")
    pg.click(".desktop-add")
    pg.wait_for_selector(".desktop-offer:has-text('is on your desktop')")
    assert pc["link"].exists()
    shot(pg, "desktop-added")
    pg.reload()
    pg.wait_for_selector("#drives .drive")
    pg.wait_for_load_state("networkidle")
    assert not pg.locator(".desktop-offer").is_visible()
    pg.click("text=Look for photos here")
    pg.click(".modal .primary")
    pg.wait_for_selector(".first-steps")
    pg.click("[data-tab=manage]")
    open_tool(pg, "desktop")
    pg.wait_for_selector("text=Take it off the desktop")
    shot(pg, "desktop-manage")
    pg.click("text=Take it off the desktop")
    pg.wait_for_selector(".panel button:has-text('Put it on my desktop')")
    assert not pc["link"].exists() and not pg.errors


def test_no_thanks_is_remembered(pc, web, tmp_path, monkeypatch):  # noqa: F811
    srv_mod, url, pg = web
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", str(pc["usb"]))
    pc["run"]("Downloads")
    pg.goto(url)
    pg.click(".desktop-offer button:has-text('No thanks')")
    pg.wait_for_selector(".desktop-offer", state="detached")
    pg.reload()
    pg.wait_for_selector("#drives .drive")
    pg.wait_for_load_state("networkidle")
    assert not pg.locator(".desktop-offer").is_visible() and not pc["link"].exists()

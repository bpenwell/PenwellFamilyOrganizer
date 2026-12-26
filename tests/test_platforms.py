"""What differs between Windows, Mac and Linux, checked on whichever of them the tests run on (familyphotos/platforms.py)."""
import os
import socket

import pytest
from PIL import Image

from familyphotos import __main__ as start
from familyphotos import clone, drives, licensing, phones, platforms, server

from .test_app import env, lib, scan  # noqa: F401


def test_a_drive_has_the_same_number_on_every_computer():
    # Windows shows only the last half of an NTFS drive's number
    assert platforms.windows_id("1A2B-3C4D", "exfat") == "1A2B3C4D"
    assert platforms.windows_id("1a2b-3c4d", "vfat") == "1A2B3C4D"
    assert platforms.windows_id("01D9ABCD1234EF56", "ntfs") == "1234EF56"
    assert platforms.windows_id("2f0c6f0e-1111-4222-8333-123456789abc", "ext4") == ""


@pytest.mark.parametrize("fs, where", [
    ("NTFS", "not-mac"), ("ntfs3", "not-mac"), ("fuseblk", "not-mac"), ("apfs", "mac"), ("hfs", "mac"), ("ext4", "linux"),
    ("exFAT", ""), ("exfat", ""), ("msdos", ""), ("", ""), (None, "")])
def test_which_computers_open_a_drive(fs, where):
    assert platforms.only_on(fs) == where


def test_the_note_on_a_copy_says_how_to_start_on_each_computer():
    both = clone._start_here(["HandDownDrive.exe", platforms.LINUX_FILE])
    windows, mac, linux = both.split("On a Mac")[0], both.split("On a Mac")[1].split("On a Linux")[0], both.split("On a Linux computer")[1]
    assert "Double-click HandDownDrive.exe" in windows and "Get the Hand-Down Drive app" in mac
    assert f"Double-click {platforms.LINUX_FILE}" in linux
    assert "can't open this drive on a Mac" in clone._start_here(["HandDownDrive.exe"], no_mac=True)


def test_a_windows_drive_on_a_mac_says_what_to_do(monkeypatch):
    d = {"root": "/Volumes/P", "library": "/Volumes/P/_PhotoLibrary", "library_info": {}, "read_only": True, "fs": "ntfs", "volume_id": "AB"}
    monkeypatch.setattr(drives, "get_drive", lambda v: d)
    monkeypatch.setattr(drives, "twins", lambda v: [])
    monkeypatch.setattr(platforms, "system", lambda: platforms.MAC)
    with pytest.raises(server.ApiError) as e:
        server.open_library("AB")
    assert "exFAT" in str(e.value) and "lock switch" not in str(e.value)


def test_the_page_can_close_the_app_without_a_key():
    assert "/api/quit" in licensing.FREE_POSTS


def test_the_usual_port_is_used_again_right_after_a_restart():
    """A connection that just ended keeps the port busy for a minute on a Mac and Linux; the page would look at the old address."""
    with socket.socket() as s:
        if platforms.system() != platforms.WINDOWS:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port)):
            there, _ = s.accept()
            there.close()  # this side closes first, so the wait is on this side
    assert start._free_port(port) == port


def test_a_port_taken_at_the_last_moment_does_not_keep_the_app_from_opening(monkeypatch):
    """A Mac download once found its port free and in use a moment later, and quit instead of opening."""
    real, tries = start.make_server, []

    def make(port):
        tries.append(port)
        if len(tries) == 1:
            raise OSError(48, "Address already in use")
        return real(port)

    monkeypatch.setattr(start, "make_server", make)
    monkeypatch.setenv("FAMILYPHOTOS_NO_AUTOIMPORT", "1")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        wanted = s.getsockname()[1]
    srv, port = start._start_server(wanted)
    try:
        assert len(tries) == 2 and srv.server_address[1] == port
    finally:
        srv.server_close()


def test_names_that_differ_only_in_capitals_are_two_photos(env, lib):  # noqa: F811
    """Linux drives can hold both. Neither may stand in for the other, or go when the other does."""
    folder = os.path.join(env, "Capitals")
    os.makedirs(folder)
    for name, colour in (("Beach.JPG", "red"), ("beach.jpg", "blue")):
        Image.new("RGB", (400, 300), colour).save(os.path.join(folder, name), "JPEG")
    if len(os.listdir(folder)) < 2:
        pytest.skip("this disk takes them for the same file, as Windows and Macs do")
    scan(lib)
    rows = "SELECT id, status, quick_hash FROM photos WHERE path=?"
    one, two = (lib.conn().execute(rows, (f"Capitals/{n}",)).fetchone() for n in ("Beach.JPG", "beach.jpg"))
    assert one["id"] != two["id"] and one["quick_hash"] != two["quick_hash"]
    os.remove(os.path.join(folder, "beach.jpg"))
    scan(lib)
    one, two = (lib.conn().execute(rows, (f"Capitals/{n}",)).fetchone() for n in ("Beach.JPG", "beach.jpg"))
    assert (one["status"], two["status"]) == ("ok", "missing")


def test_the_app_starts_without_asking_the_network_for_a_name(monkeypatch):
    """On a Mac the answer took 40 seconds, on every start."""
    def asked(*a):
        raise AssertionError("asked the network")
    for name in ("getfqdn", "gethostbyaddr"):
        monkeypatch.setattr(socket, name, asked)
    for kind in (platforms.WebServer, phones._PhoneServer):
        kind(("127.0.0.1", 0), None).server_close()

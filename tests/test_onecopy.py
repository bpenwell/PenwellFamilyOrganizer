"""One copy of the app at a time, and one for each library (onecopy.py), each tried with real second processes."""
import json
import os
import socket
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.request

import pytest

from familyphotos import drives, onecopy, server
from familyphotos.catalog import Library

from .test_app import env, lib  # noqa: F401  (fixtures)

TOP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def python(code, *args, **kw):
    return subprocess.Popen([sys.executable, "-c", textwrap.dedent(code), *args], cwd=TOP, stdout=subprocess.PIPE, text=True, **kw)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def app(port, **more):
    return subprocess.Popen([sys.executable, "-m", "familyphotos", "--port", str(port), "--no-window", "--no-browser"], cwd=TOP,
                            env={**os.environ, "FAMILYPHOTOS_NO_UPDATE_CHECK": "1", "FAMILYPHOTOS_NO_WINDOW": "1", **more},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def answers(port, wait=60):
    end = time.time() + wait
    while time.time() < end:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=10) as r:
                return json.loads(r.read())
        except OSError:
            time.sleep(0.2)
    raise AssertionError("the app didn't start")


def end(*procs):
    for p in procs:
        if p.poll() is None:
            p.kill()
        p.wait(20)


HOLD = """
    import sys, time
    from familyphotos import onecopy
    print(onecopy.claim(sys.argv[1]), flush=True)
    time.sleep(120)
"""


def test_a_name_belongs_to_one_process_until_it_ends(tmp_path):
    name = onecopy.library_name(str(tmp_path))
    p = python(HOLD, name)
    try:
        assert p.stdout.readline().strip() == "True"
        assert not onecopy.claim(name)
    finally:
        end(p)  # ended the hard way, like a crash
    assert onecopy.claim(name, wait=5)
    assert onecopy.claim(name)  # twice by this process
    q = python(HOLD, name)
    assert q.stdout.readline().strip() == "False"
    end(q)
    onecopy.let_go(name)
    q = python(HOLD, name)
    assert q.stdout.readline().strip() == "False", "asked for twice, let go once"
    end(q)
    onecopy.let_go(name)
    onecopy.let_go(name)  # once too often does nothing
    q = python(HOLD, name)
    assert q.stdout.readline().strip() == "True"
    end(q)


def test_a_double_click_twice_opens_one_copy(env):  # noqa: F811
    """Both start before either answers, each finding its port free."""
    ports = [free_port(), free_port()]
    procs = [app(p) for p in ports]
    try:
        until = time.time() + 60
        while all(p.poll() is None for p in procs) and time.time() < until:
            time.sleep(0.1)
        left = [n for n, p in enumerate(procs) if p.poll() is None]
        assert len(left) == 1, "one of the two goes away by itself"
        assert procs[1 - left[0]].returncode == 0
        assert answers(ports[left[0]])["pid"]
    finally:
        end(*procs)


def test_a_library_open_in_another_copy_isnt_opened_again(lib, tmp_path, monkeypatch):  # noqa: F811
    volume = drives.list_drives()[0]["volume_id"]
    monkeypatch.setattr(server, "LET_GO_WAIT", 0.5)
    server.STATE.__init__()
    p = python(HOLD, onecopy.library_name(lib.lib_dir))  # as another person's copy on the same computer would
    try:
        assert p.stdout.readline().strip() == "True"
        with pytest.raises(server.ApiError) as e:
            server.open_library(volume)
        assert e.value.status == 409 and "already open" in e.value.message
        assert server.STATE.lib is None and server.STATE.claimed is None
    finally:
        end(p)
    assert server.open_library(volume)["opened"]
    q = python(HOLD, onecopy.library_name(lib.lib_dir))
    assert q.stdout.readline().strip() == "False"
    end(q)
    server.close_library()
    q = python(HOLD, onecopy.library_name(lib.lib_dir))
    assert q.stdout.readline().strip() == "True", "closing the library lets the other copy have it"
    end(q)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps a lock with the one who took it")
def test_looking_for_news_keeps_sqlites_locks(lib):  # noqa: F811
    """Two programs on one library ended with "Bus error": looking for news in the catalog's -shm file and closing it let go of
    SQLite's lock on it, so the next program to open the catalog cut that file short while it was being read."""
    lib.hold()
    lib.meta_set("t", 1)
    before = server._catalog_generation(lib)
    lib.meta_set("t", 2)
    assert server._catalog_generation(lib) != before
    p = python("""
        import fcntl, sys
        with open(sys.argv[1], "r+b") as f:
            try:
                fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 128)  # the byte that says "somebody has this open"
                print("free")
            except OSError:
                print("held")
    """, lib.db_path + "-shm")
    assert p.communicate(timeout=30)[0].strip() == "held"
    lib.release()

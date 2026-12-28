"""In-app updates: check GitHub (a fake here), download, verify, swap the exe, roll back on failure."""
import hashlib
import http.server
import json
import os
import re
import threading
import time

import pytest

from familyphotos import __version__, platforms, updater


def _serve(files: dict):
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = files.get(self.path)
            if body is None:
                self.send_response(404); self.end_headers(); return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


@pytest.fixture
def fake(tmp_path, monkeypatch):
    new_exe = b"MZ" + b"new version " * 5000
    exe = tmp_path / "Family Photos.exe"
    exe.write_bytes(b"MZ old version")
    files = {}
    srv, base = _serve(files)

    def release(version="99.0.0", digest=None, body=new_exe, name="Family.Photos.exe"):
        files["/dl/" + name] = body
        files["/latest"] = json.dumps({
            "tag_name": "v" + version, "body": "Notes", "html_url": base + "/rel",
            "assets": [{"name": name, "size": len(new_exe),
                        "browser_download_url": base + "/dl/" + name,
                        "digest": digest or "sha256:" + hashlib.sha256(new_exe).hexdigest()}],
        }).encode()

    monkeypatch.setenv("FAMILYPHOTOS_UPDATE_URL", base + "/latest")
    monkeypatch.setenv("FAMILYPHOTOS_EXE", str(exe))
    yield exe, new_exe, release
    srv.shutdown()


def _wait(u):
    for _ in range(200):
        if u.state in ("failed", "restarting"):
            return
        time.sleep(0.05)


def test_versions():
    assert updater.is_newer("0.10.0", "0.9.9")
    assert updater.is_newer("v1.0", "0.9.9")
    assert not updater.is_newer("0.5.0", "0.5.0")
    assert not updater.is_newer("", "0.5.0")


def test_no_update_when_same_version(fake):
    exe, new_exe, release = fake
    release(version=__version__)
    st = updater.Updater().check()
    assert st["latest"] == __version__ and not st["available"]


@pytest.mark.parametrize("ours, offered", [(["99.0.0", "98.0.0", "97.0.0"], "99.0.0"), (["98.0.0", "97.0.0"], "98.0.0"), ([], None),
                                           (["99.5.0", "99.1.0"], None), ([__version__], None)])
def test_offers_the_newest_version_that_has_a_file_for_this_computer(tmp_path, monkeypatch, ours, offered):
    """Mac files come later than the others, or never. 99.5.0 is above the one marked latest (taken back), 99.1.0 a pre-release."""
    app = tmp_path / "Hand-Down Drive.app"
    app.mkdir()
    monkeypatch.setenv("FAMILYPHOTOS_EXE", str(app))
    monkeypatch.setattr(platforms, "asset_ending", lambda: "-mac-apple.dmg")
    rel = lambda v: {"tag_name": "v" + v, "body": "Notes " + v, "prerelease": v == "99.1.0", "assets": [  # noqa: E731
        {"name": n, "size": 1} for n in ["HandDownDrive.exe"] + ["HandDownDrive-mac-apple.dmg"] * (v in ours)]}
    every = [rel(v) for v in ("97.0.0", "99.5.0", "99.1.0", "99.0.0", "98.0.0", __version__)]   # in no order
    monkeypatch.setenv("FAMILYPHOTOS_UPDATE_URL", "latest")
    monkeypatch.setenv("FAMILYPHOTOS_UPDATE_LIST_URL", "list")
    monkeypatch.setattr(updater, "_http_json", lambda url: every if url == "list" else rel("99.0.0"))
    u = updater.Updater()
    st = u.check()
    assert st["available"] == bool(offered) and st["not_yet"] == (None if offered else "99.0.0")
    if offered:
        assert st["latest"] == offered and u._asset["name"] == "HandDownDrive-mac-apple.dmg" and st["notes"] == "Notes " + offered
        assert [c["version"] for c in st["changes"]] == [v for v in ("99.0.0", "98.0.0", "97.0.0") if not updater.is_newer(v, offered)]


def test_update_swaps_exe_and_restarts(fake):
    exe, new_exe, release = fake
    release()
    u = updater.Updater()
    st = u.check()
    assert st["available"] and st["can_install"] and st["latest"] == "99.0.0"
    started = []
    u.start_install(lambda path: started.append(path))
    _wait(u)
    assert u.state == "restarting", u.error
    assert started == [os.path.abspath(str(exe))]
    assert exe.read_bytes() == new_exe
    old = str(exe) + ".old"
    assert open(old, "rb").read() == b"MZ old version"
    updater.clean_old()
    assert not os.path.exists(old)


def test_bad_checksum_keeps_old_exe(fake):
    exe, new_exe, release = fake
    release(digest="sha256:" + "0" * 64)
    u = updater.Updater()
    u.check()
    u.start_install(lambda path: None)
    _wait(u)
    assert u.state == "failed" and "damaged on the way" in u.error
    assert exe.read_bytes() == b"MZ old version"
    assert not os.path.exists(str(exe) + ".download")


def test_failed_restart_rolls_back(fake):
    exe, new_exe, release = fake
    release()
    u = updater.Updater()
    u.check()

    def boom(path):
        raise OSError("could not start")

    u.start_install(boom)
    _wait(u)
    assert u.state == "failed"
    assert exe.read_bytes() == b"MZ old version"


def test_offline_check_says_so(monkeypatch):
    monkeypatch.setenv("FAMILYPHOTOS_UPDATE_URL", "http://127.0.0.1:9/nothing")
    st = updater.Updater().check()
    assert not st["available"] and "online" in st["check_error"]
    assert "Error" not in st["check_error"], "no exception names on the page"


def test_source_checkout_cannot_self_install(monkeypatch):
    monkeypatch.delenv("FAMILYPHOTOS_EXE", raising=False)
    assert updater.install_blocker()


def test_install_takes_the_newest_even_if_an_older_one_was_shown(fake):
    """The card said 99.0.0, but 100.0.0 came out since: install 100.0.0."""
    exe, new_exe, release = fake
    release(version="99.0.0")
    u = updater.Updater()
    assert u.check()["latest"] == "99.0.0"
    release(version="100.0.0")  # published while the card was on screen
    st = u.start_install(lambda path: None)
    assert st["latest"] == "100.0.0"
    _wait(u)
    assert u.state == "restarting", u.error


# ---- the renames (Family Photos > Kinshelf > Hand-Down Drive) must not strand older copies

def _pick_before_rename(release):
    """pick_asset exactly as released up to 1.9.0, before the rename."""
    exes = [a for a in release.get("assets") or [] if str(a.get("name", "")).lower().endswith(".exe")]
    if not exes:
        return None
    for a in exes:
        if a["name"].lower().replace(".", " ").startswith("family photos"):
            return a
    return exes[0]


def test_old_copies_pick_the_renamed_exe(monkeypatch):
    monkeypatch.setattr(platforms, "system", lambda: "windows")
    rel = {"assets": [{"name": "HandDownDrive.exe"}]}
    assert _pick_before_rename(rel)["name"] == "HandDownDrive.exe"
    assert updater.pick_asset(rel)["name"] == "HandDownDrive.exe"
    # a release that still carried both would hand old copies the old name, so releases carry one exe
    both = {"assets": [{"name": "Family.Photos.exe"}, {"name": "HandDownDrive.exe"}]}
    assert updater.pick_asset(both)["name"] == "HandDownDrive.exe"
    assert updater.pick_asset({"assets": [{"name": "Family.Photos.exe"}]})["name"] == "Family.Photos.exe"


def _pick_kinshelf_era(release):
    """pick_asset exactly as released in 2.0.0 to 2.8.0, while the app was called Kinshelf."""
    exes = [a for a in release.get("assets") or [] if str(a.get("name", "")).lower().endswith(".exe")]
    if not exes:
        return None
    for want in ("kinshelf", "family photos"):
        for a in exes:
            if a["name"].lower().replace(".", " ").startswith(want):
                return a
    return exes[0]


def test_kinshelf_copies_pick_the_renamed_exe(monkeypatch):
    monkeypatch.setattr(platforms, "system", lambda: "windows")
    rel = {"assets": [{"name": "HandDownDrive.exe"}]}
    assert _pick_kinshelf_era(rel)["name"] == "HandDownDrive.exe"
    assert updater.pick_asset({"assets": [{"name": "Kinshelf.exe"}, {"name": "HandDownDrive.exe"}]})["name"] \
        == "HandDownDrive.exe"


def test_kinshelf_copies_are_seen_as_other_copies():
    from familyphotos import diag

    assert {"handdowndrive.exe", "kinshelf.exe", "family photos.exe"} <= set(diag._EXE_NAMES)


def test_release_workflow_publishes_one_exe():
    wf = open(os.path.join(os.path.dirname(__file__), "..", ".github", "workflows", "build.yml"), encoding="utf-8").read()
    files = re.search(r"^          files: \|\n((?:            \S+\n)+)", wf, re.M).group(1).split()
    assert files == ["dist/HandDownDrive.exe", "dist/HandDownDrive-linux.AppImage"]
    assert '--icon "assets/kinshelf.ico"' in wf


def test_release_workflow_signs_before_testing_and_only_on_main():
    wf = open(os.path.join(os.path.dirname(__file__), "..", ".github", "workflows", "build.yml"), encoding="utf-8").read()
    order = [wf.index("- name: " + n) for n in ("Build HandDownDrive.exe", "Sign HandDownDrive.exe", "Check the signature",
                                                "Smoke test the exe", "Publish release")]
    assert order == sorted(order)
    jobs = _jobs(wf)
    gate = next(ln for ln in jobs["sign"].splitlines() if ln.strip().startswith("if:"))
    assert "github.ref == 'refs/heads/main'" in gate and "github.event_name != 'pull_request'" in gate
    assert "vars.SIGNING_ACCOUNT != ''" in gate
    # every signing step is in that job, and a failed signature stops the smoke tests and the release
    assert all(jobs["sign"].count(x) == 1 == wf.count(x) for x in ("azure/login@", "azure/artifact-signing-action@"))
    assert "needs.sign.result == 'success' || needs.sign.result == 'skipped'" in jobs["smoke"]
    assert "needs.smoke.result == 'success'" in jobs["publish"]


def test_macs_never_hold_back_a_release_and_get_only_what_was_tested():
    here = os.path.join(os.path.dirname(__file__), "..", ".github", "workflows")
    build, mac, again = (open(os.path.join(here, f), encoding="utf-8").read() for f in ("build.yml", "mac.yml", "mac-again.yml"))
    assert "runs-on: macos" not in build and "gh workflow run mac.yml" in _jobs(build)["version"]
    jobs = _jobs(mac)
    assert "needs: [mac_tests, mac_app]" in jobs["mac_publish"] and "secrets." not in jobs["mac_tests"] + jobs["mac_publish"]
    assert "github.event_name != 'pull_request' && vars.MAC_SIGNING == 'on'" in jobs["mac_app"]
    assert {j for j, t in jobs.items() if "contents: write" in t} == {"mac_publish"}
    assert 'part: ["1/2", "2/2"]' in jobs["mac_tests"]
    assert "grep -qv '^cancelled after 0 steps: '" in again  # a test that failed isn't tried until it passes
    # GitHub's note on a job it found no Mac for tells it from a run that a newer one replaced, which isn't tried again
    assert "not acquired by Runner" in again and "checks: read" in again
    # only what is missing is done again, and never without an end; mac-again.yml knows the releases by the name mac.yml gives them
    assert "rerun-failed-jobs" in again and '"$TRY" -ge 6' in again and "gh workflow run" not in again
    assert "'Mac downloads for'" in mac and 'startswith(\\"Mac downloads for\\")' in again
    # started by mac.yml itself, also when a job was "cancelled": GitHub sends no workflow_run for a run that a workflow started
    assert "gh workflow run mac-again.yml" in jobs["mac_again"] and "if: ${{ always() && " in jobs["mac_again"] and "\n  workflow_run:" not in again
    # one release at a time, the newest of those that wait, and the one at work finishes: else a release every half hour means no Mac file ever
    top = mac[:mac.index("\njobs:\n")]
    assert "inputs.publish && github.run_attempt == 1 && 'release'" in top and "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in top
    # a pull request asks for a Mac only when it changes something that is different there, and never for the scarce Apple ones
    assert "paths-ignore" not in top and "'[\"intel\"]'" in jobs["mac_app"]
    for path in re.findall(r"^      - (\S+)$", top, re.M):
        assert os.path.exists(os.path.join(here, "..", "..", path)), path
    version = _jobs(build)["version"]
    assert '"$macs" -ge 2' in version and '"$busy" -gt 0' in version   # a change to the website only starts no Mac
    assert "import familyphotos" not in version   # next_release.py has just rewritten that file: an import can give the version before


@pytest.mark.parametrize("system, machine, want", [
    ("windows", "AMD64", "HandDownDrive.exe"), ("linux", "x86_64", "HandDownDrive-linux.AppImage"),
    ("mac", "arm64", "HandDownDrive-mac-apple.dmg"), ("mac", "x86_64", "HandDownDrive-mac-intel.dmg")])
def test_each_computer_gets_its_own_download(monkeypatch, system, machine, want):
    monkeypatch.delenv("FAMILYPHOTOS_EXE", raising=False)
    monkeypatch.setattr(platforms, "system", lambda: system)
    monkeypatch.setattr(platforms.platform, "machine", lambda: machine)
    names = ["HandDownDrive-linux.AppImage", "HandDownDrive-mac-apple.dmg", "HandDownDrive-mac-intel.dmg", "HandDownDrive.exe"]
    assert updater.pick_asset({"assets": [{"name": n} for n in names]})["name"] == want
    # a release whose Mac downloads aren't there yet: nothing to offer, and never another system's file
    rest = [{"name": n} for n in names if n != want]
    assert updater.pick_asset({"assets": rest}) is None


def _jobs(wf):
    parts = re.split(r"^  (\w+):\n", wf[wf.index("\njobs:\n"):], flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def test_release_workflow_gives_each_job_only_what_it_needs():
    wf = open(os.path.join(os.path.dirname(__file__), "..", ".github", "workflows", "build.yml"), encoding="utf-8").read()
    jobs = _jobs(wf)
    assert "permissions:\n  contents: read\n" in wf[:wf.index("\njobs:\n")]
    assert {j for j, t in jobs.items() if "contents: write" in t} == {"version", "publish"}
    assert {j for j, t in jobs.items() if "id-token: write" in t} == {"sign"}
    for j, t in jobs.items():  # only the job that pushes keeps the token in its checkout
        assert t.count("actions/checkout@") == t.count("persist-credentials: false") + (j == "version"), j


def test_release_waits_for_every_check():
    """The checks run side by side, so nothing but `publish` itself keeps a release from going out before they are done."""
    wf = open(os.path.join(os.path.dirname(__file__), "..", ".github", "workflows", "build.yml"), encoding="utf-8").read()
    jobs = _jobs(wf)
    testing = {j for j, t in jobs.items() if "-m pytest" in t or "smoke_update.py" in t}
    assert testing == {"test", "windows_tests", "smoke", "linux_smoke"}
    needs = re.search(r"needs: \[(.*)\]", jobs["publish"]).group(1).split(", ")
    assert testing <= set(needs)
    assert all(f"needs.{j}.result == 'success'" in jobs["publish"] for j in testing)
    for j in ("test", "windows_tests"):  # no part of the tests is left out
        parts = re.search(r"part: \[(.*?)\]", jobs[j]).group(1).replace('"', "").split(", ")
        assert parts == [f"{i + 1}/{len(parts)}" for i in range(len(parts))] and "--shard ${{ matrix.part }}" in jobs[j]


def test_release_workflow_publishes_a_version_once():
    wf = open(os.path.join(os.path.dirname(__file__), "..", ".github", "workflows", "build.yml"), encoding="utf-8").read()
    job = _jobs(wf)["publish"]
    assert "releases/tags/v$version" in job
    for step in ("actions/download-artifact@", "tools/release_notes.py", "softprops/action-gh-release@"):
        text = next(t for t in job.split("\n      - ") if step in t)
        assert "if: steps.ver.outputs.publish == 'true'" in text, step


def test_settings_folder_and_handover_names_survive_the_rename(monkeypatch):
    from familyphotos import paths, server

    monkeypatch.delenv("FAMILYPHOTOS_DATA", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", "/tmp/fp-rename-check")
    monkeypatch.setenv("XDG_DATA_HOME", "/tmp/fp-rename-check")
    assert os.path.basename(paths.app_data_dir()) == "FamilyPhotos"
    # copies from before the rename look for this header when handing over to a running copy
    assert server.Handler.server_version.startswith("FamilyPhotos")


def test_update_from_old_name_keeps_the_file_name(fake):
    exe, new_exe, release = fake
    release(name="HandDownDrive.exe")
    u = updater.Updater()
    started = []
    u.start_install(lambda path: started.append(path))
    _wait(u)
    assert u.state == "restarting", u.error
    assert os.path.basename(started[0]) == "Family Photos.exe"
    assert exe.read_bytes() == new_exe


def test_new_version_found_while_the_app_is_open(fake):
    """The open app asks for the status regularly; that checks GitHub again once the last check is old."""
    exe, new_exe, release = fake
    u = updater.Updater()
    assert not u.check()["available"]  # nothing newer when the app started
    release("99.0.0")
    assert not u.refresh()["available"], "a recent check isn't repeated"
    u.checked_at -= updater.CHECK_EVERY + 1
    u.refresh()
    for _ in range(100):
        if u.status()["available"]:
            break
        time.sleep(0.05)
    st = u.status()
    assert st["available"] and st["latest"] == "99.0.0"
    assert u.state == "idle", "it never installs by itself"
    assert exe.read_bytes() == b"MZ old version"

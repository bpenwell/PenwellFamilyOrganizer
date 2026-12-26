"""The open-source notices (tools/third_party_notices.py), and what must never be in the exe."""
import json
import os
import subprocess
import sys
from importlib import metadata

import pytest

from familyphotos import changelog, updater

from .test_app import call, env, server  # noqa: F401  (fixtures and helper)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import third_party_notices as tpn  # noqa: E402


@pytest.fixture(scope="module")
def notices():
    pytest.importorskip("imageio_ffmpeg")
    return tpn.build()


def test_every_part_has_its_exact_version_and_licence_text(notices):
    import pi_heif

    for name in ("pillow", "numpy", "opencv-python-headless", "piexif", "imageio-ffmpeg", "cryptography", "pi_heif", "pypdfium2", "xlrd"):
        d = metadata.distribution(name)
        assert f"* {d.metadata['Name']} {d.version}\n" in notices
    assert f"* libheif {pi_heif.libheif_version()}\n" in notices
    ff, _ = tpn.ffmpeg_info()
    assert f"* FFmpeg (the ffmpeg program) {ff}\n" in notices
    for text in ("GNU GENERAL PUBLIC LICENSE", "GNU LESSER GENERAL PUBLIC LICENSE", "Shiqi Yu", "Apache License",
                 "The ggml authors", "Xintao Wang", "PDFium Authors", "OpenJPEG"):
        assert text in notices, text
    assert tpn.support_email() in notices and "three years" in notices


def test_a_package_without_a_licence_stops_the_build(monkeypatch):
    monkeypatch.setattr(tpn, "package_texts", lambda d: [] if d.metadata["Name"] == "piexif" else ["x"])
    with pytest.raises(SystemExit, match="piexif"):
        tpn.build()


def _lists(folder, entries):
    os.makedirs(folder, exist_ok=True)
    for name, part in (("PYZ-00.toc", entries), ("PKG-00.toc", [])):
        with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
            f.write(repr(("x", part)))
    return str(folder)


def test_the_exe_is_checked_against_the_notices(notices, tmp_path):
    import piexif
    import pytest as not_in_notices

    ok = ("piexif", piexif.__file__, "PYMODULE")
    assert tpn.check(_lists(tmp_path / "ok", [ok]), notices) == []
    bad = tpn.check(_lists(tmp_path / "bad", [ok, ("pytest", not_in_notices.__file__, "PYMODULE")]), notices)
    assert len(bad) == 1 and "pytest" in bad[0]
    for name in ("libx265-217-abc.dll", "pillow_heif.heif", "PyInstaller.compat"):
        assert tpn.check(_lists(tmp_path / name, [ok, (name, "/somewhere", "BINARY")]), notices), name
    assert tpn.check(_lists(tmp_path / "empty", []), notices)  # nothing found is not a pass


def test_the_heic_reader_has_no_gpl_encoder():
    import pi_heif

    info = pi_heif.libheif_info()
    assert not info["HEIF"] and "x265" not in str(info)
    with pytest.raises(metadata.PackageNotFoundError):
        metadata.distribution("pillow-heif")


def test_manage_shows_the_notices(server, tmp_path, monkeypatch):  # noqa: F811
    st, body, _ = call(server, "/api/notices")
    assert st == 200 and isinstance(json.loads(body)["text"], str)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    (tmp_path / "THIRD-PARTY-NOTICES.txt").write_text("libheif 1", encoding="utf-8")
    assert changelog.bundled_text("THIRD-PARTY-NOTICES.txt") == "libheif 1"


def test_release_text_ends_with_the_download_lines_and_the_app_leaves_them_out():
    latest = changelog.bundled()[0]
    out = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "release_notes.py"), latest["version"]], cwd=ROOT,
                         env=dict(os.environ, PYTHONPATH=ROOT), capture_output=True, encoding="utf-8", check=True).stdout
    lines = [x for x in out.splitlines() if x]
    assert lines[-3:] == list(changelog.DOWNLOAD_FOOTER) and latest["summary"] in out
    assert "handdowndrive.com/?ref=github" in lines[-3] and ".dmg" in lines[-2] and "Run anyway" in lines[-1]
    shown = updater.without_footer(out)
    assert latest["summary"] in shown and "Run anyway" not in shown and "ref=github" not in shown
    assert updater.without_footer("Older notes") == "Older notes"

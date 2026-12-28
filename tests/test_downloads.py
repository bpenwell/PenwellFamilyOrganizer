"""Tools the app downloads once are kept on the photo drive (downloads.py), and the speech program comes with the app (transcribe.py)."""
import hashlib
import os
import shutil
import zipfile

import pytest

from familyphotos import clone, downloads, printed, sharpen, transcribe


@pytest.fixture()
def drive(tmp_path, monkeypatch):
    """A library on a drive that is open on this computer."""
    lib = tmp_path / "drive" / "_PhotoLibrary"
    lib.mkdir(parents=True)
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "computer 1"))
    monkeypatch.setattr(downloads, "SPARE", 0)
    monkeypatch.setattr(downloads, "_lib_dir", str(lib))
    monkeypatch.setattr(downloads, "_sound", {})
    monkeypatch.setattr(transcribe, "script_dirs", lambda: [])
    return lib


@pytest.fixture()
def model(tmp_path, monkeypatch):
    f = tmp_path / "the model.bin"
    f.write_bytes(b"speech" * 2_000_000)
    monkeypatch.setitem(transcribe.MODEL_SHA1, transcribe.MODEL, hashlib.sha1(f.read_bytes()).hexdigest())
    monkeypatch.setattr(transcribe, "MODEL_URL", f.as_uri())
    monkeypatch.setitem(transcribe.MODEL_MB, transcribe.MODEL, 12)
    return f


def on_another_computer(tmp_path, monkeypatch):
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "computer 2"))


def test_the_speech_model_goes_on_the_drive_and_the_next_computer_has_it(drive, model, tmp_path, monkeypatch):
    assert transcribe.SETUP.status()["for_drive"]
    transcribe.install_model()
    assert os.listdir(drive / "Tools") == [f"ggml-{transcribe.MODEL}.bin"]
    on_another_computer(tmp_path, monkeypatch)
    mod = transcribe.find_tools()[1]
    assert mod and downloads.is_on_drive(mod) and downloads.sound(mod, transcribe.MODEL_SHA1[transcribe.MODEL])


@pytest.mark.parametrize("why", ["full", "read only", "library on the computer", "no drive"])
def test_a_drive_that_cannot_take_it_leaves_it_on_the_computer(drive, model, tmp_path, monkeypatch, why):
    if why == "full":
        monkeypatch.setattr(downloads, "SPARE", 1 << 60)
    elif why == "read only":
        real = os.makedirs

        def makedirs(p, *a, **k):
            if str(p).startswith(str(drive)):
                raise PermissionError("read only")
            return real(p, *a, **k)

        monkeypatch.setattr(downloads.os, "makedirs", makedirs)
    elif why == "library on the computer":
        inside = tmp_path / "computer 1" / "libraries" / "x"
        inside.mkdir(parents=True)
        monkeypatch.setattr(downloads, "_lib_dir", str(inside))
    else:
        shutil.rmtree(drive)
    transcribe.install_model()
    assert transcribe.find_tools()[1].startswith(transcribe.tool_dir())
    assert not (drive / "Tools").exists()


def test_a_damaged_download_leaves_nothing(drive, model, monkeypatch):
    monkeypatch.setitem(transcribe.MODEL_SHA1, transcribe.MODEL, "0" * 40)
    with pytest.raises(transcribe.CantTranscribe, match="damaged"):
        transcribe.install_model()
    assert not transcribe.find_tools()[1] and not os.listdir(drive / "Tools")


def test_one_that_was_changed_on_the_drive_is_never_used(drive, model, tmp_path, monkeypatch):
    monkeypatch.setattr(transcribe, "bundled_dir", lambda: str(tmp_path / "app"))
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / transcribe.EXE_NAMES[0]).write_bytes(b"x")
    monkeypatch.setattr(transcribe.jobs, "run", lambda *a, **k: pytest.fail("the program was started with it"))
    transcribe.install_model()
    f = drive / "Tools" / f"ggml-{transcribe.MODEL}.bin"
    f.write_bytes(b"other!" * 2_000_000)
    with pytest.raises(transcribe.CantTranscribe, match="isn't set up"):
        transcribe.whisper_engine("a.wav", str(tmp_path / "out"), "", None, None)
    assert not f.exists() and not transcribe.SETUP.status()["installed"], "set up is offered again"


def test_what_this_computer_has_is_put_on_the_drive(drive, model):
    os.makedirs(transcribe.tool_dir())
    here = os.path.join(transcribe.tool_dir(), f"ggml-{transcribe.MODEL}.bin")
    shutil.copy(model, here)
    digest = transcribe.MODEL_SHA1[transcribe.MODEL]
    downloads.carry([(here, digest)]).join(30)
    assert (drive / "Tools" / os.path.basename(here)).read_bytes() == model.read_bytes() and os.path.isfile(here)
    assert os.listdir(drive / "Tools") == [os.path.basename(here)]
    assert downloads.carry([(here, digest)]) is None, "once is enough"


def test_a_damaged_one_on_this_computer_does_not_go_on_the_drive(drive, model):
    downloads.carry([(str(model), "0" * 40)]).join(30)
    assert not os.listdir(drive / "Tools")


def test_the_date_reader_goes_on_the_drive(drive, tmp_path, monkeypatch):
    z = tmp_path / "package.zip"
    body = {name: name.encode() * 10_000 for name, _ in printed.MODELS.values()}
    with zipfile.ZipFile(z, "w") as f:
        for name, data in body.items():
            f.writestr("rapidocr/models/" + name, data)
    monkeypatch.setattr(printed, "PACKAGE", z.as_uri())
    monkeypatch.setattr(printed, "MODELS", {k: (name, hashlib.sha256(body[name]).hexdigest()) for k, (name, _) in printed.MODELS.items()})
    printed.download_models()
    assert sorted(os.listdir(drive / "Tools")) == sorted(body)


def test_sharpening_is_unpacked_from_the_drive_on_the_next_computer(drive, tmp_path, monkeypatch):
    z = tmp_path / "tool.zip"
    with zipfile.ZipFile(z, "w") as f:
        for n in sharpen.TOOL_FILES:
            f.writestr(n, b"x")
    digest = hashlib.sha256(z.read_bytes()).hexdigest()
    monkeypatch.setattr(sharpen, "TOOL_URL", z.as_uri())
    monkeypatch.setattr(sharpen, "TOOL_SHA256", digest)
    sharpen.install(url=z.as_uri(), sha256=digest)
    assert os.listdir(drive / "Tools") == ["tool.zip"]
    on_another_computer(tmp_path, monkeypatch)
    assert not sharpen.tool_exe() and sharpen.Setup().status()["installed"], "no second download"
    monkeypatch.setattr(sharpen.subprocess, "run", lambda *a, **k: sharpen.subprocess.CompletedProcess(a, 1, b"", b""))
    with pytest.raises(sharpen.CantSharpen, match="couldn't do this photo"):
        sharpen.run_model("in.png", str(tmp_path / "out.png"))
    assert sharpen.tool_exe(), "it was unpacked on this computer"


def test_the_speech_program_is_one_fixed_file(drive, tmp_path, monkeypatch):
    assert transcribe.WHISPER_READY in transcribe.WHISPER_ZIP and "latest" not in transcribe.WHISPER_ZIP
    z = tmp_path / "w.zip"
    with zipfile.ZipFile(z, "w") as f:
        for n in ("Release/whisper-cli.exe", "Release/whisper.dll", "Release/ggml.dll", "Release/ggml-cpu-x64.dll", "Release/SDL2.dll", "Release/stream.exe", "../evil.dll"):
            f.writestr(n, b"x")
    monkeypatch.setattr(transcribe, "WHISPER_ZIP", z.as_uri())
    with pytest.raises(transcribe.CantTranscribe, match="damaged"):
        transcribe.install_whisper()
    monkeypatch.setattr(transcribe, "WHISPER_SHA256", hashlib.sha256(z.read_bytes()).hexdigest())
    transcribe.install_whisper()
    assert sorted(os.listdir(transcribe.tool_dir())) == ["ggml-cpu-x64.dll", "ggml.dll", "whisper-cli.exe", "whisper.dll"]


def test_the_app_brings_the_speech_program_on_every_system(tmp_path, monkeypatch):
    monkeypatch.setattr(transcribe.sys, "_MEIPASS", str(tmp_path), raising=False)
    for system in ("win32", "darwin", "linux"):
        monkeypatch.setattr(transcribe.sys, "platform", system)
        assert transcribe.bundled_dir() == os.path.join(str(tmp_path), "whisper")


def test_the_tools_stay_out_of_a_copy():
    assert downloads.DIR.lower() in clone.LIB_SKIP

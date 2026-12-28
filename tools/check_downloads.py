"""Is everything the app downloads for a family still there, and does it work on this system?

    python tools/build_app.py --whisper
    python tools/check_downloads.py

Other people's projects hold these files, and one of them took a file away without anybody here noticing: speech to text couldn't be set
up on Windows any more. .github/workflows/downloads.yml runs this every week on Windows, a Mac and Linux. It downloads everything onto a
made-up drive the way the app does, writes down a recorded sentence with the real speech model, then opens that drive on "another computer",
which must need no download at all. About 700 MB."""
from __future__ import annotations

import os
import sys
import tempfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from familyphotos import downloads, pets, printed, sharpen, transcribe  # noqa: E402

SAMPLE = "https://raw.githubusercontent.com/ggml-org/whisper.cpp/96ec4d9823e9d0211944172da35f9f29134af990/samples/jfk.wav"


def said(wav: str, work: str) -> str:
    return " ".join(t for _a, _b, t in transcribe.whisper_engine(wav, os.path.join(work, "said"), "Hello.", None, lambda p: None))


def main() -> int:
    work = tempfile.mkdtemp()
    drive = os.path.join(work, "drive", "_PhotoLibrary")
    os.makedirs(drive)
    os.environ["FAMILYPHOTOS_DATA"] = os.path.join(work, "computer 1")
    downloads.SPARE = 0  # a build computer's disk is small
    downloads.use(drive)
    transcribe.bundled_dir = lambda: os.path.join(ROOT, "build", "whisper")  # as in the finished app
    wrong = []

    def step(what: str, fn) -> None:
        try:
            fn()
            print("OK    ", what, flush=True)
        except Exception as e:  # noqa: BLE001 - the others are tried too
            wrong.append(what)
            print("FAILED", what, repr(e), flush=True)

    def hears() -> None:
        wav = os.path.join(work, "sample.wav")
        if not os.path.isfile(wav):
            urllib.request.urlretrieve(SAMPLE, wav)
        text = said(wav, work)
        assert "your country" in text.lower(), text

    def all_here() -> None:
        assert transcribe.SETUP.status()["installed"], "speech to text"
        assert all(pets.find_model(k) for k in pets.MODELS), "the pet finder"
        assert all(printed.find_model(k) for k in printed.MODELS), "the date reader"
        assert sharpen.Setup().status()["installed"], "sharpening"

    step("the speech program for a copy without one", transcribe.install_whisper if sys.platform == "win32" else lambda: None)
    step("the speech model", transcribe.install_model)
    step("a recorded sentence is written down", hears)
    step("the pet finder", pets.download_models)
    step("the date reader", printed.download_models)
    step("sharpening", sharpen.install)
    print("on the drive:", sorted((f, os.path.getsize(os.path.join(drive, downloads.DIR, f)) // 1_000_000) for f in os.listdir(os.path.join(drive, downloads.DIR))))
    os.environ["FAMILYPHOTOS_DATA"] = os.path.join(work, "computer 2")
    step("another computer needs no download", all_here)
    step("another computer writes the sentence down", hears)
    step("another computer opens the pet finder", pets.Engine)
    step("another computer opens the date reader", printed.Engine)
    step("another computer unpacks sharpening", lambda: sharpen.unpack(sharpen.on_drive()))
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())

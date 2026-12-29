"""The speech program inside the finished Windows exe: is it there with all it needs, and does it run?

    python tests/smoke_speech.py dist/HandDownDrive.exe

With whisper.cpp's own tiny stand-in for the speech model, so what it writes is nonsense: the real one is tried every week
by tools/check_downloads.py. (Not collected by pytest. The Mac and Linux programs are tried when they are made, tools/build_app.py.)"""
import glob
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FROM = "https://raw.githubusercontent.com/ggml-org/whisper.cpp/96ec4d9823e9d0211944172da35f9f29134af990/"
RUNTIME = ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll", "vcomp140.dll")


def fetch(url: str, to: str, tries: int = 5) -> None:
    """GitHub's file server is too busy now and then (503): wait and ask again. A file that isn't there fails at once."""
    for n in range(1, tries + 1):
        try:
            urllib.request.urlretrieve(url, to)
            return
        except urllib.error.URLError as e:
            if n == tries or getattr(e, "code", 503) not in (429, 500, 502, 503, 504):
                raise
            print(f"{e}: trying again in {5 * n} seconds")
            time.sleep(5 * n)


def main(program: str) -> None:
    from tests import smoke_app

    port = 8794
    work = tempfile.mkdtemp()
    drive, temp = os.path.join(work, "drive"), os.path.join(work, "temp")
    os.makedirs(drive)
    os.makedirs(temp)
    env = dict(os.environ, FAMILYPHOTOS_NO_BROWSER="1", FAMILYPHOTOS_NO_UPDATE_CHECK="1", FAMILYPHOTOS_ROOTS=drive,
               FAMILYPHOTOS_DATA=os.path.join(work, "data"), TEMP=temp, TMP=temp)
    p = subprocess.Popen([os.path.abspath(program), "--port", str(port)], env=env)
    try:
        smoke_app.wait_for(lambda: smoke_app.call("/api/status", port=port), 90, "the app")
        assert p.poll() is None, "another copy of the app answered"
        found = glob.glob(os.path.join(temp, "_MEI*", "whisper", "whisper-cli.exe"))
        assert found, "the speech program isn't in the app"
        for name in RUNTIME:  # this computer has them in Windows too; a family's may not
            assert os.path.isfile(os.path.join(os.path.dirname(found[0]), name)), f"{name} isn't beside the speech program"
        for name in ("models/for-tests-ggml-tiny.en.bin", "samples/jfk.wav"):
            fetch(FROM + name, os.path.join(work, os.path.basename(name)))
        out = os.path.join(work, "said")
        done = subprocess.run([found[0], "-m", os.path.join(work, "for-tests-ggml-tiny.en.bin"), "-f", os.path.join(work, "jfk.wav"), "-l", "en",
                               "-ocsv", "-of", out, "-np"], capture_output=True, timeout=300)
        assert done.returncode == 0 and os.path.isfile(out + ".csv"), (done.returncode, done.stderr[-2000:])
        print("speech program OK")
    finally:
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], stdout=subprocess.DEVNULL)
        p.wait(20)


if __name__ == "__main__":
    main(sys.argv[1])

"""Build the Mac and Linux downloads: `HandDownDrive-mac-apple.dmg`, `HandDownDrive-mac-intel.dmg`, `HandDownDrive-linux.AppImage`.

    python tools/build_app.py            on a Mac or on Linux: makes dist/<the download for this computer>
    python tools/build_app.py --whisper  only the speech program (build/whisper), on Windows too

The Windows exe is built in .github/workflows/build.yml. Everything here is what that build does, for the two other systems:
PyInstaller collects the app, tools/third_party_notices.py lists the open-source parts and checks that none is missing.

Mac: with MAC_SIGN_AS set (the name of a Developer ID certificate in the keychain) the app is signed as that maker and, with
MAC_NOTARY_KEY, MAC_NOTARY_KEY_ID and MAC_NOTARY_ISSUER, checked by Apple (docs/signing.md). Without it the app is signed as nobody's:
it runs, but the Mac asks the person to allow it once.
Linux: build it on the oldest system it should run on. It asks for that system's C library or a newer one.
"""
from __future__ import annotations

import hashlib
import os
import platform
import plistlib
import shutil
import subprocess
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD, DIST = os.path.join(ROOT, "build"), os.path.join(ROOT, "dist")
MAC = sys.platform == "darwin"
sys.path.insert(0, ROOT)

from familyphotos import APP_NAME, __version__, platforms, transcribe  # noqa: E402

WHISPER = os.path.join(BUILD, "whisper")
WHISPER_SOURCE = "https://github.com/ggml-org/whisper.cpp"
# the small program at the front of an AppImage that opens the rest of it
RUNTIME = "https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64"
RUNTIME_SHA256 = "2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d"
OLDEST_MAC = "15.0"  # what the newest OpenCV for Macs needs

ENTITLEMENTS = {"com.apple.security.cs.allow-unsigned-executable-memory": True, "com.apple.security.cs.allow-jit": True}
WHY = "Hand-Down Drive looks for photos and videos there, so you can see them in the app."
INFO = {
    "CFBundleName": APP_NAME, "CFBundleDisplayName": APP_NAME, "CFBundleShortVersionString": __version__, "CFBundleVersion": __version__,
    "CFBundleIdentifier": "com.handdowndrive.app", "LSMinimumSystemVersion": OLDEST_MAC, "NSHighResolutionCapable": True,
    "LSApplicationCategoryType": "public.app-category.photography",
    "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True, "NSAllowsArbitraryLoadsInWebContent": True},  # the page is on this Mac
    "NSRemovableVolumesUsageDescription": WHY, "NSNetworkVolumesUsageDescription": WHY, "NSDocumentsFolderUsageDescription": WHY,
    "NSDesktopFolderUsageDescription": WHY, "NSDownloadsFolderUsageDescription": WHY,
    "NSLocalNetworkUsageDescription": "Hand-Down Drive receives the photos you send from your phone over your home Wi-Fi.",
}


def run(*cmd: str, **kw) -> subprocess.CompletedProcess:
    print("+", *cmd, flush=True)
    return subprocess.run(cmd, check=True, **kw)


def whisper() -> str:
    """The speech program from source: whisper.cpp has no ready-made one for a Mac or for Linux."""
    exe = os.path.join(WHISPER, "whisper-cli")
    mark = os.path.join(WHISPER, "version")
    if os.path.isfile(exe) and os.path.isfile(mark) and open(mark).read() == transcribe.WHISPER_BUILT:
        return exe
    src = os.path.join(BUILD, "whisper-src")
    shutil.rmtree(src, ignore_errors=True)
    run("git", "clone", "-q", "--depth", "1", "--branch", transcribe.WHISPER_BUILT.split("@")[0], WHISPER_SOURCE, src)
    have = subprocess.run(["git", "-C", src, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    if have != transcribe.WHISPER_BUILT.split("@")[1]:
        raise SystemExit(f"whisper.cpp isn't the version it was: {have}")
    flags = ["-DCMAKE_BUILD_TYPE=Release", "-DBUILD_SHARED_LIBS=OFF", "-DGGML_NATIVE=OFF", "-DGGML_OPENMP=OFF", "-DGGML_METAL=OFF",
             "-DWHISPER_BUILD_TESTS=OFF", "-DWHISPER_BUILD_SERVER=OFF"]
    if MAC:
        flags += [f"-DCMAKE_OSX_DEPLOYMENT_TARGET={OLDEST_MAC}"] + (["-DGGML_CPU_ARM_ARCH=armv8.5-a+dotprod"] if platform.machine() == "arm64" else [])
    else:
        flags += ["-DCMAKE_EXE_LINKER_FLAGS=-static-libstdc++ -static-libgcc"]
    run("cmake", "-S", src, "-B", os.path.join(src, "out"), *flags, stdout=subprocess.DEVNULL)
    run("cmake", "--build", os.path.join(src, "out"), "--target", "whisper-cli", "-j", str(os.cpu_count() or 2), stdout=subprocess.DEVNULL)
    os.makedirs(WHISPER, exist_ok=True)
    shutil.copy2(os.path.join(src, "out", "bin", "whisper-cli"), exe)
    # it has to run: the project's own tiny stand-in for a speech model, and its sample sound
    out = os.path.join(WHISPER, "try")
    run(exe, "-m", os.path.join(src, "models", "for-tests-ggml-tiny.en.bin"), "-f", os.path.join(src, "samples", "jfk.wav"), "-l", "en",
        "-ocsv", "-of", out, "-np", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.remove(out + ".csv")
    with open(mark, "w") as f:
        f.write(transcribe.WHISPER_BUILT)
    return exe


def whisper_windows() -> str:
    """The speech program for Windows as whisper.cpp made it (one library for each kind of processor, old ones too), with Microsoft's
    runtime beside it: a computer that never had another program bring that along can't start it otherwise."""
    os.makedirs(WHISPER, exist_ok=True)
    z = os.path.join(BUILD, "whisper.zip")
    if transcribe._download(transcribe.WHISPER_ZIP, z, lambda p: None)[1] != transcribe.WHISPER_SHA256:
        raise SystemExit("The speech program isn't the file it was.")
    transcribe.unpack_whisper(z, WHISPER)
    for name in ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll", "vcomp140.dll"):
        shutil.copy2(os.path.join(os.environ["SystemRoot"], "System32", name), WHISPER)
    return os.path.join(WHISPER, "whisper-cli.exe")


def collect(speech: str) -> None:
    notices = os.path.join(ROOT, "THIRD-PARTY-NOTICES.txt")
    tpn = os.path.join(ROOT, "tools", "third_party_notices.py")
    run(sys.executable, tpn, notices)
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--name", "HandDownDrive", "--log-level", "WARN",
           "--add-data", "assets/kinshelf.ico:assets", "--add-data", "familyphotos/web:familyphotos/web", "--add-data", "CHANGELOG.md:.",
           "--add-data", "THIRD-PARTY-NOTICES.txt:.", "--add-data", "familyphotos/models:familyphotos/models",
           "--add-binary", f"{speech}:whisper", "--collect-submodules", "cv2", "--collect-submodules", "pi_heif", "--collect-all", "pypdfium2_raw", "--collect-all", "pypdfium2", "--collect-all", "imageio_ffmpeg",
           "--exclude-module", "PyInstaller", "--exclude-module", "setuptools", "--exclude-module", "tkinter"]
    if MAC:
        cmd += ["--windowed", "--icon", "assets/kinshelf.ico", "--osx-bundle-identifier", INFO["CFBundleIdentifier"], "--collect-all", "webview"]
    run(*cmd, "run_app.py", cwd=ROOT)
    run(sys.executable, tpn, "--check", os.path.join(BUILD, "HandDownDrive"), notices)


# ------------------------------------------------------------------ Mac
def programs(app: str) -> list[str]:
    """Every program and library in the app, the deepest first: each is signed before what holds it."""
    out = []
    for d, _dirs, files in os.walk(app):
        for f in files:
            p = os.path.join(d, f)
            if not os.path.islink(p):
                with open(p, "rb") as fh:
                    if fh.read(4) in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):
                        out.append(p)
    return sorted(out, key=lambda p: -p.count("/"))


def sign(app: str) -> str | None:
    who = os.environ.get("MAC_SIGN_AS")
    if not who:
        run("codesign", "--force", "--deep", "--sign", "-", app)
        return None
    ent = os.path.join(BUILD, "entitlements.plist")
    with open(ent, "wb") as f:
        plistlib.dump(ENTITLEMENTS, f)
    how = ["codesign", "--force", "--timestamp", "--options", "runtime", "--entitlements", ent, "--sign", who]
    for p in programs(app):
        run(*how, p, stdout=subprocess.DEVNULL)
    frameworks = [os.path.join(d, x) for d, dirs, _f in os.walk(app) for x in dirs if x.endswith(".framework")]
    for p in sorted(frameworks, key=lambda p: -p.count("/")):
        if not os.path.islink(p):
            run(*how, p)
    run(*how, app)
    return who


def mac() -> str:
    app = os.path.join(DIST, platforms.MAC_APP)
    shutil.rmtree(app, ignore_errors=True)
    os.rename(os.path.join(DIST, "HandDownDrive.app"), app)
    plist = os.path.join(app, "Contents", "Info.plist")
    with open(plist, "rb") as f:
        info = plistlib.load(f)
    with open(plist, "wb") as f:
        plistlib.dump({**info, **INFO}, f)
    who = sign(app)
    run("codesign", "--verify", "--deep", "--strict", app)
    room = os.path.join(BUILD, "dmg")
    shutil.rmtree(room, ignore_errors=True)
    os.makedirs(room)
    run("ditto", app, os.path.join(room, platforms.MAC_APP))
    os.symlink("/Applications", os.path.join(room, "Applications"))
    out = os.path.join(DIST, "HandDownDrive" + platforms.asset_ending())
    for left in range(4, -1, -1):  # "Resource busy" now and then on a build computer
        try:
            run("hdiutil", "create", "-volname", APP_NAME, "-srcfolder", room, "-fs", "HFS+", "-format", "ULFO", "-ov", "-quiet", out)
            break
        except subprocess.CalledProcessError:
            if not left:
                raise
    if who:
        run("codesign", "--force", "--timestamp", "--sign", who, out)
        run("xcrun", "notarytool", "submit", out, "--wait", "--timeout", "15m", "--key", os.environ["MAC_NOTARY_KEY"],
            "--key-id", os.environ["MAC_NOTARY_KEY_ID"], "--issuer", os.environ["MAC_NOTARY_ISSUER"])
        run("xcrun", "stapler", "staple", out)
        run("spctl", "--assess", "--type", "open", "--context", "context:primary-signature", "-v", out)
    return out


# ------------------------------------------------------------------ Linux
def linux() -> str:
    room = os.path.join(BUILD, "AppDir")
    shutil.rmtree(room, ignore_errors=True)
    shutil.copytree(os.path.join(DIST, "HandDownDrive"), os.path.join(room, "app"), symlinks=True)
    shutil.copyfile(os.path.join(ROOT, "familyphotos", "web", "logo.svg"), os.path.join(room, "handdowndrive.svg"))
    os.symlink("handdowndrive.svg", os.path.join(room, ".DirIcon"))
    with open(os.path.join(room, "handdowndrive.desktop"), "w", encoding="utf-8") as f:
        f.write(f"[Desktop Entry]\nType=Application\nName={APP_NAME}\nComment=Your family's photos\nExec=HandDownDrive\nIcon=handdowndrive\n"
                f"Terminal=false\nCategories=Graphics;Photography;\nStartupWMClass=HandDownDrive\nX-AppImage-Version={__version__}\n")
    with open(os.path.join(room, "AppRun"), "w", encoding="utf-8") as f:
        f.write('#!/bin/sh\nexec "$(dirname "$(readlink -f "$0")")/app/HandDownDrive" "$@"\n')
    os.chmod(os.path.join(room, "AppRun"), 0o755)
    runtime = urllib.request.urlopen(RUNTIME, timeout=60).read()
    if hashlib.sha256(runtime).hexdigest() != RUNTIME_SHA256:
        raise SystemExit("The start of the AppImage isn't the version it was: " + hashlib.sha256(runtime).hexdigest())
    packed = os.path.join(BUILD, "app.squashfs")
    if os.path.exists(packed):
        os.remove(packed)
    run("mksquashfs", room, packed, "-root-owned", "-noappend", "-no-progress", "-quiet", "-comp", "zstd", "-Xcompression-level", "19", "-b", "256K")
    out = os.path.join(DIST, "HandDownDrive-linux.AppImage")
    with open(out, "wb") as f, open(packed, "rb") as rest:
        f.write(runtime)
        shutil.copyfileobj(rest, f)
    os.chmod(out, 0o755)
    return out


def main(argv: list[str]) -> int:
    if sys.platform == "win32" and "--whisper" in argv:
        os.makedirs(BUILD, exist_ok=True)
        print(whisper_windows())
        return 0
    if sys.platform == "win32":
        raise SystemExit("The Windows exe is built by .github/workflows/build.yml.")
    os.makedirs(BUILD, exist_ok=True)
    speech = whisper()
    if "--whisper" in argv:
        return 0
    collect(speech)
    out = mac() if MAC else linux()
    print(f"{out}: {os.path.getsize(out) / 1e6:.0f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

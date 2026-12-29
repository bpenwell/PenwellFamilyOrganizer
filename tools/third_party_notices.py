"""Make THIRD-PARTY-NOTICES.txt: every open-source part inside the app (for the system it runs on), with its version and licence.

    python tools/third_party_notices.py THIRD-PARTY-NOTICES.txt
        before PyInstaller; fails when a part has no licence text
    python tools/third_party_notices.py --check build/HandDownDrive THIRD-PARTY-NOTICES.txt
        after PyInstaller; fails when the exe holds a package the notices don't name, or a part it must never hold

Python packages come from requirements.txt and what those need, read from the installed copies, so names, versions and
licence texts are those of this very build. Parts that aren't Python packages are written by hand in `parts()`; their
licence texts are in tools/licences/. The page Manage › Open-source parts shows the result. See docs/open-source.md.
"""
from __future__ import annotations

import ast
import glob
import json
import os
import platform
import re
import subprocess
import sys
import sysconfig
from importlib import metadata

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TEXTS = os.path.join(HERE, "licences")

LICENCE_FILE = re.compile(r"^(licen[cs]es?|copying|notice|authors)([-_.].*)?$", re.I)
# packages whose own files hold no licence text: ours was taken from their source
HAND_TEXT = {"proxy-tools": "proxy_tools.txt", "pyobjc-core": "pyobjc.txt", "pyobjc-framework-security": "pyobjc.txt",
             "pyobjc-framework-uniformtypeidentifiers": "pyobjc.txt"}
# this one keeps the licences of what is inside it in files named after the parts; those of systems the app isn't made for stay out
EVERY_TEXT = {"pypdfium2"}
NOT_OURS = re.compile(r"/(android|cibw_musl|pbin_musl|v8_xfa|all_except_musl/$)")
BUILD_PARTS = ("pyinstaller", "pyinstaller-hooks-contrib")  # their starter code is in the exe, not the packages
# never in the exe: x265 is GPL and would be loaded into the app itself; so would PyInstaller's own modules
FORBIDDEN = re.compile(r"x265|pillow_heif", re.I)
FORBIDDEN_MODULE = re.compile(r"^PyInstaller(\.|$)")


PART_LINE = re.compile(r"^\* .+\n  License: ", re.M)


class Missing(SystemExit):
    pass


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def support_email() -> str:
    with open(os.path.join(ROOT, "infra", "cdk.json"), encoding="utf-8") as f:
        return json.load(f)["context"]["supportEmail"]


def read_text(name: str) -> str:
    with open(os.path.join(TEXTS, name), encoding="utf-8") as f:
        return f.read().strip("\n")


# ------------------------------------------------------------------ Python packages
def packages() -> list[metadata.Distribution]:
    """Everything requirements.txt installs on this computer, and what those packages need in turn."""
    from packaging.requirements import Requirement

    with open(os.path.join(ROOT, "requirements.txt"), encoding="utf-8") as f:
        todo = [Requirement(line.split("#")[0].strip()) for line in f if line.split("#")[0].strip()]
    found: dict[str, metadata.Distribution] = {}
    while todo:
        r = todo.pop()
        if norm(r.name) in found or (r.marker and not r.marker.evaluate({"extra": ""})):
            continue
        try:
            d = metadata.distribution(r.name)
        except metadata.PackageNotFoundError:
            raise Missing(f"{r.name} is needed but isn't installed.")
        found[norm(r.name)] = d
        todo += [Requirement(x) for x in d.requires or []]
    for name in BUILD_PARTS:
        try:
            found[name] = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            pass
    return [found[k] for k in sorted(found)]


def package_texts(d: metadata.Distribution) -> list[str]:
    out = []
    whole = norm(d.metadata["Name"]) in EVERY_TEXT
    for f in sorted(d.files or [], key=str):
        inside = whole and ".dist-info/licenses/" in str(f).replace(os.sep, "/") and not NOT_OURS.search(str(f).replace(os.sep, "/"))
        if (inside or LICENCE_FILE.match(f.name)) and not f.name.lower().endswith((".py", ".pyc")):
            try:
                text = d.locate_file(f).read_text(encoding="utf-8", errors="replace").strip("\n")
            except OSError:
                continue
            if text.strip() and text not in out:
                out.append(text)
    hand = HAND_TEXT.get(norm(d.metadata["Name"]))
    return out or ([read_text(hand)] if hand else [])


def package_licence(d: metadata.Distribution) -> str:
    m = d.metadata
    lic = m.get("License-Expression") or (m.get("License") or "").strip()
    if not lic or "\n" in lic or len(lic) > 160:
        lic = ", ".join(c.split(" :: ")[-1] for c in m.get_all("Classifier") or [] if c.startswith("License ::"))
    return lic or "see its license text"


def package_source(d: metadata.Distribution) -> str:
    return f"https://pypi.org/project/{d.metadata['Name']}/{d.version}/"


# ------------------------------------------------------------------ everything else
def python_licence() -> str:
    for base in (sys.base_prefix, sysconfig.get_path("stdlib")):
        for name in ("LICENSE.txt", "LICENSE"):
            p = os.path.join(base, name)
            if os.path.isfile(p):
                with open(p, encoding="utf-8", errors="replace") as f:
                    return f.read().strip("\n")
    raise Missing("Python's own licence file wasn't found.")


def ffmpeg_info() -> tuple[str, str]:
    """(version, how it was built) of the ffmpeg program that goes into the exe."""
    import imageio_ffmpeg

    out = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-version"], capture_output=True,
                         text=True, check=True).stdout
    return re.search(r"ffmpeg version (\S+)", out).group(1), re.search(r"configuration: (.+)", out).group(1).strip()


def opencv_ffmpeg() -> str:
    """The version of the video library inside OpenCV, read from its file."""
    d = metadata.distribution("opencv-python-headless")
    for f in d.files or []:
        if re.search(r"videoio_ffmpeg.*\.dll$|libavcodec.*\.(so|dylib)", f.name):
            with open(d.locate_file(f), "rb") as fh:
                m = re.search(rb"Lavc(\d+\.\d+\.\d+)", fh.read())
            if m:
                return "libavcodec " + m.group(1).decode()
    raise Missing("The video library inside OpenCV has no version.")


def parts() -> list[dict]:
    """The parts that aren't Python packages. `texts` are files in tools/licences, or the text itself."""
    import pi_heif
    from cryptography.hazmat.backends.openssl import backend

    sys.path.insert(0, ROOT)
    from familyphotos import faces, pets, printed, sharpen, transcribe

    heif = pi_heif.libheif_info()
    de265 = re.search(r"version (\S+)", heif["decoders"]["libde265"]).group(1)
    if heif.get("HEIF") or "x265" in str(heif):
        raise Missing("This HEIC reader has an encoder in it (x265 is GPL). Use pi-heif.")
    ff, ff_config = ffmpeg_info()
    windows = sys.platform == "win32"
    ff_plain = re.match(r"n?(\d+(?:\.\d+)*)", ff)
    gyan = "gyan.dev" in ff
    openssl = re.search(r"OpenSSL (\S+)", backend.openssl_version_text()).group(1)
    return [
        dict(name="Python", version=platform.python_version(), licence="PSF License",
             source=f"https://www.python.org/downloads/release/python-{platform.python_version().replace('.', '')}/",
             texts=[python_licence()]),
        dict(name="FFmpeg (the ffmpeg program)", version=ff, licence="GNU General Public License, version 3 or later",
             source=(f"https://ffmpeg.org/releases/ffmpeg-{ff_plain.group(1)}.tar.xz" if ff_plain else "https://ffmpeg.org/download.html")
             + (" and https://www.gyan.dev/ffmpeg/builds/ (this build and the versions of the parts in it)" if gyan else ""),
             texts=["GPL-3.0.txt"],
             note="A separate program that Hand-Down Drive starts to read and convert videos. It isn't part of the app's own "
                  "code. It was built with these options, which name the other projects inside it (x264 and x265 among "
                  "them):\n" + ff_config),
        dict(name="libheif", version=heif["libheif"], licence="GNU Lesser General Public License, version 3 or later",
             source=f"https://github.com/strukturag/libheif/tree/v{heif['libheif']}", texts=["LGPL-3.0.txt", "GPL-3.0.txt"],
             note="Opens iPhone photos (HEIC). A separate library file, unchanged. You may change it for your own use, and take "
                  "the app apart as far as needed to make your changed copy work."),
        dict(name="libde265", version=de265, licence="GNU Lesser General Public License, version 3 or later",
             source=f"https://github.com/strukturag/libde265/tree/v{de265}", texts=["LGPL-3.0.txt", "GPL-3.0.txt"],
             note="Used by libheif. A separate library file, unchanged, on the same terms as libheif."),
        *([] if sys.platform == "darwin" else [dict(name="GCC runtime libraries (libgcc, libstdc++)", version=f"as shipped in pi-heif {metadata.version('pi-heif')}",
             licence="GNU General Public License 3 with the GCC Runtime Library Exception", source="https://gcc.gnu.org/",
             texts=["gcc-runtime-exception.txt", "GPL-3.0.txt"])]),
        *([] if not windows else [dict(name="winpthreads (MinGW-w64)", version=f"as shipped in pi-heif {metadata.version('pi-heif')}",
             licence="MIT and BSD", source="https://www.mingw-w64.org/", texts=["winpthreads.txt"])]),
        dict(name="FFmpeg libraries inside OpenCV", version=opencv_ffmpeg(),
             licence="GNU Lesser General Public License, version 2.1 or later",
             source="https://github.com/opencv/opencv_3rdparty (branches named ffmpeg)", texts=[],
             note="A separate library file, unchanged. Its license text is with opencv-python-headless below."),
        dict(name="OpenSSL", version=openssl, licence="Apache License 2.0",
             source=f"https://github.com/openssl/openssl/tree/openssl-{openssl}", texts=["Apache-2.0.txt"],
             note="Inside the cryptography package."),
        *([] if not windows else [dict(name="Microsoft Edge WebView2 SDK", version=f"as shipped in pywebview {_version('pywebview')}", licence="BSD-style",
             source="https://www.nuget.org/packages/Microsoft.Web.WebView2", texts=["webview2.txt"],
             note="Shows the app's window.")]),
        *([] if not sys.platform.startswith("linux") else [
            dict(name="AppImage runtime", version="20251108", licence="MIT, with parts under other licenses",
                 source="https://github.com/AppImage/type2-runtime/tree/20251108", texts=["appimage-runtime.txt", "LGPL-2.1.txt"],
                 note="The small program at the front of the app's file that opens the rest of it. A separate program, unchanged. Inside it are "
                      "libfuse (LGPL 2.1, https://github.com/libfuse/libfuse), squashfuse (BSD 2-Clause, https://github.com/vasi/squashfuse), "
                      "zlib and Zstandard. To use another version of libfuse, build the runtime from its source and put it in front of the file.")]),
        dict(name="GeoNames place names", version="as shipped in geonamescache 3.0.2", licence="Creative Commons Attribution 4.0",
             source="https://www.geonames.org/", texts=["CC-BY-4.0.txt", "geonamescache.txt"],
             note="Where towns are, for the photo map. Changed: only names, places and sizes were kept, and put together with Natural Earth's. "
                  "Taken from the geonamescache package (MIT, https://github.com/yaph/geonamescache)."),
        dict(name="Natural Earth map data", version="5.1.2", licence="Public domain", source="https://www.naturalearthdata.com/",
             texts=["Made with Natural Earth. All versions of Natural Earth raster and vector map data are in the public domain."],
             note="The land, lakes, borders, roads and towns of the photo map."),
        dict(name="YuNet face detection model", version=faces.MODELS["detector"][0], licence="MIT",
             source="https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet", texts=["yunet.txt"]),
        dict(name="SFace face recognition model", version=faces.MODELS["recognizer"][0], licence="Apache License 2.0",
             source="https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface", texts=["Apache-2.0.txt"]),
        dict(name="NanoDet object detection model", version=pets.MODELS["gate"][0], licence="Apache License 2.0",
             source="https://github.com/opencv/opencv_zoo/tree/main/models/object_detection_nanodet", texts=["Apache-2.0.txt"],
             note="Sees whether there is a person in a photo, and takes a quick look for dogs and cats."),
        dict(name="YOLOX object detection model", version=pets.MODELS["finder"][0], licence="Apache License 2.0",
             source="https://github.com/opencv/opencv_zoo/tree/main/models/object_detection_yolox", texts=["Apache-2.0.txt"], later=True,
             note="Finds where the dogs and cats are. Copyright (c) Megvii Inc."),
        dict(name="pet-recognition-small", version=pets.MODELS["teller"][2].split("/resolve/")[1][:12], licence="Apache License 2.0",
             source="https://huggingface.co/open-noodle/pet-recognition-small", texts=["Apache-2.0.txt"], later=True,
             note="Tells pets apart. Built on DINOv2 (facebook/dinov2-small, Apache License 2.0) and trained on Dogs-World (CC0) and "
                  "Cat Individual Images (CC BY)."),
        dict(name="PP-OCRv6 text finding and reading models", version=", ".join(m[0] for m in printed.MODELS.values()), licence="Apache License 2.0",
             source="https://github.com/PaddlePaddle/PaddleOCR and https://github.com/RapidAI/RapidOCR (made ready to use, rapidocr 3.10.1)",
             texts=["Apache-2.0.txt"], later=True, note="Read the dates printed on photos. Copyright (c) PaddlePaddle Authors and Baidu; converted by the RapidOCR Authors."),
        dict(name="whisper.cpp", version=transcribe.WHISPER_READY if windows else transcribe.WHISPER_BUILT.split("@")[0], licence="MIT",
             source="https://github.com/ggml-org/whisper.cpp", texts=["whisper.cpp.txt"],
             note="Speech to text."),
        dict(name="Whisper speech models", version=", ".join(sorted(transcribe.MODEL_SHA1)), licence="MIT",
             source="https://github.com/openai/whisper", texts=["whisper-model.txt"], later=True),
        dict(name="Real-ESRGAN", version=sharpen.TOOL_URL.split("/download/")[1].split("/")[0] + ", model " + sharpen.MODEL,
             licence="BSD 3-Clause", source="https://github.com/xinntao/Real-ESRGAN", texts=["real-esrgan.txt"], later=True,
             note="Makes sharper copies."),
        dict(name="Real-ESRGAN ncnn Vulkan", version=sharpen.TOOL_URL.rsplit("/", 1)[1], licence="MIT",
             source="https://github.com/xinntao/Real-ESRGAN-ncnn-vulkan", texts=["real-esrgan-ncnn-vulkan.txt"], later=True),
        dict(name="ncnn", version="as shipped in Real-ESRGAN ncnn Vulkan", licence="BSD 3-Clause and others",
             source="https://github.com/Tencent/ncnn", texts=["ncnn.txt"], later=True),
    ]


def _version(name: str) -> str:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return "(not in this build)"


# ------------------------------------------------------------------ the file
INTRO = """OPEN-SOURCE PARTS OF HAND-DOWN DRIVE

Hand-Down Drive is built with free software that other people made and share. This file names each part, its version,
its license and where its source code is. The full license texts follow the list.

SOURCE CODE

FFmpeg is covered by the GNU General Public License. libheif, libde265 and the FFmpeg libraries inside OpenCV are
covered by the GNU Lesser General Public License. Their source code is at the addresses in the list.

You can also get it from us. For at least three years after you received this copy of Hand-Down Drive, write to
{email} and say which version of the app you have. We will send anyone who asks the complete
source code of those parts, as used in that version, for no more than the cost of sending it.
"""


def build() -> str:
    pkgs, hand = packages(), parts()
    entries, without = [], []
    for d in pkgs:
        texts = package_texts(d)
        if not texts:
            without.append(f"{d.metadata['Name']} {d.version}")
        entries.append(dict(name=d.metadata["Name"], version=d.version, licence=package_licence(d), source=package_source(d),
                            texts=texts, note=note_for(d)))
    if without:
        raise Missing("No licence text for: " + ", ".join(without) + ".\nTake it from the project's source, put it in "
                      "tools/licences/ and name it in HAND_TEXT.")
    shared: dict[str, str] = {}   # long texts several parts use are printed once, at the end
    uses: dict[str, list[str]] = {}
    for e in hand:
        for t in e["texts"]:
            uses.setdefault(t, []).append(e["name"])
    for e in hand:
        e["show"] = []
        for t in e["texts"]:
            if not t.endswith(".txt") or "\n" in t:
                e["show"].append(t)
            elif len(uses[t]) > 1:
                shared[t[:-4]] = read_text(t)
                e["show"].append(f"The text of {t[:-4]} is at the end of this file.")
            else:
                e["show"].append(read_text(t))
    for e in entries:
        e["show"] = e["texts"]
    inside, later = [e for e in hand if not e.get("later")] + entries, [e for e in hand if e.get("later")]
    out = [INTRO.format(email=support_email())]
    for title, group in (("INSIDE THE APP", inside), ("DOWNLOADED ONLY WHEN YOU FIRST USE THEM (speech to text, sharper copies)", later)):
        out.append(f"\n{title}\n")
        out += [f"* {e['name']} {e['version']}\n  License: {e['licence']}\n  Source: {e['source']}" for e in group]
    out.append("\n\nLICENSE TEXTS")
    for e in inside + later:
        body = "\n\n".join(([e["note"]] if e.get("note") else []) + e["show"])
        out.append(f"\n{'=' * 78}\n{e['name']} {e['version']}\n{'=' * 78}\n\n{body}")
    for name in sorted(shared):
        out.append(f"\n{'=' * 78}\nText of {name}\n{'=' * 78}\n\n{shared[name]}")
    return "\n".join(out).replace("\r\n", "\n") + "\n"


def note_for(d: metadata.Distribution) -> str:
    """The parts a package says are compiled into it (cryptography's bill of materials names its Rust parts)."""
    if norm(d.metadata["Name"]) == "pi-heif":
        return "The library versions in its own list below are out of date. The real ones are under libheif and libde265 above."
    if norm(d.metadata["Name"]) != "cryptography":
        return ""
    names = []
    for f in d.files or []:
        if str(f).endswith("cyclonedx.json"):
            with open(d.locate_file(f), encoding="utf-8") as fh:
                for c in json.load(fh).get("components", []):
                    lic = [x.get("expression") or x.get("license", {}).get("id") or "" for x in c.get("licenses", [])]
                    names.append(f"{c['name']} {c.get('version', '')} ({', '.join(lic)})")
    return "Compiled into it: " + "; ".join(names) if names else ""


# ------------------------------------------------------------------ after PyInstaller
def collected(build_dir: str):
    """(name, path, kind) of every file PyInstaller put into the exe, from the lists it leaves behind."""
    def walk(x):
        if isinstance(x, (tuple, list)):
            if len(x) == 3 and all(isinstance(i, str) for i in x):
                yield x
            else:
                for i in x:
                    yield from walk(i)

    files = [p for pat in ("PYZ-*.toc", "PKG-*.toc") for p in glob.glob(os.path.join(build_dir, pat))]
    if len(files) < 2:
        raise Missing(f"PyInstaller's lists aren't in {build_dir}.")
    for p in files:
        with open(p, encoding="utf-8") as f:
            yield from walk(ast.literal_eval(f.read()))


def check(build_dir: str, notices: str) -> list[str]:
    """What's wrong: files of packages the notices don't name, and parts that must not be in the exe."""
    owner = {}
    key = lambda p: os.path.normcase(os.path.realpath(p))  # noqa: E731
    for d in metadata.distributions():
        for f in d.files or []:
            owner[key(d.locate_file(f))] = d
    site = tuple(key(sysconfig.get_path(k)) + os.sep for k in ("purelib", "platlib"))
    problems, seen = set(), set()
    for name, path, _kind in collected(build_dir):
        if FORBIDDEN.search(name) or FORBIDDEN.search(os.path.basename(path)) or FORBIDDEN_MODULE.match(name):
            problems.add(f"{name} must not be in the exe.")
        if not key(path).startswith(site):
            continue
        d = owner.get(key(path))
        if d is None:
            problems.add(f"{path} belongs to no installed package.")
        elif d not in seen:
            seen.add(d)
            if f"* {d.metadata['Name']} {d.version}\n" not in notices:
                problems.add(f"{d.metadata['Name']} {d.version} is in the exe but not in the notices.")
    if not seen:
        problems.add("No package was found in the exe, so nothing was checked.")
    return sorted(problems)


def main(argv: list[str]) -> int:
    if argv[:1] == ["--check"] and len(argv) == 3:
        with open(argv[2], encoding="utf-8") as f:
            problems = check(argv[1], f.read())
        print("\n".join(problems) or "Every package in the exe is in the notices.")
        return 1 if problems else 0
    if len(argv) != 1:
        print(__doc__)
        return 2
    text = build()
    with open(argv[0], "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print(f"{argv[0]}: {len(PART_LINE.findall(text))} parts, {len(text):,} characters")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv[1:]))

"""List the drives connected to this computer."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import struct
import sys

from . import paths

LIB_DIR = "_PhotoLibrary"
MARKER = "library.json"


def _windows_drives() -> list[dict]:
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.windll.kernel32
    k32.SetErrorMode(1)  # don't pop "insert a disk" dialogs for empty card readers
    mask = k32.GetLogicalDrives()
    out = []
    types = {2: "Removable", 3: "Fixed", 4: "Network", 5: "CD/DVD", 6: "RAM disk"}
    for i in range(26):
        if not mask & (1 << i):
            continue
        root = f"{chr(65 + i)}:\\"
        dtype = k32.GetDriveTypeW(root)
        if dtype not in types:
            continue
        label = ctypes.create_unicode_buffer(261)
        fsname = ctypes.create_unicode_buffer(261)
        serial = wintypes.DWORD()
        maxlen = wintypes.DWORD()
        flags = wintypes.DWORD()
        ok = k32.GetVolumeInformationW(
            root, label, 261, ctypes.byref(serial), ctypes.byref(maxlen), ctypes.byref(flags), fsname, 261
        )
        if not ok:
            continue  # empty card reader / disc drive
        read_only = bool(flags.value & 0x00080000)  # FILE_READ_ONLY_VOLUME
        out.append(
            {
                "root": root,
                "letter": root[:2],
                "label": label.value or "",
                "type": types[dtype],
                "fs": fsname.value,
                "volume_id": f"{serial.value:08X}",
                "read_only": read_only,
            }
        )
    return out


def _posix_drives() -> list[dict]:
    roots: list[str] = []
    extra = os.environ.get("FAMILYPHOTOS_ROOTS")
    if extra:
        roots.extend(p for p in extra.split(os.pathsep) if p)
    else:
        for base in ("/Volumes", "/media", "/mnt", f"/media/{os.environ.get('USER', '')}"):
            if os.path.isdir(base):
                for name in sorted(os.listdir(base)):
                    p = os.path.join(base, name)
                    if os.path.isdir(p) and os.path.ismount(p):
                        roots.append(p)
        roots.append(os.path.expanduser("~"))
    out = []
    for r in roots:
        r = os.path.abspath(r)
        if not os.path.isdir(r):
            continue
        try:
            st = os.stat(r)
            vid = hashlib.sha1(f"{st.st_dev}:{r}".encode()).hexdigest()[:8].upper()
        except OSError:
            continue
        out.append(
            {
                "root": r,
                "letter": r,
                "label": os.path.basename(r.rstrip("/")) or r,
                "type": "Folder",
                "fs": "",
                "volume_id": vid,
                "read_only": not os.access(r, os.W_OK),
            }
        )
    return out


def _ask(root: str, code: int, question: bytes | None, answer: int) -> bytes | None:
    """Ask Windows about the disk a drive letter is on. None when it doesn't say."""
    if sys.platform != "win32" or os.environ.get("FAMILYPHOTOS_ROOTS"):
        return None
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                    ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k32.CreateFileW(f"\\\\.\\{os.path.splitdrive(os.path.abspath(root))[0]}", 0, 3, None, 3, 0, None)
    if not h or h == wintypes.HANDLE(-1).value:
        return None
    try:
        out, got = ctypes.create_string_buffer(answer), wintypes.DWORD()
        ok = k32.DeviceIoControl(h, code, question, len(question or b""), out, answer, ctypes.byref(got), None)
        return out.raw if ok and got.value >= answer else None
    finally:
        k32.CloseHandle(h)


def disk_number(root: str) -> tuple | None:
    """Which disk in the computer a drive letter is on: two letters can be parts of one disk. None when Windows doesn't say."""
    out = _ask(root, 0x2D1080, None, 12)  # IOCTL_STORAGE_GET_DEVICE_NUMBER
    return struct.unpack("<II", out[:8]) if out else None  # kind of device, its number


def spins(root: str) -> bool | None:
    """Is it a disk that spins, so that reading in two places at once is slow? None when the drive doesn't say (many USB ones)."""
    # IOCTL_STORAGE_QUERY_PROPERTY, StorageDeviceSeekPenaltyProperty: version, size, "incurs seek penalty"
    out = _ask(root, 0x2D1400, struct.pack("<III", 7, 0, 0), 12)
    return bool(out[8]) if out else None


_MAKERS = {"seagate", "toshiba", "sandisk", "samsung", "wd", "western", "lacie", "kingston", "lexar", "crucial", "maxtor",
           "hitachi", "hgst", "verbatim", "adata", "pny", "transcend", "intenso", "buffalo", "silicon", "corsair"}
_PLAIN = {"handdown", "handdowndrive", "hdd", "newvolume", "untitled", "noname", "volume", "drive", "disk", "data", "usb",
          "usbdrive", "usbdisk", "usbstick", "removabledisk", "localdisk", "external", "externaldrive", "externalhdd",
          "elements", "easystore", "mypassport", "mybook", "expansion", "expansiondrive", "backupplus", "onetouch",
          "extremessd", "extremepro", "cruzer", "portablessd", "ssd", "t5", "t7", "t9", "backup", "storage"}


def library_name(label: str | None) -> str:
    """A name for a new library from the drive's label, unless the label only names the drive ("Seagate", "New Volume")."""
    words = re.findall(r"[^\W_]+", (label or "").lower())
    plain = re.sub(r"\d+$", "", "".join(words))
    if not words or words[0] in _MAKERS or not plain or plain in _PLAIN or "".join(words) in _PLAIN:
        return "Family Photos"
    return label.strip()


def list_drives() -> list[dict]:
    use_folders = sys.platform != "win32" or os.environ.get("FAMILYPHOTOS_ROOTS")
    drives = _posix_drives() if use_folders else _windows_drives()
    for d in drives:
        try:
            u = shutil.disk_usage(d["root"])
            d["total"], d["free"] = u.total, u.free
        except OSError:
            d["total"] = d["free"] = None
        d["library"] = find_library_dir(d)
        d["has_library"] = d["library"] is not None
        d["new_name"] = library_name(d["label"])  # what a new library on it would be called
        if d["library"]:
            d["library_info"] = paths.read_json(os.path.join(d["library"], MARKER), {})
            d["library_on"] = "drive" if d["library"].startswith(d["root"]) else "computer"
    return drives


def find_library_dir(drive: dict) -> str | None:
    on_drive = os.path.join(drive["root"], LIB_DIR)
    if os.path.isfile(os.path.join(on_drive, MARKER)):
        return on_drive
    local = local_library_dir(drive["volume_id"])
    if os.path.isfile(os.path.join(local, MARKER)):
        return local
    return None


def local_library_dir(volume_id: str) -> str:
    """Where we keep the catalog for a drive we must not (or cannot) write to."""
    return os.path.join(paths.app_data_dir(), "libraries", volume_id)


def twins(volume_id: str) -> bool:
    """Two drives with the same id: one was copied bit by bit from the other, so nothing here can say which one is meant."""
    return sum(d["volume_id"] == volume_id for d in list_drives()) > 1


def get_drive(volume_id: str) -> dict | None:
    for d in list_drives():
        if d["volume_id"] == volume_id:
            return d
    return None

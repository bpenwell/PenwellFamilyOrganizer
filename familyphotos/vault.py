"""Hidden photos: a locked vault on the drive that copies of the drive can't open.

The family copies whole drives for brothers, sisters and children. A photo the owner wants to keep but
not pass on can't just be flagged in the catalog, because the catalog, the previews and the file all go
with every copy. So hiding a photo takes it out of the library entirely:

* the file (and its 512 px preview, any crop/date backups and its .srt transcript) is encrypted with
  AES-256-GCM into ``_PhotoLibrary/Vault/<random id>/``. File names, folders, dates, tags, faces and
  stories go into an encrypted ``meta`` file next to it. Nothing readable is left in the vault folder.
* the vault key is random. ``Vault/vault.json`` keeps it twice, each wrapped with a key made from a secret
  by scrypt: once from the family member's passcode, once from a recovery code shown when the vault is set
  up. Changing the passcode re-wraps the key; nothing is encrypted again. Forget both and the photos are
  gone for good: nobody, not even Hand-Down Drive, can open them.
* the original file is overwritten with zeros and deleted only after its encrypted copy has been read
  back and checked. The catalog rows (photo, tags, faces, lineage, stories...) are deleted with SQLite's
  ``secure_delete`` on, so the old text doesn't linger in free pages; previews and face crops are dropped
  from the drive's and this computer's caches, and its entries are taken out of Claude's tag files.
* a crash between the catalog change and the wipe can't leave the file behind: the paths still to be
  wiped are kept in ``vault_wipe`` (in the same transaction) and finished when the library opens again.

Copies of the drive made after that carry only the locked vault. What it can't do: take back copies
made before the photo was hidden, or stop someone who knows the passcode (or the recovery code) from
opening the vault on their copy. The passcode is never stored; at least 8 characters are asked for,
because a copy can be attacked offline.

Hiding and putting back run as a ``jobs.Job`` (pause, stop, time left) and commit after every photo. Everything else goes on
meanwhile. What only names the photos (work lists, plans, undo files, previews in the caches) is noted in ``vault_scrub`` in that same
transaction and emptied once for all of them (``finish_tidy``): those lists take a second each on a big library.
Archived photos can be hidden too (they come back archived). A library whose catalog is kept on this
computer can't hide photos, because the drive is never written to.
"""
from __future__ import annotations

import base64
import glob
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import struct
import threading
import time
import unicodedata
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import crop, diag, jobs, livephotos, paths, safety, tagkinds, platforms
from .catalog import Library, now

FOLDER = "Vault"
MIN_PASSCODE = 8
CHUNK = 1 << 20          # plaintext bytes per sealed piece; a video can be read from the middle
MAGIC = b"KSV1"
HEADER = struct.Struct(">4sI8sQ")  # magic, chunk size, nonce prefix, plaintext length
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}
AUTO_LOCK_SECONDS = 15 * 60
TIDY_EVERY = 300         # seconds: a hide of thousands of photos empties the lists that name them now and then, not only at the end
RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I to mix up when copying it down


class VaultError(Exception):
    pass


class Locked(VaultError):
    pass


class WrongSecret(VaultError):
    pass


# --------------------------------------------------------------------------- schema
def ensure_schema(c) -> None:
    c.execute("CREATE TABLE IF NOT EXISTS vault_wipe (path TEXT PRIMARY KEY, at TEXT)")  # drive-relative paths
    c.execute("CREATE TABLE IF NOT EXISTS vault_scrub (kind TEXT, what TEXT, PRIMARY KEY (kind, what))")  # see finish_tidy
    c.execute("CREATE TABLE IF NOT EXISTS vault_todo (id INTEGER PRIMARY KEY)")  # photos still to be hidden (`unfinished`)
    c.commit()


# --------------------------------------------------------------------------- places
def vault_dir(lib: Library) -> str:
    return os.path.join(lib.lib_dir, FOLDER)


def _key_file(lib: Library) -> str:
    return os.path.join(vault_dir(lib), "vault.json")


def can_change(lib: Library) -> str | None:
    """None when photos can be hidden here, else why not."""
    if (lib.info or {}).get("stored_on") == "computer":
        return "This drive was set up so nothing on it is ever changed, and its photos can't be hidden."
    rel = os.path.relpath(lib.lib_dir, lib.drive_root)
    if rel.startswith("..") or os.path.isabs(rel):
        return "Your library isn't on the same drive as your photos, so photos can't be hidden."
    return None


def is_set_up(lib: Library) -> bool:
    return os.path.exists(_key_file(lib))


# --------------------------------------------------------------------------- keys
def _norm_secret(s: str) -> bytes:
    return unicodedata.normalize("NFC", s or "").encode("utf-8")


def _norm_recovery(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def _kdf(secret: bytes, salt: bytes, params: dict) -> bytes:
    n, r, p = int(params["n"]), int(params["r"]), int(params["p"])
    return hashlib.scrypt(secret, salt=salt, n=n, r=r, p=p, maxmem=256 * r * n + (1 << 20), dklen=32)


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _unb64(s: str) -> bytes:
    return base64.b64decode(s.encode("ascii"))


def _wrap(secret: bytes, key: bytes) -> dict:
    salt, nonce = os.urandom(16), os.urandom(12)
    kek = _kdf(secret, salt, SCRYPT)
    return {"salt": _b64(salt), "nonce": _b64(nonce), "key": _b64(AESGCM(kek).encrypt(nonce, key, b"kinshelf-vault-key")),
            "kdf": {"name": "scrypt", **SCRYPT}}


def _unwrap(secret: bytes, w: dict) -> bytes:
    kek = _kdf(secret, _unb64(w["salt"]), w.get("kdf") or SCRYPT)
    try:
        return AESGCM(kek).decrypt(_unb64(w["nonce"]), _unb64(w["key"]), b"kinshelf-vault-key")
    except InvalidTag:
        raise WrongSecret("That isn't right.") from None


def check_passcode(passcode: str) -> None:
    if len((passcode or "").strip()) < MIN_PASSCODE:
        raise VaultError(f"Use at least {MIN_PASSCODE} characters. A few words you'll remember work well.")


def new_recovery_code() -> str:
    raw = "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(24))  # 120 bits
    return "-".join(raw[i:i + 4] for i in range(0, 24, 4))


def _read_keys(lib: Library) -> dict:
    info = paths.read_json(_key_file(lib))
    if not info or "pass" not in info:
        raise VaultError("Hidden photos aren't set up on this drive yet.")
    return info


def set_up(lib: Library, passcode: str) -> tuple[bytes, str]:
    """Make the vault. Returns its key and the recovery code (shown once, never stored)."""
    why = can_change(lib)
    if why:
        raise VaultError(why)
    if is_set_up(lib):
        raise VaultError("This drive already has hidden photos. Unlock them with their passcode.")
    check_passcode(passcode)
    key, code = AESGCM.generate_key(bit_length=256), new_recovery_code()
    os.makedirs(vault_dir(lib), exist_ok=True)
    paths.write_json(_key_file(lib), {
        "app": "Kinshelf", "version": 1, "cipher": "AES-256-GCM", "created": now(),
        "pass": _wrap(_norm_secret(passcode), key),
        "recovery": _wrap(_norm_recovery(code).encode("ascii"), key),
    })
    readme = os.path.join(vault_dir(lib), "README.txt")
    with open(readme, "w", encoding="utf-8") as f:
        f.write("Hidden photos, locked. Only Hand-Down Drive with the passcode (or the recovery code) can open them.\n"
                "Deleting this folder deletes the hidden photos for good.\n")
    return key, code


def unlock(lib: Library, passcode: str | None = None, recovery: str | None = None) -> bytes:
    info = _read_keys(lib)
    if recovery:
        return _unwrap(_norm_recovery(recovery).encode("ascii"), info["recovery"])
    return _unwrap(_norm_secret(passcode or ""), info["pass"])


def change_passcode(lib: Library, key: bytes, new_passcode: str) -> None:
    check_passcode(new_passcode)
    info = _read_keys(lib)
    info["pass"] = _wrap(_norm_secret(new_passcode), key)
    info["changed"] = now()
    paths.write_json(_key_file(lib), info)


def change_recovery(lib: Library, key: bytes) -> str:
    """A new recovery code; the old one stops working."""
    info = _read_keys(lib)
    code = new_recovery_code()
    info["recovery"] = _wrap(_norm_recovery(code).encode("ascii"), key)
    paths.write_json(_key_file(lib), info)
    return code


# --------------------------------------------------------------------------- sealed files
def _aad(header: bytes, label: bytes, i: int, last: bool) -> bytes:
    return header + label + struct.pack(">I?", i, last)


def seal_file(key: bytes, src, dst: str, label: str) -> tuple[int, str]:
    """Encrypt a file (path or bytes) to dst. Returns (plaintext size, sha256). `label` (entry id and part)
    is bound into every piece, so pieces can't be swapped between files."""
    aes = AESGCM(key)
    if isinstance(src, (bytes, bytearray)):
        size, f = len(src), None
    else:
        size, f = os.path.getsize(src), open(src, "rb")
    prefix = os.urandom(8)
    header = HEADER.pack(MAGIC, CHUNK, prefix, size)
    lab = label.encode()
    sha = hashlib.sha256()
    tmp = dst + ".part"
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        with open(tmp, "wb") as out:
            out.write(header)
            count = max(1, -(-size // CHUNK))
            for i in range(count):
                piece = (f.read(CHUNK) if f else bytes(src[i * CHUNK:(i + 1) * CHUNK]))
                sha.update(piece)
                out.write(aes.encrypt(prefix + struct.pack(">I", i), piece, _aad(header, lab, i, i == count - 1)))
            out.flush()
            platforms.to_drive(out.fileno())
        os.replace(tmp, dst)
    finally:
        if f:
            f.close()
        if os.path.exists(tmp):
            os.unlink(tmp)
    return size, sha.hexdigest()


def sealed_size(path: str) -> int:
    with open(path, "rb") as f:
        magic, _chunk, _prefix, size = HEADER.unpack(f.read(HEADER.size))
    if magic != MAGIC:
        raise VaultError("This isn't one of Hand-Down Drive's hidden photos.")
    return size


def open_sealed(key: bytes, path: str, label: str, start: int = 0, end: int | None = None):
    """Yield the plaintext of bytes start..end (inclusive) of a sealed file."""
    aes = AESGCM(key)
    with open(path, "rb") as f:
        header = f.read(HEADER.size)
        magic, chunk, prefix, size = HEADER.unpack(header)
        if magic != MAGIC:
            raise VaultError("This isn't one of Hand-Down Drive's hidden photos.")
        if end is None or end >= size:
            end = size - 1
        count = max(1, -(-size // chunk))
        if size == 0:
            try:
                aes.decrypt(prefix + struct.pack(">I", 0), f.read(16), _aad(header, label.encode(), 0, True))
            except InvalidTag:
                raise VaultError("This hidden photo is damaged and can't be opened.") from None
            return
        lab = label.encode()
        i = start // chunk
        while i < count and i * chunk <= end:
            f.seek(HEADER.size + i * (chunk + 16))
            blob = f.read(min(chunk, size - i * chunk) + 16)
            try:
                piece = aes.decrypt(prefix + struct.pack(">I", i), blob, _aad(header, lab, i, i == count - 1))
            except InvalidTag:
                raise VaultError("This hidden photo is damaged and can't be opened.") from None
            lo = max(start - i * chunk, 0)
            hi = min(end - i * chunk + 1, len(piece))
            yield piece[lo:hi]
            i += 1


def read_sealed(key: bytes, path: str, label: str) -> bytes:
    return b"".join(open_sealed(key, path, label))


def _sha_of_sealed(key: bytes, path: str, label: str) -> str:
    sha = hashlib.sha256()
    for piece in open_sealed(key, path, label):
        sha.update(piece)
    return sha.hexdigest()


# --------------------------------------------------------------------------- unlocked sessions (memory only)
class Session:
    """The unlocked vault keys, kept in memory only, per library; dropped after AUTO_LOCK_SECONDS idle."""

    def __init__(self):
        self.lock = threading.Lock()
        self.keys: dict[str, tuple[bytes, float]] = {}
        self.metas: dict[str, dict] = {}

    def _id(self, lib: Library) -> str:
        return os.path.normcase(os.path.abspath(lib.lib_dir))

    def put(self, lib: Library, key: bytes) -> None:
        with self.lock:
            self.keys[self._id(lib)] = (key, time.monotonic())

    def get(self, lib: Library) -> bytes | None:
        with self.lock:
            k = self.keys.get(self._id(lib))
            if not k:
                return None
            if time.monotonic() - k[1] > AUTO_LOCK_SECONDS:
                self.keys.pop(self._id(lib), None)
                self.metas.clear()
                return None
            self.keys[self._id(lib)] = (k[0], time.monotonic())
            return k[0]

    def need(self, lib: Library) -> bytes:
        k = self.get(lib)
        if k is None:
            raise Locked("The hidden photos are locked. Unlock them with the passcode first.")
        return k

    def lock_all(self) -> None:
        with self.lock:
            self.keys.clear()
            self.metas.clear()

    def lock_lib(self, lib: Library) -> None:
        with self.lock:
            self.keys.pop(self._id(lib), None)
            self.metas.clear()


SESSION = Session()


# --------------------------------------------------------------------------- what goes with a photo
def _enc(v):
    return {"$b64": _b64(bytes(v))} if isinstance(v, (bytes, bytearray, memoryview)) else v


def _dec(v):
    return _unb64(v["$b64"]) if isinstance(v, dict) and "$b64" in v else v


def _photo_tables(c) -> list[str]:
    """Every table (but photo_tags, done by name) with a photo_id column."""
    out = []
    for (name,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        if name in ("photo_tags", "photos"):
            continue
        if "photo_id" in {r[1] for r in c.execute(f'PRAGMA table_info("{name}")')}:
            out.append(name)
    return out


def copies_of(lib: Library, ids: list[int]) -> list[int]:
    """Other files on the drive with the same picture (exact copies, archived ones too) and AI-sharpened
    copies: hiding a photo but leaving its twin in the library wouldn't keep it private."""
    c = lib.conn()
    want = set(int(i) for i in ids)
    out: set[int] = set()
    for pid in list(want):
        r = c.execute("SELECT id, quick_hash, sha1, content_key FROM photos WHERE id=?", (pid,)).fetchone()
        if not r:
            continue
        for col in ("content_key", "sha1", "quick_hash"):
            if r[col]:
                out.update(x[0] for x in c.execute(f"SELECT id FROM photos WHERE {col}=? AND status!='missing'", (r[col],)))
        try:
            out.update(x[0] for x in c.execute("SELECT photo_id FROM enhanced WHERE source_id=?", (pid,)))
        except sqlite3.Error:
            pass
    return sorted(out - want)


def _scrub_json_files(lib: Library, gone: set[str]) -> None:
    """Take the hidden photos out of Claude's work lists and tag files (they name each photo's path). The list of first folders
    names them too: it goes, and is made again without them."""
    from . import folderlist

    folderlist.drop(lib)
    keys = safety.as_json(gone)

    def clean(x):
        if isinstance(x, list):
            return [clean(i) for i in x if not (isinstance(i, dict) and i.get("path") in gone)]
        if isinstance(x, dict):
            return {k: clean(v) for k, v in x.items() if not (k in gone)}
        return x

    for sub in ("claude-tags", "claude-work"):
        for p in glob.glob(os.path.join(lib.lib_dir, sub, "**", "*.json"), recursive=True):
            try:
                with open(p, encoding="utf-8") as f:
                    text = f.read()
                if not safety.says_any(text, keys):
                    continue
                paths.write_json(p, clean(json.loads(text)))
            except (OSError, ValueError):
                continue


def wipe(path: str) -> bool:
    """Overwrite a file with zeros, then delete it. On an SSD or a copy-on-write disk the old blocks may
    survive the overwrite; the delete still takes the file away from any later copy of the drive."""
    try:
        size = os.path.getsize(path)
        with open(path, "r+b") as f:
            zero = b"\0" * min(CHUNK, max(size, 1))
            left = size
            while left > 0:
                f.write(zero[:min(left, len(zero))])
                left -= len(zero)
            f.flush()
            platforms.to_drive(f.fileno())
        os.remove(path)
        return True
    except FileNotFoundError:
        return True
    except OSError:
        try:
            os.remove(path)
            return True
        except OSError:
            return False


def finish_wipes(lib: Library) -> int:
    """Wipe files a hide noted but didn't get to (the app closed half way). Runs when a library opens."""
    c = lib.conn()
    ensure_schema(c)
    rows = [r[0] for r in c.execute("SELECT path FROM vault_wipe")]
    done = 0
    for rel in rows:
        if wipe(lib.abs_path(rel)):
            c.execute("PRAGMA secure_delete = ON")
            c.execute("DELETE FROM vault_wipe WHERE path=?", (rel,))
            c.commit()
            done += 1
    if finish_tidy(lib) or c.execute("SELECT 1 FROM meta WHERE key=? AND value='0'", (CLEAN,)).fetchone():
        clean_catalog(lib)
    return done


def finish_tidy(lib: Library) -> bool:
    """Nothing beside the catalog names the photos that were hidden either: work lists, tag files, plans and undo files, the list of a
    checked copy, the plain copy of the stories, previews and faces in the caches. Goes by `vault_scrub`, which every hide fills as it
    saves, so what was cut off is done when the library opens. True when there was something to do."""
    c = lib.conn()
    rows = [tuple(r) for r in c.execute("SELECT kind, what FROM vault_scrub")]
    if not rows:
        return False
    of = lambda kind: [w for k, w in rows if k == kind]  # noqa: E731
    gone = set(of("path"))
    _forget_previews_of(lib, of("thumb"), [int(i) for i in of("face")])
    _scrub_json_files(lib, gone)
    safety.forget(os.path.join(lib.lib_dir, "plans"), gone)
    from . import secondcheck  # (it needs clone.py, which needs this file)

    secondcheck.forget(lib, gone)
    if of("stories"):
        lib.export_stories()  # the plain copy of every story next to the catalog
    c.execute("PRAGMA secure_delete = ON")
    c.executemany("DELETE FROM vault_scrub WHERE kind=? AND what=?", rows)
    c.commit()
    return True


CLEAN = "vault_clean"  # in meta: the catalog's unused space was emptied once, and secure_delete keeps it that way


def clean_catalog(lib: Library) -> bool:
    """After a hide: nothing of the photo stays in the unused space of the catalog's file. Catalogs changed by versions
    that didn't zero old text (before 2.21) can still hold an earlier path or date there, so the first hide rebuilds the file once.
    If that can't be done now (no room, or something else is saving), the next hide or opening tries again."""
    c = lib.conn()
    try:
        if not c.execute("SELECT 1 FROM meta WHERE key=? AND value='1'", (CLEAN,)).fetchone():
            c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, '0')", (CLEAN,))  # asked for, not done yet
            c.commit()
            c.execute("VACUUM")
            # the old pages are gone only once the write-ahead log is folded in
            if c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                return False
            c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, '1')", (CLEAN,))
            c.commit()
        return not c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
    except sqlite3.Error as e:
        c.rollback()
        diag.record("Emptying the catalog's unused space after a hide", e)
        return False


def _forget_previews_of(lib: Library, thumbs: list[str], face_ids: list[int]) -> None:
    from . import thumbcache

    if thumbs:
        for thumb in thumbs:
            thumbcache.forget(lib, thumb)
        stores = [thumbcache.drive_store(lib), thumbcache.local_store(lib), thumbcache.preview_store(lib)]
        for st in stores:
            if st is None:
                continue
            with st.lock:
                try:
                    sc = st.conn()
                    sc.execute("PRAGMA secure_delete = ON")
                    table = "previews" if isinstance(st, thumbcache.PreviewStore) else "tiles"
                    # a key is the preview's path, with "|" and a version after it on this computer
                    sc.executemany(f"DELETE FROM {table} WHERE key=? OR (key>=? AND key<?)", [(t, t + "|", t + "}") for t in thumbs])
                    sc.commit()
                    sc.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()  # the picture itself can still be in the file beside it
                except sqlite3.Error:
                    pass
    if face_ids:
        from .faces import crop_store

        st = crop_store(lib)
        with st.lock:
            try:
                sc = st.conn()
                sc.execute("PRAGMA secure_delete = ON")
                sc.executemany("DELETE FROM tiles WHERE key=?", [(str(i),) for i in face_ids])
                sc.commit()
                sc.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            except sqlite3.Error:
                pass


# --------------------------------------------------------------------------- hide
_making: set[str] = set()  # entries a hide is still writing: they aren't on the Hidden photos page yet


def hide_one(lib: Library, key: bytes, pid: int, tidy: bool = True) -> dict:
    """Seal one photo into the vault and take it out of the library. Returns {"entry", "path", "size"}.
    tidy=False: more are coming, and whoever asks calls `finish_tidy` after the last one."""
    entry = uuid.uuid4().hex
    _making.add(entry)
    try:
        return _hide(lib, key, pid, entry, tidy)
    finally:
        _making.discard(entry)


def _hide(lib: Library, key: bytes, pid: int, entry: str, tidy: bool) -> dict:
    from . import labels, lineage, snapshots

    c = lib.conn()
    ensure_schema(c)
    r = c.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
    if not r:
        raise VaultError("That photo isn't in your library any more.")
    if r["status"] != "archived" and labels.outside(lib)(r["path"]):
        raise VaultError(labels.OUTSIDE)
    src = lib.abs_path(r["path"])
    if not os.path.isfile(src):
        raise VaultError("The file isn't on the drive any more.")
    folder = os.path.join(vault_dir(lib), entry)
    try:
        size, sha = seal_file(key, src, os.path.join(folder, "data"), f"{entry}/data")
        if _sha_of_sealed(key, os.path.join(folder, "data"), f"{entry}/data") != sha:
            raise VaultError("The locked copy didn't come out right, so the photo was left where it was. Try again.")
        thumb_abs = os.path.join(lib.lib_dir, *r["thumb"].split("/")) if r["thumb"] else None
        has_thumb = bool(thumb_abs and os.path.isfile(thumb_abs))
        if has_thumb:
            seal_file(key, thumb_abs, os.path.join(folder, "thumb"), f"{entry}/thumb")
        # backups of the original (crop, rotate, date writes) and the transcript go along
        extras = []
        for run in sorted(glob.glob(os.path.join(lib.lib_dir, "backups", "*"))):
            cand = os.path.join(run, *r["path"].split("/"))
            if os.path.isfile(cand):
                extras.append(cand)
        # ... also those under an earlier name or folder: a cropped HEIC became a JPG, or the photo was moved since
        crop.ensure_schema(c)
        had = {r["path"]}
        lineage.ensure_schema(c)
        for x in c.execute("SELECT from_path, to_path FROM file_changes WHERE photo_id=?", (pid,)):
            had |= {p for p in x if p}
        for x in list(had):  # its clip and edit files were in the same places
            had |= {os.path.splitext(x)[0] + e for ext in (*livephotos.CLIP_EXTS, ".aae", ".xmp") for e in (ext, ext.upper())}
        for rel, old, new in c.execute("SELECT backup, path, new_path FROM crops WHERE photo_id=?", (pid,)).fetchall():
            had |= {p for p in (old, new) if p}
            cand = os.path.join(lib.lib_dir, *(rel or "").split("/"))
            if os.path.isfile(cand) and cand not in extras:
                extras.append(cand)
        extras += glob.glob(os.path.join(lib.lib_dir, "transcripts", f"*[[]{pid}].srt"))
        # an iPhone Live Photo's clip and edit files are sealed with it (and checked like the photo)
        comps = livephotos.companions(lib, r["path"], c)
        comp_meta = []
        for n, p in enumerate(comps):
            part = os.path.join(folder, f"comp-{n}")
            _, csha = seal_file(key, lib.abs_path(p), part, f"{entry}/comp-{n}")
            if _sha_of_sealed(key, part, f"{entry}/comp-{n}") != csha:
                raise VaultError("The locked copy didn't come out right, so the photo was left where it was. Try again.")
            comp_meta.append({"file": f"comp-{n}", "path": p})
        extra_meta = []
        for n, p in enumerate(extras):
            seal_file(key, p, os.path.join(folder, f"extra-{n}"), f"{entry}/extra-{n}")
            extra_meta.append({"file": f"extra-{n}", "lib_rel": os.path.relpath(p, lib.lib_dir).replace(os.sep, "/")})

        # damaged library files that were set aside name the photo too: kept, but sealed (snapshots.py)
        aside = snapshots.aside_files(lib.lib_dir)
        for p in aside:
            label = "kept/" + os.path.basename(p)
            sealed = os.path.join(vault_dir(lib), *label.split("/"))
            _, asha = seal_file(key, p, sealed, label)
            if _sha_of_sealed(key, sealed, label) != asha:
                raise VaultError("The locked copy didn't come out right, so the photo was left where it was. Try again.")

        lineage.record(lib, pid, "hide", "", commit=False)  # stays with the photo, inside the vault
        tables = {}
        for t in _photo_tables(c):
            rows = [{k: _enc(v) for k, v in dict(x).items()} for x in c.execute(f'SELECT * FROM "{t}" WHERE photo_id=?', (pid,))]
            if rows:
                tables[t] = rows
        tags = [dict(x) for x in c.execute(
            "SELECT t.grp, t.name, pt.source, pt.confidence, pt.status, pt.note, pt.updated_at"
            " FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.photo_id=?", (pid,))]
        stories = [dict(x) for x in c.execute("SELECT * FROM stories WHERE target='photo' AND target_key=?", (r["path"],))]
        face_ids = [x["id"] for x in tables.get("faces", [])]
        meta = {
            "version": 1, "entry": entry, "hidden_at": now(), "sha256": sha, "size": size,
            "photo": {k: _enc(v) for k, v in dict(r).items()}, "tables": tables, "tags": tags, "stories": stories,
            "thumb": has_thumb, "extras": extra_meta, "companions": comp_meta,
        }
        seal_file(key, json.dumps(meta).encode("utf-8"), os.path.join(folder, "meta"), f"{entry}/meta")
    except BaseException:
        c.rollback()
        shutil.rmtree(folder, ignore_errors=True)
        raise

    # the sealed copy is checked: take the photo out of the catalog and note what's left to wipe, together
    try:
        c.execute("PRAGMA secure_delete = ON")
        for t in tables:
            c.execute(f'DELETE FROM "{t}" WHERE photo_id=?', (pid,))
        c.execute("DELETE FROM stories WHERE target='photo' AND target_key=?", (r["path"],))
        labels.forget_path(c, r["path"])
        # the picture of a document can have been made since this began (doclook.py); nobody else can save one now
        late = c.execute("SELECT thumb FROM photos WHERE id=?", (pid,)).fetchone()
        late = late[0] if late and late[0] != r["thumb"] else None
        c.execute("DELETE FROM photos WHERE id=?", (pid,))
        if r["event_id"]:
            c.execute("UPDATE events SET photo_count=(SELECT COUNT(*) FROM photos WHERE event_id=?"
                      " AND status NOT IN ('missing','archived')) WHERE id=?", (r["event_id"], r["event_id"]))
        drive_rel = lambda p: os.path.relpath(p, lib.drive_root).replace(os.sep, "/")  # noqa: E731
        to_wipe = [r["path"]] + ([drive_rel(thumb_abs)] if has_thumb else []) + ([drive_rel(os.path.join(lib.lib_dir, *late.split("/")))] if late else []) + [drive_rel(p) for p in extras]
        to_wipe += [drive_rel(p) for p in aside] + comps + [drive_rel(p) for p in livephotos.cached_clips(lib, pid)]
        from . import folderlist

        to_wipe += [drive_rel(p) for p in folderlist.files(lib)]  # it names the photo
        c.executemany("INSERT OR IGNORE INTO vault_wipe(path, at) VALUES (?,?)", [(p, now()) for p in to_wipe])
        mark = snapshots.new_mark(c)  # the catalog's spare copies still have this photo's rows
        scrub = [("path", p) for p in had | set(comps)] + [("face", str(i)) for i in face_ids]
        scrub += [("thumb", t) for t in (r["thumb"], late) if t] + ([("stories", "")] if stories else [])
        c.executemany("INSERT OR IGNORE INTO vault_scrub(kind, what) VALUES (?,?)", scrub)
        c.execute("DELETE FROM vault_todo WHERE id=?", (pid,))
    except BaseException:  # it couldn't be noted: the photo stays in the library, and only there
        c.rollback()
        shutil.rmtree(folder, ignore_errors=True)
        raise
    c.commit()  # when this fails nobody knows whether it was saved, and then the file may be wiped later: the locked copy stays
    from . import dupes

    dupes.Deleter.gone += 1  # the list of duplicates leaves it out instead of comparing every photo again (server._after_removals)
    dupes.Deleter.changed += 1
    snapshots.drop(lib, mark)
    for rel in to_wipe:
        if wipe(lib.abs_path(rel)):
            c.execute("DELETE FROM vault_wipe WHERE path=?", (rel,))
    c.commit()
    if tidy:
        finish_tidy(lib)
    return {"entry": entry, "path": r["path"], "size": size}


# --------------------------------------------------------------------------- list, show, put back, delete
def _entry_dirs(lib: Library) -> list[str]:
    d = vault_dir(lib)
    try:
        return sorted(e.name for e in os.scandir(d) if e.is_dir() and len(e.name) == 32)
    except OSError:
        return []


def entry_count(lib: Library, without: set[str] = frozenset()) -> int:
    return len(set(_entry_dirs(lib)) - without - _making)


def meta(lib: Library, key: bytes, entry: str) -> dict:
    if entry in SESSION.metas:
        return SESSION.metas[entry]
    if entry not in _entry_dirs(lib):
        raise VaultError("That hidden photo isn't there any more.")
    m = json.loads(read_sealed(key, os.path.join(vault_dir(lib), entry, "meta"), f"{entry}/meta"))
    SESSION.metas[entry] = m
    return m


def listing(lib: Library, key: bytes, without: set[str] = frozenset()) -> dict:
    """Every hidden photo, newest first, undated last. The page filters and sorts them itself: they are all there.
    `without`: the ones being put back or deleted right now."""
    items, damaged = [], 0
    for e in _entry_dirs(lib):
        if e in without or e in _making:
            continue
        try:
            m = meta(lib, key, e)
        except (VaultError, ValueError, OSError):
            damaged += 1
            continue
        p = m["photo"]
        tags = [t for t in m.get("tags", []) if t.get("status") != "rejected"]
        items.append({"entry": e, "filename": p.get("filename"), "kind": p.get("kind"), "taken_at": p.get("taken_at"),
                      "path": p.get("path"), "size": m.get("size"), "hidden_at": m.get("hidden_at"), "thumb": m.get("thumb"),
                      "width": p.get("width"), "height": p.get("height"), "ext": p.get("ext"),
                      "tags": [t["name"] for t in tags], "tag_groups": [t["grp"] for t in tags]})
    items.sort(key=lambda x: x["taken_at"] or "", reverse=True)
    return {"items": items, "total": len(items), "damaged": damaged}


def part_path(lib: Library, entry: str, part: str) -> str:
    if entry not in _entry_dirs(lib) or part not in ("data", "thumb"):
        raise VaultError("Not found.")
    return os.path.join(vault_dir(lib), entry, part)


def _free_slot(lib: Library, rel: str) -> str:
    if not os.path.exists(lib.abs_path(rel)):
        return rel
    stem, ext = os.path.splitext(rel)
    n = 2
    while os.path.exists(lib.abs_path(f"{stem} ({n}){ext}")):
        n += 1
    return f"{stem} ({n}){ext}"


def _insert(c, table: str, row: dict) -> bool:
    cols = {r[1] for r in c.execute(f'PRAGMA table_info("{table}")')}
    row = {k: v for k, v in row.items() if k in cols}
    for attempt in (row, {k: v for k, v in row.items() if k != "id"}):
        if not attempt:
            return False
        try:
            c.execute(f'INSERT INTO "{table}" ({",".join(attempt)}) VALUES ({",".join("?" * len(attempt))})',
                      list(attempt.values()))
            return True
        except sqlite3.IntegrityError:
            if "id" not in attempt:
                return False
    return False


def put_back(lib: Library, key: bytes, entry: str) -> dict:
    """Unseal a hidden photo to where it was (or beside it, if something took its place) and give it its
    catalog row, tags, faces, stories and history back."""
    from . import lineage

    m = meta(lib, key, entry)
    folder = os.path.join(vault_dir(lib), entry)
    c = lib.conn()
    p = {k: _dec(v) for k, v in m["photo"].items()}
    rel = _free_slot(lib, p["path"])
    dst = lib.abs_path(rel)
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    tmp = dst + ".kinshelf-part"
    sha = hashlib.sha256()
    try:
        with open(tmp, "wb") as f:
            for piece in open_sealed(key, os.path.join(folder, "data"), f"{entry}/data"):
                sha.update(piece)
                f.write(piece)
        if sha.hexdigest() != m["sha256"]:
            raise VaultError("The hidden copy is damaged, so it wasn't put back.")
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    old_id = p["id"]
    try:
        p["path"] = rel
        p["filename"] = rel.rsplit("/", 1)[-1]
        if p.get("thumb") and m.get("thumb"):
            t_abs = os.path.join(lib.lib_dir, *p["thumb"].split("/"))
            if os.path.exists(t_abs):
                p["thumb"] = None  # the next scan makes a new preview
            else:
                os.makedirs(os.path.dirname(t_abs), exist_ok=True)
                with open(t_abs, "wb") as f:
                    f.write(read_sealed(key, os.path.join(folder, "thumb"), f"{entry}/thumb"))
        else:
            p["thumb"] = None
        st = os.stat(dst)
        p["mtime"] = st.st_mtime
        if p.get("event_id") and not c.execute("SELECT 1 FROM events WHERE id=?", (p["event_id"],)).fetchone():
            p["event_id"] = None
        # taken since, also by one that was deleted: what is kept about that one isn't about this photo
        if any(c.execute(f"SELECT 1 FROM {t} WHERE {k}=?", (old_id,)).fetchone() for t, k in (("photos", "id"), ("origins", "photo_id"), ("file_changes", "photo_id"))):
            p["id"] = c.execute(f"SELECT {lineage.NEW_ID}").fetchone()[0]
        cols = {r[1] for r in c.execute("PRAGMA table_info(photos)")}
        row = {k: v for k, v in p.items() if k in cols}
        new_id = c.execute(f'INSERT INTO photos ({",".join(row)}) VALUES ({",".join("?" * len(row))})',
                           list(row.values())).lastrowid
        # the family's own first: two tags may be one since it was hidden (tagkinds.py)
        for t in sorted(m.get("tags", []), key=tagkinds.rank, reverse=True):
            tid = lib.tag_id(t["grp"], t["name"])
            c.execute("INSERT OR IGNORE INTO photo_tags(photo_id, tag_id, source, confidence, status, note, updated_at)"
                      " VALUES (?,?,?,?,?,?,?)", (new_id, tid, t["source"], t["confidence"], t["status"], t["note"], t["updated_at"]))
            if t["grp"] == "People":
                c.execute("INSERT OR IGNORE INTO people(name) VALUES (?)", (t["name"],))
        face_ids_changed = False
        for table, rows in (m.get("tables") or {}).items():
            if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                continue
            if table == "face_quality" and face_ids_changed:
                continue
            for x in rows:
                x = {k: _dec(v) for k, v in x.items()}
                x["photo_id"] = new_id
                if table == "faces" and c.execute("SELECT 1 FROM faces WHERE id=?", (x.get("id"),)).fetchone():
                    face_ids_changed = True
                _insert(c, table, x)
        for s in m.get("stories", []):
            s = dict(s)
            s.pop("id", None)
            s["target_key"] = rel
            _insert(c, "stories", s)
        for x in m.get("companions", []):  # a Live Photo's clip and edit files, named after the photo again
            dst_x = lib.abs_path(livephotos.new_name(x["path"], m["photo"]["path"], rel))
            if not os.path.exists(dst_x):
                os.makedirs(os.path.dirname(dst_x), exist_ok=True)
                with open(dst_x, "wb") as f:
                    for piece in open_sealed(key, os.path.join(folder, x["file"]), f"{entry}/{x['file']}"):
                        f.write(piece)
        for x in m.get("extras", []):
            dst_x = os.path.join(lib.lib_dir, *x["lib_rel"].split("/"))
            if not os.path.exists(dst_x):
                os.makedirs(os.path.dirname(dst_x), exist_ok=True)
                with open(dst_x, "wb") as f:
                    for piece in open_sealed(key, os.path.join(folder, x["file"]), f"{entry}/{x['file']}"):
                        f.write(piece)
        if p.get("event_id"):
            c.execute("UPDATE events SET photo_count=(SELECT COUNT(*) FROM photos WHERE event_id=?"
                      " AND status NOT IN ('missing','archived')) WHERE id=?", (p["event_id"], p["event_id"]))
        c.commit()
    except BaseException:
        c.rollback()
        try:
            os.remove(dst)
        except OSError:
            pass
        raise
    lineage.ensure_schema(c)
    c.execute("INSERT INTO file_changes (photo_id, reason, from_path, to_path, at) VALUES (?,?,?,?,?)",
              (new_id, "unhide", "", rel, now()))
    c.commit()
    if m.get("stories"):
        lib.export_stories()
    shutil.rmtree(folder, ignore_errors=True)
    SESSION.metas.pop(entry, None)
    return {"id": new_id, "path": rel}


def delete_entry(lib: Library, entry: str) -> None:
    """Delete a hidden photo for good (the family confirmed it). It was only ever readable with the key."""
    if entry not in _entry_dirs(lib):
        raise VaultError("That hidden photo isn't there any more.")
    shutil.rmtree(os.path.join(vault_dir(lib), entry))
    SESSION.metas.pop(entry, None)


# --------------------------------------------------------------------------- background job
ACTIONS = {"hide": ("Hiding Photos", "Hid"), "unhide": ("Putting Hidden Photos Back", "Put back"),
           "delete": ("Deleting Hidden Photos", "Deleted")}


class _Batch:
    """One thing the family confirmed: what is hidden, put back or deleted, and how it went."""

    def __init__(self, number: int, action: str, items: list):
        self.number, self.action, self.items = number, action, items
        self.state, self.done, self.bytes, self.errors = "waiting", 0, 0, []

    def status(self) -> dict:
        return {"id": self.number, "action": self.action, "state": self.state, "files": len(self.items), "done": self.done,
                "failed": len(self.errors), "errors": self.errors[:20]}


class VaultJob:
    """Hide, put back or delete for good in the background, one photo at a time, with progress, pause and stop. One of these runs
    at a time (job key "vault"); what is confirmed while it works is added to it (`add`), so nobody waits for the one before.
    `after`: a delete that is at work (dupes.Deleter); this one starts when that is done."""

    _numbers = 0

    def __init__(self, lib: Library, key: bytes, items: list, action: str, after=None):
        self._may(lib, action)
        self.lib = Library(lib.drive_root, lib.lib_dir)
        self.key = key
        self.stop = threading.Event()
        self.by_hand = False  # somebody pressed Stop; when the app closes instead, the rest is offered again (`unfinished`)
        self.ctl = jobs.Job("vault", ACTIONS[action][0], stop=self.stop,
                            busy=lambda: after.ctl.label if after is not None and after.running else "")
        self.batches: list[_Batch] = []
        self.error_id = None
        self._lock = threading.Lock()
        self._over = False
        self.add(lib, items, action)
        self.thread = threading.Thread(target=self._run, daemon=True)

    @staticmethod
    def _may(lib: Library, action: str) -> None:
        if action not in ACTIONS:
            raise ValueError("Unknown action.")
        why = can_change(lib)
        if why:
            raise VaultError(why)

    def start(self) -> "VaultJob":
        jobs.register(self.ctl)
        self.thread.start()
        return self

    def add(self, lib: Library, items: list, action: str) -> int | None:
        """More to do, after what is waiting already. Its number, or None when this one is finishing or was stopped."""
        self._may(lib, action)
        with self._lock:
            if self._over or self.stop.is_set():
                return None
            if action == "hide":  # so that closing the app half way doesn't leave them in the library without a word
                c = lib.conn()
                ensure_schema(c)
                c.executemany("INSERT OR IGNORE INTO vault_todo(id) VALUES (?)", [(int(i),) for i in items])
                c.commit()
            VaultJob._numbers += 1
            b = _Batch(VaultJob._numbers, action, list(items))
            self.batches.append(b)
            self.ctl.total += len(b.items)
            return b.number

    def running(self) -> bool:
        return self.ctl.state in ("working", "paused", "waiting", "stopping")

    def _going(self, *actions) -> set:
        with self._lock:
            return {i for b in self.batches if b.state in ("waiting", "working") and b.action in actions for i in b.items}

    def going(self) -> set[int]:
        """Photos on their way out of the library that may still be in it."""
        return self._going("hide")

    def going_entries(self) -> set[str]:
        """Hidden photos on their way out of the vault that may still be in it."""
        return self._going("unhide", "delete")

    @property
    def result(self) -> dict:
        of = list(self.batches)
        out = {"action": of[-1].action, "done": sum(b.done for b in of), "errors": [e for b in of for e in b.errors],
               "bytes": sum(b.bytes for b in of)}
        if self.error_id:
            out["error_id"] = self.error_id
        return out

    def status(self) -> dict:
        r = self.result
        return {**self.ctl.status(), **r, "errors": r["errors"][:20], "failed": len(r["errors"]), "batches": [b.status() for b in self.batches[-50:]]}

    def _next(self) -> _Batch | None:
        with self._lock:
            b = next((b for b in self.batches if b.state == "waiting"), None)
            if b is not None:
                b.state = "working"
            return b

    def _nothing_more(self) -> bool:
        """Nothing was added while the last things were tidied up: from now on `add` says no."""
        with self._lock:
            self._over = self.stop.is_set() or not any(b.state == "waiting" for b in self.batches)
            return self._over

    def _tidy(self) -> None:
        """What names the photos hidden so far (finish_tidy), once for all of them: the lists of a big library take a second each."""
        c = self.lib.conn()
        if not c.execute("SELECT 1 FROM vault_scrub LIMIT 1").fetchone():
            return
        from . import folderlist

        self.ctl.note = "Finishing up"
        try:
            finish_tidy(self.lib)
            clean_catalog(self.lib)
            folderlist.refresh(self.lib)
        except Exception as e:  # noqa: BLE001 - they are hidden; the rest is done when the library opens again
            c.rollback()
            diag.record("Tidying up after hiding photos", e)
        finally:
            self.ctl.note = ""

    def _one(self, b: _Batch, item) -> str:
        if b.action == "hide":
            b.bytes += hide_one(self.lib, self.key, int(item), tidy=False)["size"]
            return ""
        if b.action == "unhide":
            return put_back(self.lib, self.key, str(item))["path"].rsplit("/", 1)[-1]
        delete_entry(self.lib, str(item))
        return ""

    def _work(self, b: _Batch) -> None:
        self.ctl.label, self.ctl.detail = ACTIONS[b.action][0], ""
        tidied = time.monotonic()
        for item in b.items:
            if self.ctl.paused or time.monotonic() - tidied > TIDY_EVERY:  # nothing names them while it rests, for however long
                self._tidy()
                tidied = time.monotonic()
            if not self.ctl.checkpoint():
                return
            name = ""
            try:
                name = self._one(b, item)
                b.done += 1
            except (VaultError, OSError) as e:
                b.errors.append({"item": item, "error": diag.plain(e)})
            self.ctl.progress(self.ctl.done + 1, detail=name)

    def _forget_todo(self, b: _Batch) -> None:
        if b.action == "hide" and (self.by_hand or not self.stop.is_set()):
            c = self.lib.conn()
            c.executemany("DELETE FROM vault_todo WHERE id=?", [(int(i),) for i in b.items])
            c.commit()

    def _run(self) -> None:
        state = "done"
        try:
            ensure_schema(self.lib.conn())
            self.ctl.checkpoint()  # a delete that is still at work goes first
            while True:
                while not self.stop.is_set() and (b := self._next()):
                    try:
                        self._work(b)
                        how = "stopped" if self.stop.is_set() and b.done + len(b.errors) < len(b.items) else "done"
                    except Exception as e:  # noqa: BLE001 - the next ones may still work
                        self.lib.conn().rollback()
                        self.error_id = diag.record(ACTIONS[b.action][0], e)
                        b.errors.append({"item": None, "error": diag.plain(e)})
                        how = state = "failed"
                    self._forget_todo(b)
                    b.state = how
                self._tidy()
                if self._nothing_more():
                    break
            for b in self.batches:
                if b.state == "waiting":
                    self._forget_todo(b)
        except Exception as e:  # noqa: BLE001
            self.error_id = diag.record(ACTIONS[self.batches[-1].action][0], e)
            state = "failed"
        finally:
            self.key = b""
            with self._lock:
                self._over = True
                for b in self.batches:
                    if b.state in ("waiting", "working"):
                        b.state = "stopped" if state == "done" else "failed"
            if self.stop.is_set():
                state = "stopped"
            of = [(ACTIONS[a][1], sum(b.done for b in self.batches if b.action == a)) for a in ACTIONS if any(b.action == a for b in self.batches)]
            self.ctl.finish(state, ". ".join(f"{did} {n:,}" for did, n in of))
            self.lib.close()


def unfinished(lib: Library) -> list[int]:
    """Photos somebody asked to hide that are still in the library, because the app closed first."""
    c = lib.conn()
    ensure_schema(c)
    return [r[0] for r in c.execute("SELECT t.id FROM vault_todo t JOIN photos p ON p.id=t.id WHERE p.status!='missing' ORDER BY t.id")]


def leave_unfinished(lib: Library) -> None:
    c = lib.conn()
    ensure_schema(c)
    c.execute("DELETE FROM vault_todo")
    c.commit()

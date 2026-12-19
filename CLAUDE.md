# Notes for Claude

This repo is public. Never commit photos, catalogs, thumbnails, real family names, birth dates or
place names from the family's library. Test data comes from `tests/sample_drive.py` only.

## Layout

* `familyphotos/` Python package (stdlib HTTP server + Pillow). No web framework, no JS build step.
  * `drives.py` drive listing (Windows via ctypes; `FAMILYPHOTOS_ROOTS` for tests)
  * `catalog.py` library folder, SQLite schema, tag helpers
  * `scanner.py` read-only scan, thumbnails, event grouping
  * `metadata.py` EXIF / XMP / MP4 dates, GPS, existing keywords
  * `search.py` plain-English query → chips → SQL
  * `claude_tags.py` work list out, tag files in, known places, review queue
  * `updater.py` in-app updates from GitHub releases (download, verify, swap exe, restart)
  * `posters.py` background video previews for videos scanned without ffmpeg
  * `dupes.py` exact and look-alike duplicates; delete = move to `_PhotoLibrary/Deleted` (restorable)
  * `blur.py` sharpness score from each preview, Blurry tab and filter; "it's fine" marks (`photos.blur_ok`)
  * `server.py` JSON API + static files; `web/` the single-page UI
* `docs/claude-tags-format.md` the contract for nightly tagging runs.

## Rules

* The scan must never write to anything outside the library folder.
* Anything a family member set (`photo_tags.source = 'user'`, `events.status = 'confirmed'`,
  `photos.date_source = 'user'`) must never be overwritten by a scan or by Claude.
* File moves/renames are never done by the app directly: write a plan to `_PhotoLibrary/plans/`
  and apply it with a script that asks first and writes an undo file.
  The one exception (asked for by the family): deleting from the app after a confirmation. It only moves
  the file into `_PhotoLibrary/Deleted/` on the same drive and can be restored; emptying that folder
  needs a second confirmation (typing DELETE).
* Fixed dates are saved in the catalog (`date_source = 'user'`); the app doesn't write into photo files.
* Run `python -m pytest -q` before every commit.

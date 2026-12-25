# Performance plan

External USB hard drives are fast at reading one big file and slow at reading thousands of small
ones (each needs a seek of about 10 ms). A photo grid shows hundreds of thumbnails at once, so the
slowness is in the disk, not in the database. On a 46,000-photo test catalog every query
(year filter, tags, search, sidebar counts) takes 15–90 ms on its own.

## Done in 0.3.1

| Change | Why it helps |
| --- | --- |
| **Thumbnail cache on the computer.** Thumbnails are copied to `%LOCALAPPDATA%\FamilyPhotos\thumb-cache` the first time they're shown, and a background copier fills in the rest (newest first, paused between files, stops if the computer has less than 5 GB free). | After the first pass every thumbnail comes from the internal SSD. The drive still holds the real copy, and the cache can be deleted at any time. |
| **Browser caches thumbnails for a week** (`immutable`) | Going back to a year you already looked at doesn't touch the disk at all. |
| **Year filters use the date index** (a range instead of `substr`) | Picking a year or a decade no longer reads every row. |
| **SQLite: 64 MB page cache, memory-mapped reads, temp in memory** | Fewer trips to the drive for the catalog itself. |
| **Grid only adds new pages** instead of redrawing everything, the first page is smaller (120), and selection just toggles CSS | Scrolling and selecting stay smooth with thousands of photos loaded. |
| **Out-of-date answers are dropped** | Clicking several years quickly shows the last one you clicked, not whichever answer arrived last. |
| `content-visibility: auto` on grid cells | The browser skips painting off-screen thumbnails. |

## Done in 0.4.0

| Change | Why it helps |
| --- | --- |
| **Grid tiles packed into one file.** 256 px tiles (about a quarter of the bytes of a 512 px preview) live in `_PhotoLibrary/tiles.sqlite`. Scans write them as they go, and older libraries get backfilled in the background. | The grid reads from a single file, with no per-file lookups on the drive. |
| **A tile cache on this computer** is now one SQLite file per library, `%LOCALAPPDATA%\FamilyPhotos\thumb-cache\<id>.sqlite`, filled newest-first in the background. | After the first pass the grid never touches the external drive. |
| **Answers are kept in memory** for photo pages and sidebar counts, and dropped as soon as anything in the catalog changes. | Going back to a year or search you already used comes back right away. |

The 512 px previews stay as separate files in `thumbs/`, because the viewer and AI tagging runs open them directly.

## Imports from a phone

Measured with `tools/bench_phone_import.py --photos <folder of HEICs>`, a made-up USB disk and a 40 MB/s Wi-Fi, 4 cores, 999 photos of 2.7 MB:
in the library after 7 min 29 s before (2.35.1), after 3 min 26 s with the two changes below. Saving them took 1 min 38 s both times.

* Previews are made while photos arrive (`ahead.py`), and there is no processor limit by default.
* What a real import waited for is on its finish screen and in Report a problem (`importclock.py`). Look there first: LocalSend
  sends two files at once, whatever the app does.
* Next: decode a photo once for its preview and its faces (the preview step can keep a 1280 px copy; it must be wiped with a
  hidden photo), check files in groups so a disk's head moves less, write the undo lines of a sort in groups.

## Next steps, in order of expected payoff

1. **Keep a local copy of `catalog.sqlite`.** Read from the copy on this computer and write changes
   to both. This only matters on a cold start. The OS cache already covers repeat reads.
2. **Precompute the sidebar counts** (years, tags, cameras) after each scan or import, and only run
   live counts when a search or filter is active.
3. **A virtual grid for "everything"**, which only creates cells for the rows on screen, plus a
   year/month scrubber to jump straight to 1994.
4. **Disk-contention notice.** When a scan or another tool (such as a video probe) is reading the
   same drive, show a small "drive busy" banner. Two programs reading one hard drive at once are
   each much slower than either alone.
5. **Timing log.** Add `?debug=1`, which shows how long each request took and whether thumbnails
   came from the cache or the drive, so we can measure on the real library.

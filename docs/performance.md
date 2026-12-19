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

## Next steps, in order of expected payoff

1. **Pack the thumbnails into one file** (`thumbs.sqlite`, rows of JPEG bytes keyed by photo id) in
   place of 46,000 separate files. That means one big sequential file for the drive, faster scans
   (no file creation per photo), and copying a library to a new drive goes much faster. The current
   folder can be migrated on open.
2. **Smaller grid thumbnails.** Make 256 px (~12 KB) tiles for the grid and keep 512 px for the
   viewer. That's about a quarter of the bytes per screen.
3. **Keep a local copy of `catalog.sqlite`.** Read from the copy on this computer and write changes
   to both. This only matters on a cold start. The OS cache already covers repeat reads.
4. **Precompute the sidebar counts** (years, tags, cameras) after each scan or import, and only run
   live counts when a search or filter is active.
5. **A virtual grid for "everything"**, which only creates cells for the rows on screen, plus a
   year/month scrubber to jump straight to 1994.
6. **Disk-contention notice.** When a scan or another tool (such as a video probe) is reading the
   same drive, show a small "drive busy" banner. Two programs reading one hard drive at once are
   each much slower than either alone.
7. **Timing log.** Add `?debug=1`, which shows how long each request took and whether thumbnails
   came from the cache or the drive, so we can measure on the real library.

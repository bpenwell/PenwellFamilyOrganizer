# What's new in Family Photos

Each version starts with a short summary, most important change first.

## 1.5.0 — 2026-12-19

A new Blurry tab finds photos that are out of focus or shaken, blurriest first, and can make an AI-sharpened copy of any of them. The copy is saved as a new file next to the original, says "Edited with AI" in its bottom-right corner, and the original is never changed. You can also crop a photo by hand from the viewer, for example to cut the white border off a scanned print, after checking the before and after.

- Sharpening uses Real-ESRGAN, a free AI tool that runs on this computer's graphics card. The app downloads it once (about 45 MB) when you first ask, and photos are never uploaded. Faces aren't "restored", so people keep looking like themselves.
- "Compare" in the viewer shows the original and the sharpened copy side by side. Sharpened copies keep the original's date, event and tags.
- "Blurry" is also a filter in the Photos sidebar, you can type "blurry" or "out of focus" in search, and the viewer says when a photo looks blurry. Marking a photo as fine is kept, even after a rescan.
- Cropping keeps the photo's dates, camera details and GPS, copies the original to _PhotoLibrary\backups first, and "Put the original back" in the viewer undoes it. The original's name and fingerprint are recorded so it can be matched to the untouched copy on a master drive later.

## 1.2.0 — 2026-12-19

Search no longer changes what you type: a name like "Rodney" is searched as typed instead of being swapped for a similar name like "Sydney". When a search finds nothing, the app suggests a correction with how many photos it would find, and you click it if it's right. Updating now always installs the newest version, even if the update card was showing an older one.

- Typo suggestions only come from names and tags that start with the same letter.
- The app checks for new versions every 10 minutes instead of every hour.

## 1.0.1 — 2026-12-19

Clearing a filter is now reliable. Before, on a slow drive the sidebar kept showing the old selection while new results loaded, and clicking it again switched the filter back on. Now the sidebar updates the moment you click, the old photos dim until the new ones arrive, and every active filter shows as a chip with an × to remove it.

- If the drive is busy and a page of photos fails to load, the app tries again by itself instead of leaving the old results up.
- New automatic browser tests cover choosing and clearing years, types and tags, double clicks, a slow drive, Back/Forward and refresh.

## 1.0.0 — 2026-12-19

Dates you fix in the app can now be written into the photo files themselves, including the file name when it holds the wrong date, with a preview, backups and a one-click undo. Duplicates are now matched on the picture itself, so a copy is still found after its date, name or folder changes. The start screen shows only your photo libraries, with other drives one click away. And this "What's new" list now lives inside the app.

- **Write fixed dates into files** (Library tab): previews every change, writes the date field of JPEG photos without re-saving the picture, renames files whose names hold a date, keeps backups and an undo file.
- **Duplicates survive changes**: copies stay linked after a date write, a rename or a move to another folder, inside or outside the app.
- **Start screen**: photo libraries first, with the one you opened last clearly marked; drives that aren't scanned are under "Show other drives".
- **What's new**: summaries and full notes for each version, shown in the app before and after you update.
- A date set by a family member is never replaced by a date read from the file.

## 0.8.0 — 2026-12-19

A tidy-up for tags from Claude's first tagging runs, which used older rules. It removes remark-style keywords such as "low value", splits joined settings like "home; school", and takes unsure event names off each photo so they stop filling Review. You preview it in the Library tab and it only runs when you click.

- New Claude results follow the same rules automatically.
- Family-set tags are never touched.

## 0.7.0 — 2026-12-19

A Duplicates tab finds exact copies and look-alikes (resized or re-saved copies) and lets you delete the extras safely. Deleted files go to a Deleted folder on the same drive and can be restored; emptying it asks twice. A "Wrong date?" link in the viewer fixes a date with one click by copying it from a matching photo.

- Tags, stories and dates move to the copy you keep.
- Duplicate sets with mixed dates can all take the kept photo's date.

## 0.6.0 — 2026-12-19

The app can now update itself: a card offers each new version, and "Update and restart" downloads, checks and installs it. The browser's Back button now moves around inside the app, and refreshing keeps your place. Every video gets a thumbnail, because ffmpeg now ships inside the app.

- Older videos get thumbnails in the background after you open the drive.

## 0.5.0 — 2026-12-19

The Review tab was redesigned with clear Keep and Remove buttons, a live count and each photo's other tags. The Organize switch is gone, events no longer mix years, and names and tags forgive typos.

- The viewer's close button sits at the top right; the duplicate path line is gone.
- A memory check found no leak.

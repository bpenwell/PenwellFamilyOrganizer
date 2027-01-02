# Notes for Claude

The app is called **Hand-Down Drive** (it was *Kinshelf* in 2.0 to 2.8 and *Family Photos* up to 1.9). Keep the internal names (`familyphotos`
package, `kinshelf_web`, `KINSHELF_*`, the licence and vault key labels, `FAMILYPHOTOS_*`, `%LOCALAPPDATA%\FamilyPhotos`, the `FamilyPhotos/` server header) so old installs keep working.
Releases must carry exactly one `.exe`, `HandDownDrive.exe` (copies from before a rename take the first one they find), beside `HandDownDrive-linux.AppImage`,
`HandDownDrive-mac-apple.dmg` and `HandDownDrive-mac-intel.dmg`; each copy of the app takes its own (`updater.pick_asset`).

This repo is public. Never commit photos, catalogs, thumbnails, real family names, birth dates or
place names from the family's library. Test data comes from `tests/sample_drive.py` only.

## Start here

* **What it is:** an app for Windows, Mac and Linux that turns the drive with a family's photos into an album (the free Viewer; a one-time key to add and change things),
  sold at handdowndrive.com. Sales have been open since December 24, 2026.
* **What comes first now:** orders on the website. When choosing between tasks, take the one that helps a visitor get to a paid, working key.
  [docs/business.md](docs/business.md) has the path from visit to key, what each step is counted by, and which file changes it. Read it before any
  website, pricing, checkout, email or launch work.
* **The goal, sales numbers and launch plans are private** and never go in this repo, its issues or pull requests. In the owner's Claude project they are in
  `/mnt/project-files/business/orders-goal.md` (read it first when it's there); the plans are in the private repo `HandDownDrive-Plans`.
  Who we build for, and what we only guess about them, is beside it in `target-customer.md`: read it before changing what a visitor or a new user sees. The ad tests are in `ad-test-plan.md`.
* **Shipping:** a merge to `main` is a release. App changes with a `changes/` file publish a new version by themselves; `website/` and `infra/` changes
  deploy the live shop by themselves in about 5 minutes. A merge never waits for the Mac checks (the owner asked for this): Windows and Linux passing is enough. A Mac check that failed still gets fixed. Open work is in the GitHub issues, `P0` to `P3`; `needs owner` waits for the owner.

## Layout

* `familyphotos/` Python package (stdlib HTTP server + Pillow). No web framework, no JS build step.
  * `platforms.py` what differs between Windows, Mac and Linux: which download is ours (`app_file`, `asset_ending`), what's running (`running_app`: the exe,
    the .app or the AppImage), a drive's id and disk, `to_drive` instead of `os.fsync`. Ask it, never `sys.platform` for something new; words that differ by system too (`status.os` on the page)
  * `drives.py` drive listing (Windows via ctypes, /Volumes on a Mac, /media, /run/media and /mnt on Linux, and the home folder; `FAMILYPHOTOS_ROOTS` for tests)
  * `desktop.py` the app's window: WebView2 on Windows, WKWebView on a Mac, on Linux a Chrome-like browser as an app window or else a tab (`IN_BROWSER`, then Manage offers Quit)
  * `catalog.py` library folder, SQLite schema, tag helpers
  * `scanner.py` read-only scan, thumbnails, event grouping; a scan cut short is kept in meta `scan_unfinished` and goes on when the drive opens
    (`server.carry_on_looking`), unless somebody pressed Stop (then the list of years offers "Read the rest"); `picked_folders` (meta `scan_folders`: folders to take and to skip) is kept to by later scans; `"Include documents" is off until it's ticked (`wants_documents`; the family asked for this), and documents already in the library stay; `move_to_event` moves photos the family picked to another or a new event (confirmed, never renamed by the AI)
  * `reading.py` how many photos the scan reads from the drive at once: whole files, one after the other on a spinning disk (`drives.spins`), measured
    while it runs; the work on them goes on every core. `tools/bench_first_read.py` times it on a made-up disk
    a file the drive didn't give (`drives.is_trouble`) or that memory ran out on is tried again and never saved as damaged; five in a row end the scan
    (`DriveTrouble`), which goes on when the drive opens again
  * `crashwatch.py` did the computer crash while the app was at work (`running.json`, Windows' own log)? Then `jobs.careful` for three days, until somebody picks a
    speed; the stop code is in Report problem. `note_faults`: where every thread was when a fault in a bundled part (OpenCV, PDFium) ended the app
  * `metadata.py` EXIF / XMP / MP4 dates, GPS, existing keywords
  * `search.py` plain-English query → chips → SQL; "quoted words" are an exact phrase (`catalog.has_phrase`, whole words)
    a word that is a tag is still looked for everywhere (`_said`, `catalog.says`): never narrow it to the tag it matched (the family asked for this); names and short words
    count elsewhere only as whole words. What it was is told afterwards (`_found`, "Found in" under the box). The People page's links use the filter `person`, so their counts stay exact
  * `tagkinds.py` the kinds of tag (`KINDS`): Events is what was going on, Activities what people are doing. Occasions became Events: `kind()` renames it on every way in
    (`Library.tag_id`), `fold_old_kinds` joins old ones each time a catalog is opened (an older app on the same drive can add them again). Never write a kind that isn't in `KINDS`
  * `claude_tags.py` work list out, tag files in, known places, review queue (live photos only; `tag_undo` lets a removal be put back; `rename_suggestion` renames a suggestion for many photos, undone with `rename_undo`)
  * `ai_tags.py` Manage › AI tags (docs/ai-tags.md): the way in settings.json `ai_tags` (`cloud` Hand-Down Drive cloud via
    the website's `POST /api/tag` with the product key, first on the page; `own_key` a pasted Anthropic API key (never on the drive) and `files`
    an outside agent, under "Other ways"). Always one event first (`try_one`: its answer is only shown, kept in memory, and saved by `try_done`), and nothing starts the rest
    before one was kept (`checked`; the family asked for this). Then the `AITagger` job (small events together for the cloud, one at a time with an own key; answers written to
    `claude-tags/ai-*.json` and imported with `claude_tags.import_batch`, resumable via `answered_event_ids`, live
    photos only), consent before the first request (`CONSENT`: a new name there asks again when more leaves); `web/aitags.js` the panel
  * `agent_prompt.py` the `files` way: one prompt to copy that says everything (the family asked for this), and how far the agent is (`status`, asked every 10 seconds by the page)
  * `ai_prompt.py` the AI tags prompt, structured-output schema, Messages API call (stdlib) and answer → tag file;
    an identical copy is `website/backend/kinshelf_web/ai_prompt.py` (a test keeps them the same)
  * `faces.py` face finding (OpenCV YuNet + SFace), look-alike groups, naming and matching; resumes after restart (`meta.faces_state`);
    starts by itself after a scan or import, the first time too, but last: `server.AfterPhotos` compares for duplicates and look-alikes first, then blurry (the family asked for this order)
    never before somebody said yes (`agreed`, meta `faces_answer`): asked once on the home page (`faceQuestion` in people.js) and by "Find family and friends"; a library with faces already isn't asked.
    an unsure face (below `SURE_FACE`) gets a second look (`Engine.clearness`, `faces.clear`; docs/not-a-face.md): below `NOT_A_FACE` it is left out, below `CLEAR` it is only
    ever a question and teaches nothing. Ones from older versions get it by themselves (`_look_again`), never one named by hand. "Not a face" is `ignore`, Undo `not_ignored`
    `delete_all` ("Delete all face data", People › Options, free without a key) wipes the face codes, small pictures, spare and damaged catalogs; names given by hand stay as tags
    people only in the background (`background_flags`: size beside the biggest face, edge, unclear; `faces.background`, reworked when `BG_RULE` changes) get no
    group and no guess unless `set_show_background`; a "no" also rules out look-alikes of that face (`_ruled_out`) and ends the guessing on it
    strangers (`set_stranger`, `status='stranger'`): somebody nobody needs to name. Out of every list, count and question that says `status='ok'`; `match` is empty when somebody said it, and only those are
    compared with: each check sets the same stranger aside in other photos (`STRANGER_SIM`, never a face as much like somebody named, or while a name on the photo waits for its face), and takes it back when the
    stranger was undone. `familiar` keeps one that was brought back from being set aside again. Whoever is a stranger to a relative stays open here (`merge.py`)
    a photo without a clear face is looked at turned too (docs/sideways-faces.md): boxes are in the photo as it is, `turns` puts a face upright; `photo_faces` gives them as shown
    naming is group-first (the family asked for it): `name_group` confirms the faces that were on screen and the rest that clearly belong, remembers the ones clicked away, and leaves the
    doubtful ones to the matching; `_trusted` keeps a wrongly confirmed face from teaching it; `_settle_groups` moves corrected faces to the right group after each check (`cluster_all` takes half a minute, so never per change)
    somebody tagged on a photo without a face there gets "Find face" (`without_face`, `look_closer`, `add_face`; `findFace` in people.js): a closer look that only asks, or a box they draw. Such a face
    (`faces.by_hand`) stays when faces are looked for again, and moves along when the file is cropped or turned (`file_cropped`, `file_turned`)
  * `pets.py` People › Pets (docs/pets.md): dogs and cats found (NanoDet, then YOLOX), told apart and named like faces, tag group `Pets` (source `pet`), never
    People. Off until asked for (`meta.pets_state`), models downloaded once, the job waits for every other one; the small pictures are in the table
    itself, so hiding and copies take them along; `web/pets.js` (also the pets beside an open photo: `viewerPets`). Every find gets two closer looks (`_sure`): hair, faces in a crowd
    and ultrasounds look like pets from afar. Raising `LOOK` has every photo looked at again by itself; what the family said stays
    "Which pets to list": in a long list Automatic shows pets and groups in 5 or more photos (`least`; the family asked for this), 10 on the People page
  * `printed.py` dates printed on the picture (docs/printed-dates.md): two text readers (PP-OCRv6, downloaded once) read them on this computer. Only a suggestion, in
    `printed_dates`: Fix the date offers it for the open photo, Manage › Dates lists them (`accept` makes an ordinary fixed date, with undo). The job looks only at photos
    without a sure date, off until asked for (`meta.printed_state`), then new photos by themselves, waiting for every other job; `web/printed.js`
  * `tooearly.py` photos dated before a confirmed person in them was born: the first list on Manage › Dates (`web/tooearly.js`), each with a better date where there is one (printed on it, a copy,
    the photos beside it, its first folder). `who` is asked wherever a date is offered (Fix the date, printed dates, AI tags), so none is from before somebody's birth
  * `filedates.py` "Dates inside your photos and videos", the first panel on Manage › Dates (`web/filedates.js`): `Check` reads every file whose date isn't from its own file (`metadata.read_metadata`'s
    `embedded`: date, source, doubt) and offers what it says; `use` and `undo` keep the old date in `file_dates`. The date in the file goes before folder names (the family asked for this); one that may be the day of
    a scan or an edit is only offered unticked, unless the photo came from a phone. Never over a date set by hand. Raise `VERSION` when metadata.py learns to read more
  * `tapedates.py` printed dates in home videos: ffmpeg gives a still for every other second, `days` turns the reads into the days on the tape and where each starts (`printed_dates.spans`,
    listed on the video's page). Part of `PrintedJob`, after the photos; `ask` puts the video somebody has open first
    `Engine` reads a blank line of the widest size first: with a narrow one first, OpenCV 5.1 ends the whole app on Windows at the next wide one
  * the People page is called "Family and friends" on every screen (the family asked for this; its button is "Find family and friends"). "Face" and "people" are not words for the page: "face" only where privacy needs it
    (the permission question, what is saved, deleting it; docs/wording.md). In the code, the library and folder names made by a sort (`With people`) it is still People; `groupName` in app.js shows the tag group
  * `people.py` one name per person: split "A and B", merge, delete, tidy-up suggestions; details (relation, known from,
    location, work/school, description), `person_links` between people, and the People map (`graph`)
  * `circles.py` who stands together on the People map (`web/peoplemap.js`): links somebody entered hold tightest (the family asked for this), a couple with their children is a home, and a child
    with a family has a home of its own near the parents' one; everybody else by the photos they share, measured against how many each is in. `bonds` says how close every two groups are.
    The map is one connected drawing (the family asked for it: 2D, no cards in rows, no dots): every group an island of its own color, and the room between two islands follows from `close`,
    so near and far mean something. Everybody with a name is on it, a bigger picture for more photos. No graph library
  * `diag.py` error ids with stack traces, "Report problem" details (was Copy diagnostics), watches every catalog save (who holds the
    write lock, saves over 2 s logged), finds other copies of the app still running
  * `licensing.py` product keys (docs/licensing.md): offline Ed25519 check of website keys, key in settings.json and on
    the drive (`_PhotoLibrary/product-key.json`, left out of handed-down copies), asked for when the app opens, the free Viewer
    lock (every POST not in `FREE_POSTS` answers 402, apart from naming the first `FREE_NAMES` people), admin override `auto` (unlocked while `KEYS_REQUIRED` is False) / `off` / `on` (from source only); `web/licence.js` Manage › Product key, and without one the Unlock everything page; work the app starts by itself asks `unlocked_for(lib)`; `count_computer` tells the website which computers use a key (2 each, any drives; no answer never locks)
  * `account.py` signing in with an email when the app opens, once on each computer, for everybody (the family asked for this; docs/licensing.md): `web/account.js` the page, the website's `accounts.py` and
    `/signin` the link. A working key counts as signed in, and trouble with the website or the email never keeps anybody from their photos (`reach`). Only the page waits: never refuse a request for it
  * `onecopy.py` one copy of the app at a time and one for each library: `claim`/`let_go` (a named mutex on Windows, a lock in the temp folder elsewhere, nothing on the
    drive), taken before the app starts and in `_open_library`; a second start brings the first forward (`first_copy`)
  * `progress.py` Manage › Progress (`web/progress.js`, "See your progress" on the Next up card): first `story`, at the start + added - removed = now (the family asked for the original number up front; it must always add up,
    so all four come from the same rows), then who can be found now, what was done, counted from what the catalog keeps anyway, so work from before it existed counts, and a bar for each year.
    Done and left are never one fraction or a percentage (the family asked for this). `progress_marks` keeps the start and every import, never a total of the library (it would tell that a photo was hidden); a copy handed down begins its own.
    "Mark done" (meta `progress_enough`) finishes a step: `stepTodo` in manage.js, not `stepLeft`, is what is still offered
    Each part of the page comes in by itself, never held up by the slowest one. The counts read `progress.INDEXES`, never a whole table: a hard disk needs half a minute for that
  * `ready.py` reads the catalog ahead once when a drive opens and keeps the numbers for Progress counted, lightly (the family asked for this): one thread that gives way, rests 50 times as long
    as the last count took, and looks only when something was saved. Nothing it counts is written down
  * `updater.py` in-app updates from GitHub releases (download, verify, swap exe, restart); when the newest one has no file for this computer (Macs), the newest that does is offered,
    never one above "latest" or a pre-release: that is how a bad one is taken back
  * `portable.py` the app carried on the photo drive (docs/run-from-drive.md): `home_drive` (the exe's own drive, opened
    at start by `server.open_home_drive`), Manage › App on drive (`copy_to_drive`, `_PhotoLibrary/app.json`),
    `preload` (a copy on a USB drive imports everything at start); `server.drive_gone`/`reconnect_drive` reopen a
    library whose drive came back under another letter
  * `desktopicon.py` Manage › Desktop icon, also offered under the list of drives (`desktopOffer` in app.js) until it's there or "No thanks": an icon on this
    computer's desktop, for a copy of the app in `%LOCALAPPDATA%\Programs` when it runs from a USB drive or Downloads. No setup program, on purpose (docs/run-from-drive.md)
  * `posters.py` background video previews for videos scanned without ffmpeg
  * `clone.py` Manage › Copy drive: the library on another drive for family: what the catalog knows (`make_plan`), its
    sidecars and the app; other folders are measured (`Survey`) and go only when ticked, system folders never (this drive only read,
    nothing overwritten, hidden photos never go, resumable: `clone-files.txt` lists what the copy wrote and each file's fingerprint), then `_check_copy` reads every file
    back whole and compares; `left` names what stays behind (unticked, closed and never-scanned folders); `finish_without` accepts files that can't be read;
    The copy goes to the top of the drive or into a folder there (`into`; `in_folder` in library.json): `drives.folder_libraries` lists such a folder like a drive of its own, and a scan of the drive around it leaves it out.
    The page never waits for the `Survey`: what it finds comes in when it's ready (the family asked for this)
    What was said in the videos and the pets go along unless unticked (`KEEPABLE`, `kept_back` in library.json, so updates keep to it; `_keep_back` wipes them; the family asked for this). Neither goes into a shared people file
    A copy tells nothing about photos that aren't on it, deleted ones too (`_forget_gone`, `_forget_people`, `_tag_files`; `tests/test_clone_privacy.py` looks for leaks): a new table that
    names a photo, person, pet or place belongs there
    `library.json` `name`/`note` greet whoever opens it (`homeNotes` in home.js); `web/clone.js`
  * `clone_update.py` the same page, for a copy made earlier: what's new since goes onto it (`whats_new`, `Updater`, a `clone.Cloner`), and what they did there
    stays (`carry` compares here, there and the day of the copy). `update_wrote` on the copy says what an update brought; whatever else was set there since the copy was made is theirs through every update (`set_there`). Only adds files; folders private here or left out there stay out; a folder that joined here since
    joins there for the new photos only. `library.json` `updated_at` moves on when nothing is missing
  * `merge.py` Manage › Names and tags: another drive's names, faces, tags, events, dates, stories and speech to text on the photos both have
    (matched by fingerprint; a copy cleared out here counts as the photo it was cleared out for, `_cleared_out`; a smaller or re-saved copy by its look, never a guess between burst shots, `_resized`). The other drive is only read, through a copy of its catalog on this computer (`Source`); nothing set by hand here is replaced;
    `people_plan` asks when a name may be someone else ("Dad"); every change is saved together with its undo row (`merge_undo`, goes with its photo), so it can be
    stopped, cut off and undone. Where both said something else by hand, this drive's stays and `merge_differs` keeps the other for "Compare them" (`differences`, `settle_difference`). Only photos `something_to_add` finds are gone through (keep it in step with what `_Writer.photo` brings). What was said in the videos and pets' names can be left out (`keep`). "How they're related" stays behind: that depends on whose drive it is. `web/merge.js`; an import from such a drive offers it (`mergeOffer`)
  * `sharefile.py` Family and friends › Share names and Open shared names (`web/sharepeople.js`): a locked file (code shown once) the family emails itself, or the website emails
    to people on the same family plan (`send`, `relatives`; `POST /api/shares/send`: passed on, never kept, and never with its code), which also passes on "Mia shared 12 people with you" (`tell`, `waiting`; `POST /api/shares`). Names set by hand, up to 8 face pictures each and photo fingerprints, never face codes, file names or dates.
    Only from photos in Family folders (`_by_hand`), no documents. Birthdays, nicknames and links only when ticked (`_details`). A name that came from a relative (`_from_others`) starts unticked. Opening checks every value and makes a small library of it (`Shared`, a
    `merge.Source`), so Names and tags brings it in with the same questions and undo. The receiver's app measures the pictures (`person_refs`), only after a yes to faces, and
    uses them only for people with fewer than `faces.OWN_ENOUGH` faces named there; where it knows somebody well, another name goes to "Compare them" (`careful`)
  * `ownfolders.py` Manage › Folders › Your folders (`web/folders.js`, the tool key is `labels`; it was Family folders): the drive's folders like in File Explorer, what each
    one is for (labels: Family, Property, Work or one's own; a folder can have several, and the ones inside follow it), and photos moved into a folder by hand ("Move to folder…" in Photos,
    an open photo, look-alikes, Similar and a sort's preview). A photo has the label of the folder it's in: ask `Places` (`goes`, `own`), never the path. Copy drive, its update and Check copy take
    only the ticked labels, and nothing on the copy may name what stayed (`clone._forget_labels`; `tests/test_clone_labels.py` looks for leaks): a new table that names a photo, person or place goes there too.
    Sorting leaves folders of one's own and photos put somewhere by hand alone. The page never waits for a count or a label (the family asked for this).
    Picking a label only says what a folder is for (the family asked for this): one that is private or left out stays so, one nobody said anything about joins and is read in the background,
    and one that is in the library already isn't read again (`server.label_folder`). A folder that joins during a scan is read after it (`_read_later`, meta `folders_next`).
    A move by hand is a `Reorganizer` run (`server._move_by_hand`); `to_place` holds photos until their files have followed, and `_finish_moves` ends one that was cut off
  * `labels.py` which folders are in the library at all (private, left out, added; `web/labels.js` goes through them), at any depth. Family = in the library
    (`scanner.picked_folders`); work, private and unlabelled folders aren't in the catalog at all, so no reader has to leave them out. Private is
    never offered for a scan or copy (`private_check`, `left_out`); every scan's `skip` comes from `left_out`. `leave` takes photos out with
    their tiles and work-list lines; `clone._forget_left` keeps every word about them out of a copy.
    `outside(lib)` is asked by everything that changes a file; `open_for_sorting` ticks a folder the app sorts into and keeps what was there out (`kept_out`).
    `goThrough` (labels.js) asks folder by folder (`to_check`, `peek` read the drive, `hold_back` first takes the unanswered ones out); the yeses are scanned together at the end
  * `foldertree.py` the folder list of Refresh and Import › From drive (`folderTree` in app.js), read ahead by a thread while the list is open
    (folders on screen first, `/api/folders/ahead`); a folder's count is everything in it, however deep. In Refresh a folder with photos in the
    library is ticked and locked: nothing leaves the library there, only in Your folders (the family asked for this)
  * `oldfolders.py` Manage › Original folders (`web/original.js`): every folder as it was first seen, from `lineage.origins`, with the kept photo
    standing in for a deleted copy and `also in` folders of other drives; read-only, cached per catalog change
  * `folderlist.py` the first folders as web pages on the drive (`_PhotoLibrary/Original folders/`), for a computer without the app: made when asked, again after each sort (`refresh`),
    wiped when a photo is hidden or leaves the library (`drop`), never in a handed-down copy
  * `samefolders.py` Manage › Duplicate folders (`web/samefolders.js`): pairs guessed from the catalog, then `Compare` reads both whole (documents
    too, read-only); only photos and videos that are the same can go, through `deleteFlow`; other files are never taken out
  * `copycheck.py` "Make a second copy first?" (`web/copycheck.js`): `guard` asks before a sort, date writes, a whole tab of Duplicates and emptying the Deleted folder (never for photos picked by hand: the family asked for this), unless a copy that was read
    back whole holds the photos (`copy_checks`, `copy_covers`, written by `clone._wrap_up` and by a check); `hold` keeps older photos the app would move by itself waiting. Every POST address is in
    `GUARDED` or in `tests/copy_question_not_asked.json` with a reason. `_news` turns the question into a stop (a ticked box; for a delete the DELETE typed for it is enough)
  * `relatives.py` hints that another drive is a copy of this one, or this one of it (same library, handed down, same places, same photos, a pair kept in the app data folder); never proof
  * `secondcheck.py` Manage › Check copy (`web/secondcheck.js`): every file on this drive read whole and looked for on another drive or a folder on it (same place first, then
    anywhere by size and fingerprint); a row per file in `_PhotoLibrary/checks/check.sqlite`, so it goes on after a stop and "again" reads only what changed; both drives only read, apart
    from `how="fill"` (copies missing files over, new files only, read back). Private and hidden files are only ever a number; `forget` when a photo is hidden
  * `lineage.py` original path/name/fingerprint of every photo the app changes (`lineage.record` before,
    `lineage.after` after); used by date writes, deletes, scan-found moves, crops, merges
    a new row in `photos` takes its id from `lineage.NEW_ID`, or it gets the id of a deleted photo and with it that one's original name
  * `datefix.py` writes fixed dates into files (EXIF + file name) with backups and undo; `parse_typed_date` reads typed dates;
    `date_fixes.prev_*` keeps the date a fix replaced so `forget` can undo it before it's written
    several dates on one photo or video (an album page, a sheet of stills): the first is `photos.taken_at`, the others are in `photo_dates` (`other_days`, `set_other_days`), and search, the years,
    On this day and holiday words (`search._holiday`) look at both. Only the main date is ever written into a file
  * `changelog.py` reads CHANGELOG.md for the in-app What's new
  * `dupes.py` exact and look-alike duplicates; keeper choice (resolution, then the folder with a telling name, then file name); the `Deleter` job
    that deletes for good, archives or puts back (`action`), one confirmed `_Batch` after the other: what is confirmed meanwhile is added (`add`).
    The page hides photos at once (`archiveJob`, `GOING` in app.js) and never waits. An open photo that goes makes room for the next one (`viewerGone`), and picked photos leave the Photos tab in place (`gridDrop`). `server._after_removals` takes what went out of the last list
    (`as_it_is_now`) instead of comparing every photo again. `web/dupesall.js` archives or deletes a whole tab: asked twice, `still_so` checks every set once more
    On the page every photo of a set has its own Keep and Remove (`dupGoes` in app.js; the family asked for this, so several look-alikes can stay): copies start with one kept, look-alikes all as Keep apart
    from the `worse` ones (blurry, eyes closed, a smaller copy). "Remove 7 photos" (`dupRemove`) only archives. Several kept are saved like "Not duplicates" (`dupSettle`), so they aren't asked about again
  * `broken.py` Duplicates › Damaged files (`web/damaged.js`): empty, blank, cut off or unreadable videos (`photos.broken`), found by the scan and by `posters.py` when no preview could be made. They are in no duplicate set:
    two empty files are the same byte for byte, and one of them was "the one to keep". Trouble with the drive or a slow video is never called damage, and nothing goes by itself (`broken_ok`: left alone)
  * `together.py` "Tag all 16" on a set in Duplicates (`web/together.js`, not on exact copies): look-alikes that belong together, such as the pages of a diary, get tags, a date, an event and a story
    in one save (`server.tag_together`), and the set is hidden like "Not duplicates" unless that box is unticked. One Undo for all of it, kept in memory only (on the drive it would name photos hidden later); what somebody changed since stays
  * `splitevents.py` the panel on top of Events (`web/splitevents.js`): events that hold photos from different times, each part shown with its photos and dates, split together with one Undo (memory only,
    like together.py). "Keep together" (`events.keep_whole`) is never offered again; an event with a story isn't split, because the story would leave the photos that move
  * `discs.py` a DVD or video disc that is on the drive twice: Duplicates never offers one of its files (`part_of`, `safety.breaks`), only the whole extra one (`discFlow` in app.js).
    `look` compares names and sizes, `take_out` reads both whole, then the folder is renamed into the Archive in one step; it comes back whole too (`put_back`)
    `Pairs` works out for the list what can go; different DVDs with a clip in common aren't listed as copies (`stuck`, `stuckLine`). A DVD copied without its VIDEO_TS folder counts too (`_loose`)
  * `archive.py` archived photos: moved to `_PhotoLibrary/Archive/<old path>`, `photos.status='archived'`,
    `archived_from`/`archived_at`; listing, put back, old Deleted folder moved in
  * `crop.py` hand crop and rotate from the viewer: confirm, backup, a note on the drive (`state` started), replace the file, undo (JPEG rotate is lossless); `finish_changes` settles one that was cut off when the library opens;
    HEIC can be read, not written (`pi-heif`, never `pillow-heif`: docs/open-source.md), so it becomes a JPG beside where it was;
    `set_view_turns` remembers a turn for viewing only (`photos.view_turns`, turned preview, `/media` served turned), file untouched
  * `similar.py` Similar photos in the viewer: one score from date, look, place, people, tags and event (`WEIGHTS`, only what is known about the open photo counts), with `why` for the page;
    archived ones always after the others (the family asked for both). Flat numpy arrays, cached per catalog change
  * `sharpen.py` AI-sharpened copies (Real-ESRGAN, downloaded once to the app data folder), saved next to the original
  * `vault.py` hidden photos: AES-256-GCM sealed files in `_PhotoLibrary/Vault/<random id>/` (data, thumb, meta, extras),
    key wrapped by scrypt from the passcode and from a recovery code (`Vault/vault.json`), unlocked key in memory only
    (`SESSION`, auto-lock), hide/put back/delete as a `VaultJob` in the background (`add` takes more, takes turns with `dupes.Deleter`: `after`); what only names the photos is
    emptied once per queue (`vault_scrub`, `finish_tidy`); `vault_wipe` finishes an interrupted hide on open, `vault_todo` offers the rest again (`unhiddenNote`)
  * `snapshots.py` spare copies of the catalog: `Keeper` makes one about daily (backup API, checked, 3 in `_PhotoLibrary/snapshots`,
    the newest also in the app data folder); every hide changes `meta.snapshots_mark` and wipes them all; `probe` is the quick
    damage check on open, `restore`/`start_over` set the damaged file aside (`POST /api/library/repair`, page `damagedDialog`)
  * `rescue.py` a damaged or lost catalog: `mend` ("Repair my library") reads every row that is left into a new one with the same ids, `adopt` does it when a library
    opens that was started over (files set aside, pieces in FOUND.000, spare copies older than the library; only while nobody changed anything in the new one), so the
    scan reads only what is missing. `mend_marker` makes library.json again. During a long scan `snapshots.Keeper` saves a copy about every hour (`halfway`)
  * `reorganize.py` Manage › Folders › Sort photos (was Organize folders, then Sort into folders, then Folders): layouts (one's own order of `LEVELS`, or year/month, year/event, year + old folder name, year, person,
    place), `plan` writes `plans/reorganize-<run>.json` (preview, nothing moves), `Reorganizer` job applies it
    (undo line in `plans/undo-reorganize-<run>.jsonl` before each move, `lineage.record`, sidecars along, never
    over another file) or undoes it; `meta.reorganize` keeps the options so new photos are counted on the Manage card; folders never touched, at any depth: `never_moves` (nothing out, nothing in; saved on the tick by `set_never`); options `months` (name/number/legacy), `decades`, `undated`, `videos` (together merges split photo/video folders)
  * `safety.py` what every file change leans on (docs/data-safety.md): `move_new` (never over a file), `Journal` (on the drive before the step),
    the census of every file before and after a sort, `copy_checked`, `WorkFolders`/`in_set` (what belongs to work or to another program), `forget` for hidden photos
  * `livephotos.py` iPhone Live Photos: IMG_1.HEIC/JPG + a short IMG_1.MOV (and IMG_1.AAE) are one photo. The scan
    leaves the clip out of the catalog and sets `photos.live`; `companions()` finds the clip and edit files, and every
    move, archive, put back, delete, hide and date rename takes them along (only with the last copy when HEIC and JPG
    twins share a clip); `/media/<id>/live` plays it as H.264 cached in `_PhotoLibrary/live/`
  * `photomap.py` the photo map on People › Places (`web/photomap.js`): photos close together are one picture with a count, zooming in splits them, pressing one shows them (the family asked for this, for the whole
    world). A photo is where its own location says, else where its Places tag is (`atlas.py`: 240,000 places), else in the middle of its state or country, apart from the others (`WIDE`); the rest are counted. The
    filter `spot` names squares of the map, worked out the same here and on the page, so the count is what opens. Everything is in the app (`web/map/`, made by hand with `tools/make_map.py` from
    Natural Earth and GeoNames): never ask a map or address service on the internet, it would learn where the family was. Nothing about it is written on the drive
  * `aimark.py` the "Edited with AI" corner label and EXIF note for AI-changed pictures
  * `foldernames.py` (a doubt or a range in one, "1970-1980 Farm", stays as written: `metadata.vague_date`, shown by the viewer as `date_said`) old folder names ("Fargo trip") stay on photos as tags (closest folder Events, outer ones Keywords, source `file`) when they're first sorted or come
    from another drive; `also_in` keeps the folder a photo that was here already had there (`file_changes` reason `also in`); `catch_up` once for older sorting
  * `phones.py` Import (was Import from phone, then Import photos). Another drive: `DriveSource`, folders ticked in the tree (`folderTree` in app.js, `/api/folders?path=`,
    `/api/phones/pick`), kept as they were under `From other drives/<drive>/` until they're sorted. A phone, over the home Wi-Fi: "Whole albums" with the Immich app comes first (`immich.py`; the family asked for this), "Selected photos" with the LocalSend app (`localsend.py`) is beside it; no cable
    and no shortcut (the family asked for both to go). A camera or memory card with a drive letter (`FolderSource`, DCIM) is
    offered in one line on Drive photos only while it is plugged in: the page for phones never offers another way in (the family asked for this). "This drive" there is Refresh.
    Every file is written into its month folder as it arrives and read back whole first (`check_saved`); sorting is only suggested. "Already here" needs the
    file on the drive (`Known.came_before`); ones deleted in the app are `removed`: left out, never called here.
    What's new (`classify`: per-phone ledger `phone_imports`, then `Known`: library incl. archived, HEICs a cable turned into JPGs (`_cable_copy`), photos deleted for good via
    `lineage.origins`, hidden photos only while unlocked; name + size confirmed by `quick_hash`), `Importer` job for cards (staging folder
    `<dest>/.kinshelf-incoming`, `Placer` files into `<dest>/<phone>/<YYYY-MM>/`, never overwrites, Live Photo pairs and
    .AAE together, then scans the new folders), `WifiReceiver` (second server on the LAN address, on while the page is
    open and, once a phone has connected, in the background until that phone is done: `_background_over`; `_sync_job`
    puts its progress in the job for the bottom bar; `arrived` gives the page previews of the photos that just came in).
    Both screens show the same four steps (on the computer Connect, Pick, Save, Done; adding to the library isn't one: it goes on
    behind the finish screen and behind the next batch, `batch_waits`, so nobody waits for it between LocalSend's 999 at a time) from the
    first pick (`phStepper` in phones.js; the start has its own numbered list) to the finish screen (`phFinale`, `#alldone` on the phone); `body.busy` on the phone hides all but its step.
    The phone page (`PHONE_PAGE`, opened by the code) leads to LocalSend in the right store and asks `app` whether LocalSend has
    answered from this phone (a web page can't see which apps are installed, and LocalSend has no link that opens it);
    sending from the browser is a folded fallback: `check` + streamed `upload`, waits out a lost connection (`backOnline`) and only
    counts real errors. `trouble` is a full/unplugged drive on both screens, `_measure` makes the one time left both show; token in the URL.
    `NET` looks up the network's name for the page in the background, `net_state` says when this computer left the network its code was made for
  * `airdrop.py` Import › AirDrop, on a Mac only: no app can be in the iPhone's AirDrop list and a Windows or Linux computer can't be either, but a Mac is. Photos macOS marked as
    AirDropped (`com.apple.quarantine` by `sharingd`, the last day) are shown from Downloads and imported like a card's (`FolderSource`) once somebody presses Import; Downloads is only read
  * `filing.py` what happens right after an import, by itself (the family asked for no button and no optional step): the photos
    wait in the table `to_sort`, `server._settle` scans their folders (`fix_dates` gives undated pictures the phone's date, or an unsure one from inside the file if that is earlier,
    `date_source='phone'`), sorts them with the options of the last sort in Folders (`sort_plan`, a `Reorganizer` run that can be
    undone) and starts the checks (`server.AfterPhotos`); an interrupted import finishes when the drive opens (`_finish_imports`). A date fixed by hand moves the
    file the same way (`follow_dates`, `server._dates_changed`, only in sorted folders); `names_again` rereads dates in names once
  * `localsend.py` receives from the free LocalSend app (its protocol v2: announce, register, prepare-upload, upload, cancel)
    inside a `WifiReceiver`, for iPhone and Android. It sends the original files, so there is no setting to check. A phone that
    opened the phone page is let in; any other waits for `POST /api/phones/wifi/answer`. `apps` holds the phones whose LocalSend answered.
    It shows this computer as "Hand-Down Drive - <library name>" (`name_for`) with one id for each computer (`fingerprint`), so two drives can be told apart.
    A group sent again counts each photo once (`_relisted`: in the batch that saved it, else in the newest one).
    `_report` feeds `phone_state`, so the progress card, bottom bar and finish screen are the same ones
  * `immich.py` receives from the free Immich phone app too (docs/import-with-immich.md), beside LocalSend and without its 999 limit, and the first choice on the import page: this computer answers the few
    questions of Immich's API the app asks, no Immich server runs. On while the import page's import is on. A phone that left Immich stops sending: `cut` and `GO_ON` say "Open Immich on your phone to continue". It never tells the phone that a photo was
    deleted or that one is here before it was read back; what came is remembered in `immich.sqlite` in the app data folder, never on the drive
    Every phone has its own sign-in (`phonelogins.py`, `web/phonelist.js`): the password says which phone it is, is good for one phone and is kept in memory only; the keys and names are in `immich.sqlite`.
    The phone knows one address: `_guard` keeps port 53319 (or takes it back) and listens anew when this computer doesn't answer itself; `deaf` and a phone's state `moved` tell the page
    What is here already (`knownsums.py`): the list a phone gets is made from the drive (`photos.sha1`, `origins.sha1`, `phone_sums`), so it is the same on every computer. The scan makes the fingerprints; for older
    photos and videos `Listing.ahead` does, only the next ones after a photo a phone sent that is here already (never the whole drive first, that took hours: the family asked for this). Anything that writes new bytes into a file sets `sha1=NULL`. Ids on the list are the same everywhere (`Seen._id`). Sign-ins go with the drive (`phonelogins.carry`, `bring`), and
    `homename.py` answers for `handdown-xxxx.local`, the drive's own address on the home network
    There is no switch to import by itself, and the app never starts with the computer (the family asked for both): the phone decides when Immich may send in the background
    `why` says why a phone is quiet: `away` (it stopped answering at its address), `icloud` (a few photos every 5 minutes) or `idle`: Immich sends only what it had ready when it began and then stops
    without a word until it is opened again; nothing here can start it. `immichlive.py` answers the line the app keeps open while it is on the screen, which is how we know; over it the phone is told to ask for the list again.
    A phone can be renamed while it sends (`rename` moves everything kept by its name). A named phone's photos get its name as a tag (`filing.tag_phones`)
    The app always sends three files at a time and nothing here can change that; each waits until its photo was read back (docs/import-with-immich.md has the measurements)
  * `finishing.py` what is done with a LocalSend file once it has arrived (write out, read back, place), beside the receiving:
    LocalSend has a fixed couple of files on their way and waits for each answer, so the answer comes on arrival, and the last
    files of a batch are answered only once all of it is checked ("Finished" on the phone means it's on the drive). `Finisher` bounds what waits;
    `Lanes` measures how many checks at once suit the drive. The phone page measures how many it sends at once (`steer`).
    `tools/bench_phone_import.py` times an import over a made-up Wi-Fi and drive
  * `ahead.py` previews (and everything else the scan reads of a photo: `scanner.read_file`) made as soon as an imported photo is checked, while the
    others still arrive; the scan takes them (`take`) if the file is still the same. Nothing goes into the catalog from there; videos are left to the scan
  * `importclock.py` where the time of a LocalSend batch goes: every moment is given to what the import was waiting for (phone, Wi-Fi, a step at the drive),
    never thread time added up. `begin`/`step`/`end` do nothing outside an import. The last 10 in `import-times.json` (app data folder, counts and seconds
    only) and in Report problem; the finish screen has one bar of phone, Wi-Fi and drive, only from a minute up, with what took most of it and one tip for a faster import (`words`, `phTimes`; the family asked for this)
  * `originals.py` for the browser fallback: did the iPhone send originals or the picker's smaller copies? Judged from the file (JPG/H.264 signed by an
    iPhone that saves HEIC/HEVC); the phone page asks (`looks` route) before sending and holds the batch (phase `held`), always with
    "Send these anyway" (Most Compatible cameras save JPG). Never put `image/heic` in the iPhone `accept` list (Safari converts JPGs)
  * `qr.py` QR code encoder (byte mode, versions 1–40) drawn as SVG, for the Wi-Fi import
  * `web/carousel.js` the random photos across the top of the search page, the place for them (the family asked for this: no Surprise me button anywhere, no Recent and no Latest photos there),
    with the library's name over their bottom edge. `lucky.some` picks them: no screenshots, blurry or low-priority ones while there are others. Shuffle or L deals new ones; it stops moving while somebody points at it and
    after 4 quiet minutes, so the drive can rest. A photo that goes leaves it at once (`drop`, called by `viewerGone`)
  * `lucky.py` random photos (was Surprise me, and I'm feeling lucky; the code keeps the name `lucky`): for the carousel, and one after the other for the Slideshow opened from it: a random live photo (by theme: on this day, favorites, one event at a time; by person and decade; skips recent, low priority last) with
    when/ages/place, the Slideshow's options, and A day from the past; read-only apart from the page's favorite star
    and Archive or delete (the trash can or the Delete key, `deleteFlow`; the family asked for this): `luckyDrop` in lucky.js takes a photo that goes out of it, also from a photo's page opened there
  * `growing.py` Growing up: one person's pictures with a sure date, a row for every age (from the birth date) and then-and-now
    pairs, best shots first; read-only; `web/growing.js` the page (`openGrowing`), its row on the search home (`growingHome`)
  * `bestshot.py` a job over the duplicate sets and blurry photos: first whether there is somebody in each (docs/people-in-photos.md: `people_hint` keeps the numbers, `level_sql`
    makes yes, maybe, no or not checked yet of them; the family clears whole pages by it, so an unsure one is never called "No people"), then which look-alike is the best shot
  * `blur.py` sharpness score from each preview, Manage › Blurry and filter; "it's fine" marks (`photos.blur_ok`)
  * `screenshots.py` Manage › Screenshots (`web/screenshots.js`): `judge` lists a picture only for a reason the page shows (`shot` 2 surely: the phone's note
    in the file, its name or its first folder, no camera; 1 maybe: a PNG the size of a phone screen in `SCREENS`). `RULES` up = everything is judged again from the catalog;
    the note is read once per file (`shot_note`, `Finder`); `shot_ok` is what somebody kept. "Clear all" is `to_clear`: every sure one, and the ones somebody used by hand (`toolpics.held(by_hand=True)`: never a name found by itself or an event's name) once the box in its dialog is ticked.
    One picture, one list: Thumbnails and Plain photos leave out everything listed here (`shots`), kept or not
  * `toolpics.py` Manage › Thumbnails (`web/toolpics.js`): small pictures other programs made, each for a reason (`WHY`: folder, name, Apple library, album cover, a script's output folder), judged by where
    it was first (`lineage.origins`). "Clear all" leaves out what the family used (`held`: named face or pet, story, heart, own tag or date), thumbnails with no full-size photo here (`full_size`, group
    `check`) and stills that may show a printed date (`_waiting`, until printed.py found none or somebody answered). `_full_again` remembers which
    full-size photo each one has, so the page stays quick while others are being deleted. `dates`: a thumbnail's date for its undated full-size photo, saved like one fixed by hand
  * `tones.py` pictures that are almost one color (black, white, any other; also black and white photos), measured on the grid tiles while the page is open
    (`Measurer`, table `thumb_tones`): the thumbnails first, every other photo when its tab "Plain photos" is opened. `flat`: nothing at all on it, so it can't show a
    printed date and "Clear all" needn't wait for one. "Select all" is never offered for black and white photos, and leaves out what was used or may show a date
  * `longtasks.py` Manage › Long tasks (`web/longtasks.js`; a box of its own beside the checklist, and a row, `TASKS_ROW`, at the end of Clean up and the checklist: the family wanted it out of Clean up): every task that can take long, how it stands and how long it takes before anybody starts it (the family asked
    for this), ticked and started together (`server.start_tasks`). Times come from what `jobs.Job` tells about its own speed (`task-speeds.json`, app data folder), else a range from `GUESS`; videos
    count by length. A new task that can take long gets a line there (`BY_ITSELF` or `ASKED_FOR`, and `server._start_task`), with a short title as its name ("Finding Family and Friends", docs/wording.md; the family asked for this).
    One that asks something first (Sort photos, Copy drive, Check copy: `_own_pages`) is on the same list with a button instead of a box. What costs money is never ticked by "Tick all"
  * `jobs.py` pause / resume / stop, processor limit and time left for every long job; `jobs.run` runs programs
    (whisper, ffmpeg) under a Windows job object CPU cap and suspends them on pause; `jobs.prefetch` reads a few
    items ahead (never `pool.map`, which reads everything at once); memory limit and whole-app CPU cap
  * `downloads.py` tools downloaded once (speech model, pet finder, date reader, sharpening) are kept on the drive, `_PhotoLibrary/Tools` (the family asked for this), and only on the
    computer when the drive can't take them. Save with `home` and `keep`, call `sound` before using one, `carry` puts older ones on the drive; never start a program from the drive.
    Pin the address and fingerprint of every download, never "latest": `tools/check_downloads.py` tries them all every week (`downloads.yml`), and a new one goes in there
  * `transcribe.py` speech to text for videos (whisper.cpp on this computer, in the app on every system; 5-minute pieces, resumable),
    imports tapes the old transcribe.ps1 finished; segments in `transcript_segments`, .srt files in `_PhotoLibrary/transcripts`
  * `playable.py` videos a browser can't open (camcorder, DVD, .avi, .wmv, an old .mov): ffmpeg makes them playable while they play (`/media/<id>/play?t=`), nothing is
    written; the page starts a new stream for another place and shows its own slider (`playVideo`, `videoSlider` in videos.js). `metadata.not_a_video` keeps DVD menus and other `.mod` files out
  * `speechoffer.py` "Search what people say in your home videos" on the Videos tab only (`web/speech.js`; the family asked for it to stay off the home page): offered once, when there's an hour or more of
    videos over 10 minutes and nobody has started speech to text; without a key it only says what a key adds. The biggest files are measured in the background first
  * `videos.py` the Videos tab: videos with length (transcript or MP4 header, kept in `video_info`), tape number, people,
    transcript lines that match the search; the Photos tab sends `novideo=1` (`search.hide_kinds`) to leave videos out while browsing, never for a typed search; new search words take earlier filters off on both tabs (`setWords`, `videoSearch`)
  * `doclook.py` pictures of documents and the page that shows one: first pages (`thumbnail`; a PDF by PDFium, the rest painted), `page` (Word, Excel, slides as plain HTML that
    can't run anything), the `Looks` job (`server.look_at_documents`: after a scan, when the drive opens, the ones on the screen first). They are in `photos.thumb`, so
    anything that shows "photos with a thumb" must say `kind!='document'`; `document_looks` remembers what can't be shown. `docread.py` reads the files, by content and with limits
  * `documents.py` the Documents tab (`web/documents.js`, shown once the library has a document): `kind='document'` rows by name, folder, kind of file and year, answered from the
    index `ix_photos_documents` (write `kind='document'` as a literal or it isn't used); the Photos tab always sends `nodocs=1` (`search.hide_kinds`) and a search says how many match. `open_here` opens one in this
    computer's program, by id only. Documents are in no event, and their names never go to AI tags.
    An import from another drive brings them only when "Include documents" is ticked (`phones.new_documents`, body `documents: true`), into `phones.DOC_DEST`, never beside photos: a folder with documents keeps its photos from being sorted
  * `web/manage.js` the Manage hub: the checklist `STEPS` (screenshots, duplicates and blurry first, asked for by the family; fixed order and numbers, every step counted), the first box on Manage and a page of its own (`checklistPage`; the family wanted it to look like the other boxes). `server.manage_summary` answers at once: comparing photos
    runs on its own thread (`_Compare`, a job with time left), what isn't final is in `still`, what broke in `failed`; never call a step done while it is in either
  * the drive is named under the library's name in the top bar (`driveChip`, `driveName`), never a bare letter; pressed, it says what it is, the room left (`/api/drive-room`) and offers Switch drive (`driveMenu`)
  * the bar at the bottom (`renderWorkbar` in app.js, `WORK.jobs`) is one bar shared between the tasks under way, each with its own piece and name; how many fit goes by the window.
    One bar at a time (the family asked for this): while the import page shows an import, the bottom bar leaves it and every other task out. A bar that doesn't know how far it is
    glows where it stands (`breathe` in style.css, in steps); nothing slides along it. The way back at the top of a page is `backButton`
  * an empty search box shows one thing to try at a time, rolling (`searchHint` in app.js; ideas from the library itself on the search page), never a line or rows of buttons, and recent searches only
    in the list under the box (`suggest.js`). The tabs are in the middle of the window on the search page, at every width, and slide over for the search box elsewhere (`placeTabs`; the family asked for all of this)
  * `web/arriving.js` "Start looking around" on the scan page once 200 photos are in, and `followScan` for everything read in a library that has photos (a folder that joins, Refresh, going on after a restart):
    in the background, with only the bar at the bottom, never the page that waits or a line at the top (the family asked for this). New photos show only when asked for ("Show 12 new ones" in that bar).
    The scan reads the folders with the latest dates in their names first (`scanner.newest_first`)
  * `web/boxes.js` the boxes on Manage (Your checklist, Long tasks, Import, Clean up, Family, events and tags, Share and back up, Settings and help) and the page each opens;
    every new entry in `TOOLS` needs a place in `BOXES` (a test checks). Every count in a status is on a line of its own (`statusLines` splits at " · "; the family asked for this)
  * `web/yearpick.js` the Year list on Photos and Videos (one list to open, not a row for every year; the family asked for this). `year` in a search can be "1996,1998,none" (`search.years_picked`);
    the list always has every year the other filters leave
  * the small line at the bottom left, "All changes saved. Safe to unplug" (`savedLine` in app.js; the family asked for this): only true when `server.drive_saved` says so (no task at work, the catalog written
    through to the drive). Closing the window while photos are being read asks first (`server.closing_stops`, `desktop._closing`, `askToClose`); a second press always closes
  * `web/icons.js` the app's own icons (`icon('lock')`, `withIcon('check', 'Keep')`), solid and bold like the logo. Drawn in and made by `tools/make_app_icons.py`; sizes in
    `web/icons.css`. Never an emoji or a sign from a font in their place (the family asked for this; `tests/test_icons.py` checks)
  * `assets/` app icon (`kinshelf.ico`, made from `web/logo.svg` and, at 32 px and below, `web/favicon.svg` by `tools/make_icons.py`);
    the brand kit (icon, favicon, lockups, one-colour mark, share card) is `brand/` at the repo root, copied into the website by `website/tools/make_og.py`
  * `server.py` JSON API + static files; `web/` the single-page UI: `app.js` (tabs: Photos, Videos, Manage; Events, People and Review open from Manage; Manage tools `TOOLS`), `look.css` the album look (loaded last; colours and fonts live there),
    `people.js` the People page (face sorter, faces in the viewer, People details), `peoplemap.js` the People map, `photoedit.js` editing tags, place, event and stories in the viewer and in quick look (`photoEditPanel`),
    `suggest.js` search suggestions, `organize.js` Sort photos page (`window.ORG_PRESET` opens it for one folder), `phones.js` Import page, `vault.js` Hidden photos page (searched, filtered and sorted on the page), its ways in from the Photos tab, and the hide/unlock dialogs, `home.js` On this day, `lucky.js` the Slideshow (full-screen random photos, themes) and A day from the past, `aitags.js` Manage › AI tags, `keys.js` shortcuts, `help.js` Help and Email us (address: `diag.SUPPORT_EMAIL`), `gallery.js` tile size, `videos.js` Videos tab
* `.github/workflows/build.yml` tests, builds and releases for Windows and Linux; `mac.yml` does the same for Macs beside it and adds the .dmg files to the release
  when they pass, because GitHub's Macs can keep a job waiting for hours: one release at a time, then the newest that waits, so many releases never get Mac files. Never link to
  `releases/latest` for a Mac file: the download page finds the newest release that has them (`macFiles`), and `tiers.json` names one that always works. A pull request gets a Mac only
  for the files listed in mac.yml; a new file that is different on a Mac goes on that list. `tools/build_app.py` makes the Mac and Linux downloads; `tests/smoke_app.py` and
  `tests/smoke_update.py` open and update the finished download. Something new that depends on the system gets a check there.
* `tools/third_party_notices.py` THIRD-PARTY-NOTICES.txt at build time (docs/open-source.md), shown by Manage › Open-source parts;
  a new bundled part that isn't a Python package needs an entry in `parts()` and its licence in `tools/licences/`.
* `docs/claude-tags-format.md` the tag file contract for any AI agent (and the built-in AI tags); `docs/ai-tags.md` the three ways.
* `website/` the Hand-Down Drive marketing and purchase site (static `site/`, Python `backend/`, `dev_server.py` runs it
  locally with fake payments and email); `infra/` its AWS CDK stack. Separate from the app: they don't import
  `familyphotos`, and prices live only in `website/backend/tiers.json`.
  `backend/experiments.json` splits an ad's visitors between versions of a page (website/README.md, "Experiments"): open the issue that cleans it up first, get the owner's yes to the pages, one big change at a time.
  One page for each kind of visitor, each with one main button: `index.html` old family photos, `phone-photos.html` a full phone, `prices.html` everything about buying, `download.html`. Keep them short.
  `kinshelf_web/cloud_tags.py` + `open_models.py` are the AI tags service (Gemma 4 on Amazon Bedrock, nothing kept). `aiModel` in `infra/cdk.json` is the one setting for who is
  asked; limits, the off switch and the other ways are in infra/README.md, "AI tags". Another one means other words in the app and on the privacy page.

## Rules

* The scan must never write to anything outside the library folder.
* Anything a family member set (`photo_tags.source = 'user'`, `events.status = 'confirmed'`,
  `photos.date_source = 'user'`) must never be overwritten by a scan or by Claude.
* File moves/renames are never done by the app directly: write a plan to `_PhotoLibrary/plans/`
  and apply it with a script that asks first and writes an undo file.
  The exceptions (asked for by the family): Import (`phones.py`: only adds new files under the chosen
  folder, never overwrites or deletes anything, never touches the phone or the other drive), Manage › Folders (`reorganize.py`: the plan file is the
  preview, the family confirms, an undo file is written as it goes and each run can be undone; it always covers
  every photo, so a new style leaves no old folders behind), the same sorting without a preview for photos just imported and photos whose date was fixed (`filing.py`), archiving from the app (moves into `_PhotoLibrary/Archive` and
  back, after a confirmation, with `lineage.record` first) and deleting from the app. Only photos the family picked are
  deleted, after a confirmation, and they are removed for good (the family asked for this; they never used
  the Deleted folder). Automation may only tick photos for review, never delete them. Deletes run as a
  `dupes.Deleter` job with a progress bar. Files older versions moved to `_PhotoLibrary/Deleted/` can still
  be restored, and emptying that folder needs typing DELETE.
* Archived photos (`photos.status='archived'`) are left out of everything a "live photos" query covers: use
  `status NOT IN ('missing','archived')`, never just `!='missing'`. They stay in only on purpose: Similar
  photos (marked) and the Archive page under Manage. Never in Duplicates (the family asked for this): there a photo that came in later is offered beside the one kept before (`dupes.kept_before`). The scan leaves them alone.
  Every review that removes photos goes through `deleteFlow` in app.js, which offers Archive or Delete for good (the sets of Duplicates only Archive): one question for a few photos, a second one only for a whole page or more than 20 (the family asked for this).
* Hidden photos (`vault.py`) must leave nothing readable on the drive: the file, preview, catalog rows (with
  `secure_delete`), tile and face caches, stories.json and Claude's work files lose every trace, and the original is
  wiped only after its sealed copy reads back the same. Never store the passcode, the recovery code or the key on disk.
  `photos.priority` (1 favorite, 0 normal, -1 low) only orders searches (`search.ranked`); it never hides anything.
* Fixed dates are saved in the catalog (`date_source = 'user'`) and queued in `date_fixes`. They reach the files
  only through Manage › Dates (`datefix.py`): preview, confirmation, backups in `_PhotoLibrary/backups/`,
  undo file in `_PhotoLibrary/plans/`. Duplicates match on `content_key` (the JPEG image data), which those writes,
  renames and moves don't change.
* Cropping and rotating (`crop.py`) are done by hand in the viewer, never automatically. It replaces the photo file only after the
  family member checks a before/after and confirms; the original goes to `_PhotoLibrary/backups/` first, with an
  undo file in `_PhotoLibrary/plans/` and "Put the original back" in the viewer.
* Any picture the app changes with AI (sharpening) is saved as a new copy next to the original, never over it,
  and always carries `aimark.stamp` (visible "Edited with AI" label, bottom right) and `aimark.mark_exif`.
* Never edit `__version__` or CHANGELOG.md in a pull request, and leave version numbers out of its title. A change to
  the app adds one new file, `changes/<name>.md`: `patch` or `minor` on the first line, then one short sentence on what
  the person using the app can do now or what was fixed, then up to 3 short `-` points (`changes/README.md` has the style; the tests give tips as warnings). The build on main turns the waiting files into
  the next version (`tools/next_release.py`); they become the GitHub release text and the app's What's new.
* Any code that rewrites, renames or moves a family file must call `lineage.record(lib, photo_id, reason, new_path)`
  first, so each photo can be linked back to its untouched original on the master drive.
* Family files are only renamed with `safety.move_new`; what is needed to undo a change is written with `safety.Journal` before it. A new `os.remove`,
  `os.replace`, `shutil.rmtree` ... fails `tests/test_drive_safety.py` until it was looked at and counted in `tests/file_changes_allowed.json`. A new way
  to change files gets a `*_cut_off_at_any_step_*` test there.
* A new column on a table that exists already goes in with `catalog.add_column`: two threads can open an older catalog at the same moment (a test checks).
* Any new long-running job uses a `jobs.Job` (call `checkpoint()` between pieces, `progress()` for time left) so the
  family can pause or stop it and the processor limit applies.
* Changes the family makes quickly one after another (naming faces) go through `saveInTurn(label, fn, refresh)` in
  app.js: saved in order, counted in the bottom bar ("1/2 · …"), and the page redraws once after the last.
  `fn` throws when it didn't save: the bar then keeps it with Try again. Never re-check every face inside one of these
  changes: `faces.*(match=False)` saves it with its photos' tags and answers `match_later`, and the page asks for
  `/api/faces/match` once after the last one (`matchFaces`), which gives way to a newer change (`superseded`).
* Enter finishes what somebody typed: in a `modal()` it presses the primary button by itself (`enterInDialog`; never a `danger` one, and a dialog that asks for a yes or
  can't be undone gets the class `click-only`). A box outside a dialog, or with a button of its own, gets `enterPresses(button, box)`; both in app.js.
* A click opens its dialog straight away: show it, then fill in what has to be loaded, or wrap it in `openOnce`.
* Opening a photo comes first: requests for what is on screen run inside `jobs.viewing()` (`server.LOOKING_AT`), jobs rest at their next
  `checkpoint()` and long sums over many photos call `jobs.breathe()` every few hundred photos. The checks of a drive take turns (`server._after`).
* No processor or memory limit by default (`jobs.DEFAULT_LIMIT`, `DEFAULT_MEM_LIMIT` are 100; the family asked for this). Limits somebody picked stay.
* What a phone sent never waits for a scan of the drive, which can take hours or be paused: `server._phone_scan` reads it beside that one (`STATE.phone_scan`), the
  drive's scan rests meanwhile (`_phone_first`), and files are sorted after both (`_sort_later`). Ask `STATE.scanning()`, never `STATE.scan.state`.
* How many big photos or videos are open at once goes by this computer's memory (`jobs.lanes`, `jobs.run_small` for a short ffmpeg), not by its cores alone.
* Never call `cv2.setNumThreads` in a task: all tasks share OpenCV's threads, and another number while one of them is at work ends the whole app
  without a word (seen on Linux). `faces._share_opencv` says it once at the start.
* Work that reads files ahead of a slower step uses `jobs.prefetch`, not `ThreadPoolExecutor.map`.
* Sums over every photo go through `jobs.spread` (as many cores as the limit allows, files read one after the other). Never hold a
  Python object per photo of the whole library: flat numpy arrays (`dupes._Looks`), and whole rows only for the photos that need them.
  `server._cached` keeps one answer per question. `tools/bench_viewing.py` times opening a photo on a made-up 140,000-photo drive.
* Background jobs commit after every item (never hold the catalog's write lock across a batch, a pause or a
  memory slowdown); the family's own changes run inside `jobs.user_action()` and come first.
* Every word the family or a customer reads follows docs/wording.md (who reads it, one sentence then an ⓘ, the word list). It
  is in everyday words, on pages, buttons, messages and release notes: no GitHub, checksum,
  catalog, folder paths, exception names or raw error text. Turn an exception into words with `diag.plain(e)`; the
  technical details go to `diag.record`, for Copy error details.
* Errors shown to the family carry an `error_id` from `diag.record` (the page shows "Copy error details"); catalog
  connections are opened through `Library.conn()` (or passed to `diag.watch`) so a lock can be traced.
* An update must leave only one copy running: `restart_into` stops every job and the old copy exits for sure.
  It is never a reason to warn: a new job either goes on by itself when the drive opens (`_open_library`) or is named in `server.must_finish`,
  and then the update waits for it.
* A new POST endpoint that only looks (no change to the library) must be added to `licensing.FREE_POSTS`;
  everything else is locked for the free Viewer. Never let the page or a released exe force the override `on`.
* Opening the live website (handdowndrive.com) for any check: say so, or it counts as a visitor on the owner's dashboards. Use a
  User-Agent with `HandDownDrive-check` in it, or add `?internal=1` to the first address when that can't be set.
* Run `python -m pytest -q -n 4` before every commit (needs `pytest-xdist`; about 7 minutes, 27 without `-n 4`). Tests run side by side, so a
  test never counts on another one, a fixed port or a shared folder; `tests/leftovers.py` stops what a test left running.

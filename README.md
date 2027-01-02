<p align="center"><img src="brand/icon.svg" width="128" height="128" alt="Hand-Down Drive logo: a family photo handed down into an open hand"></p>

# Hand-Down Drive

**Your phone is full. Keep your photos on a drive you own.** Hand-Down Drive is an app for Windows, Mac and Linux that brings the photos and
videos on your phone onto a hard drive you own and turns it into an album: every year, every face, every trip, and a search
box in plain words. Copy the drive for your sister and every name and story goes with it. A free account, no monthly bill.

**[handdowndrive.com](https://handdowndrive.com/?ref=github)** has prices, questions and answers, and the keys.

![Searching for "Grandpa at the lake 1994" in the app, shown with drawn sample pictures that already have their tags](website/site/demo.jpg)

| | Free, with your email | With a key |
| --- | --- | --- |
| Browse, search, watch, On this day | yes | yes |
| Copy the whole drive for someone in the family | yes | yes |
| Find faces and name three people | yes | yes |
| Bring in photos from your phone, name everyone, tag, fix dates, clean up duplicates, turn speech in videos into text | | yes |

A key is a one-time purchase: $39 for you, or $69 for you and 4 family members ($39 through January 10, 2027). [Get a key](https://handdowndrive.com/?ref=github#pricing)
and it arrives by email right after paying.

**A warning the first time you open it?** Computers show one for new programs they haven't seen much of yet.

* **Windows** ("Windows protected your PC"): click **More info**, then **Run anyway**. PCs in S mode, or with Smart App Control on,
  don't offer that and won't open it.
* **Mac** ("Apple could not verify..."): click **Done**, open **System Settings › Privacy & Security**, scroll down and click
  **Open Anyway**. It asks once.

**Need help?** Write to [ben@handdowndrive.com](mailto:ben@handdowndrive.com), or
[open an issue](../../issues) if it's a bug (please don't attach family photos: issues are public).

## What it does

* **Photos straight from your phone.** Press **Import**, then **Phone photos**. Whole albums come over your home Wi-Fi with Immich,
  or select photos by hand with LocalSend. Both are free phone apps by other people. No cable, and nothing goes through a cloud.
* **Any drive.** On start it lists every connected drive and opens the one you select. The last one
  you used is offered first.
* **The library travels with the drive.** Tags, people, events and previews are stored in a
  `_PhotoLibrary` folder on the drive with paths relative to the drive root, so copying the whole
  drive to a new one keeps everything, whatever computer it's plugged into.
* **Never changes your photos.** Scanning only reads files. For an original you never want touched,
  choose *Keep the catalog on this computer* and the drive is not written to at all.
* **Search in plain words.** `bonfire in Maine`, `Alex and Sam Christmas reunion`,
  `Alex when he was 10` (uses birth dates from the Family and friends page), `1990s beach`. The chips under the
  search box show how it was understood.
  Double quotes find exactly those words, in that order: `"lake house" 1994`.
  Dates and folder names work after the first scan, people once you've named them, and places and things once photos are tagged.
* **AI tags, if you want them.** They suggest places, events, activities and things for you to check. They're optional, come with a product key, and send small
  previews to an AI after you agree. You try one event first. See [docs/ai-tags.md](docs/ai-tags.md).
* **Stories.** Add your own words to a photo, a whole event, a person or a place ("We flew out to
  see Grandma and stayed a week"). Stories are saved on the drive (also as plain `stories.json`) and
  searching any word in them finds the photos.
* **Documents too, if you tick them.** PDFs, Word files, spreadsheets and slide shows get a tab of their own, with a picture of the
  first page, and open right in the app.
* **Name family and friends once.** The app asks before it looks for faces, does it on this computer only, and groups
  the ones that look alike. Click away any face that doesn't
  belong, type a name, and that person is found in the rest of your photos and tagged, so searching
  their name finds them. Close calls wait under *Check faces* for a yes or no; anything you correct
  stays corrected. New photos are checked after each scan. Dogs and cats can be named the same way, under People › Pets.
* **Clean up at your own pace.** Manage lists screenshots, duplicates, blurry photos, small thumbnails and wrong dates. You decide what goes, and
  **See your progress** shows how far you've come.
* **Copies for the family.** Manage › Share and back up › Copy drive puts the library on another drive, with only the folders you choose. Later
  the same page adds what's new to that copy, and **Check copy** makes sure every file is really there.
* **Teach it places once.** Select photos, choose **This is…**, type *Grandma's lake cabin*. The place
  goes into `known-places.json` on the drive, and AI tagging uses it to tag other photos of the same place.

## Using it

1. Download the app for your computer from [handdowndrive.com/download](https://handdowndrive.com/download):

   | Your computer | Download | Then |
   | --- | --- | --- |
   | Windows 10 or 11 | `HandDownDrive.exe` | Double-click it. It can live at the top of the photo drive. |
   | Mac with an Apple chip (macOS 15 or newer) | `HandDownDrive-mac-apple.dmg` | Open it and drag Hand-Down Drive onto Applications. |
   | Mac with an Intel chip (macOS 15 or newer) | `HandDownDrive-mac-intel.dmg` | The same. |
   | Linux, 64-bit Intel or AMD | `HandDownDrive-linux.AppImage` | Right-click it, allow it to run as a program, then double-click it. It can live on the photo drive too. |

   The Mac downloads join a [release](../../releases) later than the others, and some releases get none. The page always gives the newest there is.
2. Open it. The app has its own window, and closing that quits the app. On Linux the window needs Chrome, Chromium, Edge or Brave;
   without one the app opens in your browser, and Manage › Settings and help › Close app ends it.
3. Select the drive. The first time, choose **Look for photos here**. Big drives take a while; later looks only
   look at new or changed files.

Video previews are made with the ffmpeg that ships inside the app. Videos scanned by an older version get their previews in the background the next time a library is opened.

**Duplicates:** Manage › Clean up › Duplicates lists exact copies and look-alikes (resized or re-saved copies). Select the one to keep; its copies' tags and stories go to it. Then choose for the others: **Archive** moves them out of the way on the same drive, and Manage › Clean up › Archive can put them back. **Delete for good** removes them, and that can't be undone.

**Wrong dates:** "Wrong date?" in the photo viewer offers the dates of the same photo's copies and its neighbours in the folder, or a typed date. Fixes are saved in the catalog straight away. Manage › Clean up › Dates puts them into the files too (the EXIF date of JPEGs and any date in the file name), after a preview, with backups and an undo.

**Speech to text:** Manage › Family, events and tags › Speech turns what is said in every video into timed text with [whisper.cpp](https://github.com/ggml-org/whisper.cpp), on this computer. The program comes with the app. The `small.en` speech model is downloaded once on request, checked against whisper.cpp's published SHA-1 and kept on the photo drive (`_PhotoLibrary/Tools`), so other computers need no download. It also reuses a copy in `Documents\PhotoCatalog\tools\whisper`. Videos are done in 5-minute pieces, so it can be stopped and continued any time; the words become searchable and show in the viewer.

**Activity:** long tasks (scan, previews, faces, speech to text) can be paused, resumed and stopped from Manage › Settings and help › Activity or the bar at the bottom, and show time left. The panel shows Hand-Down Drive's live processor and memory use against its limits, with Quiet, Balanced and Fast presets. There is no processor or memory limit until you set one; on Windows, programs like whisper run in a job object with a hard CPU cap, the same mechanism Opera GX's limiter uses.

**Updates:** the app checks GitHub for a new release when it starts and every hour. "Update and restart" downloads the new version for your computer, checks its SHA-256 against GitHub, puts it in the place of the running one (the old one is kept until the new one starts) and restarts on the same address.
A copy installed before the rename keeps its file name (`Family Photos.exe`) when it updates, so shortcuts keep
working; rename it to `HandDownDrive.exe` any time the app is closed. Settings and the catalog are untouched either way.

## What's in `_PhotoLibrary`

| File | What it is |
| --- | --- |
| `library.json` | Library name and unique id (so copies of the same library are recognized) |
| `catalog.sqlite` | Every photo and video, its date and where the date came from, tags, people, events |
| `faces.sqlite` | Small crops of every face found (the catalog holds the faces and names) |
| `thumbs/` | 512px previews (the viewer and AI tagging read these) |
| `tiles.sqlite` | 256px grid tiles packed in one file, so the grid loads fast from a hard drive |
| `claude-work/`, `claude-tags/` | Work lists for AI tagging and its answers |
| `known-places.json` | Places the family has taught the AI |
| `stories.json` | A readable copy of every story (the catalog holds the working copy) |
| `transcripts/` | An .srt subtitle file for each video whose speech has been turned into text |
| `plans/` | Proposed file moves/renames, applied only by scripts that ask first and write an undo file |

## Developing

```
pip install -r requirements.txt pytest
python tools/get_face_models.py                   # optional: face and people models (~43 MB), else fetched on first use
python -m pytest -q
python tests/sample_drive.py /tmp/sample          # a fake drive with test images
FAMILYPHOTOS_ROOTS=/tmp/sample python -m familyphotos
```

`FAMILYPHOTOS_ROOTS` (path list) replaces drive detection for testing; `FAMILYPHOTOS_DATA` moves the
app's own settings folder.

Every push to `main` runs the tests on Windows and Linux, builds `HandDownDrive.exe` and `HandDownDrive-linux.AppImage`, opens and
updates both the way a person would, and publishes them as the release for the version in `familyphotos/__init__.py`
(`.github/workflows/build.yml`). The same is done beside it on two kinds of Mac, and the `.dmg` files join that release when they pass
(`.github/workflows/mac.yml`), one release at a time and only the newest of those that wait, because GitHub has few Macs. `mac-again.yml` does the jobs again that got none. `python tools/build_app.py` makes the download for the Mac or Linux computer it runs on. The version and
`CHANGELOG.md` are updated by that build from the notes in `changes/`, so a pull request adds a note there and never
bumps the version itself (see `changes/README.md`).

The logo is `familyphotos/web/logo.svg` (with `favicon.svg`, the simpler drawing used at 32 px and below);
the whole brand kit (lockups, one-colour mark, share card) is in `brand/`. After changing the logo,
`python tools/make_icons.py` redraws `assets/kinshelf.ico` (exe, window and taskbar icon) and
`website/tools/make_og.py` redraws the website's icons and link-preview card.
The Python package, `FAMILYPHOTOS_*` variables and the `%LOCALAPPDATA%\FamilyPhotos` settings folder keep
their old names on purpose, so installs from before the rename find their settings.

No photos, catalogs or personal data belong in this repository: only code.

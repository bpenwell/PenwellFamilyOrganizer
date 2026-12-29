# Open-source parts and their licences

The app carries other people's work. The build makes `THIRD-PARTY-NOTICES.txt` (every part with its
version, licence, source address and licence text), puts it in the app, and Manage › Open-source parts shows it.

* `tools/third_party_notices.py` makes the file before PyInstaller runs. Python packages come from `requirements.txt`
  and what those need; other parts (ffmpeg, libheif, the face models, tools downloaded later) are written by hand in
  `parts()`, with their texts in `tools/licences/`. **The build fails when a part has no licence text.**
* After PyInstaller, `--check` compares the notices with what really went into the exe, and fails when a package isn't
  named or a forbidden part got in.

## Rules

* **Nothing GPL is loaded into the app itself.** The app is sold, and GPL code inside it would ask for the whole app to
  be GPL. ffmpeg is GPL and stays a separate program the app starts.
* **HEIC: `pi-heif`, never `pillow-heif`.** They read iPhone photos the same way, but pillow-heif's files include the
  encoder x265 (GPL). Don't install pillow-heif where the app is built or tested. `pi-heif` can't write HEIC, so
  cropping or turning one saves a JPG (`familyphotos/crop.py`).
* `pi-heif` 1.4.0 (June 2026) is its last release: it gets no more fixes, including security fixes for the libheif and
  libde265 in it. Before a new Python version, or when a flaw in either is announced, build our own copy of
  pillow-heif without x265.
* PyInstaller's own modules stay out of the exe (`--exclude-module`); its starter code has an exception that allows this.

* **PDFs: PDFium (`pypdfium2`), never PyMuPDF or Poppler**, which are AGPL and GPL.

* **The photo map** (`familyphotos/web/map/`): Natural Earth is public domain, GeoNames is CC BY 4.0, so "GeoNames" stays written on the map and
  in the notices. OpenStreetMap data is ODbL, which asks for more: don't mix it in.

## Source code on request

The notices promise the source code of ffmpeg, libheif, libde265 and OpenCV's FFmpeg libraries by email for three years.
To keep that promise, save the matching source of each released version when it goes out: web addresses can disappear.
For ffmpeg that means FFmpeg itself and the projects compiled into it (the build page the notices name lists them).

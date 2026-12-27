# Dates printed on photos and videos

Old camcorders and film cameras printed the date in a corner of the picture ("JUN.22 1998"). `familyphotos/printed.py` reads it and offers it as
the photo's date: at the top of Fix the date for the open photo, and as a list on Manage › Clean up › Dates (`familyphotos/web/printed.js`).

## The rules

* A date that was read is a suggestion in the table `printed_dates`. `taken_at` changes only when somebody presses the button; it's then an
  ordinary fixed date (`date_source='user'`, `date_fixes`), so Undo and "Save the dates in the files" work as always.
* The task looks only at photos whose date is a guess (`metadata.UNCERTAIN_SOURCES`). Fix the date reads any photo.
* Off until somebody asks. After that, new photos are read by themselves once every other check is done.
* "Use all" takes only the ones that are sure: read well, one way to read it, and not January 1 (a camera whose clock was never set).
* The page always shows the printed date cut out of the photo, so it can be checked by eye. That picture is made when asked for and never stored.

## The readers

PP-OCRv6 small by PaddleOCR, Apache 2.0, in the ONNX form RapidOCR publishes: a finder (10 MB, where is there writing) and a reader (21 MB, what does
it say). They run in OpenCV, which the app has already. Both come out of the `rapidocr` 3.10.1 package on PyPI, whose address never changes,
and are checked by fingerprint. Not bundled in the download of the app.

The reader knows 18,000 signs. `Engine.SIGNS` holds the places in its list of the ones a date can have; another model needs that list again.

## Home videos

`familyphotos/tapedates.py` goes through a video with ffmpeg, a still for every other second, and reads each one like a photo. Nothing is written: ffmpeg
hands the pictures over in memory. Videos come after the photos, one at a time, behind every other task. Fix the date on a video has "Look for a date in this
video", which reads that one first and leaves the others alone.

* A day counts when it was read in two stills, or clearly in one. A date that is read now and then between many good reads of another is a misread and is left out.
* The first day on the tape is the video's main date, the others are its other dates (`photo_dates`), so it shows up for each of them. Saying yes on the Dates page takes them all.
* `printed_dates.spans` keeps where each day starts. Once the dates are saved, the video's page lists them, and a click plays from there.
* Not ticked beforehand: a day seen in one still only, one that can be read two ways, or January 1.
* A video cut off by Stop is read again from its start. One on a drive that went away stays on the list.

## The widest line first

`Engine` reads one blank line, as wide as a line can be, before anything else. OpenCV 5.1 gets a part of the reader ready for the first line it
sees. After a line of up to 96 dots (12 steps) that part has room for 12 steps only and OpenCV doesn't look again, so on Windows a wider line is written past the
end of it and Windows ends the app at once (0xC0000409 in `cv2.pyd`, nothing in the log). On Linux another part of OpenCV does that work.
Tried on Windows with OpenCV 5.1.0.95: 72 then 400 dots ends the program every time, 400 then 72 then 400 never.

## What was measured (December 2026)

* **Camcorder stills**, 98 real ones at 320 x 240: 68 with a date, 66 read right, 2 not found, none read wrong. None of the 30 without a date got one.
  65 of the 66 were sure enough to be ticked.
* **Sheets of stills** (30 small pictures on one page, 4 real ones): every page gave between 3 and 5 dates in about 2 s. The Dates page never ticks these by itself.
* **Film cameras** (orange '98 6 22): only tried on made-up pictures. The digits are read, but the ' looks like a 0 and the gaps get lost,
  so most aren't offered yet. Needs real scans to work on.
* **Speed**: about 0.1 s for a small still and 0.25 s for a photo on 4 cores, plus reading the file.
* **Home videos**: only tried on made-up tapes (720 x 480, H.264, MPEG-2 and MPEG-4, the date shown for 6 s of each scene). Every date that was whole
  in the picture was found, with the right place, and none read wrong. About 2.5 minutes for an hour of tape on 4 cores. Needs real tapes to confirm.

A line counts only when all of it is a date (`dates_in`); a clock time beside it is fine. A month and a day that could be either way round gives two dates.

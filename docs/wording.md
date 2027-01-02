# Wording guide

Hand-Down Drive should sound like a kind relative sitting next to you: plain, short and calm. Every word in the app, on the
website and in our emails follows this page.

## Who is reading

Write one sentence that works for both of these people. If it only works for one of them, it isn't done.

* **A parent of 32**, on the sofa, with ten minutes. They skim. They want the next button.
* **A grandparent of 74**, on their own, a little worried about breaking something. They read every word. They want to know
  that the photos are safe.

## The rules

1. **Say what happens, in the fewest words that can't be misread.** A label beats a sentence. An instruction or a warning is a whole sentence: who does it, and to what. "Then name each child once, and it looks for them in
   the rest" leaves out who, what and the rest of what.
2. **One idea on the page, and leave the rest out.** The visible line is one sentence, about 10 words. An ⓘ is only for a question people really ask at that spot,
   not for what was cut from the page. How the app does it goes nowhere, unless not knowing makes somebody do the wrong thing. Anything that can lose a photo, cost money or send something away stays visible.
3. **Use the words people already say.** Photo, name, folder, drive, copy. If you would have to explain a word to
   a grandparent, pick another one.
4. **One name for one thing.** Use the word list below everywhere: button, page title, help and email.
5. **Talk about people, not only children.** The library holds grandparents, friends and the dog too.
6. **Say "you" for the person and "Hand-Down Drive" or "the app" for the app.** Never a bare "it" that could be either.
7. **Be honest.** The app looks for a person and gets some wrong. Say "looks for", never "finds every photo".
8. **No hurry, no hype, no scolding.** No exclamation marks in errors. No "simply", "just" or "easy".

## The pieces of a page

| Piece | How to write it | Example |
|---|---|---|
| Name of a page | One or two words, the same in the menu, on the checklist, on the page and in every path | Family and friends |
| Line under a name | One sentence: what you do or get there, so a short name can't be misread | Name someone once, and the app looks for them in your other photos. Then search by name. |
| Status | A fact, with the number first. Two facts go on two lines | 12 groups to name |
| Button | A verb and its thing. It says what happens next | Find family and friends |
| ⓘ hover | One or two sentences. Starts with the answer, never repeats the line beside it | Faces are found on this computer. Nothing is uploaded. |
| Progress | What is happening, how far, what you may do meanwhile | Finding family and friends: 1,200 of 8,000 photos. You can keep using the app. |
| Finished | What you have now, then one button. A finish screen has about 40 words at most | 240 photos saved to your drive |
| Error | What didn't work, what is safe, what to do | The drive didn't answer. Your photos are fine. Check that it's plugged in, then try again. |
| Are you sure? | Name the thing and the number. Say if it can be undone. The button repeats the verb | Delete 3 photos for good? This can't be undone. |
| Nothing here | Why it's empty and how it fills up | No places yet. Select some photos and press "This is…" to name one. |

## Word list

| Say | Not |
|---|---|
| the full app (what a key unlocks, on the website); the full app for 5 people | "$39 to name everyone", paid once (say "no monthly bill"), a key on its own where nobody has read yet what it does |
| Refresh (the page and its button); looking for new photos (while it runs) | scan, rescan (people scan paper photos) |
| Family and friends (the page); Find family and friends (its button) | People, Name faces, Look for faces. "Face" is only for privacy: the permission question, what the app saves about a face, what goes in a shared file, and deleting it |
| find family and friends, check everyone again | detect, re-match, run |
| name someone; a picture (one small picture of somebody, to name) | name a face, tag a person, identify |
| event: what was going on (a birthday, Christmas, a trip) | occasion |
| activity: what was being done (swimming, opening presents) | event, for something people do |
| not named yet; the ones without a name | faces without a name, unsorted, unmatched faces |
| AI tags; tags the AI suggested | tagging run, batch |
| select photos, faces, a drive or a folder; unselect; tick a box | pick, unpick, picked, mark, check ("pick up where you left off" is fine) |
| photos that look alike | near-duplicates |
| what was said in your videos | transcript, transcribed (only the task is called "Video Transcription") |
| hidden photos, locked | vault, encrypted (fine inside an ⓘ) |
| archive: set aside, easy to put back | move to archive status |
| delete for good | permanently remove, purge |
| save the date in the file | write to the file, metadata |
| put back, undo | restore, revert |
| task | job, process, run |
| photo thumbnails, video thumbnails (the small pictures you scroll through) | grid previews, tiles |
| a second copy | clone, backup of the library |
| product key, or key | licence, activation |
| free version | Viewer, trial |
| the photo's own page | viewer |
| label: what a folder's photos are for (Family, Property) | tag, type, category (a tag is on a photo) |
| left out: a folder that isn't in the library | excluded, ignored, work |

"Hand-Down Drive" is the app. "Your drive" is the thing you plug in. "Your library" is the photos in the app, never "the album".

## Names of pages

One or two words, and the same everywhere: the menu, the checklist, the heading and every path in a text. The line under the name says what it does.

| Box | Pages |
|---|---|
| Import | Phone photos, Drive photos, Names and tags |
| Long tasks | Opens straight away. Also the last row of Clean up and Your checklist |
| Clean up | Screenshots, Duplicates, Blurry, Thumbnails, Dates, Archive, Deleted folder |
| Family, events and tags | Family and friends, Events, AI tags, AI suggestions, Speech |
| Share and back up | Copy drive, Share names, Check copy, App on drive, Hidden photos |
| Folders | Your folders, Sort photos, Original folders, Duplicate folders |
| Settings and help | Progress, Help, Updates, Refresh, Product key, Switch drive, Desktop icon, Activity, Report problem, Library details, Video thumbnails, Old AI tags, File list, Open-source parts |

A button keeps its verb: "Find family and friends", "Save dates". A sentence can still say "name someone" or "make a second copy", as long as it isn't the name of a page.

## Counting photos

A count says "photos", also when videos are in it: "292 photos", never "292 photos and videos". Documents are counted apart: "3 photos and 2 documents".
Say both words where there is no count ("Select the photos and videos on the phone"), and where files leave the drive for good, so nobody is surprised that videos go too.
A count of videos alone says "videos".

## Counting an import

One line, the same on every screen (`phTally` in `phones.js`, `tally` in `phones.py`): the total first, then how many were new.

* Some new: "292 photos checked, 180 new ones saved to your drive"
* All new: "180 photos saved to your drive"
* Nothing new: "112 photos checked, all already on your drive"
* Some failed: add ", 3 didn't copy". The total is saved, already there and failed together.
* Still going: say "so far", never a total that can still change.
* On the computer while photos come in, the big line has the total ("1,344 photos from iPhone so far") and the line under the bar what became of
  them ("1,323 new · 21 already on your drive"), and nothing when all of them are new. A number is said once on a page.

## The Progress page

Headings and labels are short titles with capitals, one to four words, because each stands beside a big number: "Photos at Start", "Photos Now", "Pictures You Named", "Photos by Year", "Done", "To Do".

* The line on top always adds up: Photos at Start, then "+1,036 Added" and "−1,325 Removed", then Photos Now. Never "added since" or "cleared".
* "Removed" is deleted for good and moved to the Archive together. Its ⓘ says how many of each.
* The start has its date under it. When it was worked out afterwards, that line says "Estimate for", with an ⓘ.
* A step is "Done" once somebody presses "Mark done", and "Reopen" brings it back. "Done · 5 new" when more came in later.

## Small things

* Sentence case everywhere: "Copy drive", not "Copy Drive". Only the names of tasks and the headings above them (see Tasks in Activity) and the titles on the Progress page have capitals. No full stop on titles, buttons and statuses.
* Numbers as digits, with commas: 1,240 photos. "1 photo", never "1 photo(s)".
* Contractions are good: "can't", "you're", "it's".
* No em dashes, arrow chains, "etc." or "e.g." Write "for example" or "such as".
* Paths to a page use ›: Manage › Clean up › Archive.
* Keyboard shortcuts go in the ⓘ or a hover, never in the main line.
* People in examples are Sam, Theo, Alex and Grandma Jo. Never a real family name.

## Before and after

| Before | After | Rule |
|---|---|---|
| Then name each child once, and it looks for them in the rest | Finds the faces in your photos, so you can put names to them | 1, 5, 6 |
| Re-match using my corrections | Check the other faces again | 3 |
| Write fixed dates into files | Save fixed dates in the files | 3 |
| Lock it away in the hidden vault, out of every copy of this drive | Lock this photo so only you can open it | 2, 3 |
| Scan for new photos | Refresh, with the line "Find photos you put on the drive yourself." | 3, 4 |
| Look for faces, then Name faces (two steps) | Family and friends (one step) | 4 |
| 292 photos and videos checked | 292 photos checked | 3 |
| 340 transcribed, 12 part way | 340 videos done, 12 part way | 3 |
| Couldn't follow the job here. Activity at the top shows how it went. | This page lost track of the task. Open Activity at the top to see how it went. | 1 |

## Tasks in Activity

A task's name is a short title, two to four words with capitals: "Finding Family and Friends", "Finding Blurry Photos", "Identifying Incorrect Dates", "Video Transcription". No "your", no "looking for",
and no second half that explains it: that goes in the ⓘ. The name is the same on Long tasks, in Activity and in the bar at the bottom. On a page of its own it is part of a sentence, without the capitals:
"Finding family and friends: 1,200 of 8,000 photos". Long tasks sorts them under In Progress, Paused, To Do and Done. A task that asks something first, such as which drive, is on the same list with a button in place of a box.

A task that starts by itself has an ⓘ (`JOB_TIPS` in `app.js`): what it is for, and that the photos stay as they are.

## What to leave out

Take a line out when the page already shows it. Don't write:

* how the app checks its own work ("Each one was read back from the drive")
* what didn't happen, or won't ("What came in isn't copied twice")
* an offer for another page's job (another drive, on the page for phones)
* a sentence that repeats a number, bar or button next to it ("Working on 3 tasks, within the limits below")
* a setting that isn't on ("no limit")
* "Come back later", "More may show up later", "You can keep using the app" on a page that isn't an import

Say that photos are safe, or that something can be undone, once: in the question where the person decides. Leave it out of the line at the top,
the ⓘ and the finish line of that same page. With no question, say it once on the page. After an error, always say it.

Keep the few words that say a photo is safe, can be put back, or will be gone for good.

## Before you ship a line

Read it out loud to someone who has never seen the app. Then ask:

1. Do they know what will happen when they press the button?
2. Do they know their photos are safe?
3. Can you take out five more words?

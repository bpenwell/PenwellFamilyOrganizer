# Import with the Immich phone app

The first choice on Import › Phone photos, called "Whole albums". "Selected photos" (LocalSend, up to 999 at a time) is beside it. [Immich](https://immich.app) is a free phone app that backs up whole albums. It is made for people who
run Immich's own photo server at home. Hand-Down Drive answers the phone app itself (`familyphotos/immich.py`), so there is no server to install.

* **Cost:** the app is free in both stores. No account with anyone, no cloud, nothing for us to run.
* **Where it runs:** in Hand-Down Drive, on the computer the drive is plugged into, while the import is on. The import page turns it on when it opens.
* **Ours is our own code.** Immich is AGPL-3.0. `immich.py` was written from its public API description; never copy its code or API file into this repo.
* **Written against** the phone app 4.0.1. An app update can break it, which is why LocalSend stays beside it.

## What to know

* The app must stay open on an iPhone to send steadily. In the background iOS lets it work only now and then, and the import has to be on.
* Photos that are on the drive already aren't sent (below). A few are only recognised once they arrive; they aren't saved twice.
* A phone that signed in with the computer's number (`192.168.1.20`) has to sign in again when that number changes. One that signed in with the drive's name doesn't.
* Photos can't be looked at in Immich: the album is Hand-Down Drive on the computer.
* The app doesn't tell us how many are coming, so our page counts up and the phone shows what is left.
* When the phone leaves Immich, it stops sending and goes on once Immich is open again. After 25 seconds without anything the import page and the bottom bar say
  "Open Immich on your phone to continue". A photo that was cut off (`run["cut"]`) tells us for sure that there is more; otherwise the finish screen only offers it.
* The screen after a batch is a waiting one while the import is on ("Waiting for more photos", the family asked for this): Immich going on is enough, nobody presses anything here.
  "Finish import" turns it off, and only then there is "Import more".

* It also stops when the phone is full: Immich downloads originals that are only in iCloud to the phone before it sends them (seen with a real iPhone, "asset not found on
  iCloud"). We can only guess that from the timing (below), so the ⓘ beside "Open Immich on your phone to continue" says to check the free space.

## What a phone doesn't have to send

The app makes a fingerprint (SHA-1) of each whole file on the phone, gets our list when it opens or comes back, and sends what isn't on it. "Remainder" in Immich is that difference.

* **What we control: the list** (`familyphotos/knownsums.py`). Until 2.80 it held only what Immich had sent to this one computer, so another computer, or photos that
  came by cable, LocalSend or an old backup, meant sending everything again. Now it is made from the drive. New photos get their fingerprint in the scan.
* **Photos from before that** have no fingerprint yet, and making one takes the whole file. Up to 2.84 the app read every photo and video that may be from a phone first ("Finding photos
  your phone can skip"): hours on a big drive, more than sending everything would take, and the phone didn't wait for it. Now nothing is read until a phone sends a photo that is here.
  Then the app reads the next older ones on the drive, 1 GB, and twice as much each time the phone turns out to have those too (`Listing.ahead`). Nobody has to wait for it, and a phone with only
  new photos costs nothing. What was read is kept on the drive.
* **Why that works**, from the source of the app 4.0.1: it sends the newest photo first, and right before each one it looks once more whether the photo is on our list. So what we find while it
  sends still counts, as long as we are ahead of it.
  Tried in December 2026 with the app's own code for the list, the choice of photos and the sending (4.0.1, run on a computer, with a stand-in for the phone's photo library, about 0.2 s for each
  photo): of 300 photos, 280 of them on the drive without a fingerprint, it sent 73 in 6 seconds. Without reading ahead it sent all 300 in 22. Not tried on a real phone with a big drive yet.
* A photo is on the list only while its file is on the drive. One that was changed here (a date saved in it, a crop) counts under the file it was before, which is what the phone has.
* **What Immich decides**: while Immich is open on the phone, the app has it ask for the list again when the list grew (`Immich._tell_apps`, every 5 seconds), also in the middle of sending.
  When it is closed, it asks by itself the next time it opens. It makes the fingerprints
  on the phone, and for a photo that is only in iCloud it has to download it for that. A photo whose file differs (edited on the phone, turned into a JPG by a cable) is sent once and known from then on.
* A photo that was deleted from the drive is never on the list, and is refused when it is sent.

## The same sign-in on every computer

* **The account** goes with the drive (`phone_logins` in the catalog): name, account id and a fingerprint of the phone's key, which lets nobody in. Whichever computer has the drive knows the phone.
  A phone that is removed or signs out is out everywhere. Copies made with Copy drive start without phones.
* What a phone was told is noted on each computer, so when it comes from another one the list starts over: a few seconds, no photos are sent.
* **The address** (`familyphotos/homename.py`): `http://handdown-xxxx.local:53319`, a name made from the library's id that this computer answers for on the home network, as printers do.
  It is the same on every computer and network. The number is still shown first, because not every phone and router knows such names. The page behind the code tries the name on the phone and gives it
  when it works. Not tried with a real iPhone yet.
* Phone and computer still have to be on the same Wi-Fi.

## Each phone signs in for itself

Several phones on one Wi-Fi can send at the same time (`familyphotos/phonelogins.py`, `web/phonelist.js`).

* **A password is good for one phone.** The first phone that signs in with it has it; "Add another phone" makes the next one. The email only shows whose phone it is, any email works.
* The code beside the password opens a page on the phone with a Copy button for each line. Immich can't read a code itself.
* The import page lists the phones and what each is doing: "Sending" from its first photo to its last, "Paused" while the page says to open Immich again, "Connected" when it is
  here and sends nothing. How many photos ever came from it is there before an import only; during one the big line counts. There a phone can be renamed, signed in again or removed. A removed phone can't send anything more; its photos stay.
* New photos of a phone with a name get that name as a tag. Photos that came before it had a name don't.
* Phones that signed in with an earlier version stay signed in.

## Why Immich stops by itself

Read in the source of the phone app 4.0.1 (only read; none of it is here), and it fits what a real import looked like: nearly 2,000 photos in 11 minutes, then 67, then 27, and after a new
sign-in 3 and nothing more, with Immich open on the screen and no error anywhere.

* Immich reads each photo completely before it can send it ("Preparing" on its cloud page). A photo that is only in iCloud is downloaded for that, and there is no time limit on it.
* It then sends the photos that were ready **when it began**, three at a time, and stops without a word. After signing in, after Enable Backup is turned on and after choosing albums, nothing starts
  it again once more photos are ready. Opening Immich does: from the home screen, not by keeping it on the screen.
* **Nothing a server can say starts it again.** So the steps on the import page end with going to the home screen and opening Immich again.
* **How we notice** (`familyphotos/immichlive.py`): the app keeps a line open to its server while it is on the screen (Socket.IO). We answer it now. A line that is open while no photo has come for
  30 seconds, after at least one did, is `why` "idle": the page and the bottom bar say what to do. An import doesn't end by itself while a phone has Immich open.
* Report problem lists when a phone signed in, opened and closed Immich and stopped sending, with counts, never names.

## The space Immich shows

"0 bytes" and "∞" were the numbers of an account without a limit. Immich shows how full the server is only to its owner, so every phone hears that it is the owner (`isAdmin`). The app uses that for
nothing else we would answer.

## Another name for a phone

A phone can be renamed at any time, also while it sends: the sign-in, the count and the photos on their way stay together (`Immich.rename`). Where only capitals changed, its folder stays the same one.

## Why a phone is quiet

* **Immich is open but has stopped** (`idle`): above.
* **Not on this Wi-Fi** (`Links`): while a phone is quiet, the app tries to reach it at its last address. Only a phone that answered before and then missed three times in a row
  is called away; it may be on mobile data, asleep or out of the house, so the page says "seems".
* **Waiting for iCloud** (`icloud`): seen in a real import, three photos every 5 minutes for more than an hour, mostly older ones, while recent ones took a second or two each. The likely reason is
  that Immich gives up on an original in iCloud after 5 minutes. A few photos, then a gap of about 5 minutes, is read as this. We can't see it from here for sure.

## Staying where the phone looks

The Immich app knows one address, `http://<this computer>:53319`, and only says "timeout" when nothing answers there. Windows drops calls to a port nobody listens on, so an
import that is off looks the same from the phone as a computer that is switched off.

* **The port** (`Immich._guard`): an import that began while the last one was still closing used to get another port and keep it, so signed-in phones ran into timeouts
  while the page here looked ready. Now it goes on trying for 53319 every second and takes it as soon as it is free. An import that ends also hangs up on phones that
  keep a connection open, or they would go on talking to the old one.
* **Not answering**: every 15 seconds the app asks itself what a phone asks first, at the same address. After two misses it listens anew; after three the page says that the phone can't reach this
  computer. This can't see a firewall or the Wi-Fi in between.
* **Another address**: each phone's last address is kept, so the list says "Sign in again: this computer has a new address".
* Only the message that the phone can't reach this computer says to close and open both apps. The line that always said so is gone (the family asked for this): a phone that goes quiet gets
  "Open Immich on your phone to continue" after 25 seconds, and an import without a phone turns itself off after 30 minutes.

## Why there is no automatic import

There was a switch, "Import new photos automatically". It kept this computer listening, but the phone decides when Immich may send, so it promised something it couldn't do
(taken out in December 2026; the family asked for this). Instead the page says to open Immich next time.

* **iPhone:** in the background iOS wakes an app for [up to 30 seconds](https://developer.apple.com/documentation/backgroundtasks/choosing-background-strategies-for-your-app), when it likes, and
  [normally not at all](https://developer.apple.com/forums/thread/685525) once the app was swiped away. Nothing on the network can wake it. Background App Refresh has to be on, Low Power Mode off
  (Immich's [guide](https://docs.immich.app/features/mobile-backup) and [FAQ](https://docs.immich.app/FAQ)).
* **Android:** some phones stop it to save battery.
* Hand-Down Drive doesn't start with the computer either, on purpose (the family asked for this).

The computer doesn't fall asleep by itself for 10 minutes after a photo came in (`WifiReceiver.AWAKE`, every kind of phone import).

## Which date a photo gets

The date inside the file, always (`metadata.read_metadata`; for a video the day it was filmed, not the day it was exported). The app's form also has `fileCreatedAt` and
`fileModifiedAt`, but after photos were put on a new phone those can be that day for every photo. They only count for a file without a date of its own, and then the earlier of
the two. Until 2.75 the import folder went by `fileCreatedAt` alone, because a file was read under a made-up name without an ending, and photos whose own date was
a little unsure kept the import's month. Manage › Clean up › Dates finds and fixes those (`filedates.py`).

## How fast

* The app sends **three files at a time**. That number is fixed in the app: no setting changes it, and a server can't ask for more. (A slider was
  [proposed](https://github.com/immich-app/immich/pull/29553) and closed without being added, August 2026.) "1,600 ready" is its queue.
* Each of the three waits for our answer before its next photo, so what we can do is answer sooner. The answer comes once the photo was written, read back and is in
  its folder. With the numbers below, answering before that check (as LocalSend gets it) would save up to another 17%, but a photo that didn't save could then
  be called backed up and be cleared off the phone. So it stays this way.
* Never more than three files are here at once, so `Lanes` (finishing.py) has nothing to find out. Previews and the scan of every 500 photos don't slow the
  receiving: 150 photos took 31.5 s with a scan every 40 photos and 31.4 s with none on the way.
* What a real import waited for is on its finish screen and in Report problem, as for LocalSend.

`tools/bench_phone_import.py --app immich`, 80 photos of 3 MB (30 on the USB stick), made-up Wi-Fi and drives. Before, each answer lost about 40 ms because it went
out as two small pieces and the second waited for the phone to confirm the first (`disable_nagle_algorithm`):

| Drive, Wi-Fi | Before | Now | Wait for each answer |
|---|---|---|---|
| no waits, 60 MB/s | 54 MB/s | 59 MB/s | 57 → 15 ms |
| SSD, 60 MB/s | 46 MB/s | 54 MB/s | 84 → 41 ms |
| USB disk, 40 MB/s | 22 MB/s | 24 MB/s | 253 → 222 ms |
| USB disk, 20 MB/s | 16 MB/s | 17 MB/s | 223 → 178 ms |
| USB stick, 20 MB/s | 8.1 MB/s | 8.2 MB/s | 819 → 804 ms |

On the phone: keep Immich open with the screen on, use 5 GHz Wi-Fi near the router, and know that with "Optimize iPhone Storage" each original comes from iCloud first.

## Safety

* The connection is plain `http`, like our phone page and LocalSend. Someone on the same Wi-Fi who knows how could read along: for home networks only.
* Sending needs the password on the import page (8 characters, for one phone, new every time, and new again after 10 wrong tries).
* A photo counts as backed up only after it was read back from the drive. Immich's "Free Up Space" deletes backed-up photos from the phone, so the import
  page says to make a second copy first.
* We never tell the app that a photo was deleted here, because on Android it can be set to delete it from the phone as well.
* A photo that was deleted or hidden on the drive earlier is refused, so the app shows it as failed instead of as backed up.

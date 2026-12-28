# Import with the Immich phone app

The first choice on Import › Phone photos, called "Whole albums". "Hand-picked" (LocalSend, up to 999 at a time) is beside it. [Immich](https://immich.app) is a free phone app that backs up whole albums. It is made for people who
run Immich's own photo server at home. Hand-Down Drive answers the phone app itself (`familyphotos/immich.py`), so there is no server to install.

* **Cost:** the app is free in both stores. No account with anyone, no cloud, nothing for us to run.
* **Where it runs:** in Hand-Down Drive, on the computer the drive is plugged into, while the import is on. The import page turns it on when it opens.
* **Ours is our own code.** Immich is AGPL-3.0. `immich.py` was written from its public API description; never copy its code or API file into this repo.
* **Written against** the phone app 4.0.1. An app update can break it, which is why LocalSend stays beside it.

## What to know

* The app must stay open on an iPhone to send steadily. In the background iOS lets it work only now and then, and the import has to be on.
* The first time it sends everything in the chosen albums. Photos that are on the drive already are recognised once they arrive and aren't saved twice.
* If the computer gets another address on the network, the phone has to sign in again.
* Photos can't be looked at in Immich: the album is Hand-Down Drive on the computer.
* The app doesn't tell us how many are coming, so our page counts up and the phone shows what is left.
* When the phone leaves Immich, it stops sending and goes on once Immich is open again. After 25 seconds without anything the import page and the bottom bar say
  "Open Immich on your phone to continue". A photo that was cut off (`run["cut"]`) tells us for sure that there is more; otherwise the finish screen only offers it.

* It also stops when the phone is full: Immich downloads originals that are only in iCloud to the phone before it sends them (seen with a real iPhone, "asset not found on
  iCloud"). We can only guess that from the timing (below), so the ⓘ beside "Open Immich on your phone to continue" says to check the free space.

## Each phone signs in for itself

Several phones on one Wi-Fi can send at the same time (`familyphotos/phonelogins.py`, `web/phonelist.js`).

* **A password is good for one phone.** The first phone that signs in with it has it; "Add another phone" makes the next one. The email only shows whose phone it is, any email works.
* The code beside the password opens a page on the phone with a Copy button for each line. Immich can't read a code itself.
* The import page lists the phones, what each is doing and how many photos came from it. There a phone can be renamed, signed in again or removed. A removed phone can't send anything more; its photos stay.
* New photos of a phone with a name get that name as a tag. Photos that came before it had a name don't.
* Phones that signed in with an earlier version stay signed in.

## Why a phone is quiet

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
* The import page always has the line "No new photos coming in? Close Hand-Down Drive and Immich, then open both again."

## Import new photos automatically

A tick in Whole albums, and under the phones during an import (`familyphotos/always.py`, `web/always.js`), off until somebody ticks it. While the app is open and the drive is plugged in,
Immich can send without the import page, and the 10 and 30 minute stops don't apply.

* Kept for each library on this computer, never on the drive: opening somebody else's drive doesn't bring this phone's photos into it.
* Only Immich is answered while the import page is closed. This computer isn't announced to LocalSend then.
* Finish keeps it on (it listens again 20 seconds later). Cancel, and Stop in Activity, turn it off.
* Another network: it moves to this computer's new address by itself, and the phone has to sign in there once.
* It needs a key, as every import. Turning it off never does.
* **What the switch can't do.** It keeps this computer's side listening; when a phone sends in the background is up to the phone. Immich's guide
  ([mobile backup](https://docs.immich.app/features/mobile-backup), [FAQ](https://docs.immich.app/FAQ), read December 2026): on an iPhone, Background App Refresh has to be on,
  Low Power Mode stops it, and iOS picks the moment, more often for an app that is opened often. On Android some phones stop it to save battery. The turns are short, so the first
  thousands of photos need Immich open. "What your phone needs" under the tick says this, open right after ticking (`phAlwaysNeeds`).
* The computer has to be awake. For 10 minutes after a photo came in it doesn't fall asleep by itself (`WifiReceiver.AWAKE`, every kind of phone import). While it only waits it may
  sleep, and then no phone reaches it.
* Hand-Down Drive doesn't start with the computer, on purpose (the family asked for this).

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

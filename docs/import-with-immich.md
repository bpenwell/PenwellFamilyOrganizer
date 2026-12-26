# Import with the Immich phone app

The first choice on Import › From phone, called "Whole albums". "Photos you pick" (LocalSend, up to 999 at a time) is beside it. [Immich](https://immich.app) is a free phone app that backs up whole albums. It is made for people who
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
  iCloud"). We can't tell that from here, so the ⓘ beside "Open Immich on your phone to continue" says to check the free space.

## Safety

* The connection is plain `http`, like our phone page and LocalSend. Someone on the same Wi-Fi who knows how could read along: for home networks only.
* Sending needs the password on the import page (8 characters, new every time, and new again after 10 wrong tries).
* A photo counts as backed up only after it was read back from the drive. Immich's "Free Up Space" deletes backed-up photos from the phone, so the import
  page says to make a second copy first.
* We never tell the app that a photo was deleted here, because on Android it can be set to delete it from the phone as well.
* A photo that was deleted or hidden on the drive earlier is refused, so the app shows it as failed instead of as backed up.

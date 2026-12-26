# Import with the Immich phone app (trial)

LocalSend stops at 999 photos at a time. [Immich](https://immich.app) is a free phone app that backs up whole albums. It is made for people who
run Immich's own photo server at home. Hand-Down Drive answers the phone app itself (`familyphotos/immich.py`), so there is no server to install.

* **Cost:** the app is free in both stores. No account with anyone, no cloud, nothing for us to run.
* **Where it runs:** in Hand-Down Drive, on the computer the drive is plugged into, while the import is on and only after Immich was picked there.
* **Ours is our own code.** Immich is AGPL-3.0. `immich.py` was written from its public API description; never copy its code or API file into this repo.
* **Written against** the phone app 4.0.1. An app update can break it, which is why LocalSend stays the main way.

## What to know

* The app must stay open on an iPhone to send steadily. In the background iOS lets it work only now and then, and the import has to be on.
* The first time it sends everything in the chosen albums. Photos that are on the drive already are recognised once they arrive and aren't saved twice.
* If the computer gets another address on the network, the phone has to sign in again.
* Photos can't be looked at in Immich: the album is Hand-Down Drive on the computer.
* The app doesn't tell us how many are coming, so our page counts up and the phone shows what is left.

## Safety

* The connection is plain `http`, like our phone page and LocalSend. Someone on the same Wi-Fi who knows how could read along: for home networks only.
* Sending needs the password on the import page (8 characters, new every time, and new again after 10 wrong tries).
* A photo counts as backed up only after it was read back from the drive. Immich's "Free Up Space" deletes backed-up photos from the phone, so the import
  page says to make a second copy first.
* We never tell the app that a photo was deleted here, because on Android it can be set to delete it from the phone as well.
* A photo that was deleted or hidden on the drive earlier is refused, so the app shows it as failed instead of as backed up.

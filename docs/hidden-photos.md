# Privacy levels and hidden photos (2.6.0)

Every photo has one of four levels:

| Level | Shared with copies of the drive | In searches |
|---|---|---|
| Hidden | No (locked in the vault) | Never |
| Low priority | Yes | Last |
| Normal | Yes | By date |
| Favorite | Yes | First |

Favorite, Normal and Low priority are `photos.priority` (1, 0, -1). They only change the order of searches
(words in the search box); browsing by date, folder or event keeps date order. They can be set in the viewer
and with Priority… on the bar for selected photos, filtered in the Filters panel, and "favorites" in the search
box finds only starred photos.

## Why hiding can't be a flag

The family shares photos by copying a whole drive (photos plus `_PhotoLibrary`). A "hidden" flag in the
catalog would travel with the copy, the file would still be on it, and the preview, tile cache, face crops,
`stories.json` and the AI tagging work files would all show it. So hiding takes the photo out of the library
altogether and keeps it only in encrypted form.

## How it works

* `Vault/vault.json` holds a random 256-bit key, wrapped twice with AES-GCM: once under a key derived from
  the passcode (scrypt, n=2^15, r=8, p=1, random salt), once under one derived from a recovery code
  (24 characters, 120 bits) shown when the vault is set up. Changing the passcode or the recovery code
  re-wraps the key; nothing else is rewritten. Neither secret is stored anywhere.
* Each hidden photo is a folder `Vault/<random 32 hex>/` with `data` (the file), `thumb` (its preview), `meta`
  (catalog row, tags, faces, lineage, stories, original path) and `extra-N` (crop/date backups and its .srt
  transcript). Every file is sealed in 1 MiB pieces with AES-256-GCM; the folder id, part name, piece number
  and a "last piece" flag are bound into each piece, so pieces can't be swapped, reordered or cut off. A video
  can be played from the middle without unsealing the rest.
* Hiding: seal everything, read the sealed file back and compare SHA-256, then in one transaction delete the
  catalog rows (with `PRAGMA secure_delete`) and note the files to wipe in `vault_wipe`; then overwrite the
  original, preview and backups with zeros and delete them, drop the tiles and face crops from the drive's and
  this computer's caches, rewrite `stories.json`, and take the photo out of `claude-tags/`, `claude-work/` and `plans/`.
  If the app stops half way, `vault_wipe` is finished the next time the library opens.
* The caches and the lists that only name the photo are done once for everything that was confirmed (`vault.finish_tidy`), not after
  each photo: on a drive with 140,000 photos those lists took a second per photo, more than sealing it. What is left to do is noted in
  `vault_scrub` in the transaction that takes the photo out, and is finished when the queue is empty, before a pause, on Stop, every
  5 minutes of a long hide, and when the library opens.
* Hiding, putting back and deleting run in the background (`vault.VaultJob`). The photos leave the page as soon as it's confirmed, more
  can be added, and a delete or archive confirmed meanwhile waits for its turn (and the other way round). Photos still to go are in
  `vault_todo`: if the app is closed first, the home page says so and offers to hide them. Only ids of photos that are still in the
  library are kept there, and none of these tables goes into a handed-down copy.
* Exact copies elsewhere on the drive (same content key, SHA-1 or quick hash) and AI-sharpened copies are
  offered for hiding too, ticked by default.
* The unlocked key lives only in the app's memory, locks after 15 minutes without use, and is dropped when the
  library closes. Hidden previews and files are served from memory with `Cache-Control: no-store`.
* The Hidden photos page gets the whole list while it's unlocked and searches, filters and sorts it itself, so what is
  typed there never reaches the catalog or a log. A photo that is filtered out is unselected, so Put back and Delete only
  ever touch what is on the page. "Lock now" clears the filters. It opens from Manage, from Filters on the Photos tab, and
  from the line above a search for "hidden".
* Put back unseals the file to its old place (or beside it), and restores the catalog row, tags, faces,
  stories, history and backups. Delete for good removes the sealed folder.
* Libraries whose catalog lives on this computer can't hide photos (the app never writes to those drives).

## What it can't do

* Copies of the drive made before a photo was hidden still have it.
* Someone with a copy can see that a vault exists and how big it is, and can delete it from their copy.
* Someone who knows (or guesses) the passcode, or has the recovery code, can open the vault on their copy.
  At least 8 characters are required because a copy can be attacked offline; a few words work well.
* Overwriting a file with zeros doesn't reach old blocks on an SSD or a copy-on-write disk. A file-by-file copy
  of the drive (what the family does) never carries those, but a sector-by-sector disk image could.
* Forget the passcode and lose the recovery code, and the hidden photos are gone for good.

## Spare copies of the library file

The app saves a spare copy of the names, tags and dates about once a day (`snapshots.py`), on the drive and on the
computer. Hiding a photo wipes all of them; a copy on a computer that wasn't there at the time is wiped the next time the
drive is opened on it, and is never offered for repair. A damaged library file that was set aside is sealed into the vault
(`Vault/kept/`) by the next hide.

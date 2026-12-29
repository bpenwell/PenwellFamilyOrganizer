# Running Hand-Down Drive from the photo drive

Should the app live on the hard drive with the photos instead of being installed on each computer?

**Yes, on Windows and Linux.** (On a Mac the app goes into Applications; see "Known limits".) The same `HandDownDrive.exe` works both ways, and putting it at the top of the drive is what
makes a drive a thing you can hand down: plug it into any Windows computer, open the drive, double-click
`HandDownDrive.exe`, and the library is there. Nothing is installed on that computer unless somebody asks for the desktop icon. The catalog
(`_PhotoLibrary/`) already lives on the drive and stores every path relative to the drive root, so the drive
letter never mattered to the catalog. Keep the computer copy working too: some families will still want a
desktop shortcut, and the exe doesn't care where it runs from.

## An icon on the desktop

There is no setup program, on purpose: a second .exe would be one more thing Windows warns about, releases must carry exactly
one .exe, and the same file has to run from the drive and update itself. The app does the useful part of a setup program itself
(`desktopicon.py`): its first page and Manage › Desktop icon offer to put an icon on the desktop. Started from a USB drive
or from Downloads, it first saves a copy in `%LOCALAPPDATA%\Programs\Hand-Down Drive\`, because an icon that points at a drive
letter or into Downloads soon opens nothing. The copy updates itself, and a newer app started from the drive renews it.
Taking the icon off removes that copy too (unless it's the one that is open).

## What was missing or broken, and what 2.14.0 changes

| Problem when the exe lives on the drive | Now |
| --- | --- |
| Nothing put the app on the drive (the drive's README already told family to double-click it there). | Manage › App on drive copies the running exe to the top of the drive and notes its version in `_PhotoLibrary/app.json`. It offers to update an older copy. |
| On a computer that had never seen the drive, the app opened on the drive picker (no "opened last time"). | Started from a drive with a library, the app opens that library at once. The picker lists that drive first ("The app runs from this drive"). The system drive (C:) is never opened this way. |
| Unplugging the drive, or plugging it back under another letter, left the app pointing at the old path: file and catalog errors everywhere. | Every request checks that the open library is still there (its `library.json` id). If the drive comes back anywhere, the library is opened again by itself; until then the page says the drive isn't connected. A different drive that took the old letter isn't mistaken for it. |
| The exe's Python code is read from the exe file itself. With the exe on a USB drive that was re-plugged, any part of the app not loaded yet failed to load. | A copy running from a drive other than the system drive imports all its modules (and numpy, OpenCV, Pillow's formats) at start. |

## What stays per computer (on purpose)

Settings, the log and the fast tile cache stay in
`%LOCALAPPDATA%\FamilyPhotos` on each computer (`~/Library/Application Support/FamilyPhotos` on a Mac, `~/.local/share/FamilyPhotos` on Linux). That keeps the drive free of anything private and keeps browsing
fast. The face models and the speech program are inside the app, so they work on a new computer without a download.

## Tools downloaded once are on the drive

What the app downloads the first time it's used (what speech to text needs to understand speech, the pet finder, the reader for printed
dates, sharpening) is saved in `_PhotoLibrary/Tools` (`downloads.py`), so every computer the drive is plugged into has it: Windows, Mac or
Linux. When the drive can't take it (it can only be read, or has less than 2 GB to spare) it goes in the app data folder of the computer.
Tools downloaded before 2.90 are copied onto the drive the next time a task uses them. Files on the drive are checked against their known
fingerprint before use, and programs aren't started from the drive: sharpening is unpacked on the computer first. They stay out of a copy
that is handed down. `.github/workflows/downloads.yml` checks every week that all of them can still be downloaded.

The product key is kept on the drive as well (`_PhotoLibrary/product-key.json`), so it's entered once and known on
every computer the drive is plugged into. Manage › Copy drive leaves it out: whoever gets the copy looks,
searches and plays for free, and adds their own key to organize. Anyone holding the drive itself can use its key.

## Known limits

* **One app for each system.** `HandDownDrive.exe` for Windows and `HandDownDrive.AppImage` for Linux can lie side by side at the
  top of the drive, and Hand down a copy takes along every one that is there. The Mac app isn't carried on the drive: macOS wants
  apps from elsewhere allowed on each Mac, and an .app is a folder of many small files. `START HERE.txt` on a copy says where Mac owners get it.
* **NTFS on a Mac.** A Mac only reads an NTFS drive, so the library on it doesn't open there. The app says so, and Hand down
  a copy says so before it copies to such a drive. exFAT works on all three.
* **File system.** Never FAT32 (4 GB file limit cuts long videos). NTFS is the safer choice for families with only Windows
  families because it journals, which matters when someone pulls the drive out. exFAT if the family also has a Mac.
* **Unplugging.** No system can safely eject a drive while a program on it is running. Close the app first
  (the App on drive page says so).
* **Start-up time.** The one-file exe unpacks itself to the computer's temp folder at every start. From a USB 3
  drive that's a few seconds; from USB 2 it's slower. A one-folder build would be worse on USB (thousands of
  small files).
* **No autorun.** Windows hasn't started programs from USB drives by itself since Windows 7, so people open the
  drive and double-click. A printed quick-start card in the box and a clear drive name help.
* **SmartScreen and antivirus.** The exe is unsigned until signing is turned on (`signing.md`). Do that before
  selling preloaded drives, so Windows shows the publisher instead of "unknown publisher".
* **Two copies.** Only one copy runs at a time. Starting the drive's copy while a computer copy is open brings
  the open one forward; select the drive there.

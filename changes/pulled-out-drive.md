patch

Pulling out a USB drive while the app is reading from it is now less likely to close the app without a word. The app used a faster way of reading that can't recover when the drive is suddenly gone. It now uses that only on the computer's own drive.

- On a test library of 60,000 photos, opening pages and searching took about as long as before.

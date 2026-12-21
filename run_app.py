"""Entry point used by PyInstaller to build 'HandDownDrive.exe'."""
import sys

from familyphotos.__main__ import main

if __name__ == "__main__":
    sys.exit(main())

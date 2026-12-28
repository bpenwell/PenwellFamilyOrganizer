"""Download the face models, and the one that sees whether there is a person in a photo, into familyphotos/models (CI runs this before building the exe).

The app can also fetch them itself on first use; bundling them means it works offline.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from familyphotos import faces, pets  # noqa: E402


def fetch(dest: str, models: dict | None = None, tries: int = 4, wait: float = 5.0) -> None:
    """A download that came in broken or not at all is tried again: one bad moment shouldn't end a whole build."""
    for n in range(1, tries + 1):
        try:
            return faces.download_models(dest, models=models)  # skips files already there with the right fingerprint
        except (OSError, RuntimeError) as e:
            if n == tries:
                raise
            print(f"Try {n} of {tries} didn't work ({e}). Trying again.", flush=True)
            time.sleep(wait * n)


if __name__ == "__main__":
    dest = os.path.join(os.path.dirname(os.path.abspath(faces.__file__)), "models")
    fetch(dest)
    fetch(dest, {"gate": pets.MODELS["gate"]})
    print("Models ready in", dest, sorted(os.listdir(dest)))

"""Download the face models, and the one that sees whether there is a person in a photo, into familyphotos/models (CI runs this before building the exe).

The app can also fetch them itself on first use; bundling them means it works offline.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from familyphotos import faces, pets  # noqa: E402

if __name__ == "__main__":
    dest = os.path.join(os.path.dirname(os.path.abspath(faces.__file__)), "models")
    faces.download_models(dest)  # skips files already there with the right fingerprint
    faces.download_models(dest, models={"gate": pets.MODELS["gate"]})
    print("Models ready in", dest, sorted(os.listdir(dest)))

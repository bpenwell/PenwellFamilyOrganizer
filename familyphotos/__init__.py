"""Hand-Down Drive (formerly Kinshelf, and Family Photos before that): a portable viewer and organizer that lives on each photo drive."""
__version__ = "2.100.0"
APP_NAME = "Hand-Down Drive"
# Kept on purpose after the rename from "Family Photos": the settings/cache folder (%LOCALAPPDATA%\FamilyPhotos),
# the FAMILYPHOTOS_* variables, the "FamilyPhotos/" server header older copies look for when handing over,
# and each drive's _PhotoLibrary folder. Changing any of them would orphan existing installs.

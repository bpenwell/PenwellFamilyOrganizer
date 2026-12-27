"""Import › "Import new photos automatically": while the app is open, the phone's Immich app (immich.py) can send at any time, without
the import page and without the ways an import ends by itself. Off until somebody turns it on.

* Kept for each library on this computer (`settings.json`), never on the drive: opening somebody else's drive doesn't pour this
  family's phone into it.
* It is an ordinary `WifiReceiver` with `always` set: the same checks, folders, bottom bar and sorting. LocalSend and the phone page
  only show themselves while the import page is open (`WifiReceiver.resting`).
* `server._keep_receiving` looks every few seconds: starts it when the drive opens, again after an import was finished, and on the
  new address when this computer joined another network. Cancel, or Stop in Activity, turns the switch off too: nothing starts again
  behind the back of somebody who stopped it.
"""
from __future__ import annotations

import threading

from . import paths

EVERY = 5.0   # seconds between two looks
AFTER = 20.0  # an import that was finished: the page still shows what came in

_lock = threading.Lock()
trouble = ""  # why it can't listen now, in words


def _key(lib) -> str:
    return str((lib.info or {}).get("id") or "")


def _all() -> dict:
    got = paths.settings().get("always_receive")
    return got if isinstance(got, dict) else {}


def on(lib) -> bool:
    return bool(_key(lib)) and _key(lib) in _all()


def address(lib) -> str:
    """The address somebody picked for this computer, when it has more than one."""
    return str(_all().get(_key(lib)) or "")


def turn(lib, want: bool, ip: str = "") -> None:
    global trouble
    with _lock:
        s, k = paths.settings(), _key(lib)
        kept = {**_all()}
        if want and k:
            kept[k] = ip or kept.get(k, "")
        else:
            kept.pop(k, None)
        s["always_receive"] = kept
        paths.save_settings(s)
        trouble = ""

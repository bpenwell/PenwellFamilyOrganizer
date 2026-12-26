"""The finished app makes pictures of documents: the part that draws PDFs is in the download and works. Standard library only.

    python tests/smoke_documents.py dist/HandDownDrive.exe

(Not collected by pytest. smoke_app.py does the same on a Mac and on Linux.)"""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def look(call, wait_for, drive: str) -> None:
    from tests import sample_documents as papers

    papers.pdf(os.path.join(drive, "Papers", "house deed.pdf"), ["Warranty deed", "Lot 7 of the Orchard Hill plan"])
    papers.docx(os.path.join(drive, "Papers", "apple pie.docx"), "Apple pie", ["- 6 apples"])
    papers.xls(os.path.join(drive, "Papers", "trips.xls"), [["Where", "Miles"], ["Lake house", 212.0]])
    d = call("/api/drives")["drives"][0]
    call("/api/scan", {"volume_id": d["volume_id"], "store": "drive", "include_documents": True})
    names = ("house deed.pdf", "apple pie.docx", "trips.xls")

    def ready():
        items = {i["filename"]: i for i in call("/api/documents")["items"]}
        return items if all(n in items and items[n]["thumb"] for n in names) else None

    items = wait_for(ready, 120, "the pictures of documents")
    for n in names:
        assert call(f"/thumb/{items[n]['id']}?s=l", raw=True)[:3] == b"\xff\xd8\xff", n
    assert b"6 apples" in call(f"/media/{items['apple pie.docx']['id']}/page", raw=True)
    assert b"Lake house" in call(f"/media/{items['trips.xls']['id']}/page", raw=True)
    print("documents OK")


def main(program: str) -> None:
    from functools import partial

    from tests import smoke_app

    port = 8795  # its own: the copy an earlier step opened can still be there on the usual one
    call, wait_for = partial(smoke_app.call, port=port), smoke_app.wait_for
    work = tempfile.mkdtemp()
    drive = os.path.join(work, "drive")
    os.makedirs(drive)
    env = dict(os.environ, FAMILYPHOTOS_NO_BROWSER="1", FAMILYPHOTOS_NO_UPDATE_CHECK="1", FAMILYPHOTOS_ROOTS=drive, FAMILYPHOTOS_DATA=os.path.join(work, "data"))
    p = subprocess.Popen([os.path.abspath(program), "--port", str(port)], env=env)
    try:
        wait_for(lambda: call("/api/status"), 90, "the app")
        assert p.poll() is None, "another copy of the app answered"
        look(call, wait_for, drive)
    finally:
        if sys.platform == "win32":  # the exe starts itself once more: both go
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], stdout=subprocess.DEVNULL)
        else:
            p.terminate()
        p.wait(20)


if __name__ == "__main__":
    main(sys.argv[1])

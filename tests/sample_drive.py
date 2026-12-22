"""Build a small fake photo drive for tests and demos (no real family photos)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

from PIL import Image, ImageDraw

XMP = """<?xpacket begin='' id='W5M0MpCehiHzreSzNTczkc9d'?>
<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:lr="http://ns.adobe.com/lightroom/1.0/">
<dc:subject><rdf:Bag><rdf:li>Alex</rdf:li><rdf:li>beach</rdf:li></rdf:Bag></dc:subject>
<lr:hierarchicalSubject><rdf:Bag><rdf:li>People|Alex</rdf:li><rdf:li>Places|USA|Maine|Bar Harbor</rdf:li></rdf:Bag></lr:hierarchicalSubject>
</rdf:Description></rdf:RDF></x:xmpmeta>
<?xpacket end='w'?>"""


def _img(path, color, size=(800, 600), exif_date=None, gps=None, xmp=None, make=None, model=None, fmt=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    im = Image.new("RGB", size, color)
    d = ImageDraw.Draw(im)
    d.ellipse((size[0] // 4, size[1] // 4, size[0] * 3 // 4, size[1] * 3 // 4), fill=(255, 255, 255))
    d.text((10, 10), os.path.basename(path), fill=(0, 0, 0))
    exif = Image.Exif()
    if make:
        exif[271] = make
    if model:
        exif[272] = model
    if exif_date:
        exif.get_ifd(0x8769)[36867] = exif_date
    if gps:
        lat, lon = gps

        def dms(v):
            v = abs(v)
            d_ = int(v)
            m = int((v - d_) * 60)
            s = round(((v - d_) * 60 - m) * 60, 2)
            return (d_, m, s)

        g = exif.get_ifd(0x8825)
        g[1] = "N" if lat >= 0 else "S"
        g[2] = dms(lat)
        g[3] = "E" if lon >= 0 else "W"
        g[4] = dms(lon)
    kw = {"exif": exif}
    if xmp:
        kw["xmp"] = xmp.encode()
    im.save(path, fmt or "JPEG", quality=85, **kw) if (fmt or "JPEG") == "JPEG" else im.save(path, fmt)


def build(root: str) -> str:
    if os.path.exists(root):
        shutil.rmtree(root)
    P = os.path.join(root, "Pictures")
    _img(f"{P}/2005 Lake Trip/DSC0001.jpg", (40, 90, 160), exif_date="2005:07:04 10:00:00", make="Canon", model="Canon PowerShot A75")
    _img(f"{P}/2005 Lake Trip/DSC0002.jpg", (40, 100, 170), exif_date="2005:07:04 14:30:00", make="Canon", model="Canon PowerShot A75")
    _img(f"{P}/2005 Lake Trip/DSC0003.jpg", (60, 100, 140), exif_date="2005:07:06 19:45:00", make="Canon", model="Canon PowerShot A75")
    _img(f"{P}/2005 Lake Trip/DSC0004.jpg", (60, 100, 140), exif_date="2005:07:10 09:00:00", make="Canon", model="Canon PowerShot A75")
    _img(f"{P}/Maine/IMG_1001.jpg", (200, 120, 40), exif_date="2012:08:15 20:10:00", gps=(44.3876, -68.2039), xmp=XMP,
         make="Apple", model="iPhone 4S")
    _img(f"{P}/Phone Backup/IMG_20090704_153012.jpg", (90, 160, 60))  # date only in name
    _img(f"{P}/Downloads 2016-03-02/scan0001.jpg", (150, 140, 120))   # folder date (download date)
    _img(f"{P}/Misc/old print.png", (170, 160, 150), fmt="PNG")        # no date at all
    os.makedirs(f"{P}/Copies", exist_ok=True)
    shutil.copy2(f"{P}/2005 Lake Trip/DSC0001.jpg", f"{P}/Copies/DSC0001 (copy).jpg")
    os.makedirs(os.path.join(root, "Documents", "Letters"), exist_ok=True)
    with open(os.path.join(root, "Documents", "Letters", "1994-08-02 letter from grandma.txt"), "w") as f:
        f.write("Dear kids, the garden is doing well this year.\n")
    Image.new("RGB", (200, 260), (255, 255, 255)).save(os.path.join(root, "Documents", "recipe card.pdf"))
    with open(f"{P}/Misc/broken.jpg", "wb") as f:
        f.write(b"\xff\xd8\xff\xe0" + b"not really a jpeg" * 300)
    with open(f"{P}/Misc/Thumbs.db", "wb") as f:
        f.write(b"x" * 5000)
    os.makedirs(os.path.join(root, "System Volume Information"), exist_ok=True)
    _img(os.path.join(root, "System Volume Information", "skip.jpg"), (0, 0, 0))
    ff = shutil.which("ffmpeg")
    if ff:
        os.makedirs(os.path.join(root, "Videos"), exist_ok=True)
        subprocess.run(
            [ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=duration=4:size=320x240:rate=10",
             "-metadata", "creation_time=1996-06-14T18:00:00Z", "-pix_fmt", "yuv420p",
             os.path.join(root, "Videos", "1996 Birthday.mp4")],
            check=True,
        )
    return root


if __name__ == "__main__":
    print(build(sys.argv[1] if len(sys.argv) > 1 else "/tmp/fp-sample-drive"))


HEIC = {(200, 60, 40): "red", (40, 160, 60): "green", (90, 90, 90): "grey"}


def heic(path: str, picture, date: str = "2022:05:01 10:00:00") -> None:
    """An iPhone photo as HEIC (a drawn picture from tests/heic): `picture` is one of HEIC's colours, or "upright"."""
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "heic", f"{HEIC.get(picture, picture)}.heic")
    with open(src, "rb") as f:
        data = f.read()
    assert data.count(b"2022:05:01 10:00:00") == 1 and len(date) == 19
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data.replace(b"2022:05:01 10:00:00", date.encode("ascii")))

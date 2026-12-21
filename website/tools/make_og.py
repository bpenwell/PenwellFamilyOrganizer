"""Draw the Hand-Down Drive social card and touch icon from the shapes in site/assets/logo.svg (Pillow only)."""
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "site" / "assets"

def logo(size):
    S = 4 * size  # draw big, shrink for smooth edges
    k = S / 256
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    R = lambda x, y, w, h, r, c: d.rounded_rectangle([x*k, y*k, (x+w)*k, (y+h)*k], r*k, fill=c)
    R(8, 8, 240, 240, 56, "#1f4b5a")
    R(44, 70, 40, 122, 7, "#e9a23b"); R(44, 92, 40, 8, 0, "#c9821f"); R(44, 160, 40, 8, 0, "#c9821f")
    R(94, 88, 84, 104, 8, "#fbf4e6"); R(104, 98, 64, 72, 3, "#bfe1ed")
    d.ellipse([140*k, 106*k, 160*k, 126*k], fill="#ef7f5a")
    d.polygon([(x*k, y*k) for x, y in [(104,170),(104,152),(124,132),(140,148),(150,140),(168,158),(168,170)]], fill="#3f8f6b")
    lean = Image.new("RGBA", (S, S), (0, 0, 0, 0)); ld = ImageDraw.Draw(lean)
    ld.rounded_rectangle([188*k, 84*k, 218*k, 192*k], 6*k, fill="#d9634c"); ld.rectangle([188*k, 104*k, 218*k, 111*k], fill="#b54a36")
    im.alpha_composite(lean.rotate(-14, center=(214*k, 192*k), resample=Image.BICUBIC))
    R(30, 190, 196, 14, 7, "#fbf4e6")
    return im.resize((size, size), Image.LANCZOS)

def font(px):
    for name in ("georgiab.ttf", "Georgia Bold.ttf", "DejaVuSerif-Bold.ttf"):
        try: return ImageFont.truetype(name, px)
        except OSError: pass
    return ImageFont.load_default(px)

card = Image.new("RGB", (1200, 630), "#f3e6cf")
d = ImageDraw.Draw(card)
d.rectangle([0, 560, 1200, 630], fill="#3b2416")
card.paste(i := logo(300), (90, 150), i)
d.text((440, 215), "Hand-Down Drive", font=font(72), fill="#2a1a10")
d.text((446, 340), "Every face, name and story\ngoes with every copy.", font=font(44), fill="#7e2e10", spacing=12)
d.text((90, 578), "Windows · pay once · nothing uploaded", font=font(30), fill="#f3e6cf")
card.save(OUT / "og.png", optimize=True)
icon = Image.new("RGB", (180, 180), "#1f4b5a"); icon.paste(i := logo(180), (0, 0), i)
icon.save(OUT / "apple-touch-icon.png", optimize=True)

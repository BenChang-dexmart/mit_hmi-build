"""Regenerate the installer wizard images from the company logo JPG.

Usage: python3 -E -s packaging/make_wizard_images.py /path/to/DEXMART-LOGO_BLACK.jpg
(not -I: that drops this folder from the path, and the ring comes from make_icons.py)

Writes packaging/windows/wizard/large-<scale>.bmp (left panel of the welcome and finish pages) and
small-<scale>.bmp (top right of the other pages). BMP, not PNG: Inno Setup reads PNG only from 6.5.2 on.
"""

import sys
from pathlib import Path

from make_icons import mark
from PIL import Image

HEADER_BG = (0x2B, 0x2B, 0x2B)  # theme.HEADER_BG (table headings); the wizard keeps the dark banner
BRAND_TEAL = (0x00, 0xB4, 0xA0)  # theme.BRAND_TEAL
LARGE = {100: (202, 386), 150: (336, 643), 200: (430, 824)}  # Inno 6.6+ sizes
SMALL = {100: (58, 58), 150: (97, 97), 200: (124, 124)}

OUT = Path(__file__).resolve().parent / "windows" / "wizard"


def wordmark(source: Path) -> Image.Image:
    """The logo with white letters and a transparent background, for the dark panel."""
    rgb = Image.open(source).convert("RGB")
    out = Image.new("RGBA", rgb.size)
    pixels = []
    for r, g, b in rgb.getdata():
        if g - r > 60:  # teal ring: keep
            pixels.append((r, g, b, 255))
        else:  # black letters on white: darkness becomes white opacity
            pixels.append((255, 255, 255, 255 - min(r, g, b)))
    out.putdata(pixels)
    return out.crop(out.getbbox())


def large(size: tuple[int, int], ring: Image.Image, words: Image.Image) -> Image.Image:
    w, h = size
    panel = Image.new("RGB", size, HEADER_BG)
    side = int(w * 0.62)
    disc = ring.resize((side, side), Image.LANCZOS)
    panel.paste(disc, ((w - side) // 2, int(h * 0.22)), disc)
    text_w = int(w * 0.82)
    text = words.resize((text_w, round(words.height * text_w / words.width)), Image.LANCZOS)
    panel.paste(text, ((w - text_w) // 2, int(h * 0.22) + side + int(h * 0.08)), text)
    stripe = max(2, h // 100)
    panel.paste(BRAND_TEAL, (0, h - stripe, w, h))
    return panel


def small(size: tuple[int, int], ring: Image.Image) -> Image.Image:
    w, h = size
    tile = Image.new("RGB", size, (255, 255, 255))
    side = min(w, h)
    disc = ring.resize((side, side), Image.LANCZOS)
    tile.paste(disc, ((w - side) // 2, (h - side) // 2), disc)
    return tile


def main(source: Path) -> None:
    ring, words = mark(source), wordmark(source)
    OUT.mkdir(exist_ok=True)
    for scale, size in LARGE.items():
        large(size, ring, words).save(OUT / f"large-{scale}.bmp")
    for scale, size in SMALL.items():
        small(size, ring).save(OUT / f"small-{scale}.bmp")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(Path(sys.argv[1]))

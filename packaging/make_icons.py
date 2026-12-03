"""Regenerate the HMI icons from the company logo JPG.

Usage: python3 -I packaging/make_icons.py /path/to/DEXMART-LOGO_BLACK.jpg

Writes src/dexmart_hmi/assets/icon-32.png, icon-256.png, logo-28.png, logo-56.png and
packaging/windows/DexmartHMI.ico.
"""

import sys
from pathlib import Path

from PIL import Image, ImageDraw

MARK_CENTRE = (449, 125)
MARK_RADIUS = 112
WORK = 1024
ICO_SIZES = [16, 24, 32, 48, 64, 128, 256]

ROOT = Path(__file__).resolve().parents[1]


def mark(source: Path) -> Image.Image:
    box = (
        MARK_CENTRE[0] - MARK_RADIUS,
        MARK_CENTRE[1] - MARK_RADIUS,
        MARK_CENTRE[0] + MARK_RADIUS,
        MARK_CENTRE[1] + MARK_RADIUS,
    )
    big = Image.open(source).convert("RGB").crop(box).resize((WORK, WORK), Image.LANCZOS).convert("RGBA")
    disc = Image.new("L", (WORK, WORK), 0)
    ImageDraw.Draw(disc).ellipse((0, 0, WORK - 1, WORK - 1), fill=255)
    big.putalpha(disc)
    return big


def header_logo(source: Path) -> Image.Image:
    """The whole logo in its own colours, the white paper made transparent (the header is white)."""
    rgb = Image.open(source).convert("RGB")
    out = Image.new("RGBA", rgb.size)
    out.putdata([(r, g, b, 255 - min(r, g, b)) for r, g, b in rgb.getdata()])
    return out.crop(out.getbbox())


def main(source: Path) -> None:
    big = mark(source)
    assets = ROOT / "src" / "dexmart_hmi" / "assets"
    for size in (32, 256):
        big.resize((size, size), Image.LANCZOS).save(assets / f"icon-{size}.png")
    words = header_logo(source)
    for height in (28, 56):
        width = round(words.width * height / words.height)
        words.resize((width, height), Image.LANCZOS).save(assets / f"logo-{height}.png")
    big.save(ROOT / "packaging" / "windows" / "DexmartHMI.ico", sizes=[(s, s) for s in ICO_SIZES])


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(Path(sys.argv[1]))

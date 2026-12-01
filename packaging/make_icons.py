"""Regenerate the HMI icons from the company logo JPG.

Usage: python3 -I packaging/make_icons.py /path/to/DEXMART-LOGO_BLACK.jpg

Writes src/dexmart_hmi/assets/icon-32.png, icon-256.png and packaging/windows/DexmartHMI.ico.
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


def main(source: Path) -> None:
    big = mark(source)
    assets = ROOT / "src" / "dexmart_hmi" / "assets"
    for size in (32, 256):
        big.resize((size, size), Image.LANCZOS).save(assets / f"icon-{size}.png")
    big.save(ROOT / "packaging" / "windows" / "DexmartHMI.ico", sizes=[(s, s) for s in ICO_SIZES])


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(Path(sys.argv[1]))

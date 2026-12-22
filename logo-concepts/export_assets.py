#!/usr/bin/env python3
"""Export the Scrappy emerald pixel mark to PWA, Android and inline SVG assets.

Requires Pillow (only for asset generation, not at app runtime):
    python3 logo-concepts/export_assets.py

Fix constants:
- emerald body #22C55E on near-black tile #0E0E11 / #0A0A0B
- crisp pixel rectangles (no blur)
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw
from generate import SCRAPPY

ROOT = Path(__file__).resolve().parent.parent
BG = (10, 10, 11)        # #0A0A0B
TILE = (14, 14, 17)      # #0E0E11
BORDER = (35, 35, 39)    # #232327
EMERALD = (34, 197, 94)  # #22C55E
EMERALD_HEX = "#22C55E"
SS = 4  # supersampling for rounded background only


def bbox(rows: list[str]) -> tuple[int, int, int, int]:
    xs = [x for row in rows for x, ch in enumerate(row) if ch == "#"]
    ys = [y for y, row in enumerate(rows) if "#" in row]
    return min(xs), max(xs) + 1, min(ys), max(ys) + 1


def runs(rows: list[str]):
    for y, row in enumerate(rows):
        x = 0
        while x < len(row):
            if row[x] != "#":
                x += 1
                continue
            start = x
            while x < len(row) and row[x] == "#":
                x += 1
            yield y, start, x


def max_radius_cells(rows: list[str]) -> tuple[float, float, float]:
    minc, maxc, minr, maxr = bbox(rows)
    cx = (minc + maxc) / 2
    cy = (minr + maxr) / 2
    far = 0.0
    for y, row in enumerate(rows):
        for x, ch in enumerate(row):
            if ch != "#":
                continue
            for px in (x, x + 1):
                for py in (y, y + 1):
                    far = max(far, math.hypot(px - cx, py - cy))
    return cx, cy, far


def render_icon(size: int, maskable: bool = False) -> Image.Image:
    big_size = size * SS
    big = Image.new("RGB", (big_size, big_size), TILE if maskable else BG)
    draw = ImageDraw.Draw(big)
    if not maskable:
        margin = round(16 / 512 * big_size)
        radius = round(112 / 512 * big_size)
        border = max(1, round(2 / 512 * big_size))
        draw.rounded_rectangle(
            [margin, margin, big_size - margin - 1, big_size - margin - 1],
            radius=radius, fill=TILE, outline=BORDER, width=border,
        )
    img = big.resize((size, size), Image.Resampling.LANCZOS)
    draw = ImageDraw.Draw(img)

    minc, maxc, minr, maxr = bbox(SCRAPPY)
    wc, hc = maxc - minc, maxr - minr
    cx, cy, far = max_radius_cells(SCRAPPY)
    if maskable:
        # Stay inside the 80% safe-zone circle.
        cell = max(1, int(0.39 * size / far))
    else:
        cell = max(1, round(0.79 * size / max(wc, hc)))
    ox = round(size / 2 - cx * cell)
    oy = round(size / 2 - cy * cell)
    for y, start, end in runs(SCRAPPY):
        x0, x1 = ox + start * cell, ox + end * cell
        y0, y1 = oy + y * cell, oy + (y + 1) * cell
        draw.rectangle([x0, y0, x1 - 1, y1 - 1], fill=EMERALD)
    return img


def num(value: float) -> str:
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def adaptive_path(view: float = 108.0, safe_radius: float = 32.5) -> str:
    cx, cy, far = max_radius_cells(SCRAPPY)
    cell = safe_radius / far
    mid = view / 2
    parts = []
    for y, start, end in runs(SCRAPPY):
        x0 = mid + (start - cx) * cell
        x1 = mid + (end - cx) * cell
        y0 = mid + (y - cy) * cell
        y1 = mid + (y + 1 - cy) * cell
        parts.append(f"M{num(x0)} {num(y0)}H{num(x1)}V{num(y1)}H{num(x0)}Z")
    return " ".join(parts)


def inline_path(view: float = 16.0) -> str:
    cx, cy, _ = max_radius_cells(SCRAPPY)
    mid = view / 2
    parts = []
    for y, start, end in runs(SCRAPPY):
        x0 = mid + (start - cx)
        x1 = mid + (end - cx)
        y0 = mid + (y - cy)
        y1 = mid + (y + 1 - cy)
        parts.append(f"M{num(x0)} {num(y0)}H{num(x1)}V{num(y1)}H{num(x0)}Z")
    return " ".join(parts)


SVG_HEAD = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<vector xmlns:android="http://schemas.android.com/apk/res/android"\n'
    '    android:width="108dp"\n'
    '    android:height="108dp"\n'
    '    android:viewportWidth="108"\n'
    '    android:viewportHeight="108">\n'
)


def main() -> None:
    static = ROOT / "src" / "scrapix" / "static"
    render_icon(192).save(static / "icon-192.png", optimize=True)
    render_icon(512).save(static / "icon-512.png", optimize=True)
    render_icon(512, maskable=True).save(static / "icon-maskable-512.png", optimize=True)

    res = ROOT / "android" / "app" / "src" / "main" / "res"
    legacy = {
        "mipmap-mdpi": 48,
        "mipmap-hdpi": 72,
        "mipmap-xhdpi": 96,
        "mipmap-xxhdpi": 144,
        "mipmap-xxxhdpi": 192,
    }
    for folder, size in legacy.items():
        (res / folder).mkdir(parents=True, exist_ok=True)
        render_icon(size).save(res / folder / "ic_launcher.png", optimize=True)

    drawable = res / "drawable"
    drawable.mkdir(parents=True, exist_ok=True)
    path = adaptive_path()
    (drawable / "ic_launcher_foreground.xml").write_text(
        SVG_HEAD
        + f'    <path\n        android:fillColor="{EMERALD_HEX}"\n'
        + f'        android:pathData="{path}" />\n'
        + "</vector>\n",
        encoding="utf-8",
    )
    anydpi = res / "mipmap-anydpi-v26"
    anydpi.mkdir(parents=True, exist_ok=True)
    (anydpi / "ic_launcher.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
        '    <background android:drawable="@color/ic_launcher_background" />\n'
        '    <foreground android:drawable="@drawable/ic_launcher_foreground" />\n'
        '</adaptive-icon>\n',
        encoding="utf-8",
    )
    colors = res / "values" / "colors.xml"
    colors.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<resources>\n"
        '    <color name="bg">#0a0a0b</color>\n'
        '    <color name="ic_launcher_background">#0e0e11</color>\n'
        "</resources>\n",
        encoding="utf-8",
    )
    print("inline SVG path for 16x16 viewBox:")
    print(inline_path())
    print("exported icons + android adaptive vector")


if __name__ == "__main__":
    main()

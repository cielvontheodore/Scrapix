#!/usr/bin/env python3
"""Generate 8-bit Scrapix logo prototypes (SVG + preview sheet).

Pixel maps use '#' for body pixels; transparent/eye holes are '.'.
Run: python3 logo-concepts/generate.py
"""
from __future__ import annotations

from pathlib import Path

OUT = Path(__file__).resolve().parent
PALETTES = {"emerald": "#22c55e", "terracotta": "#d97757"}

SCRAPPY = [
    "................",
    "..##........##..",
    ".####......####.",
    ".##.##....##.##.",
    ".##.##....##.##.",
    "..###......###..",
    "...##......##...",
    "....########....",
    "...##########...",
    "..############..",
    "..###..##..###..",
    "..###..##..###..",
    "..############..",
    "...##########...",
    "..##.##..##.##..",
    "..##.##..##.##..",
]

DOWNLOAD_IMP = [
    "................",
    "...##########...",
    "..############..",
    "..############..",
    "..###..##..###..",
    "..###..##..###..",
    "..############..",
    "..#####..#####..",
    "..#####..#####..",
    "..###......###..",
    "..####....####..",
    "..#####..#####..",
    "..############..",
    "...##########...",
    "..##.##..##.##..",
    "..##.##..##.##..",
]


def build_pixel_s() -> list[str]:
    grid = [["."] * 18 for _ in range(18)]

    def fill(x0: int, y0: int, x1: int, y1: int, ch: str = "#") -> None:
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                grid[y][x] = ch

    # Chunky S built from 4-cell strokes.
    fill(2, 1, 15, 4)    # top bar
    fill(2, 1, 5, 8)     # upper-left vertical
    fill(2, 5, 15, 8)    # middle bar
    fill(12, 5, 15, 14)  # lower-right vertical
    fill(2, 11, 15, 14)  # bottom bar

    # Eyes cut into the top bar.
    for x0 in (6, 10):
        fill(x0, 2, x0 + 1, 3, ".")

    # Little feet under the bottom bar.
    for x0 in (4, 12):
        fill(x0, 15, x0 + 1, 16)

    return ["".join(row) for row in grid]


PIXEL_S = build_pixel_s()
CONCEPTS = {
    "scrappy": ("Scrappy", "Little grabber crab with raised pincers", SCRAPPY),
    "download-imp": ("Download Imp", "Boxy imp with a down-arrow cutout", DOWNLOAD_IMP),
    "pixel-s": ("Pixel S", "Chunky S critter with eyes and tiny feet", PIXEL_S),
}


def sprite_svg(rows: list[str], color: str) -> str:
    width, height = len(rows[0]), len(rows)
    cell = 432 // max(width, height)
    ox = (512 - width * cell) // 2
    oy = (512 - height * cell) // 2
    rects = []
    for y, row in enumerate(rows):
        x = 0
        while x < width:
            if row[x] != "#":
                x += 1
                continue
            start = x
            while x < width and row[x] == "#":
                x += 1
            rects.append(
                f'<rect x="{ox + start * cell}" y="{oy + y * cell}" '
                f'width="{(x - start) * cell}" height="{cell}"/>'
            )
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" '
        'role="img" shape-rendering="crispEdges">\n'
        '  <rect x="16" y="16" width="480" height="480" rx="112" '
        'fill="#0e0e11" stroke="#232327" stroke-width="2"/>\n'
        f'  <g fill="{color}" style="shape-rendering:crispEdges">\n'
        + "\n".join(f"    {r}" for r in rects)
        + "\n  </g>\n</svg>\n"
    )


def preview_html() -> str:
    cards = []
    for palette, color in PALETTES.items():
        for slug, (name, tagline, _) in CONCEPTS.items():
            src = f"{slug}-{palette}.svg"
            cards.append(
                f"""
        <article class="card">
          <div class="big"><img src="{src}" alt="{name} {palette}"></div>
          <div class="copy">
            <div class="title">{name} <span class="pal" style="background:{color}">{palette}</span></div>
            <div class="sub">{tagline}</div>
            <div class="sizes">
              <img src="{src}" width="64" height="64" alt="">
              <img src="{src}" width="40" height="40" alt="">
              <img src="{src}" width="28" height="28" alt="">
              <img src="{src}" width="20" height="20" alt="">
            </div>
          </div>
        </article>"""
            )
    return f"""<!doctype html>
<html lang="id">
<head>
<meta charset="utf-8">
<title>Scrapix — Logo Concepts</title>
<style>
* {{ box-sizing: border-box; }}
body {{
  margin: 0; padding: 30px 34px 36px;
  background: #0a0a0b; color: #f4f4f5;
  font-family: 'Inter', system-ui, -apple-system, 'Segoe UI', sans-serif;
}}
h1 {{ margin: 0; font-size: 24px; font-weight: 600; letter-spacing: -0.02em; }}
p.lead {{ margin: 6px 0 22px; color: #90929b; font-size: 13px; }}
.grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; max-width: 1280px; }}
.card {{ display: flex; gap: 16px; align-items: center; padding: 16px; background: #111113; border: 1px solid #222327; border-radius: 16px; }}
.big img {{ width: 168px; height: 168px; display: block; }}
.copy {{ min-width: 0; }}
.title {{ font-size: 15px; font-weight: 600; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
.pal {{ font-size: 10px; font-weight: 500; color: #0a0a0b; padding: 2px 7px; border-radius: 999px; }}
.sub {{ margin-top: 5px; font-size: 12px; line-height: 1.45; color: #90929b; max-width: 190px; }}
.sizes {{ display: flex; align-items: center; gap: 8px; margin-top: 14px; opacity: 0.95; }}
.sizes img {{ border-radius: 5px; }}
</style>
</head>
<body>
  <h1>Scrapix — 8-bit logo concepts</h1>
  <p class="lead">Original pixel mascots inspired by blocky terminal sprites. Baris atas: emerald (aksen UI), baris bawah: terracotta. Ukuran kecil: 64 / 40 / 28 / 20 px.</p>
  <div class="grid">{"".join(cards)}</div>
</body>
</html>
"""


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for slug, (_, _, rows) in CONCEPTS.items():
        for palette, color in PALETTES.items():
            (OUT / f"{slug}-{palette}.svg").write_text(sprite_svg(rows, color), encoding="utf-8")
    (OUT / "preview.html").write_text(preview_html(), encoding="utf-8")
    print(f"Generated {len(CONCEPTS) * len(PALETTES)} SVGs and preview.html in {OUT}")


if __name__ == "__main__":
    main()

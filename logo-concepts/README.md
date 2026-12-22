# Scrapix 8-bit logo concepts

Prototipe maskot pixel 8-bit original (bukan copy maskot Claude Code), dibuat di folder
ini dulu sebelum dipasang ke aplikasi.

## Konsep

- **Scrappy** (`scrappy-*.svg`) — kepiting/grabber kecil dengan pincer terangkat, empat kaki, dan mata kotak.
- **Download Imp** (`download-imp-*.svg`) — makhluk kotak dengan mata dan lubang panah download di perut.
- **Pixel S** (`pixel-s-*.svg`) — huruf S balok tebal yang jadi karakter, dengan mata dan kaki kecil.

Palet:

- **emerald** `#22c55e` — nyambung dengan aksen UI Scrapix.
- **terracotta** `#d97757` — nuansa yang lebih dekat dengan Claude Code.

## Files

- `preview.png` — contact sheet semua konsep & palet.
- `preview.html` — versi HTML dari contact sheet.
- `<konsep>-<palet>.svg` — ikon 512×512 (tile gelap rounded + sprite pixel, `crispEdges`).
- `generate.py` — source pixel map; jalankan `python3 logo-concepts/generate.py` buat regenerate.
- `export_assets.py` — export **Scrappy emerald** ke icon PWA, mipmap/adaptive Android, dan path inline SVG.

## Status

**Scrappy emerald** sudah dipakai sebagai logo aplikasi (PWA + Android adaptive/legacy + brand di UI).

## Catatan

Sprite Scrappy emerald sekarang diekspor ke `src/scrapix/static/` dan
`android/app/src/main/res/` lewat `export_assets.py`.

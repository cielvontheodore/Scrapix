from __future__ import annotations

import argparse
from pathlib import Path

from . import __version__
from .ui import run


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="scrapix",
        description="TUI downloader for YouTube, Instagram, TikTok, X, Reddit, Facebook and Pinterest.",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path.home() / "Downloads" / "Scrapix",
        help="folder tujuan (default: ~/Downloads/Scrapix)",
    )
    parser.add_argument(
        "-c",
        "--cookies",
        type=Path,
        default=None,
        help="file cookies.txt (Netscape) buat konten yang butuh login",
    )
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)
    cookies = args.cookies.expanduser() if args.cookies else None
    if cookies is not None and not cookies.is_file():
        parser.error(f"file cookies tidak ditemukan: {cookies}")
    raise SystemExit(run(args.output.expanduser(), cookies=cookies))

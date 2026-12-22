# Scrapix handoff

Last updated: 2026-11-21. Project version in the zip: **0.2.0**.

## Goal

All-in-one downloader for YouTube, Instagram and TikTok (video, audio-only, pictures).
End goal: runs **fully on the user's own Android phone**, no outside server, and no
Termux for the end user (the user thinks Termux needs too much technical skill).

## Repo and where things are

- GitHub: `cielvontheodore/Scrapix` (branch `main`). Readable through the Graphify MCP
  (`list_repositories`, then `graphify_rank_files` and friends). Last index seen was commit `cc854c2`,
  which is **v0.1.0 (TUI only)**.
- `scrapix.zip` (v0.2.0) was handed to the user in chat. It adds the web app. It is **not
  confirmed pushed** to GitHub yet, so the repo may still be on v0.1.0.
- User machine: CachyOS (Arch), zsh, uses `uv`. Also wants to run it on Android.

## Decisions already made (do not re-litigate)

1. **Wrapper, not scrapers.** Use yt-dlp (video/audio) and gallery-dl (images).
2. **Python.** Import yt-dlp and gallery-dl as libraries, no shelling out.
3. **TUI** with `questionary` + `rich` (Textual maybe later). Name: **Scrapix**.
4. **Phone version = PWA with Flask backend** (installable from Chrome), not FastAPI:
   pydantic's Rust build is painful on Termux.
5. **Step 2 plan = Android APK** that embeds Python (Chaquopy) and shows the same web UI in a
   WebView against a Flask server on localhost. Step 1 work is the app's contents.

## What exists (v0.2.0)

```
pyproject.toml            hatchling, src layout, scripts: scrapix, scrapix-web
src/scrapix/
  sites.py                Site list (YouTube, Instagram, TikTok) + detect_site(url)
  downloader.py           probe(), download_media(), download_images(), video_format(), DownloadFailed
  ui.py / cli.py          TUI flow + argparse (-o/--output)
  web.py                  Flask app: create_app(), main() for scrapix-web
  static/                 index.html (single page, Indonesian UI), manifest.webmanifest, sw.js, 3 icons
tests/                    test_scrapix.py, test_web.py, test_download_e2e.py (needs ffmpeg)
```

Flow (TUI and web): paste link (site auto-detected from the host) -> pick type ->
probe (yt-dlp, no download) -> pick video height + audio bitrate -> download with
progress. Images skip the probe.

Web API: `GET /api/config`, `POST /api/probe`, `POST /api/download` (returns job id),
`GET /api/jobs/<id>`, `GET /api/jobs/<id>/files/<n>`. Jobs run in a 2-worker thread pool,
in memory, max 50 kept.

Safety choices in `web.py`: binds `127.0.0.1` by default, Host-header allowlist (anti DNS
rebinding), POST must be JSON, URLs limited to the 3 sites unless env
`SCRAPIX_ALLOW_ANY_URL=1` (used for local tests only), no login.

## Tested vs not tested

Tested (sandbox, local file server + ffmpeg, 16 tests pass):
- probe, video download, MP3 download, progress callback, bad-link error.
- Flask routes, job flow, file download, host guard, input rejection.
- Interactive TUI driven through a pty (v0.1.0 flow).
- Wheel contains the static files.

**Not tested:**
- **Not yet verified on real sites or a real phone**:
  - Real YouTube / Instagram / TikTok / X / Reddit / Facebook / Pinterest links.
  - Real gallery-dl image download (only that the API can be called).
  - The web UI in a real browser, and the Chrome "Install app" prompt (`beforeinstallprompt`).
  - The Android APK on a real device (APK builds successfully; no device attached in the sandbox).

## Known issues and gaps

- **Instagram needs login.** Instagram, X/Twitter, Facebook and some Reddit
  content often need cookies (401 / gallery-dl exit code 4 otherwise).
  `--cookies FILE` (CLI/web) and web upload are now implemented; uploaded
  cookies live at `~/.config/scrapix/cookies.txt` (0600) and gallery-dl/yt-dlp
  both receive them. Image jobs serialize through `downloader.GALLERY_LOCK`
  and folder diffing is inside that lock, so concurrent image jobs no longer
  mix file lists.
- Playlist links are rejected on purpose (single video only).
- Video + audio are two streams, so the progress bar resets once during video downloads.
- Image jobs find their files by diffing the output folder before/after. Two image jobs
  running at the same time can mix their file lists.
- Default output on desktop is `~/Downloads/Scrapix`. Android uses app-private
  `files/downloads`; the WebView download listener copies finished files to public
  `Downloads/Scrapix` via DownloadManager. Termux is deprecated/dropped.
- Newer yt-dlp may want a JS runtime for YouTube (unverified). If YouTube errors mention it,
  try `nodejs`/`deno`.
- A bug was found and fixed this session: audio extraction deleted a same-named video file.
  Audio now goes through a temp folder `.scrapix-*` inside the output dir and is moved out
  without overwriting.

## Next steps (suggested order)

1. Install `android/app/build/outputs/apk/debug/app-debug.apk` on a real arm64 Android 9+
   phone and report issues (Python startup, WebView, cookie picker, DownloadManager,
   FFmpeg extraction from nativeLibraryDir).
2. Test real links for all 7 sites and real cookies (Instagram / X / Facebook).
3. Polish before a release: replace placeholder manifest screenshot, bump version and
   commit current work, maybe add signed release build + GitHub Release workflow.
4. Google Play will most likely reject a YouTube downloader. Distribute via GitHub
   releases or F-Droid.
5. Existing apps that already do the video part: Seal and YTDLnis. Scrapix is only worth it
   for the custom flow.

## Working notes for the next session

- The user writes Indonesian mixed with English and asked for **"caveman mode"** (short,
  blunt sentences, small words). Reply in Indonesian, keep it short.
- Be honest about what is untested. Say it when a result comes from a sandbox that cannot reach
  the real sites.
- In the sandbox bash tool, do not `pkill -f <name>` when that name appears in the same
  command line: it kills the shell. Save PIDs with `$!` and `kill` them.

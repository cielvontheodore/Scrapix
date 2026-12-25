# Scrapix

Downloader for YouTube, Instagram, TikTok, X/Twitter, Reddit, Facebook and
Pinterest. Wraps
[yt-dlp](https://github.com/yt-dlp/yt-dlp) (video, audio) and
[gallery-dl](https://github.com/mikf/gallery-dl) (images).

Three ways to use it:

- `scrapix`: terminal menu (TUI)
- `scrapix-web`: small local web app you can install from Chrome (PWA)
- Android APK: the same web UI in a WebView with Python + FFmpeg embedded

## Install

```bash
sudo pacman -S ffmpeg        # needed for merge + MP3
uv tool install .            # or: pipx install .
```

## Terminal (TUI)

```bash
scrapix                      # saves to ~/Downloads/Scrapix
scrapix -o ~/Videos          # pick another folder
scrapix -c ~/cookies.txt     # optional login cookies (Netscape cookie file)
```

Flow: paste link (site is auto-detected) -> pick type -> pick video/audio quality -> download.

## Web app (PWA)

```bash
scrapix-web                  # then open http://localhost:8000 in Chrome
scrapix-web --port 9000 -o ~/Videos
scrapix-web -c ~/cookies.txt # optional login cookies
```

In Chrome, use the "Install app" button (or the browser menu) to add it to the home
screen. The server only listens on `127.0.0.1` by default and has no login, so do not
expose it with `--host 0.0.0.0` on a network you do not trust.

Flow: paste link (with **Copy/Paste** buttons inside the input) -> **Lanjut** -> preview
(thumbnail/title) + only the content kinds the site supports -> quality -> download.
UI Downloader memakai topbar **Single link / Batch & Playlist** + tombol **Riwayat**,
kartu link/preview baru, kartu jenis konten, kartu kualitas & opsi yt-dlp, serta kartu
progres dengan log collapsible. TikTok photo posts detect as foto + musik: choose
**Gambar / Foto** or **Video dari Foto + Lagu** (composed to MP4 with FFmpeg).

The sidebar (desktop) / burger drawer (phone) is grouped into **Ambil Konten**,
**Media & Dokumen**, **Produktivitas**, and **Sistem & Jaringan**, and opens:
- **Anime** — YouTube-style home feed + search, stream, and download anime episodes
  via Miruro (Python port of ani-cli 5.2.4). Top bar has a wide search field +
  **Riwayat Download / Riwayat Nonton** buttons. Home (`/api/anime/home`, cached
  10 min with stale fallback when the provider is down) shows a spotlight carousel,
  a **Lanjut Nonton** card that resumes the last episode/time from server-side
  reading history (mirrored to localStorage), and **Lagi Ramai**, **Episode
  Terbaru**, **Segera Tayang** rails with all provider items (no 12/24 caps) and
  arrow scrolling; **Lihat semua (N)** opens a full card grid. Search results use
  the same card grid. Card titles reserve two lines so 1-line and 2-line titles keep
  identical card/poster height. Cards open a detail view with a wide hero, action
  buttons including a bell **Pantau / Diikuti** toggle, **player above the searchable
  Daftar Episode card**, and watched/resume episode markers.
  Followed anime are stored locally in `~/.config/scrapix/anime_follows.json`
  (`GET/POST /api/anime/follows`, `DELETE /api/anime/follows/<id>`,
  `POST /api/anime/follows/<id>/seen`, `POST /api/anime/updates/check` via
  `anime_alerts.py`), appear in a **Diikuti** home rail with **Cek sekarang** and an
  **Eps baru** badge, and new episodes are detected from the provider latest feed
  with a capped `episodes()` fallback. On Android a daily WorkManager job checks
  around 19:00 local (flex ±2 hours) only on Wi-Fi and posts an episode notification;
  foreground checks also respect the 19:00/Wi-Fi rule (manual check is always
  available), unseen markers clear when detail is opened, and notification taps deep
  link to `#/anime/show/<show_id>`. History drawer groups anime downloads per anime + date and watch history
  per anime with `Lanjut 0:12`, `Ditonton ✓`, `Terdownload ✓` badges; unfinished
  entries resume on tap. Streaming uses bundled hls.js with sub/dub, quality
  selector, and subtitles (WebVTT/SRT/ASS); downloads become MP4 files in history.
  Custom anime player (no native `<video controls>`): emerald overlay with green
  seek bar (played/buffer/thumb, draggable), play/pause buttons at bottom-left and
  a large center overlay button (shown in both playing/paused states while chrome
  is visible), green-arrow SVG skip buttons, elapsed/total time, buffering spinner,
  volume button + inline volume slider (mute remembers previous volume), fullscreen
  button, and auto-hiding top bar with anime title + `Episode N · Sub/Dub` on the
  left and quality chip on the right. Subtitle position is configurable from the
  **Aa** button: it opens the **Pengaturan Subtitle** panel below the player/watch
  bar (above Daftar Episode) with X/Y sliders (0–100), **Kiri / Kanan / Atas /
  Bawah** presets, a 70–180% size slider, and live preview `Contoh subtitle`.
  A gear button opens **Pengaturan Pemutar** with **Skip 2× tap** and **Kontrol
  hilang** inputs plus gesture hints. Both panels float inside the player in
  fullscreen (and restore under the player on exit). The subtitle auto-lifts away
  from top/bottom chrome and returns to exact X/Y when chrome hides; changes are
  instant (no left/top transition), so cues with different line counts don't slide.
  Controls + title fade after a configurable timeout (default 3s, 1–30s) while
  playing, reappear on tap, and stay visible when paused. Hold the video ~420ms for
  temporary 2× speed (release restores previous rate); double tap/click left/right
  skips backward/forward by the configurable skip amount (default 10s, 2–60s),
  center toggles play/pause, with a green SVG-arrow indicator (no emoji). Rapid
  repeated double-taps on the same side accumulate: e.g. 3× double-tap = +30s, shown
  as an updated total and reset when switching sides or pausing the burst. Player
  settings persist in server reading prefs (`anime_skip_seconds`,
  `anime_controls_timeout`, `anime_subtitle_x`, `anime_subtitle_y`,
  `anime_subtitle_size`). Fullscreen is an in-page fixed overlay using the
  `ScrapixAndroid.setPlayerFullscreen` bridge on Android (immersive + landscape,
  restore on exit) or the Fullscreen API on desktop; Back exits fullscreen. The
  top-left title/episode fades together with the bottom controls.
- **Komik** — one menu for **Manga / Manhwa / Manhua** with three sources:
  **Shinigami** (`comic_shinigami.py`, Indonesian translations), **KomikIndo**
  (`comic_komikindo.py`), and **KomikCast** / VoraToon (`comic_komikcast.py`),
  selectable in the source dropdown; default Shinigami. Spotlight home with Lagi
  Ramai / Update Terbaru / Manhwa / Manhua rails, kind chips, search grid, detail
  with language selector, chapter list, and a cross-source **"Cari di ..."** button
  cycling to the next source. Full-screen reader supports vertical scroll
  (webtoon/manhwa default) or paged mode; in vertical mode the top bar and bottom
  controls (with a `Ch. 12 · Hal 3/20` chapter indicator) auto-hide after 2 seconds
  and a short tap on the page toggles them (scroll/drag doesn't toggle; paged mode
  keeps controls visible). Each chapter can be downloaded as a PDF from the chapter
  list or reader toolbar (with progress + cancel), saved through the normal file/save
  flow, and listed under the Komik **Diunduh** history tab. Progress is saved per
  chapter + source (server-side reading history + localStorage mirror;
  `Lanjut hal X` / `Selesai ✓` in the Komik Riwayat drawer and a Lanjut Baca card
  on home). Cover/page images are proxied through the local server
  (`/api/comic/image/<token>`) with per-source Referer/Origin headers, home is
  cached 10 minutes per source with stale fallback, and safe/suggestive content
  rating is used. Shinigami remains the primary source for Indonesian chapters;
  KomikIndo uses the `komikindo.sh` HTML listing/detail/reader pages, while
  KomikCast reads VoraToon's RSC page payload (`v3.voratoon.com` redirects to the
  active mirror) because its public API returns encrypted payloads. If a source
  has no images for a chapter the reader shows a clear notice + button to try the
  next source; old MangaDex/Comick history entries are dropped during migration.
- **Konverter** — local file conversion: image (JPG/PNG/WEBP, image→PDF), audio/video
  (MP3/M4A/WAV/FLAC, video→MP4/GIF), PDF (merge, split, rotate, PDF→TXT,
  best-effort PDF→DOCX) and DOCX→PDF (simple best-effort). No upload to outside servers.
  UI workbench (`#/convert`) memakai dropzone/file card, grid kartu format tujuan
  (sesuai operasi yang tersedia untuk file terpilih), panel hasil/progres dengan
  tombol Batalkan, serta panel **Operasi yang didukung**; semua ID/logika lama tetap.
- **Kompres** — section sidebar sendiri (`#/compress`) dengan UI tool picker + workbench:
  - **Kompres**: Kompres Foto (kualitas, max sisi, JPG/WEBP/PNG), Kompres Video
    (preset Hemat/Seimbang/Tinggi + target MB opsional), Kompres PDF (optimasi content
    stream PDF teks). **Alat Media**: Potong Audio/Video (trim), Ambil Audio MP3,
    Video ke GIF, dan Hapus Metadata (EXIF/GPS/INFO).
  - Kartu tool dengan icon inline SVG, dropzone/browse file (drag & drop di desktop),
    opsi yang menyesuaikan tool, progress + tombol batalkan, dan hasil dengan tombol
    simpan/download. File diproses lokal lewat `/api/tools/media` (maks 200 MB).
  - Pembuat stiker WA statis/animasi sudah dihapus dari UI dan backend.
- **Dokumen (PDF + DOCX)** — unified local document library with **PDF** and **DOCX**
  tabs; files stay on-device and are never uploaded. Library UI v2 memakai topbar tab
  dengan badge jumlah + tombol Riwayat, panel dokumen dengan kartu thumbnail/meta/flag
  anotasi + progress baca terakhir, tombol Buat/Pilih, empty state, dan panel tips lokal.
  - **PDF viewer** — previews + file details (name, pages, size, date). Tap a preview
    for a fullscreen-style reader (bundled PDF.js): **continuous vertical scroll**
    with pages fit to screen width on a neutral canvas (lazy-rendered/virtualized for
    long documents), **pinch zoom** (plus double-tap toggle, `−`/`+`, percent
    reset-to-fit, Ctrl+wheel on desktop), rotate, page text search, and page
    navigation. Top bar and bottom controls **auto-hide**; tap the page to toggle
    them, and a small page badge stays visible while reading. Offline; reader remembers
    the last page. Top-right **Riwayat** shows recently viewed PDFs with
    `terakhir hal X` and resumes there. On the Android APK, Scrapix also appears in
    **Open with / Share** for PDF files.
  - **PDF editor** — Edit mode with highlight (stabilo), pen/freehand, **Catatan**
    text box, color picker, and **Edit Teks** (tap an existing PDF text object → tap
    replaces/erases it with a background patch whose color is sampled from the
    rendered page + replacement text using the sampled text color/size; formatting
    sheet supports font Helvetica/Times/Courier, font size, bold, italic,
    strike-through, text color and highlight color; best-effort per text run);
    undo/redo; page organizer (reorder, duplicate, rotate per page, delete, reset).
    Annotations/page layout are auto-saved as a JSON sidecar so they remain editable
    when reopened. Save opens a sheet: **Simpan salinan** (flattens annotations +
    page ops into a new PDF, original stays untouched) or **Timpa PDF asli**
    (two-click confirm). Edit Teks is visual replacement of existing text runs, not
    paragraph reflow; complex backgrounds/embedded-font paragraphs remain best
    handled via PDF→DOCX→edit. Pinch zoom preview uses CSS transform during the
    gesture and commits layout + debounced/queued canvas rerender on release (no
    per-frame page reflow).
  - **DOCX viewer/editor** — import local `.docx`, read paragraphs/headings/lists/
    basic tables with formatting, and enter Edit mode for text editing, bold/italic/
    underline/**strike-through**, **font family**, **font size**, **text color**,
    **highlight color**, headings H1–H3, alignment, bullet/numbered lists, table-cell
    text, undo/redo, clear formatting. Saves via **Simpan salinan** or **Timpa DOCX
    asli**. Built with stdlib OOXML (`zipfile` + `ElementTree`) to stay
    Android/Chaquopy-friendly; basic text/formatting/table MVP — complex Word layout,
    images/shapes and macros may be simplified on save.
  - **Buat dokumen baru** — **＋ Buat PDF** (nama, ukuran A4/Letter, orientasi
    portrait/landscape) dan **＋ Buat DOCX** (nama) di tab masing-masing; file
    kosong langsung masuk library dan terbuka (DOCX langsung mode edit). Endpoint
    `POST /api/pdf/new` dan `POST /api/docx/new`.
- **Downloader batch, playlist & custom yt-dlp** — Share teks/link dari aplikasi
  lain ke Scrapix (Android `ACTION_SEND text/plain`), kartu **Batch & Playlist**
  (banyak URL sekaligus atau ekspansi link playlist via `POST /api/playlist`),
  opsi yt-dlp custom yang tervalidasi (`--limit-rate`, `--no-part`, dll; flag
  berbahaya seperti `--exec`/plugin/output path diblokir), serta **log download**
  lengkap dengan tombol copy.
- **Notes** — section sidebar sendiri (`#/notes`) dengan UI ala Apple Notes:
  - **Desktop 3 panel**: smart folder (Semua Catatan, Disematkan, Pengingat, Hari Ini,
    7 Hari Terakhir) + filter tag berwarna, daftar catatan dengan pencarian dan
    pengelompokan tanggal (Hari Ini/Kemarin/7 Hari Terakhir/Lebih Lama), serta editor
    dengan judul, isi, checklist, tag, pin, metadata tanggal dibuat/diedit, dan autosave.
  - **Mobile single-pane**: daftar catatan + search + FAB catatan baru; tap catatan
    membuka editor full-screen dengan tombol Back (tombol Back Android menutup editor
    atau modal pengingat dulu sebelum keluar section).
  - **Pengingat terhubung ke catatan**: modal pengingat berisi quick preset (nanti malam,
    besok pagi, lusa), tanggal, jam, dan ulangi (harian/mingguan/bulanan). Reminder
    menyimpan `note_id`, judul/cuplikatan ikut tersinkron saat catatan disimpan, dan
    reminder terkait ikut terhapus saat catatan dihapus. Smart folder **Pengingat**
    menampilkan catatan berpengingat + pengingat standalone lama (bisa dicentang,
    diubah tanggal/ulanginya, atau dihapus). Notifikasi memakai channel Android
    **Pengingat catatan** (aksen amber, tombol **Buka Catatan** ke `#/notes`) lewat
    `ScrapixAndroid.notifyLocal` / Notification browser (icon + badge + tag) dan
    polling tetap jalan global walau section Notes tidak dibuka.
- **Music** — section sidebar sendiri (`#/music`, semua icon inline SVG tanpa emoji):
  - **Download dari YouTube** di paling atas: tempel link video (preview judul/channel/
    durasi via `/api/probe`), atau ketik judul lagu lalu **Cari** (`POST /api/music/search`
    via yt-dlp), pilih bitrate 128/192/320 kbps, progress + log + batal. Hasil MP3
    (dengan tag metadata `FFmpegMetadata`) masuk otomatis ke folder `Music` dan muncul
    di library; kalau FFmpeg tidak punya encoder MP3, otomatis fallback ke M4A/AAC.
  - **Your Library** dengan tab **Playlists / Albums / Artists / Songs**: Liked Songs +
    playlist custom (buat/ubah/hapus, tambah/hapus lagu, deskripsi), album & artis
    dikelompokkan otomatis dari tag (mutagen), cover/artwork asli, pencarian library.
    Favorit & playlist disimpan server-side lokal di `music.json` (`GET/POST
    /api/music/favorites`, `GET/POST /api/music/playlists`, `DELETE /api/music/playlists/<id>`)
    jadi tetap ada setelah reload/migrasi dari localStorage lama.
  - **Detail playlist/album/artis** + **mini-player sticky** (cover, judul, artis,
    prev/play-pause/next, progress) dan **Now Playing sheet** (cover besar, seek,
    shuffle/repeat, favorit, lirik `.lrc` sinkron, upload lagu, muat ulang).
  - Di Android playback memakai **Kotlin MusicService** foreground service +
    `MediaPlayer` + `MediaSession` + notifikasi **MediaStyle** (kontrol prev/play-pause/
    next + lock screen, tetap jalan saat app di background); desktop fallback ke
    HTMLAudio + MediaSession browser. Lagu dengan cover memakai cover aslinya; lagu
    tanpa cover memakai artwork fallback custom Scrapix di `MusicArtwork.kt` (logo
    maskot + wordmark `SCRAPIX MUSIC` + variasi palet Emerald/Violet/Sunset/Ocean)
    yang dipakai untuk notifikasi, lockscreen, dan media carousel lewat
    `MediaMetadata`; tap notifikasi membuka `#/music`.
  - Download YouTube memakai **QuickJS-ng** yang dibundle untuk solver JS yt-dlp
    (`SCRAPIX_QUICKJS` + `yt-dlp-ejs`) dan retry otomatis bila YouTube merespons
    403 (client alternatif lalu force IPv4), jadi tidak terkunci ke client `visionos`
    tanpa JS runtime.
- **Files** — section sidebar sendiri (`#/files`) dengan file manager v2:
  - **Desktop** bergaya Explorer: panel navigasi root/penyimpanan + akses cepat,
    toolbar (kembali, naik, breadcrumb, cari, folder baru, upload, tampilan list/grid,
    urutkan, menu), tabel dengan multi-select, klik kanan/opsi baris, dan status bar.
    **Mobile** bergaya file manager native: toolbar judul + path, root pills, daftar
    atau grid, FAB untuk folder baru/upload, long-press multi-select dengan bottom
    action bar, serta bottom sheet untuk aksi file.
  - Aksi: browse, cari **fuzzy ala fzf** (subsequence, multi-kata/path seperti
    `download catatan`, hasil diurutkan relevansi) yang default-nya mencakup **seluruh
    penyimpanan** (file + folder) dengan opsi menu untuk membatasi ke folder aktif,
    buat folder, rename, hapus (konfirmasi), copy/move lewat clipboard internal + bar
    **Tempel di sini**, compress zip, upload multipart, preview gambar/audio/video/
    teks/PDF, info file dengan **SHA-256** async, download, dan bagikan lewat share
    sheet Android (`ShareFileProvider`, tanpa hash file).
  - Performa: daftar folder langsung tampil dengan cache sesi + cache server, jumlah
    item folder dihitung lazy (batch + cache, tidak scan semua subfolder saat list),
    navigasi folder tidak memanggil stats rekursif, pencarian punya batas waktu 5 detik
    dan melewati folder terlarang (`Android/data`, `Android/obb`, `.thumbnails`), preview
    foto memakai thumbnail **Pillow** dan video memakai poster **FFmpeg** yang
    di-cache, SHA-256 dihitung terpisah di background/manual untuk file besar, sheet
    Info/Info penyimpanan/menu titik tiga terbuka instan, serta tap area luar kartu
    preview menutup preview. Menu titik tiga juga menyediakan **Cari duplikat** dan
    **File besar (≥ 10 MB)**.
  - **Navigasi & gesture mobile**: tombol Back Android menutup preview/sheet/dialog/
    burger menu, membatalkan multi-select, menghapus pencarian, lalu kembali ke folder
    sebelumnya lewat stack navigasi Files sebelum keluar aplikasi. Swipe kanan untuk
    membuka burger drawer bisa dimulai dari area mana pun (tidak hanya tepi kiri) dengan
    live drag mengikuti jari + threshold responsif; swipe kiri menutup drawer.
  - **Android** meminta izin **All files access** (`MANAGE_EXTERNAL_STORAGE`, API 30+)
    atau izin legacy `READ/WRITE_EXTERNAL_STORAGE` (Android 9/10) lewat permission gate
    untuk membuka seluruh penyimpanan internal; folder Scrapix tetap bisa dipakai tanpa
    izin tersebut. Di desktop default root adalah folder Scrapix, dengan opsi
    `--fm-root PATH` (bisa diulang) atau env `SCRAPIX_STORAGE_ROOT` untuk menambah root.
  - Backend `/api/fm/*` (`fm_service.py`) dengan engine Rust **`scrapix-fm`**
    (`rust/scrapix_fm`) untuk list/child count lazy, search, duplicates, file besar,
    hash SHA-256, locate, disk, dan stats; otomatis fallback ke Python bila binary
    tidak ada. Thumbnail/poster ada di `fm_media.py` (cache di `SCRAPIX_FM_CACHE`).
    Endpoint lama `/api/files/*` tetap dipertahankan untuk fitur lain/kompatibilitas.
- **Code** — section sidebar sendiri (`#/code`) dengan editor ala Acode:
  - **Explorer**: pilih root (Folder Scrapix / Penyimpanan internal + izin Files), tree
    folder lazy, buka file, file/folder baru, ubah nama, hapus (klik kanan/tekan lama),
    refresh; baca/tulis lewat `GET/POST /api/fm/text` (UTF-8, maks 2 MB, atomic write,
    path jail + tolak symlink/biner).
  - **Editor CodeMirror 5** (di-vendor lokal di `static/vendor/codemirror/`): multi-tab
    dengan indikator belum tersimpan, line numbers, syntax highlighting (JS/TS, JSON,
    HTML, CSS, XML, Markdown, Python, Java, Kotlin, C/C++, Shell, YAML, SQL, PHP),
    pilihan bahasa manual, undo/redo, auto-close bracket/quote, toggle comment, word
    wrap, ukuran font, search & replace, quick open (`Ctrl+P`), simpan (`Ctrl+S`), dan
    preview HTML (`srcdoc`) untuk file `.html/.htm`.
  - **Termux bridge (Android)**: tombol **Termux** menyimpan file lalu mengirim perintah
    ke aplikasi Termux via intent `com.termux.RUN_COMMAND`. Scrapix memeriksa dan meminta
    izin runtime `com.termux.permission.RUN_COMMAND` lewat dialog Android (otomatis lanjut
    setelah diizinkan), lalu menampilkan diagnosa error dari bridge bila gagal. Termux
    perlu `allow-external-apps=true` dan harus di-restart paksa setelah properti diubah.
    Interpreter otomatis `.py`→`python`, `.js`→`node`, `.sh`→`bash`, dll; file harus di
    penyimpanan bersama (bukan folder private app). Perintah dijalankan di sesi terminal
    baru lalu sesi ditahan dengan `exec bash -l` supaya output dan exit code tetap terlihat;
    ekstensi tanpa runner menampilkan catatan lalu membuka shell. Ada panduan setup + tombol
    buka halaman unduh Termux. Tanpa Termux, tombol menampilkan panduan.
- **Update APK** — tombol **Cek update** di bagian bawah sidebar/burger menu:
  - Backend `GET /api/update/check` membaca release GitHub `android-latest`
    (cache 5 menit; cek manual bypass cache) dan membandingkan commit build APK (`BuildConfig.BUILD_COMMIT`
    dari git saat build) dengan commit di body release.
  - Di Android, `UpdateManager` download APK via HTTPS (progress real-time ke UI,
    verifikasi SHA-256 bila tersedia, validasi package name), lalu membuka system
    installer lewat `UpdateFileProvider`; kalau izin “Install unknown apps” belum
    aktif, app membuka Settings untuk mengizinkan Scrapix. Tidak ada silent install.
  - Di browser/desktop tombol membuka halaman release GitHub.
- **Toolkit** — section workbench dengan pencarian tool, tab kategori (Web & API,
  Jaringan, Teks, Data, Sistem), daftar tool di kiri dan workbench di kanan (mobile:
  kartu horizontal + workbench di bawah), plus tombol **Coba contoh** dan panduan
  singkat di tiap tool:
  - **HTTP Client (Mini API Client)**: method GET/POST/PUT/PATCH/DELETE/HEAD/OPTIONS,
    params & headers table, auth None/Bearer/Basic, body JSON/Raw/None, format JSON,
    response Body/Headers + status/waktu/ukuran, copy response, copy as cURL, simpan
    request & riwayat lokal (`localStorage`), dan endpoint demo lokal
    `GET/POST/PUT/PATCH/DELETE/OPTIONS /api/tools/echo`.
  - **Jaringan**: Ping, Cek Port, Wake-on-LAN, DNS Lookup (`A/AAAA/MX/TXT/NS/CNAME`
    via Cloudflare DoH + fallback socket), TLS Inspector (subject/issuer, masa berlaku,
    sisa hari, SAN, protocol/cipher).
  - **Teks**: Hash (MD5/SHA-1/SHA-256/SHA-512), Base64 encode/decode, UUID generator,
    Regex Tester.
  - **Data**: JSON format/minify, QR Generator, Timestamp converter (Unix ↔ lokal/UTC).
  - **Sistem**: Backup zip manual + auto-backup harian + daftar riwayat backup
    (`GET /api/tools/backups`) dengan tombol unduh.
- **Nebeng** — section sidebar sendiri (`#/nebeng`), berbagi file + chat lokal lewat
  browser perangkat lain di Wi-Fi yang sama (`nebeng.py` + `static/nebeng/`):
  - Panel pemilik: tombol nyalakan/matikan, URL tamu + tombol salin, PIN besar, QR,
    tombol **Bagikan** (Android share sheet) + **Buka halaman** (browser), daftar
    **Anggota aktif** dan **File di folder Nebeng** yang auto-refresh saat section
    terbuka, plus tombol **Kelola di Files**; server tetap jalan saat pindah section.
  - Halaman tamu ala Discord dengan navbar Scrapix tanpa burger menu: login card di
    tengah (**Username + PIN**), channel `# umum` (chat polling + grouping/date
    separator) dan `# file` (upload streaming langsung tanpa base64 + progress/
    multi-file, auto-refresh, download), panel **Anggota** online, tab channel di HP.
  - Auth pakai session cookie `HttpOnly; SameSite=Strict` (PIN tidak di query URL),
    rate-limit salah PIN (8 kali / 5 menit), file tetap di folder `Nebeng` (maks
    50 MB/file); server hanya aktif saat dinyalakan.
- **Riwayat per section** — no global history sidebar anymore: each section has a
  top-right **Riwayat** button opening a slide-in drawer (Downloader downloads,
  Converter conversions, PDF viewed history, Anime watch/download history, Komik
  reading/download history). Server history persists the last 100
  download/convert/anime/comic entries at `~/.config/scrapix/history.json` with
  thumbnails + expandable file list. Reading history + comic source/mode prefs are
  stored server-side at `~/.config/scrapix/reading.json` (localStorage is only a
  cache/migration source), so they survive Android WebView origin/port changes.
  Anime follows/alerts are stored separately at `~/.config/scrapix/anime_follows.json`
  with atomic private writes.
- **Penyimpanan** (burger menu) — storage manager showing sizes/counts for downloader,
  converter, anime, comic PDFs, PDF library + inbox, DOCX library, Android WebView
  cache, reading history, and metadata. Scoped cleanup actions: clear history only or
  delete files + history per section, clear watch/reading history, delete all PDFs,
  delete all DOCX, or clear the Android cache without touching downloads/documents.
- **Cancel & notifications** — every download/convert job (downloader, converter,
  anime, comic PDF) shows a **✕ Batalkan** button while queued/running; cancel is
  cooperative, removes partial/temp files, and does not add history entries. Android
  “Simpan ke Galeri” transfers can be cancelled too from the file row. Completed or
  failed jobs show an in-app toast; on the Android APK notifications use the Scrapix
  logo small icon + shared large icon and separate channels: **Download & konversi
  selesai** (tap/aksi ke `#/history`), **Pengingat catatan** (amber, **Buka Catatan**
  ke `#/notes`), **Episode anime baru** (cover anime, judul, “Episode X baru sudah
  tayang”, **Tonton** ke detail, group + summary kalau banyak), dan **Scrapix Music**
  (media card custom). Browser/PWA notifications use `/icon-192.png` icon/badge, tag
  per topik, dan klik fokus ke route terkait. Android 13+ asks notification permission
  once (saat mulai follow/pengingat).
- **Pindah menu = tab-like**: switching sections no longer resets state. Anime keeps
  detail/search/player (position, subtitles, quality), pausing while away and
  auto-resuming at the same second on return; Comic keeps detail/search and a
  suspended reader overlay at the same chapter/page/scroll; PDF keeps the library and
  the open document/page/zoom/rotation; Downloader/Converter keep their inputs/results;
  per-view scroll positions are restored. On mobile, swipe right from anywhere (not only
  the left edge) opens the burger drawer with live drag feedback and swipe left closes
  it (ignored while readers/fullscreen/preview/sheets are open, on interactive controls,
  or horizontal scrollers).
- **Situs didukung** and **Cookies & panduan** (upload + tutorial for `cookies.txt`,
  plus in-app login on the Android APK).

## Android (APK)

Runs fully on the phone: Python (Chaquopy) + Flask in a WebView, with FFmpeg bundled.
Finished downloads are fetched over loopback and saved on tap through the WebView JS
bridge: images to `Pictures/Scrapix`, videos to `Movies/Scrapix`, audio to `Music/Scrapix`,
other files to `Download/Scrapix` (MediaStore on Android 10+, legacy public dirs + media
scanner on Android 9). Each file row shows **Simpan ke Galeri** and changes to
**Tersimpan ✓** once saved.

**Download without building:** grab `Scrapix-android.apk` from the latest CI build at
[Releases: android-latest](https://github.com/cielvontheodore/Scrapix/releases/tag/android-latest)
(or the `scrapix-debug-apk` artifact in Actions). Updates install over existing builds
because local and CI use the same debug key.

Or build locally:

```bash
cd android
./scripts/fetch-ffmpeg.sh     # downloads arm64 FFmpeg 9.0.3 + libmp3lame (gitignored)
./gradlew assembleDebug       # -> app/build/outputs/apk/debug/app-debug.apk
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

Needs JDK 17, Android SDK platform 36, and Python 3.13 on the build machine. See
[`android/README.md`](android/README.md) for details. Termux is not supported.

## Notes

- Public links only for now. Instagram, X/Twitter, Facebook, TikTok (restricted/
  sensitive posts) and some Reddit content often need a login. Pass a Netscape
  `cookies.txt` file with
  `--cookies`, upload it from the **Cookies** page, or on the Android APK use the
  in-app **Login TikTok / Instagram / X / Facebook** buttons (WebView login, cookies
  captured via `CookieManager` and converted to Netscape format). Cookies are saved
  locally at `~/.config/scrapix/cookies.txt` with `0600` permissions and can be
  removed from the UI. gallery-dl's own config
  (`~/.config/gallery-dl/config.json`) is still used when no Scrapix cookies
  file is active. The web UI shows which content types (video, audio, image)
  each supported site can fetch.
- Conversions run locally through `converter.py` (`pypdf`, `Pillow`, `fpdf2` + FFmpeg).
  PDF↔DOCX is best-effort (text/basic formatting/images; no OCR for scanned PDFs; no
  complex Word layout fidelity). PDF viewer uses bundled PDF.js with continuous
  vertical scroll, pinch zoom, lazy page rendering and auto-hiding controls. PDF
  annotations/page ops are flattened with `pypdf` + `fpdf2` overlays; DOCX editing
  uses stdlib `zipfile` + `ElementTree` OOXML (MVP: text, basic formatting, headings,
  lists and table cells; complex Word objects may not survive a save).
- TikTok photo posts ("Photo Mode") can be saved as the original images or composed
  into an MP4 slideshow with the post's music (via FFmpeg; the app bundles a static LGPL
  FFmpeg 9.0.3 with `libmp3lame` on Android and falls back to MPEG-4 video when libx264
  is unavailable; desktop needs `ffmpeg` on PATH). If an FFmpeg build lacks any MP3
  encoder, audio download/MP3 conversion falls back to M4A/AAC automatically.
- Anime streaming uses bundled [hls.js](https://github.com/video-dev/hls.js) (vendor
  license in `src/scrapix/static/vendor/hls.LICENSE`) and a local tokenized HLS proxy:
  playlists/segments/keys are fetched server-side with the provider's `Origin`/`Referer`,
  m3u8 URLs are rewritten to `/api/anime/hls/<token>`, tokens expire after 4 hours, and
  `Range` requests are forwarded. Subtitles are proxied and normalized to WebVTT
  (SRT and ASS/SSA converted on the fly; Indonesian/English tracks sorted first, up
  to 20 options). Desktop/PWA use native `<track>` subtitles + CC; on Android
  WebView (which does not render `<track>` in its native video player) the UI parses
  WebVTT cues itself, shows a Subtitle selector, and mirrors the active cue into the
  native fullscreen overlay via `ScrapixAndroid.setFullscreenSubtitle`. Episode
  downloads go through the same local HLS proxy: the bundled Android FFmpeg has no
  TLS/HTTPS protocol, so Python `requests` fetches the provider stream and FFmpeg only
  reads local HTTP (`-c copy`, MP4, with an encoder fallback if stream copy fails) into
  the normal job/history/save flow. The provider is Miruro (`src/scrapix/anime.py`,
  port of ani-cli v5.2.4); no remote code or auto-update is executed, so if Miruro
  changes its page format, update that module and its tests.
  Anime needs internet access and depends on a third-party provider that may change or
  be blocked; the app does not host any content. On Android, fullscreen overlays are
  immersive + forced landscape and restore the previous orientation when exiting;
  custom anime fullscreen uses the in-page overlay + bridge (no native close X).
- Comics/manga/manhwa use three third-party sources: Shinigami
  (`comic_shinigami.py`, internal JSON API `api.shinigami.io` also used by Tachiyomi/
  Kotatsu extensions), KomikIndo (`comic_komikindo.py`, `komikindo.sh` HTML pages), and
  KomikCast/VoraToon (`comic_komikcast.py`, RSC pages on rotating `voratoon.com`
  mirrors). Shinigami has Indonesian chapters and real CDN images (cursor pagination,
  cached chapter lists); KomikIndo provides Indonesian Manga/Manhwa/Manhua listings
  and chapters; KomikCast uses `slug::index` chapter IDs and reads image lists from
  VoraToon's RSC `initialData` payload instead of its encrypted API. Images/cover URLs
  are proxied with per-source headers; all providers are unofficial/third-party and
  can rate-limit, rotate domains, change, or be unavailable. Reading history/progress
  and comic source/mode preferences are persisted server-side (`reading.json`) with a
  localStorage mirror; old `mangadex`/`comick` preferences fall back to Shinigami and
  their history entries are filtered out. Comic downloads assemble chapter images into
  a local PDF per chapter through `comic_download.py`.
- Download only what you have the right to download.

## Tests

```bash
pip install -e ".[dev]" && pytest
```

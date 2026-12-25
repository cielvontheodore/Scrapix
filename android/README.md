# Scrapix Android (Chaquopy + Flask + WebView)

APK Android yang menjalankan Scrapix sepenuhnya di HP, tanpa Termux dan tanpa server luar.
Python (Chaquopy) membungkus `scrapix` + Flask di loopback, WebView menampilkan PWA yang sama.

## Struktur

```
android/
├── settings.gradle / build.gradle / gradle.properties
├── gradlew / gradlew.bat / gradle/wrapper/   # Gradle wrapper
├── scripts/fetch-ffmpeg.sh                   # download FFmpeg arm64 (gitignored)
├── scripts/fetch-quickjs.sh                  # download QuickJS-ng arm64 (gitignored)
├── scripts/fetch-rustfm.sh                   # download Rust scrapix-fm arm64 (gitignored)
└── app/
    ├── build.gradle                          # AGP 8.13, Kotlin 2.2.10, Chaquopy 17.2
    └── src/main/
        ├── AndroidManifest.xml
        ├── java/com/scrapix/app/
        │   ├── MainActivity.kt               # WebView, bridge, saver, fullscreen, callbacks
        │   ├── LoginActivity.kt              # in-app WebView login -> cookies.txt
        │   └── ShareFileProvider.kt          # ContentProvider share file Files v2
        ├── python/main_server.py             # Flask loopback via werkzeug make_server
        ├── res/...                           # layout, theme gelap, icon adaptive
        └── jniLibs/arm64-v8a/                # libffmpeg/libquickjs/libscrapix_fm (gitignored)
```

Kode Python `scrapix` yang sama dipakai lewat `chaquopy.sourceSets` (`srcDir "../../src"`);
file static (HTML, JS, font, icon) ikut dibundel sebagai data files dan diekstrak ke
filesystem oleh Chaquopy, jadi `web.STATIC` tetap jalan.

## Build

Kebutuhan build:
- JDK 17
- Android SDK (platform 36, build-tools 36) + `ANDROID_HOME` (atau `local.properties`)
- Python 3.13 (harus match dengan `chaquopy.defaultConfig.version = "3.13"`; Pillow
  belum punya wheel Android untuk Python 3.14)
- `curl`, `unzip`

```bash
cd android
./scripts/fetch-ffmpeg.sh          # download static FFmpeg 9.0.3 + libmp3lame arm64 -> jniLibs
./scripts/fetch-quickjs.sh         # download QuickJS-ng 0.19.0 arm64 -> jniLibs (yt-dlp EJS)
./scripts/fetch-rustfm.sh          # download Rust scrapix-fm 0.1.2 arm64 -> jniLibs (engine Files)
./gradlew assembleDebug            # APK: app/build/outputs/apk/debug/app-debug.apk
./gradlew assembleRelease          # unsigned release (butuh signing config sendiri)
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

APK debug dibuat otomatis dengan debug keystore; bisa langsung di-sideload ke HP arm64 (Android 9+).
Arsitektur yang didukung: **arm64-v8a saja** (FFmpeg prebuilt arm64, Python 3.13 64-bit).
FFmpeg diambil dari build static LGPL 9.0.3 milik Scrapix (`ffmpeg-android-9.0.3` release,
di-build dengan NDK r28c/API 28, 16 KB page aligned, **libmp3lame 3.100 enabled**);
hanya butuh library sistem (`libm`, `libandroid`, `libcamera2ndk`, `libmediandk`,
`libz`, `libdl`, `libc`) — tidak butuh `libc++_shared.so`.
QuickJS-ng 0.19.0 arm64 diambil dari release `quickjs-android-0.19.0` (dibutuhkan
`yt-dlp-ejs` untuk solver JS challenge YouTube; dipasang sebagai `libquickjs.so` dan
dipakai lewat `SCRAPIX_QUICKJS`).

Rust engine **`scrapix-fm` 0.1.2** (`rust/scrapix_fm`, JSON CLI) diambil dari release
`rustfm-android-0.1.2` sebagai `libscrapix_fm.so` (hanya butuh `libdl`/`libc`, 16 KB page
aligned, stripped) dan dipasang di `nativeLibraryDir` lalu diekspos lewat env
`SCRAPIX_RUST_FM`. Engine ini menangani list hemat stat (child count lazy lewat command
`counts`), search fuzzy ala fzf (subsequence + multi-kata/path, file+folder, batas waktu
5 detik), duplicates, file besar, hash SHA-256, dan stats untuk Files v2; kalau binary
tidak ada, `fm_service.py` otomatis fallback ke Python. File manager juga menerima env `SCRAPIX_STORAGE_ROOT` (`/storage/emulated/0`)
untuk root penyimpanan internal dan `SCRAPIX_FM_CACHE` (`filesDir/cache/fm`) untuk cache
thumbnail/poster Pillow/FFmpeg.

## Ambil APK dari GitHub Actions

Push ke `main` menjalankan `.github/workflows/android.yml`: build debug APK, upload artifact,
dan publish ke GitHub Release tag `android-latest`
(`https://github.com/cielvontheodore/Scrapix/releases/tag/android-latest`, file
`Scrapix-android.apk`). Local build dan CI memakai debug keystore yang sama
(`android/keystore/debug.keystore`), jadi update APK bisa di-install di atas build lama.
Di Android: buka halaman release itu → download `Scrapix-android.apk` → install (izinkan
"Install unknown apps" untuk browser/Files). Lewat adb: `adb install -r Scrapix-android.apk`.

## Cara kerja

1. `MainActivity` memilih port loopback dari rentang tetap `47820..47839` (fallback port
   acak kalau semua terpakai; `ServerSocket` bind ke `127.0.0.1`), lalu thread background
   memanggil `main_server.run(port, filesDir/downloads, nativeLibraryDir/libffmpeg.so,
   nativeLibraryDir/libquickjs.so, BUILD_COMMIT, nativeLibraryDir/libscrapix_fm.so,
   /storage/emulated/0)` lewat Chaquopy. Port tetap menjaga origin WebView
   `http://127.0.0.1:<port>` stabil;
   data baca utama tetap server-side (`reading.json`) sehingga aman walau port berubah.
2. `main_server.py` set `SCRAPIX_FFMPEG`, `SCRAPIX_QUICKJS`, `SCRAPIX_RUST_FM`,
   `SCRAPIX_STORAGE_ROOT`, dan `SCRAPIX_FM_CACHE`, lalu menjalankan Flask di
   `127.0.0.1:port` dengan `allowed_hosts` ketat (`127.0.0.1:port`, `localhost:port`).
3. Kotlin polling `GET /api/config` sampai siap (maks 30 detik), lalu WebView load
   `http://127.0.0.1:port/`. Gagal start → halaman error gelap.
4. WebView `DownloadListener` dan JS bridge memakai saver internal (bukan DownloadManager):
   file diambil dari loopback `127.0.0.1` lewat `HttpURLConnection`, lalu disimpan setelah
   user menekan tombol file:
   - image → `Pictures/Scrapix` via `MediaStore.Images`
   - video → `Movies/Scrapix` via `MediaStore.Video`
   - audio → `Music/Scrapix` via `MediaStore.Audio`
   - lainnya → `Download/Scrapix` via `MediaStore.Downloads`
   (API 29+; API 28 pakai folder publik yang sama + `MediaScannerConnection` + izin
   `WRITE_EXTERNAL_STORAGE`). Folder `Download/Scrapix` untuk media sengaja tidak dipakai
   di API 29+ karena `RELATIVE_PATH` Download ditolak untuk collection Images/Video/Audio
   (penyebab toast "Gagal menyimpan" sebelumnya).
   JS memanggil `window.ScrapixAndroid.saveFile(url, name, mime, callbackId)` saat tombol
   file ditekan, lalu `window.__scrapixSaveResult` mengubah label jadi **Tersimpan ✓**
   atau **Gagal · tekan lagi**. Selama menyimpan muncul tombol ✕ di samping file yang
   memanggil `ScrapixAndroid.cancelSave(callbackId)`: koneksi diputus, flag `cancelled`
   dicek di loop copy, file/MediaStore parsial dihapus, dan label menjadi **Dibatalkan**.
   Notifikasi Android sekarang memakai ikon kecil logo Scrapix (`ic_stat_scrapix.xml`,
   bukan ikon download lagi) dan helper `NotificationHelper.kt` dengan channel terpisah:
   `scrapix_downloads` (Download & konversi selesai, aksi **Buka Riwayat** → `#/history`),
   `scrapix_reminders` (Pengingat catatan, aksen amber, **Buka Catatan** → `#/notes`),
   `scrapix_anime_updates` (Episode anime baru, cover + **Tonton** → `#/anime/show/<id>`,
   group + summary kalau banyak), dan `scrapix_music` (lihat bawah). Bridge
   `notifyDone(title, message, ok)`/`notifyLocal(title, message)` tetap ada;
   `notifyAnimeUpdate(showId, title, episode, cover)` posting notif anime dari WebView
   (background thread); `requestNotificationPermission()` meminta izin
   `POST_NOTIFICATIONS` (Android 13+) sekali; `isWifiConnected()` mengecek Wi-Fi;
   `consumePendingRoute()` mengambil route deep-link saat cold start, sedangkan saat app
   sudah hidup MainActivity memanggil `window.__scrapixOpenRoute(route)`; notifikasi
   memakai extra intent `open_route` untuk membuka `#/history`, `#/notes`,
   `#/anime/show/<id>`, atau `#/music`. `getCacheBytes()` / `clearCache()` untuk halaman
   Penyimpanan (hanya cache HTTP/Code WebView, bukan localStorage).
   `ScrapixAndroid.setPlayerFullscreen(active)` untuk fullscreen anime custom in-page:
   menyembunyikan system bar + `FLAG_KEEP_SCREEN_ON`, memaksa landscape, dan restore
   orientasi sebelumnya saat keluar; Back Android memakai history WebView/popstate
   untuk keluar fullscreen (tanpa tombol X di kanan atas).
   Video fullscreen (HTML5 `<video>`, termasuk anime): `WebChromeClient.onShowCustomView`
   memindahkan view video ke overlay `fullscreenContainer` di `activity_main.xml`,
   menyembunyikan status/nav bar, menahan layar tetap menyala, dan memaksa orientasi
   `SCREEN_ORIENTATION_LANDSCAPE` (langsung horizontal walau auto-rotate off). Keluar
   lewat tombol X di pojok kanan atas atau tombol Back (`exitFullscreen()` →
   `onCustomViewHidden()`), lalu orientasi sebelumnya dipulihkan dan system bar
   dikembalikan. `onConfigurationChanged` re-apply immersive mode saat rotasi.
   Sebelumnya custom view tidak ditangani sehingga tombol fullscreen di kontrol video
   WebView tidak berbuat apa-apa.
5. `WebChromeClient.onShowFileChooser` membuka file picker Android supaya upload
   `cookies.txt` di UI tetap bisa. Cookies tersimpan di `files/.config/scrapix/cookies.txt`
   (0600), sama seperti versi desktop.
   Di halaman **Cookies & panduan**, tombol **Login TikTok / Instagram / X / Facebook**
   memanggil `ScrapixAndroid.openLogin(...)` → `LoginActivity` membuka WebView situs login
   (domain login/auth saja). Tombol **Simpan cookies** membaca `CookieManager.getCookie`
   untuk URL HTTPS situs itu, menyusun format Netscape, lalu POST ke `/api/cookies`
   lokal. Hasil dikirim balik ke JS lewat `window.__scrapixLoginResult`.
6. FFmpeg: `libffmpeg.so` diekstrak ke `nativeLibraryDir` (executable), dipakai yt-dlp lewat
   `ffmpeg_location` dan dipakai `downloader.download_slideshow` untuk compose foto + musik
   TikTok jadi MP4. Build LGPL 9.0.3 ini punya encoder `libmp3lame` (MP3) + encoder native
   AAC/MPEG-4, tetapi tidak punya encoder GPL seperti `libx264`, jadi slideshow/kompres
   video mencoba `libx264` dulu lalu fallback otomatis ke `mpeg4` (`-c:v mpeg4`) + AAC.
   `downloader.audio_output_codec()` memeriksa `ffmpeg -encoders`; kalau suatu build tidak
   punya `libmp3lame`/`libshine`, download audio & konversi MP3 otomatis fallback ke
   M4A/AAC. Karena dijalankan dari native lib dir, aturan W^X Android 10+ tidak kena.
   QuickJS di `nativeLibraryDir/libquickjs.so` dipakai yt-dlp lewat `js_runtimes`;
   download YouTube juga retry otomatis bila 403 (ganti player client lalu paksa IPv4)
   dan pesan error diberi saran cookies/koneksi.
   Probe foto TikTok memakai metadata gallery-dl (`probe_photo`, DataJob, tanpa download).
7. Riwayat menyimpan `thumbnail` + entry lama tanpa thumbnail fallback ke file gambar
   pertama (`/api/history/<id>/files/0?inline=1`) atau icon jenis; daftar file ada di
   `<details>` agar ringkas.
8. Clipboard: `ScrapixAndroid.copyText` / `pasteText` memakai `ClipboardManager`
   (dipanggil dari tombol Copy/Paste di input link, fallback `navigator.clipboard`).
9. Konverter: `/api/convert` (multipart + header `X-Scrapix-Request: 1`, maks 200 MB)
   memakai `converter.py`; dependency Python `pypdf`, `Pillow`, `fpdf2` di-install
   Chaquopy (butuh Python 3.13 karena belum ada wheel Pillow Android untuk 3.14).
   PDF viewer memakai PDF.js offline di `src/scrapix/static/pdfjs` (di-cache service worker).
   Menu **Dokumen** berisi tab **PDF** dan **DOCX**. Alat kompres/olah media ada di
   section sidebar **Kompres** (`#/compress`): kartu tool Kompres Foto/Video/PDF +
   Potong Audio/Video, Ambil Audio MP3, Video ke GIF, Hapus Metadata; dropzone file,
   opsi dinamis, progress/cancel, dan hasil simpan/download lewat `/api/tools/media`.
   Library PDF lokal (`pdf_store.py`, disimpan di `files/pdfs` + index JSON): upload
   lewat `POST /api/pdf/import` (multipart + `X-Scrapix-Request: 1`), daftar
   `GET /api/pdf/list`, file `GET /api/pdf/file/<id>`, preview JPEG
   `GET/POST /api/pdf/thumb/<id>`, hapus `DELETE /api/pdf/<id>`. UI PDF Viewer
   menampilkan kartu file dengan thumbnail halaman pertama + keterangan (nama,
   jumlah halaman, ukuran, tanggal, badge ada edit); tekan kartu untuk membuka reader
   overlay dengan **scroll vertikal kontinu** (semua halaman ditumpuk, fit lebar
   layar, background abu/emerald netral, lazy-render + evict halaman jauh), **pinch
   zoom dua jari** (ditambah double-tap, tombol `−`/`+`, label persen reset ke fit,
   Ctrl+wheel di desktop), putar, cari teks, navigasi halaman. Top bar + kontrol
   bawah auto-hide (tap halaman untuk toggle, badge halaman tetap terlihat); posisi
   halaman/zoom/rotasi/scroll tetap ada saat pindah menu.
   **PDF editor** (`pdf_edit.py`): tombol pensil membuka Edit mode berisi stabilo,
   pen/coretan, **Catatan** (bottom sheet), pemilih warna, **Edit Teks** (tap objek
   teks PDF → teks lama ditutup kotak warna latar hasil sampling canvas + teks baru;
   sheet format sediakan font Helvetica/Times/Courier, ukuran pt, bold, italic,
   strike-through, warna teks, warna highlight; bisa hapus teks; best-effort per
   objek teks, bukan reflow paragraf), undo/redo, panel **Halaman** (naik/turun,
   duplikat, putar per halaman, hapus, reset). Sidecar JSON (`annotations` tipe
   pen/highlight/text/replace termasuk field font/color/highlight/strike,
   `page_order`, `page_rotations`) disimpan otomatis lewat
   `GET/PUT/DELETE /api/pdf/<id>/annotations`; tombol **Simpan** memanggil
   `POST /api/pdf/<id>/save` (`mode=copy|overwrite`) untuk flatten anotasi + urutan/
   rotasi halaman via `pdf_edit.py` (overlay `pypdf` + `fpdf2`, core font
   Helvetica/Times/Courier, highlight/shading + garis strike), default salinan baru,
   overwrite pakai konfirmasi klik kedua. Pinch zoom sekarang preview pakai
   `transform: scale()` (tanpa reflow per frame), commit layout + rerender canvas
   antrean dengan debounce saat jari dilepas. **Buat baru**: `POST /api/pdf/new`
   (nama, A4/Letter, portrait/landscape) membuat PDF kosong 1 halaman via `fpdf2`.
   `create_app` menerima `pdf_store`/`pdf_inbox`; `main_server.py` memakai
   `filesDir/pdfs` dan `filesDir/pdf_inbox`.
   **DOCX library/editor** (`docx_store.py`, `docx_edit.py`): library lokal di
   `filesDir/docx` (derive dari parent pdf store) dengan `GET /api/docx/list`,
   `POST /api/docx/import` (multipart + header lokal), `POST /api/docx/new` (bikin
   DOCX kosong minimal via `new_docx()`), `GET /api/docx/file/<id>`,
   `GET /api/docx/document/<id>` (JSON blocks), `POST /api/docx/<id>/save`
   (`blocks`, `mode=copy|overwrite`), `DELETE /api/docx/<id>` dan `DELETE /api/docx`.
   Parser/penulis OOXML pakai stdlib `zipfile` + `ElementTree` (tanpa dependency
   lxml): baca/tulis paragraf, heading, bold/italic/underline/strike-through,
   font family (`w:rFonts`), warna/ukuran, highlight (`w:highlight`/`w:shd`),
   alignment, list bullet/nomor (bikin `numbering.xml` + rels bila perlu), dan teks
   sel tabel. Viewer menampilkan HTML WYSIWYG; tombol pensil mengaktifkan
   contenteditable + toolbar (B/I/U/S, pilih font & ukuran, warna teks, highlight,
   clear format, H1–H3, P, align, list, undo/redo, keyboard Android). Save default
   salinan; overwrite dua klik. Kompleks layout/gambar/shape Word belum
   dipertahankan 100% (best-effort MVP).
   **Open with Android**: `MainActivity` punya intent-filter `VIEW` (`content/file`
   `application/pdf` + `application/x-pdf`), `SEND`, dan `SEND_MULTIPLE`, serta
   `launchMode=singleTask`. Saat dibuka dari file manager/aplikasi lain, URI dibaca
   lewat `ContentResolver` dan disalin ke `filesDir/pdf_inbox` (maks 200 MB) dengan
   sidecar nama; halaman memanggil `window.__scrapixPdfInboxReady()` → JS
   `POST /api/pdf/sync-inbox` memindahkan file ke library, refresh daftar, lalu
   membuka `#/pdf/read/<id>` langsung di reader (termasuk saat app sudah jalan lewat
   `onNewIntent`). Hardware Back mengikuti history WebView; tombol back di reader
   kembali ke daftar PDF.
10. Riwayat per section: menu global "Riwayat" dihapus dari sidebar. Tombol pojok
    kanan atas ada di Downloader (`#historyDownloaderBtn`), Konverter
    (`#historyConvertBtn`), Dokumen/PDF (`#historyPdfBtn`), Anime
    (`#animeDownloadHistoryBtn` + `#animeWatchHistoryBtn` di topbar kanan), dan Komik
    (`#historyComicBtn` dengan tab Dibaca/Diunduh). Satu
    drawer `#historyDrawer` dengan backdrop; data dari `/api/history?scope=downloader|
    convert|anime|comic`, `/api/pdf/history`, dan reading store server-side
    `~/.config/scrapix/reading.json` (`GET/PUT /api/reading`, `/api/reading/anime|comic|
    prefs`, `DELETE` untuk clear) dengan mirror localStorage
    `scrapix-anime-watch-history-v1` (maks 200 episode, migrasi key lama
    `scrapix-anime-continue-v1`) dan `scrapix-comic-history-v1` (maks 300 chapter).
    Saat boot, data server di-merge dengan localStorage lokal lalu disimpan balik;
    perubahan ditulis debounce 500ms + flush `visibilitychange/pagehide` keepalive.
    Server juga menyimpan preferensi `comic_source`/`comic_reader_mode`. Follow anime
    (notifikasi episode baru) disimpan terpisah di `~/.config/scrapix/anime_follows.json`
    (`anime_alerts.py`). Riwayat tontonan anime dikelompokkan per anime:
    badge `Lanjut mm:ss` (dengan progress bar), `Ditonton ✓`, `Terdownload ✓` (match
    `show_id` + `episode` dari history download); tap baris langsung resume episode.
    Riwayat download anime dikelompokkan per anime + tanggal dengan tombol simpan file.
    PDF menyimpan `last_viewed_at`/`last_page` (`POST /api/pdf/<id>/progress`,
    `GET /api/pdf/history`); riwayat PDF menampilkan halaman terakhir dan tap item
    resume ke halaman itu. History anime menyimpan `show_id`, `episode`, `show_title`,
    `thumbnail` agar grouping & badge `Terdownload ✓` akurat.
11. Anime: beranda ala YouTube dari `/api/anime/home` (parse data Miruro: spotlight,
    Lagi Ramai, Episode Terbaru, Segera Tayang; cache 10 menit + fallback data lama
    saat provider error). Backend tidak lagi memotong rail di 12/24 item; frontend
    menampilkan semua item rail + tombol **Lihat semua (N)** ke grid penuh, kartu
    hasil pencarian memakai grid yang sama, dan kartu beranda membuka halaman detail
    dengan hero lebar, aksi **Putar Eps N / Download Episode**, player di atas kartu
    **Daftar Episode** yang bisa dicari, penanda episode ditonton/resume, serta
    **Lanjut Nonton** (watch history server-side + mirror localStorage
    `scrapix-anime-watch-history-v1`: show/episode/detik/complete; kartu beranda ambil
    entry belum selesai terbaru; riwayat lengkap + grouping per anime ada di tombol
    pojok kanan atas). Top bar berisi search field lebar + tombol **Riwayat Download /
    Riwayat Nonton**. Card memakai tinggi judul tetap 2 baris supaya card 1 baris vs 2
    baris (mis. Frieren) tetap sama tinggi. Tombol lonceng **Pantau / Diikuti** di hero
    detail menyimpan follow ke `anime_alerts.py` (`GET/POST /api/anime/follows`,
    `DELETE /api/anime/follows/<show_id>`, `POST /api/anime/follows/<show_id>/seen`,
    `POST /api/anime/updates/check?force=1`): section **Diikuti** di beranda menampilkan
    **Cek sekarang**, badge **Eps baru**, dan penanda episode baru; membuka detail
    menghapus unseen; tap notifikasi membuka `#/anime/show/<id>`. Deteksi memakai feed
    latest `anime.home()` + fallback `anime.episodes()` (maks 8 per siklus, cooldown 30
    menit; error provider tidak menaikkan baseline), baseline diambil saat follow.
    `AnimeUpdateWorker.kt` (WorkManager `work-runtime-ktx`, `android.useAndroidX=true`)
    menjadwalkan cek harian unik `scrapix_anime_update_daily` ke jam **19:00 lokal**
    berikutnya, periodik 24 jam, constraint `NetworkType.UNMETERED` + cek Wi-Fi di worker;
    foreground auto-check hormati jam 19:00/Wi-Fi lewat bridge dan manual **Cek sekarang**
    selalu bisa. Streaming memakai hls.js bundled
    (`src/scrapix/static/vendor/hls.min.js`, ikut di-cache service worker) lewat proxy
    HLS lokal bertoken `/api/anime/hls/<token>` (rewrite m3u8 + URI key/subtitle,
    teruskan `Range`, inject `Origin`/`Referer` provider, token berlaku 4 jam).
    Pilihan Sub/Dub dan kualitas. Player custom (tanpa `<video controls>` native):
    overlay gelap-emerald dengan seek bar hijau (played/buffer/thumb + drag seek),
    tombol play/pause di kiri bawah DAN tombol besar di tengah video (tampil saat
    play maupun pause selama chrome terlihat), tombol skip dengan arrow SVG hijau,
    waktu elapsed/total, spinner buffering, tombol volume + slider volume inline
    (mute mengingat volume sebelumnya), tombol fullscreen; top bar kiri menampilkan
    judul anime + `Episode N · Sub/Dub` dan kanan chip kualitas. Tombol **Aa** membuka
    panel **Pengaturan Subtitle** (slider X/Y 0–100 + preset **Kiri / Kanan / Atas /
    Bawah** + ukuran 70–180%, live preview `Contoh subtitle`) di bawah watch bar &
    di atas Daftar Episode; tombol gear membuka panel **Pengaturan Pemutar** (Skip
    2× tap, Kontrol hilang, hint gestur). Saat fullscreen kedua panel dipindah
    mengambang ke dalam `#animePlayer` lalu dikembalikan ke bawah watch bar saat
    keluar. Saat chrome sembunyi subtitle turun ke posisi X/Y; saat chrome muncul
    digeser aman kalau bakal nabrak kontrol/top bar (reposisi instan, tanpa transisi
    left/top, jadi cue 1 vs 2 baris nggak kelihatan meluncur). Chrome (top bar +
    bottom controls) auto-hide setelah `anime_controls_timeout` (default 3 dtk, 1–30
    dtk), tap video toggle, tetap tampil saat pause. Tahan video ±420ms = 2× speed
    sementara (lepas restore kecepatan sebelumnya), double tap/klik kiri 35% = mundur,
    kanan 35% = maju sebesar `anime_skip_seconds` (default 10 dtk, 2–60 dtk), tengah =
    play/pause. Indikator skip pakai arrow SVG hijau + teks (tanpa emoji); double-tap
    beruntun di sisi yang sama numpuk (mis. 3× double-tap = +30 dtk, total
    ditampilkan dan reset kalau pindah sisi/jeda). Dua setting itu ada di panel
    Pengaturan Pemutar dan tersimpan di reading store server-side
    (`PUT /api/reading/prefs`, mirror localStorage `scrapix-anime-skip-seconds-v1` /
    `scrapix-anime-controls-timeout-v1`; subtitle X/Y/size pakai
    `anime_subtitle_x|y|size` + key lokal masing-masing).
    Fullscreen anime = overlay fixed in-page (bukan native `WebChromeClient` custom
    view) + `ScrapixAndroid.setPlayerFullscreen(true/false)` untuk immersive +
    landscape/restore; history.pushState/popstate untuk Back; desktop pakai
    Fullscreen API wrapper. Subtitle WebVTT
    (SRT + ASS/SSA dinormalisasi di proxy; track Indonesian/English diurutkan duluan,
    maks 20 pilihan): di desktop/PWA pakai `<track>` native, tapi native
    video player WebView Android tidak merender `<track>`, jadi UI fetch VTT dari
    proxy, parse cue di JS, render overlay DOM di atas video, dan sediakan dropdown
    Subtitle (Off / English / Signs). Teks cue aktif juga dikirim ke
    `ScrapixAndroid.setFullscreenSubtitle` untuk `TextView` overlay di fullscreen.
    Download episode juga lewat proxy HLS lokal: FFmpeg Android ini tidak punya
    TLS/HTTPS (tanpa OpenSSL/GnuTLS), jadi job download resolve stream → register token
    → FFmpeg membuka `http://127.0.0.1:<port>/api/anime/hls/<token>`, sementara server
    Python yang HTTPS ke provider. FFmpeg `-c copy` ke MP4 lalu masuk job/riwayat/
    penyimpanan biasa; history anime menyimpan `show_id`, `episode`, `show_title`,
    `thumbnail` agar grouping & badge `Terdownload ✓` akurat. Provider Miruro =
    port ani-cli 5.2.4 di `src/scrapix/anime.py`;
    butuh internet dan tidak menjalankan kode update remote.
12. Komik (manga/manhwa/manhua): tiga sumber — `src/scrapix/comic_shinigami.py`
    (Shinigami `api.shinigami.io`, JSON API internal yang juga dipakai ekstensi
    Tachiyomi/Kotatsu), `src/scrapix/comic_komikindo.py` (KomikIndo `komikindo.sh`,
    scraping HTML listing/detail/reader), dan `src/scrapix/comic_komikcast.py`
    (KomikCast/VoraToon, RSC `initialData` dari mirror `voratoon.com` karena API
    publiknya mengembalikan payload terenkripsi; chapter ID `slug::index`). Dropdown
    **Sumber** (`?source=shinigami|komikindo|komikcast`; default Shinigami).
    Endpoint `/api/comic/home`, `/search`, `/detail/<id>`, `/chapters/<id>?lang=id`,
    `/chapter/<id>` menerima `source`; cache home per sumber + stale fallback.
    Cover/halaman diproksi lokal `/api/comic/image/<token>` dengan header per sumber
    (Shinigami `shinigami.id` + UA mobile, TTL 2 jam; KomikIndo `komikindo.sh`;
    KomikCast mirror aktif `voratoon.com`). UI **Komik**: dropdown sumber + chip
    Semua/Manga/Manhwa/Manhua, beranda, detail, tombol **Cari di ...** cycling ke
    sumber berikutnya (Shinigami → KomikIndo → KomikCast), reader overlay (scroll
    vertikal default manhwa, paged manga), progress per chapter + sumber di reading
    store server-side + mirror localStorage `scrapix-comic-history-v1` (preferensi
    lama `mangadex`/`comick` jatuh ke Shinigami, riwayat sumber lama dibuang), kartu
    Lanjut Baca, riwayat per judul di pojok kanan atas. Controls reader (top bar +
    bottom pill berisi label chapter `Ch. X · Hal Y/Z`) auto-hide setelah 2 detik di
    mode scroll vertikal; tap pendek di halaman toggle show/hide (drag/scroll > 10px
    diabaikan), paged mode tetap selalu nampilin controls, error state juga nggak
    auto-hide. Tombol unduh di daftar chapter / toolbar reader memanggil
    `POST /api/comic/download`: `comic_download.py` mengunduh gambar lewat provider
    aktif (header per sumber), menyusunnya jadi PDF per chapter di folder download,
    progress halaman + tombol batal, tercatat sebagai history `kind=comic`
    (`scope=comic`, tab Diunduh). Shinigami punya chapter Indonesia lengkap (TBATE
    258 chapter) + gambar CDN beneran; list chapter cursor-paginated (12/hal, cache
    5 menit) dan halaman chapter via `/v1/chapter/detail/{id}`. Live-tested dari
    sandbox: KomikIndo search/detail/chapter/pages via `komikindo.sh`; KomikCast
    search/detail/chapter/pages via RSC `14.voratoon.com`; gambar kedua provider
    mengembalikan HTTP 200.
13. Pembatalan, notifikasi, dan penyimpanan:
    - `Job` punya `cancel_event` + status `queued|running|done|cancelled|error`;
      `POST /api/jobs/<id>/cancel` (JSON `{}`). Worker mengecek flag secara kooperatif
      (`src/scrapix/cancel.py`: yt-dlp progress hook, gallery-dl `handle_url`, FFmpeg
      `Popen` + terminate via `run_process`, loop konversi/PDF komik). File kerja
      ditulis ke staging `.scrapix-job-<id>` lalu di-commit unik ke folder output saat
      sukses; cancel/error menghapus staging sehingga nggak ada file parsial/entry
      riwayat. Job queued langsung `cancelled` dan dilewati saat giliran worker.
    - UI: tombol **✕ Batalkan** di kartu progres Downloader/Konverter/Anime/Komik
      (detail + bar reader); poll berhenti di status `cancelled`. Toast in-app
      `#toast` muncul saat job selesai/gagal dan dibatalkan tidak memicu notifikasi.
    - Halaman **Penyimpanan** (`#/storage`): `GET /api/storage` (ukuran/count per
      scope history, reading store, PDF library + inbox, folder download, metadata),
      `DELETE /api/history?scope=...&delete_files=1|0`, `DELETE /api/reading/anime|
      comic`, `DELETE /api/pdf` (semua PDF + inbox), cache via bridge Android. Hapus
      file hanya untuk path tercatat di riwayat yang aman di dalam folder output dan
      tidak masih dipakai entry di scope lain; tombol destruktif pakai konfirmasi
      klik kedua.
14. State per section dipertahankan ala tab saat pindah menu: anime player di-pause
    sementara lalu auto-resume di detik yang sama (detail/search/quality/subtitle
    tetap), comic reader di-suspend tanpa menghapus halaman/scroll, PDF reader
    di-suspend tanpa destroy dokumen (halaman/zoom/rotasi/scroll kontinu/anotasi/edit
    tetap), DOCX viewer tetap tersimpan saat pindah menu (hash `#/docx/read/<id>`),
    downloader/converter tetap, posisi scroll per view disimpan; overlay/route reader
    pakai history yang disesuaikan supaya tombol Back tetap menutup reader. `onBackPressed`
    memanggil `window.__scrapixHandleBack()` dulu: tombol Back menutup preview/sheet/dialog/
    burger menu, membatalkan multi-select, menghapus pencarian, lalu kembali ke folder
    sebelumnya lewat stack navigasi Files sebelum fallback `webView.goBack()`/keluar app.
    Di HP, swipe kanan dari area mana pun (bukan hanya tepi kiri) membuka burger drawer
    dengan live drag mengikuti jari + threshold responsif; swipe kiri menutupnya;
    diabaikan saat reader/fullscreen/preview/sheet/drawer lain aktif, sentuhan mulai di
    kontrol interaktif, atau container horizontal scroll.

15. **Toolkit & Downloader lanjutan** (Batch 1–4):
    - Downloader: `ACTION_SEND text/plain` share ke Scrapix (Kotlin
      `handleIncomingShareIntent` → `window.__scrapixSharedText`), kartu batch +
      playlist (`POST /api/playlist`, `downloader.list_playlist`), opsi yt-dlp custom
      tervalidasi (`downloader.parse_extra_args`, block `--exec`/plugin/output path),
      `Job.logs` + copy log di UI.
    - `file_tools.py`: tool lokal (kompres/olah media Pillow/FFmpeg/pypdf, scan music +
      metadata/cover mutagen + lirik `.lrc` via `GET /api/music/list`, `/lyrics`, `/art`,
      ping/port/WoL/HTTP/hash/base64/JSON/QR). UI section **Kompres** (`#/compress`)
      dan **Notes** (`#/notes`) terpisah dari **Toolkit**; Toolkit tinggal tab
      **Network** dan utilitas teks (Hash/Base64/JSON/QR) dalam satu halaman; **Code**
      jadi section sidebar sendiri (`#/code`). Pembuat stiker WebP dihapus. Endpoint
      `/api/files/*` lama tetap ada.
    - **Code** (`#/code`) ala Acode: explorer root Folder Scrapix/penyimpanan internal
      (butuh izin All files access), tree lazy + new/rename/delete, multi-tab dirty,
      CodeMirror 5 lokal (syntax highlight multi-bahasa, search/replace, word wrap,
      font size, preview HTML), baca/tulis `GET/POST /api/fm/text` (UTF-8 maks 2 MB,
      atomic, path jail). **Termux bridge**: `ScrapixAndroid.termuxAvailable()`,
      `termuxPermissionGranted()`, `termuxRequestPermission()`, `termuxLastError()`, dan
      `termuxRunCommand(command, cwd, background)` memakai intent
      `com.termux.RUN_COMMAND` + izin runtime `com.termux.permission.RUN_COMMAND`
      (dialog izin dipanggil dari bridge; `onRequestPermissionsResult` memanggil balik
      `__scrapixTermuxPermission` untuk lanjut otomatis). Termux perlu
      `allow-external-apps=true` + restart paksa setelah diubah (panduan ada di modal
      Code). File harus di shared storage `/storage/emulated/0/...` karena Termux tidak
      bisa membaca folder private app; `.py`→python, `.js`→node, `.sh`→bash, dll, atau
      buka shell di folder. `RUN_COMMAND_SESSION_ACTION` dikirim sebagai string `"0"` +
      label sesi; sesi hasil “Jalankan di Termux” ditahan dengan `exec bash -l` setelah
      command selesai agar output/exit code tidak hilang saat sesi langsung tertutup.
      Kegagalan bridge menyimpan diagnosa di `termuxLastError()`.
    - **Toolkit** (`#/toolkit`): workbench dengan search + tab kategori, daftar tool
      dan panel kerja. **HTTP Client** (mini API client: GET/POST/PUT/PATCH/DELETE/
      HEAD/OPTIONS, params/headers/auth/body, response viewer, copy cURL, simpan +
      history lokal, demo `/api/tools/echo`), **DNS Lookup**, **TLS Inspector**,
      Ping, Cek Port, Wake-on-LAN, Hash, Base64, UUID, Regex Tester, JSON, QR,
      Timestamp, dan **Backup manager** (buat + daftar + unduh zip).
    - **Notes** (`#/notes`) ala Apple Notes: desktop 3 panel (smart folder + tag, daftar
      catatan dengan search/group tanggal, editor autosave dengan checklist/tag/pin),
      mobile single-pane dengan FAB + Back Android menutup editor/modal; reminder
      terhubung via `note_id` (sync judul/cuplikatan, ikut terhapus saat catatan
      dihapus), modal tanggal/jam + quick preset + repeat harian/mingguan/bulanan,
      smart folder Pengingat juga menampilkan reminder standalone lama, polling
      notifikasi global via `notifyLocal`/Notification; data di `notes.json` (atomic, 0600).
    - **Files v2** jadi section sidebar sendiri (`#/files`): UI Explorer dua panel di
      desktop + single-pane native-style di HP (FAB, bottom action bar, long-press
      multi-select, root pills, permission gate), backend `/api/fm/*` di
      `fm_service.py` + engine Rust `scrapix-fm` (`libscrapix_fm.so`, fallback Python)
      untuk list/child count lazy/search/duplicates/large/hash/stats, `fm_media.py`
      untuk thumbnail foto (Pillow) + poster video (FFmpeg) cache; operasi tulis
      (mkdir/rename/delete/copy/move/compress/upload) di Python. Info/SHA-256 async,
      tombol bagikan tidak hash file, tap area luar kartu preview menutup preview.
      Android memakai
      `MANAGE_EXTERNAL_STORAGE` (API 30+, tombol pengaturan All files access) dan
      `READ/WRITE_EXTERNAL_STORAGE` legacy (`maxSdkVersion`, `requestLegacyExternalStorage`)
      untuk Android 9/10; bridge `fmStorageState`, `fmRequestStorageAccess`,
      `fmShareFile` (`ShareFileProvider`). Desktop default folder Scrapix + opsi
      `--fm-root` / `SCRAPIX_STORAGE_ROOT`.
    - **Music** jadi menu sidebar sendiri (`#/music`, `MusicService.kt`): UI player
      Spotify-like dengan semua icon inline SVG (tanpa emoji), cover asli dari
      embedded artwork, metadata title/artist/album/duration dari mutagen.
      Form **Download dari YouTube** di atas (link preview `/api/probe`, search
      yt-dlp `POST /api/music/search`, bitrate 128/192/320, progress/cancel,
      `POST /api/music/download` commit MP3 ke folder `Music` dengan tag
      `FFmpegMetadata`), **Your Library** tab Playlists/Albums/Artists/Songs,
      Liked Songs + playlist custom via `MusicStore` (`music.json`, `GET/POST
      /api/music/favorites`, `GET/POST/DELETE /api/music/playlists`), detail
      playlist/album/artis, mini-player sticky, dan Now Playing sheet (lirik `.lrc`).
      Android memakai foreground service `MusicService` (`foregroundServiceType=
      mediaPlayback`, izin `FOREGROUND_SERVICE_MEDIA_PLAYBACK` + `WAKE_LOCK` +
      `POST_NOTIFICATIONS`) dengan `MediaPlayer`, audio focus, queue dari JS bridge
      (`musicPlayQueue`, `musicToggle`, `musicNext`, `musicPrevious`, `musicSeek`,
      `musicSetRepeat`, `musicStop`, `musicGetState`), `MediaSession`, dan notifikasi
      **MediaStyle** (prev/play-pause/next, judul/artis/cover, progress, kontrol lock
      screen). Lagu dengan cover memakai cover aslinya; lagu tanpa cover memakai
      fallback artwork 512×512 dari `MusicArtwork.kt` (gradient Emerald/Violet/Sunset/
      Ocean, ring vinyl, maskot Scrapix, wordmark `SCRAPIX MUSIC`) yang juga dipasang ke
      `MediaMetadata.METADATA_KEY_ALBUM_ART` + `METADATA_KEY_ART` supaya lockscreen dan
      media carousel ikut; tap notifikasi membuka `#/music`. Listener
      `MusicService.stateListener` push state ke `window.__scrapixMusicState`; UI
      polling posisi 500ms. Desktop fallback HTMLAudio + MediaSession browser.
    - `notes_store.py`: JSON atomik `notes.json` (catatan: checklist/tag/pin/cari;
      pengingat: due_at/repeat/done) + endpoint `/api/notes`, `/api/reminders`;
      notifikasi via bridge Kotlin `notifyLocal` ke channel `scrapix_reminders` (judul
      `Pengingat: <judul>`, aksen amber, tombol Buka Catatan ke `#/notes`; browser
      memakai icon/badge/tag + klik route) dan polling 15 detik (tidak butuh exact alarm).
    - `anime_alerts.py`: store follow `anime_follows.json` + checker episode baru
      (`anime.home()` latest, fallback `anime.episodes()`), dipakai endpoint web dan
      WorkManager lewat `check_default_json(false)`.
    - `nebeng.py` + `static/nebeng/`: HTTP server LAN sementara (`0.0.0.0` random
      port, PIN 6 digit + login Username, session cookie `HttpOnly; SameSite=Strict`,
      rate-limit 8 percobaan PIN / 5 menit). UI ala Discord dengan navbar Scrapix
      tanpa burger menu: login card tengah, channel `# umum` (chat polling) dan
      `# file` (upload streaming raw + progress via XHR, auto-refresh file list,
      download cookie-auth, maks 50 MB), panel Anggota online + tab channel di HP.
      File tetap disimpan di folder `Nebeng`; QR dari `qr_data_url`; dependency
      `qrcode` di Chaquopy/pyproject. Nebeng sekarang **section sidebar sendiri**
      (`#/nebeng`, bukan tab Toolkit): panel pemilik menampilkan tombol start/stop,
      URL + salin, PIN besar, QR, tombol Bagikan (`ScrapixAndroid.shareText`), Buka
      halaman (`ScrapixAndroid.openExternal`), daftar Anggota aktif + File folder
      Nebeng (auto-refresh saat section terbuka), Kelola di Files, dan status tetap
      jalan saat pindah section.
    - Backup manual/auto harian (saat app dibuka) zip ke `outdir/Backups`.
    - **Update APK** (`UpdateManager.kt` + `UpdateFileProvider.kt`): tombol
      **Cek update** di bawah sidebar memanggil `GET /api/update/check` (GitHub release
      `android-latest`, cache 5 menit + refresh manual, commit build dari `BuildConfig.BUILD_COMMIT`
      yang dikirim ke `main_server.py`). Di Android APK didownload ke
      `filesDir/updates/Scrapix-update.apk` dengan progress via
      `window.__scrapixUpdateState`, verifikasi SHA-256 + package name, lalu dibuka
      lewat FileProvider/system installer (izin `REQUEST_INSTALL_PACKAGES`; user
      diarahkan ke Settings “Install unknown apps” bila belum aktif). Browser desktop
      membuka halaman release GitHub. Build CI menjalankan `fetch-quickjs.sh` dan
      memasang `yt-dlp-ejs`.
    - Catatan: Music sudah native foreground service
      (`MusicService` + `MediaPlayer` + `MediaSession` + notifikasi MediaStyle;
      tanpa ExoPlayer) dan perlu verifikasi notifikasi/lock-screen di perangkat
      fisik. Archive 7z/RAR belum didukung (zip/tar/gz dulu). Files v2 butuh
      verifikasi alur izin **All files access** + eksekusi `libscrapix_fm.so` di
      perangkat Android fisik (sandbox hanya bisa mock bridge + build APK).

## Catatan

- File hasil download pertama-tama ada di storage privat app (`files/downloads`); user
  menekan tombol file di progress/history lalu file disimpan ke folder media publik
  (lihat daftar folder di atas) dan label tombol jadi **Tersimpan ✓**.
- Riwayat download (maks 100 entri) tersimpan di `~/.config/scrapix/history.json`
  dan tetap ada setelah app restart; file lama bisa diunduh ulang selama masih ada.
- Login in-app memakai WebView; Google OAuth/2FA/captcha kadang ditolak WebView.
  Kalau gagal, export `cookies.txt` dari browser desktop lalu upload / transfer ke HP.
- Post TikTok foto + musik bisa dipilih jadi **Video dari Foto + Lagu**; hasilnya MP4
  H.264/AAC 1080×1920 dengan durasi mengikuti musik (foto dibagi rata / di-loop).
- Konverter PDF↔DOCX best-effort: teks/basic formatting/gambar dasar; PDF hasil scan
  gak bisa (OCR belum ada); layout Word kompleks bisa disederhanakan. PDF viewer jalan
  offline pakai PDF.js dengan scroll vertikal kontinu, pinch zoom, lazy page render,
  dan kontrol auto-hide (butuh tes gesture di perangkat fisik). PDF editor (anotasi
  + urutan/rotasi halaman) memakai sidecar JSON dan flatten `pypdf`+`fpdf2`; DOCX
  editor MVP berbasis OOXML stdlib — gambar/shape/layout Word kompleks belum tentu
  bertahan setelah disimpan. Video re-encode di Android pakai MPEG-4 (LGPL FFmpeg gak ada
  libx264).
- Anime butuh internet dan bergantung ke provider pihak ketiga (Miruro); kalau format
  halaman/provider berubah, update `src/scrapix/anime.py` + test. Streaming, subtitle
  overlay, fullscreen subtitle, dan download via proxy lokal belum dites di perangkat
  Android asli; jalur HLS + parser subtitle + bridge (mock) + build APK sudah dites di
  sandbox.
- Belum dites di perangkat Android asli dari sandbox; build APK + isi APK sudah diverifikasi.
- Google Play kemungkinan menolak downloader YouTube; distribusi via GitHub Releases / F-Droid.
- Untuk emulator x86_64 perlu tambah ABI di `abiFilters` dan FFmpeg x86_64; default hanya arm64.

# Scrapix Android (Chaquopy + Flask + WebView)

APK Android yang menjalankan Scrapix sepenuhnya di HP, tanpa Termux dan tanpa server luar.
Python (Chaquopy) membungkus `scrapix` + Flask di loopback, WebView menampilkan PWA yang sama.

## Struktur

```
android/
├── settings.gradle / build.gradle / gradle.properties
├── gradlew / gradlew.bat / gradle/wrapper/   # Gradle wrapper
├── scripts/fetch-ffmpeg.sh                   # download FFmpeg arm64 (gitignored)
└── app/
    ├── build.gradle                          # AGP 8.13, Kotlin 2.2.10, Chaquopy 17.2
    └── src/main/
        ├── AndroidManifest.xml
        ├── java/com/scrapix/app/MainActivity.kt
        ├── python/main_server.py             # Flask loopback via werkzeug make_server
        ├── res/...                           # layout, theme gelap, icon
        └── jniLibs/arm64-v8a/libffmpeg.so    # di-download, tidak di-commit
```

Kode Python `scrapix` yang sama dipakai lewat `chaquopy.sourceSets` (`srcDir "../../src"`);
file static (HTML, JS, font, icon) ikut dibundel sebagai data files dan diekstrak ke
filesystem oleh Chaquopy, jadi `web.STATIC` tetap jalan.

## Build

Kebutuhan build:
- JDK 17
- Android SDK (platform 36, build-tools 36) + `ANDROID_HOME` (atau `local.properties`)
- Python 3.14 (harus match dengan `chaquopy.defaultConfig.version = "3.14"`)
- `curl`, `unzip`

```bash
cd android
./scripts/fetch-ffmpeg.sh          # download FFmpegBin 9.1 android arm64 -> jniLibs
./gradlew assembleDebug            # APK: app/build/outputs/apk/debug/app-debug.apk
./gradlew assembleRelease          # unsigned release (butuh signing config sendiri)
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

APK debug dibuat otomatis dengan debug keystore; bisa langsung di-sideload ke HP arm64 (Android 9+).
Arsitektur yang didukung: **arm64-v8a saja** (FFmpeg prebuilt arm64, Python 3.14 64-bit).

## Ambil APK dari GitHub Actions

Push ke `main` menjalankan `.github/workflows/android.yml`: build debug APK, upload artifact,
dan publish ke GitHub Release tag `android-latest`
(`https://github.com/cielvontheodore/Scrapix/releases/tag/android-latest`, file
`Scrapix-android.apk`). Local build dan CI memakai debug keystore yang sama
(`android/keystore/debug.keystore`), jadi update APK bisa di-install di atas build lama.
Di Android: buka halaman release itu → download `Scrapix-android.apk` → install (izinkan
"Install unknown apps" untuk browser/Files). Lewat adb: `adb install -r Scrapix-android.apk`.

## Cara kerja

1. `MainActivity` memilih port loopback bebas, lalu thread background memanggil
   `main_server.run(port, filesDir/downloads, nativeLibraryDir/libffmpeg.so)` lewat Chaquopy.
2. `main_server.py` set `SCRAPIX_FFMPEG` (dibaca `downloader.py`), lalu menjalankan Flask di
   `127.0.0.1:port` dengan `allowed_hosts` ketat (`127.0.0.1:port`, `localhost:port`).
3. Kotlin polling `GET /api/config` sampai siap (maks 30 detik), lalu WebView load
   `http://127.0.0.1:port/`. Gagal start → halaman error gelap.
4. WebView `DownloadListener` dan JS bridge memakai saver internal (bukan DownloadManager):
   file diambil dari loopback `127.0.0.1` lewat `HttpURLConnection`, lalu ditulis ke
   `Downloads/Scrapix` via **MediaStore** (API 29+, collection sesuai tipe: Images/Video/
   Audio/Downloads supaya muncul di Galeri) atau direct file + MediaScanner (API 28,
   perlu izin `WRITE_EXTERNAL_STORAGE`). JS memanggil
   `window.ScrapixAndroid.saveFile(url, name, mime)` otomatis begitu job selesai, jadi
   user tidak perlu tap link file lagi (link tetap ada sebagai fallback).
5. `WebChromeClient.onShowFileChooser` membuka file picker Android supaya upload
   `cookies.txt` di UI tetap bisa. Cookies tersimpan di `files/.config/scrapix/cookies.txt`
   (0600), sama seperti versi desktop.
6. FFmpeg: `libffmpeg.so` diekstrak ke `nativeLibraryDir` (executable), dipakai yt-dlp lewat
   `ffmpeg_location`. Karena dijalankan dari native lib dir, aturan W^X Android 10+ tidak kena.

## Catatan

- File hasil download pertama-tama ada di storage privat app (`files/downloads`), lalu
  disalin ke `Downloads/Scrapix` otomatis setelah job selesai (MediaStore/MediaScanner).
- Riwayat download (maks 100 entri) tersimpan di `~/.config/scrapix/history.json`
  dan tetap ada setelah app restart; file lama bisa diunduh ulang selama masih ada.
- Belum dites di perangkat Android asli dari sandbox; build APK + isi APK sudah diverifikasi.
- Google Play kemungkinan menolak downloader YouTube; distribusi via GitHub Releases / F-Droid.
- Untuk emulator x86_64 perlu tambah ABI di `abiFilters` dan FFmpeg x86_64; default hanya arm64.

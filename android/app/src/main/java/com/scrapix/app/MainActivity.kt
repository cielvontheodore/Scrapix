package com.scrapix.app

import android.annotation.SuppressLint
import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ComponentName
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.ActivityInfo
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.Color
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.provider.MediaStore
import android.provider.OpenableColumns
import android.provider.Settings
import android.util.Log
import android.view.View
import android.view.ViewGroup
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.webkit.ConsoleMessage
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.MimeTypeMap
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.TextView
import android.widget.Toast
import com.chaquo.python.Python
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.HttpURLConnection
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.URL
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CountDownLatch
import java.util.UUID
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

@Suppress("DEPRECATION")
class MainActivity : Activity() {

    companion object {
        private const val TAG = "Scrapix"
        private const val REQ_STORAGE = 1001
        private const val REQ_FILE_CHOOSER = 1002
        private const val REQ_LOGIN = 1003
        private const val REQ_NOTIFICATIONS = 1004
        private const val REQ_FULL_STORAGE = 1005
        private const val REQ_TERMUX = 1006
        private const val TERMUX_RUN_PERMISSION = "com.termux.permission.RUN_COMMAND"
    }

    private class PendingDownload(
        val url: String,
        val filename: String,
        val mimetype: String?,
        val callbackId: String = "",
    ) {
        val cancelled = AtomicBoolean(false)
        @Volatile var connection: HttpURLConnection? = null
    }

    private data class SaveDestination(val collection: Uri, val relative: String)

    inner class AndroidBridge {
        @JavascriptInterface
        fun saveFile(url: String, filename: String, mime: String?, callbackId: String?): Boolean {
            Log.d(TAG, "saveFile($filename, callback=$callbackId) from $url")
            if (!url.startsWith("$baseUrl/api/")) return false
            return queueDownload(
                PendingDownload(
                    url,
                    sanitizeFilename(filename),
                    mime?.takeIf { it.isNotBlank() },
                    callbackId ?: "",
                ),
                notify = false,
            )
        }

        @JavascriptInterface
        fun setPlayerFullscreen(active: Boolean) {
            runOnUiThread {
                if (active) {
                    if (!playerFullscreenActive) {
                        playerFullscreenActive = true
                        playerPreviousOrientation = requestedOrientation
                    }
                    applyFullscreen(true)
                    requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE
                } else if (playerFullscreenActive) {
                    playerFullscreenActive = false
                    if (fullscreenView == null) applyFullscreen(false)
                    val restore = playerPreviousOrientation
                    playerPreviousOrientation = null
                    if (restore != null && !isFinishing && !isDestroyed) {
                        requestedOrientation = restore
                    }
                }
            }
        }

        @JavascriptInterface
        fun cancelSave(callbackId: String?): Boolean {
            val id = callbackId ?: return false
            val active = activeSaves[id]
            if (active != null) {
                active.cancelled.set(true)
                runCatching { active.connection?.disconnect() }
                return true
            }
            var found = false
            runOnUiThread {
                val queued = pendingDownloads.firstOrNull { it.callbackId == id }
                if (queued != null && pendingDownloads.remove(queued)) {
                    queued.cancelled.set(true)
                    notifySaveResult(id, false, "Dibatalkan")
                    found = true
                }
            }
            return found
        }

        @JavascriptInterface
        fun requestNotificationPermission(): Boolean {
            if (Build.VERSION.SDK_INT < 33) return false
            if (checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) ==
                PackageManager.PERMISSION_GRANTED) return false
            val prefs = getSharedPreferences("scrapix", MODE_PRIVATE)
            if (prefs.getBoolean("notif_asked", false)) return false
            prefs.edit().putBoolean("notif_asked", true).apply()
            runOnUiThread {
                requestPermissions(
                    arrayOf(android.Manifest.permission.POST_NOTIFICATIONS),
                    REQ_NOTIFICATIONS,
                )
            }
            return true
        }

        @JavascriptInterface
        fun notifyDone(title: String?, message: String?, ok: Boolean) {
            if (appVisible) return
            NotificationHelper.postDownload(
                applicationContext,
                (title ?: "Scrapix").take(100),
                (message ?: "").take(500),
                ok,
            )
        }

        @JavascriptInterface
        fun notifyLocal(title: String?, message: String?) {
            NotificationHelper.postReminder(
                applicationContext,
                (title ?: "Scrapix").take(100),
                (message ?: "").take(500),
            )
        }

        @JavascriptInterface
        fun notifyAnimeUpdate(showId: String?, title: String?, episode: String?, cover: String?) {
            val cleanTitle = title?.trim().orEmpty().ifEmpty { "Anime" }.take(160)
            val cleanShowId = showId?.trim().orEmpty().ifEmpty { cleanTitle }
            if (cleanShowId.isEmpty()) return
            val cleanEpisode = episode?.trim().orEmpty().ifEmpty { "?" }.take(40)
            val cleanCover = cover?.trim().orEmpty().take(2048)
            Thread {
                runCatching {
                    NotificationHelper.postAnimeUpdates(
                        applicationContext,
                        listOf(
                            AnimeUpdate(
                                showId = cleanShowId,
                                title = cleanTitle,
                                episode = cleanEpisode,
                                cover = cleanCover,
                            ),
                        ),
                    )
                }.onFailure { t ->
                    Log.e(TAG, "notifyAnimeUpdate gagal", t)
                }
            }.apply {
                name = "scrapix-anime-notify"
                start()
            }
        }

        @JavascriptInterface
        fun isWifiConnected(): Boolean = NetworkState.isWifiConnected(this@MainActivity)

        @JavascriptInterface
        fun consumePendingRoute(): String = takePendingRoute()

        @JavascriptInterface
        fun musicPlayQueue(queueJson: String?, index: Int, repeatMode: String?): Boolean {
            return try {
                MusicService.playQueue(
                    applicationContext,
                    queueJson ?: "[]",
                    index,
                    repeatMode ?: "none",
                )
                true
            } catch (t: Throwable) {
                Log.e(TAG, "musicPlayQueue gagal", t)
                false
            }
        }

        @JavascriptInterface
        fun musicPlay(): Boolean = runCatching { MusicService.play(applicationContext); true }.getOrElse { false }

        @JavascriptInterface
        fun musicPause(): Boolean = runCatching { MusicService.pause(applicationContext); true }.getOrElse { false }

        @JavascriptInterface
        fun musicToggle(): Boolean = runCatching { MusicService.toggle(applicationContext); true }.getOrElse { false }

        @JavascriptInterface
        fun musicNext(): Boolean = runCatching { MusicService.next(applicationContext); true }.getOrElse { false }

        @JavascriptInterface
        fun musicPrevious(): Boolean = runCatching { MusicService.previous(applicationContext); true }.getOrElse { false }

        @JavascriptInterface
        fun musicSeek(positionMs: Double): Boolean = runCatching {
            MusicService.seek(applicationContext, positionMs.toLong().coerceAtLeast(0L))
            true
        }.getOrElse { false }

        @JavascriptInterface
        fun musicSetRepeat(mode: String?): Boolean = runCatching {
            MusicService.setRepeat(applicationContext, mode ?: "none")
            true
        }.getOrElse { false }

        @JavascriptInterface
        fun musicStop(): Boolean = runCatching { MusicService.stop(applicationContext); true }.getOrElse { false }

        @JavascriptInterface
        fun musicGetState(): String = runCatching { MusicService.stateJson() }.getOrElse {
            "{\"active\":false,\"playing\":false,\"index\":0,\"position\":0,\"duration\":0,\"title\":\"\",\"artist\":\"\",\"album\":\"\",\"queueLength\":0,\"repeat\":\"none\"}"
        }

        @JavascriptInterface
        fun getCacheBytes(): Long {
            val appData = File(applicationInfo.dataDir, "app_webview/Default")
            return directoryBytes(cacheDir) +
                directoryBytes(File(appData, "HTTP Cache")) +
                directoryBytes(File(appData, "Code Cache"))
        }

        @JavascriptInterface
        fun clearCache(): Boolean {
            return try {
                runOnUiThread {
                    if (::webView.isInitialized) webView.clearCache(true)
                    deleteDirectoryContents(cacheDir)
                    val appData = File(applicationInfo.dataDir, "app_webview/Default")
                    deleteDirectoryContents(File(appData, "HTTP Cache"))
                    deleteDirectoryContents(File(appData, "Code Cache"))
                }
                true
            } catch (t: Throwable) {
                Log.e(TAG, "Gagal membersihkan cache", t)
                false
            }
        }

        @JavascriptInterface
        fun openLogin(site: String): Boolean {
            val key = site.lowercase()
            if (!LoginActivity.supports(key)) return false
            runOnUiThread {
                startActivityForResult(
                    Intent(this@MainActivity, LoginActivity::class.java)
                        .putExtra(LoginActivity.EXTRA_SITE, key)
                        .putExtra(LoginActivity.EXTRA_PORT, port),
                    REQ_LOGIN,
                )
            }
            return true
        }

        @JavascriptInterface
        fun updateBuildInfo(): String = UpdateManager.buildInfo(this@MainActivity)

        @JavascriptInterface
        fun updateStartDownload(url: String?, digest: String?): Boolean {
            val target = url ?: return false
            return UpdateManager.startDownload(applicationContext, target, digest ?: "") { state ->
                pushUpdateState(state)
            }
        }

        @JavascriptInterface
        fun updateInstall(): Boolean = UpdateManager.install(this@MainActivity) { state ->
            pushUpdateState(state)
        }

        @JavascriptInterface
        fun copyText(text: String): Boolean {
            return try {
                runOnUiThread {
                    val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                    cm.setPrimaryClip(ClipData.newPlainText("Scrapix link", text))
                }
                true
            } catch (t: Throwable) {
                Log.e(TAG, "Clipboard copy failed", t)
                false
            }
        }

        @JavascriptInterface
        fun pasteText(): String {
            val latch = CountDownLatch(1)
            var result = ""
            runOnUiThread {
                try {
                    val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                    val clip = cm.primaryClip
                    if (clip != null && clip.itemCount > 0) {
                        val item = clip.getItemAt(0)
                        result = item.coerceToText(this@MainActivity)?.toString()
                            ?: item.text?.toString()
                            ?: ""
                    }
                } catch (t: Throwable) {
                    Log.e(TAG, "Clipboard paste failed", t)
                } finally {
                    latch.countDown()
                }
            }
            try {
                latch.await(2, TimeUnit.SECONDS)
            } catch (_: InterruptedException) {
            }
            return result
        }

        @JavascriptInterface
        fun shareText(text: String?): Boolean {
            val payload = text?.trim().orEmpty().take(4000)
            if (payload.isEmpty()) return false
            val latch = CountDownLatch(1)
            var dispatched = false
            try {
                runOnUiThread {
                    try {
                        val send = Intent(Intent.ACTION_SEND).apply {
                            type = "text/plain"
                            putExtra(Intent.EXTRA_TEXT, payload)
                            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        }
                        val chooser = Intent.createChooser(send, "Bagikan via").apply {
                            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        }
                        startActivity(chooser)
                        dispatched = true
                    } catch (t: Throwable) {
                        Log.e(TAG, "shareText gagal", t)
                    } finally {
                        latch.countDown()
                    }
                }
                latch.await(2, TimeUnit.SECONDS)
            } catch (t: Throwable) {
                Log.e(TAG, "shareText gagal", t)
            }
            return dispatched
        }

        @JavascriptInterface
        fun fmShareFile(path: String?): Boolean {
            return try {
                val raw = path?.trim().orEmpty()
                if (raw.isEmpty()) return false
                val file = File(raw).absoluteFile
                if (!file.isFile) return false
                ShareStore.file = file
                val uri = Uri.parse(
                    "content://${packageName}.sharefileprovider/share/${Uri.encode(file.name)}",
                )
                val mime = guessMime(file.name)
                val latch = CountDownLatch(1)
                var dispatched = false
                runOnUiThread {
                    try {
                        val send = Intent(Intent.ACTION_SEND).apply {
                            type = mime
                            putExtra(Intent.EXTRA_STREAM, uri)
                            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        }
                        send.clipData = ClipData.newUri(contentResolver, file.name, uri)
                        val chooser = Intent.createChooser(send, "Bagikan via").apply {
                            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                        }
                        startActivity(chooser)
                        dispatched = true
                    } catch (t: Throwable) {
                        Log.e(TAG, "fmShareFile gagal: $raw", t)
                    } finally {
                        latch.countDown()
                    }
                }
                latch.await(2, TimeUnit.SECONDS)
                dispatched
            } catch (t: Throwable) {
                Log.e(TAG, "fmShareFile gagal: $path", t)
                false
            }
        }

        @JavascriptInterface
        fun fmStorageState(): String {
            return try {
                val granted = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                    Environment.isExternalStorageManager()
                } else {
                    checkSelfPermission(android.Manifest.permission.READ_EXTERNAL_STORAGE) ==
                        PackageManager.PERMISSION_GRANTED &&
                        checkSelfPermission(android.Manifest.permission.WRITE_EXTERNAL_STORAGE) ==
                        PackageManager.PERMISSION_GRANTED
                }
                JSONObject().apply {
                    put("granted", granted)
                    put("sdk", Build.VERSION.SDK_INT)
                }.toString()
            } catch (t: Throwable) {
                Log.e(TAG, "fmStorageState gagal", t)
                JSONObject().apply {
                    put("granted", false)
                    put("sdk", Build.VERSION.SDK_INT)
                }.toString()
            }
        }

        @JavascriptInterface
        fun fmRequestStorageAccess(): Boolean {
            val latch = CountDownLatch(1)
            var dispatched = false
            try {
                runOnUiThread {
                    try {
                        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                            try {
                                val intent = Intent(
                                    Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                                    Uri.parse("package:$packageName"),
                                ).apply {
                                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                                }
                                startActivity(intent)
                                dispatched = true
                            } catch (_: ActivityNotFoundException) {
                                val fallback = Intent(
                                    Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION,
                                ).apply {
                                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                                }
                                startActivity(fallback)
                                dispatched = true
                            }
                        } else {
                            requestPermissions(
                                arrayOf(
                                    android.Manifest.permission.READ_EXTERNAL_STORAGE,
                                    android.Manifest.permission.WRITE_EXTERNAL_STORAGE,
                                ),
                                REQ_FULL_STORAGE,
                            )
                            dispatched = true
                        }
                    } catch (t: Throwable) {
                        Log.e(TAG, "fmRequestStorageAccess gagal", t)
                    } finally {
                        latch.countDown()
                    }
                }
                latch.await(2, TimeUnit.SECONDS)
            } catch (t: Throwable) {
                Log.e(TAG, "fmRequestStorageAccess gagal", t)
            }
            return dispatched
        }

        @JavascriptInterface
        fun termuxAvailable(): Boolean {
            return try {
                packageManager.getPackageInfo("com.termux", 0)
                true
            } catch (t: Throwable) {
                Log.d(TAG, "Termux tidak tersedia: ${t.message}")
                false
            }
        }

        private var termuxLastErrorText = ""

        private fun hasTermuxPermission(): Boolean {
            return try {
                checkSelfPermission(TERMUX_RUN_PERMISSION) == PackageManager.PERMISSION_GRANTED
            } catch (t: Throwable) {
                Log.w(TAG, "Gagal cek izin Termux: ${t.message}")
                false
            }
        }

        @JavascriptInterface
        fun termuxPermissionGranted(): Boolean = hasTermuxPermission()

        @JavascriptInterface
        fun termuxRequestPermission(): Boolean {
            if (hasTermuxPermission()) return true
            val requested = AtomicBoolean(false)
            val latch = CountDownLatch(1)
            try {
                runOnUiThread {
                    try {
                        requestPermissions(arrayOf(TERMUX_RUN_PERMISSION), REQ_TERMUX)
                        requested.set(true)
                    } catch (t: Throwable) {
                        Log.e(TAG, "termuxRequestPermission gagal", t)
                    } finally {
                        latch.countDown()
                    }
                }
                latch.await(2, TimeUnit.SECONDS)
            } catch (t: Throwable) {
                Log.e(TAG, "termuxRequestPermission gagal", t)
            }
            return requested.get()
        }

        @JavascriptInterface
        fun termuxLastError(): String = termuxLastErrorText

        @JavascriptInterface
        fun termuxRunCommand(command: String?, cwd: String?, background: Boolean): Boolean {
            try {
                termuxLastErrorText = ""
                if (command == null || command.isBlank()) {
                    termuxLastErrorText = "Perintah kosong"
                    return false
                }
                if (command.length > 8000) {
                    termuxLastErrorText = "Perintah terlalu panjang"
                    return false
                }
                if (cwd == null || cwd.isBlank() || cwd.length > 1000) {
                    termuxLastErrorText = "Folder kerja tidak valid"
                    return false
                }
                if (!cwd.startsWith("/")) {
                    termuxLastErrorText = "Folder kerja harus absolut"
                    return false
                }
                if (!termuxAvailable()) {
                    termuxLastErrorText = "Termux belum terpasang"
                    return false
                }
                if (!hasTermuxPermission()) {
                    termuxLastErrorText = "Izin RUN_COMMAND Termux belum diberikan"
                    return false
                }
                val intent = Intent().apply {
                    component = ComponentName(
                        "com.termux",
                        "com.termux.app.RunCommandService",
                    )
                    action = "com.termux.RUN_COMMAND"
                    putExtra(
                        "com.termux.RUN_COMMAND_PATH",
                        "/data/data/com.termux/files/usr/bin/bash",
                    )
                    putExtra(
                        "com.termux.RUN_COMMAND_ARGUMENTS",
                        arrayOf("-lc", command),
                    )
                    putExtra("com.termux.RUN_COMMAND_WORKDIR", cwd)
                    putExtra("com.termux.RUN_COMMAND_BACKGROUND", background)
                    putExtra("com.termux.RUN_COMMAND_SESSION_ACTION", "0")
                    putExtra(
                        "com.termux.RUN_COMMAND_COMMAND_LABEL",
                        "Scrapix: " + command.replace('\n', ' ').take(80),
                    )
                }
                applicationContext.startService(intent)
                termuxLastErrorText = ""
                return true
            } catch (t: Throwable) {
                termuxLastErrorText = termuxErrorText(t)
                Log.e(TAG, "termuxRunCommand gagal: $command", t)
                return false
            }
        }

        private fun termuxErrorText(t: Throwable): String {
            val raw = (t.javaClass.simpleName + ": " + (t.message ?: "")).take(220)
            val hint = when {
                t is SecurityException ->
                    "Akses ditolak Android/Termux. Pastikan allow-external-apps=true, restart paksa Termux, dan izin RUN_COMMAND Scrapix aktif."
                t is IllegalArgumentException -> "Intent Termux ditolak."
                else -> "Gagal menghubungi layanan Termux. Coba restart paksa Termux."
            }
            return "$hint [$raw]".take(360)
        }

        @JavascriptInterface
        fun openExternal(url: String?): Boolean {
            val clean = url?.trim().orEmpty()
            if (clean.isEmpty() || clean.length > 2048) return false
            val lower = clean.lowercase()
            if (!lower.startsWith("http://") && !lower.startsWith("https://")) return false
            val uri = try {
                Uri.parse(clean)
            } catch (t: Throwable) {
                Log.e(TAG, "openExternal URL tidak valid", t)
                return false
            }
            val scheme = uri.scheme?.lowercase()
            if (scheme != "http" && scheme != "https") return false
            val latch = CountDownLatch(1)
            var started = false
            try {
                runOnUiThread {
                    try {
                        val intent = Intent(Intent.ACTION_VIEW, uri).apply {
                            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        }
                        startActivity(intent)
                        started = true
                    } catch (t: Throwable) {
                        Log.e(TAG, "openExternal gagal: $clean", t)
                    } finally {
                        latch.countDown()
                    }
                }
                latch.await(2, TimeUnit.SECONDS)
            } catch (t: Throwable) {
                Log.e(TAG, "openExternal gagal: $clean", t)
            }
            return started
        }

        @JavascriptInterface
        fun setFullscreenSubtitle(text: String?) {
            val value = (text ?: "").take(600)
            latestSubtitle = value
            runOnUiThread {
                if (fullscreenView != null && ::fullscreenSubtitle.isInitialized) {
                    fullscreenSubtitle.text = value
                    fullscreenSubtitle.visibility =
                        if (value.isEmpty()) View.GONE else View.VISIBLE
                }
            }
        }
    }

    private fun pushUpdateState(state: String) {
        runOnUiThread {
            if (webAppReady && !isFinishing && !isDestroyed && ::webView.isInitialized) {
                webView.evaluateJavascript(
                    "window.__scrapixUpdateState && window.__scrapixUpdateState(" +
                        JSONObject.quote(state) + ")",
                    null,
                )
            }
        }
    }

    private fun pickServerPort(): Int {
        for (candidate in 47820..47839) {
            try {
                ServerSocket().use { socket ->
                    socket.bind(InetSocketAddress("127.0.0.1", candidate))
                    return candidate
                }
            } catch (_: Exception) {
                // Try next preferred port.
            }
        }
        return ServerSocket(0).use { it.localPort }
    }

    private val port: Int = pickServerPort()
    private val baseUrl: String = "http://127.0.0.1:$port"

    private lateinit var webView: WebView
    private lateinit var fullscreenOverlay: View
    private lateinit var fullscreenContent: ViewGroup
    private lateinit var fullscreenSubtitle: TextView
    private var fullscreenView: View? = null
    private var fullscreenCallback: WebChromeClient.CustomViewCallback? = null
    private var previousOrientation: Int? = null
    private var playerFullscreenActive = false
    private var playerPreviousOrientation: Int? = null

    @Volatile
    private var latestSubtitle: String = ""
    private val pendingDownloads = ArrayDeque<PendingDownload>()
    private val activeSaves = ConcurrentHashMap<String, PendingDownload>()
    @Volatile
    private var appVisible = false
    private var storageRequestInFlight = false
    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private val downloadExecutor = Executors.newFixedThreadPool(2)
    private val pdfInboxExecutor = Executors.newSingleThreadExecutor()
    private var webAppReady = false
    private var pdfInboxPending = false
    private var pendingSharedText: String? = null

    @Volatile
    private var pendingRoute: String? = null
    private val routeLock = Any()

    @Volatile
    private var serverError: String? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        webView = findViewById(R.id.webView)
        fullscreenOverlay = findViewById(R.id.fullscreenContainer)
        fullscreenContent = findViewById(R.id.fullscreenContent)
        fullscreenSubtitle = findViewById(R.id.fullscreenSubtitle)
        findViewById<View>(R.id.fullscreenClose).setOnClickListener { exitFullscreen() }
        configureWebView()
        AnimeUpdateWorker.schedule(this)
        handleIncomingPdfIntent(intent)
        handleIncomingShareIntent(intent)
        handleIncomingRouteIntent(intent)
        startBackend()
    }

    private fun isLocalUrl(url: String): Boolean =
        url.startsWith("$baseUrl/") || url == baseUrl

    private fun sanitizeFilename(name: String): String {
        val cleaned = name.replace('/', '_').replace('\\', '_').trim().trim('.')
        return cleaned.ifEmpty { "scrapix-download" }
    }

    private fun queueDownload(download: PendingDownload, notify: Boolean): Boolean {
        val needsPermission = Build.VERSION.SDK_INT <= Build.VERSION_CODES.P &&
            checkSelfPermission(android.Manifest.permission.WRITE_EXTERNAL_STORAGE) !=
            PackageManager.PERMISSION_GRANTED
        if (needsPermission) {
            runOnUiThread {
                pendingDownloads.add(download)
                if (!storageRequestInFlight) {
                    storageRequestInFlight = true
                    requestPermissions(
                        arrayOf(android.Manifest.permission.WRITE_EXTERNAL_STORAGE),
                        REQ_STORAGE,
                    )
                }
            }
            return true
        }
        return enqueueDownload(download, notify)
    }

    private fun numberedName(filename: String, n: Int): String {
        val dot = filename.lastIndexOf('.')
        return if (dot > 0) {
            "${filename.substring(0, dot)} ($n)${filename.substring(dot)}"
        } else {
            "$filename ($n)"
        }
    }

    private fun guessMime(filename: String): String {
        val ext = filename.substringAfterLast('.', "").lowercase()
        return MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext)
            ?: "application/octet-stream"
    }

    private fun toast(message: String) {
        runOnUiThread { Toast.makeText(this, message, Toast.LENGTH_SHORT).show() }
    }

    private fun notifySaveResult(callbackId: String, ok: Boolean, message: String) {
        if (callbackId.isEmpty()) return
        val js = "window.__scrapixSaveResult && window.__scrapixSaveResult(" +
            "${JSONObject.quote(callbackId)}, ${if (ok) "true" else "false"}, " +
            "${JSONObject.quote(message)})"
        runOnUiThread {
            if (!isFinishing && !isDestroyed && ::webView.isInitialized) {
                webView.evaluateJavascript(js, null)
            }
        }
    }

    private fun directoryBytes(dir: File?): Long {
        if (dir == null || !dir.exists()) return 0L
        var total = 0L
        try {
            dir.walkTopDown().forEach { file ->
                if (file.isFile) total += file.length()
            }
        } catch (_: Throwable) {
        }
        return total
    }

    private fun deleteDirectoryContents(dir: File?) {
        if (dir == null || !dir.exists()) return
        try {
            dir.listFiles()?.forEach { child ->
                runCatching { child.deleteRecursively() }
            }
        } catch (_: Throwable) {
        }
    }

    private fun copyWithCancel(input: InputStream, output: OutputStream, download: PendingDownload) {
        val buffer = ByteArray(64 * 1024)
        while (true) {
            if (download.cancelled.get()) throw IOException("Dibatalkan")
            val read = input.read(buffer)
            if (read < 0) break
            output.write(buffer, 0, read)
        }
    }

    private fun enqueueDownload(download: PendingDownload, notify: Boolean): Boolean {
        if (download.callbackId.isNotEmpty()) {
            activeSaves[download.callbackId] = download
        }
        return try {
            downloadExecutor.execute {
                try {
                    if (download.cancelled.get()) throw IOException("Dibatalkan")
                    val savedPath = saveDownloadFile(download)
                    Log.d(TAG, "Saved ${download.filename} to $savedPath")
                    notifySaveResult(download.callbackId, true, savedPath)
                    if (notify) toast("Tersimpan di $savedPath")
                } catch (t: Throwable) {
                    val cancelled = download.cancelled.get() ||
                        t.message.equals("Dibatalkan", ignoreCase = true)
                    if (cancelled) {
                        Log.d(TAG, "Save dibatalkan: ${download.filename}")
                        notifySaveResult(download.callbackId, false, "Dibatalkan")
                    } else {
                        Log.e(TAG, "Gagal menyimpan ${download.filename}", t)
                        val message = t.message ?: t.javaClass.simpleName
                        notifySaveResult(download.callbackId, false, message)
                        toast("Gagal menyimpan ${download.filename}: $message")
                    }
                } finally {
                    if (download.callbackId.isNotEmpty()) {
                        activeSaves.remove(download.callbackId)
                    }
                }
            }
            true
        } catch (t: Throwable) {
            if (download.callbackId.isNotEmpty()) activeSaves.remove(download.callbackId)
            Log.e(TAG, "Download gagal diproses", t)
            false
        }
    }

    private fun saveDownloadFile(download: PendingDownload): String {
        if (download.cancelled.get()) throw IOException("Dibatalkan")
        val conn = (URL(download.url).openConnection() as HttpURLConnection).apply {
            connectTimeout = 15000
            readTimeout = 60000
            requestMethod = "GET"
        }
        download.connection = conn
        try {
            val code = conn.responseCode
            if (download.cancelled.get()) throw IOException("Dibatalkan")
            if (code != HttpURLConnection.HTTP_OK) throw IOException("HTTP $code")
            val mime = download.mimetype?.takeIf { it.isNotBlank() }
                ?: guessMime(download.filename)
            conn.inputStream.use { input ->
                return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    saveViaMediaStore(download.filename, mime, input, download)
                } else {
                    saveLegacy(download.filename, mime, input, download)
                }
            }
        } finally {
            download.connection = null
            conn.disconnect()
        }
    }

    private fun saveDestination(mime: String): SaveDestination = when {
        mime.startsWith("image/") -> SaveDestination(
            MediaStore.Images.Media.EXTERNAL_CONTENT_URI,
            "${Environment.DIRECTORY_PICTURES}/Scrapix",
        )
        mime.startsWith("video/") -> SaveDestination(
            MediaStore.Video.Media.EXTERNAL_CONTENT_URI,
            "${Environment.DIRECTORY_MOVIES}/Scrapix",
        )
        mime.startsWith("audio/") -> SaveDestination(
            MediaStore.Audio.Media.EXTERNAL_CONTENT_URI,
            "${Environment.DIRECTORY_MUSIC}/Scrapix",
        )
        else -> SaveDestination(
            MediaStore.Downloads.EXTERNAL_CONTENT_URI,
            "${Environment.DIRECTORY_DOWNLOADS}/Scrapix",
        )
    }

    private fun legacyDirectory(mime: String): String = when {
        mime.startsWith("image/") -> Environment.DIRECTORY_PICTURES
        mime.startsWith("video/") -> Environment.DIRECTORY_MOVIES
        mime.startsWith("audio/") -> Environment.DIRECTORY_MUSIC
        else -> Environment.DIRECTORY_DOWNLOADS
    }

    private fun saveViaMediaStore(
        filename: String,
        mime: String,
        input: InputStream,
        download: PendingDownload,
    ): String {
        val dest = saveDestination(mime)
        var name = filename
        var n = 1
        while (mediaNameExists(dest.collection, name, dest.relative)) {
            name = numberedName(filename, n)
            n++
        }
        val values = ContentValues().apply {
            put(MediaStore.MediaColumns.DISPLAY_NAME, name)
            put(MediaStore.MediaColumns.MIME_TYPE, mime)
            put(MediaStore.MediaColumns.RELATIVE_PATH, dest.relative)
            put(MediaStore.MediaColumns.IS_PENDING, 1)
        }
        val uri = contentResolver.insert(dest.collection, values)
            ?: throw IOException("MediaStore insert gagal")
        try {
            val out = contentResolver.openOutputStream(uri)
                ?: throw IOException("OutputStream gagal")
            out.use { copyWithCancel(input, it, download) }
            if (download.cancelled.get()) throw IOException("Dibatalkan")
            val done = ContentValues().apply {
                put(MediaStore.MediaColumns.IS_PENDING, 0)
            }
            contentResolver.update(uri, done, null, null)
        } catch (t: Throwable) {
            try {
                contentResolver.delete(uri, null, null)
            } catch (_: Throwable) {
            }
            throw t
        }
        return "${dest.relative}/$name"
    }

    private fun mediaNameExists(collection: Uri, name: String, relative: String): Boolean {
        val rel = if (relative.endsWith("/")) relative else "$relative/"
        val selection = "${MediaStore.MediaColumns.DISPLAY_NAME}=? AND " +
            "${MediaStore.MediaColumns.RELATIVE_PATH}=?"
        return try {
            contentResolver.query(
                collection,
                arrayOf(MediaStore.MediaColumns._ID),
                selection,
                arrayOf(name, rel),
                null,
            )?.use { it.moveToFirst() } ?: false
        } catch (_: Throwable) {
            false
        }
    }

    @Suppress("DEPRECATION")
    private fun saveLegacy(
        filename: String,
        mime: String,
        input: InputStream,
        download: PendingDownload,
    ): String {
        val folderName = legacyDirectory(mime)
        val dir = File(
            Environment.getExternalStoragePublicDirectory(folderName),
            "Scrapix",
        )
        if (!dir.exists() && !dir.mkdirs()) {
            throw IOException("Tidak bisa membuat folder $folderName/Scrapix")
        }
        var target = File(dir, filename)
        var n = 1
        while (target.exists()) {
            target = File(dir, numberedName(filename, n))
            n++
        }
        try {
            FileOutputStream(target).use { output ->
                copyWithCancel(input, output, download)
            }
            if (download.cancelled.get()) throw IOException("Dibatalkan")
        } catch (t: Throwable) {
            runCatching { target.delete() }
            throw t
        }
        MediaScannerConnection.scanFile(
            applicationContext,
            arrayOf(target.absolutePath),
            arrayOf(mime),
            null,
        )
        return "$folderName/Scrapix/${target.name}"
    }

    private fun applyFullscreen(active: Boolean) {
        if (active) {
            window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        } else {
            window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val controller = window.insetsController
            if (active) {
                window.setDecorFitsSystemWindows(false)
                controller?.let {
                    it.hide(WindowInsets.Type.statusBars() or WindowInsets.Type.navigationBars())
                    it.systemBarsBehavior =
                        WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
                }
            } else {
                controller?.let {
                    it.show(WindowInsets.Type.statusBars() or WindowInsets.Type.navigationBars())
                    it.systemBarsBehavior = WindowInsetsController.BEHAVIOR_DEFAULT
                }
                window.setDecorFitsSystemWindows(true)
            }
        } else {
            @Suppress("DEPRECATION")
            window.decorView.systemUiVisibility = if (active) {
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY or
                    View.SYSTEM_UI_FLAG_FULLSCREEN or
                    View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or
                    View.SYSTEM_UI_FLAG_LAYOUT_STABLE or
                    View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN or
                    View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
            } else {
                View.SYSTEM_UI_FLAG_VISIBLE
            }
        }
    }

    private fun showFullscreen(view: View?, callback: WebChromeClient.CustomViewCallback?) {
        if (view == null) {
            callback?.onCustomViewHidden()
            return
        }
        if (fullscreenView != null) {
            callback?.onCustomViewHidden()
            return
        }
        (view.parent as? ViewGroup)?.removeView(view)
        fullscreenContent.removeAllViews()
        fullscreenContent.addView(
            view,
            ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT,
            ),
        )
        fullscreenView = view
        fullscreenCallback = callback
        fullscreenSubtitle.text = latestSubtitle
        fullscreenSubtitle.visibility =
            if (latestSubtitle.isEmpty()) View.GONE else View.VISIBLE
        fullscreenOverlay.visibility = View.VISIBLE
        applyFullscreen(true)
        previousOrientation = requestedOrientation
        requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE
    }

    private fun exitFullscreen() {
        val view = fullscreenView ?: return
        val callback = fullscreenCallback
        fullscreenView = null
        fullscreenCallback = null
        fullscreenContent.removeView(view)
        fullscreenSubtitle.visibility = View.GONE
        fullscreenOverlay.visibility = View.GONE
        if (!playerFullscreenActive) applyFullscreen(false)
        val restore = previousOrientation
        previousOrientation = null
        if (restore != null && !isFinishing && !isDestroyed) {
            requestedOrientation = restore
        }
        callback?.onCustomViewHidden()
    }

    @Suppress("DEPRECATION")
    private fun extractPdfUris(intent: Intent): List<Uri> {
        val uris = mutableListOf<Uri>()
        when (intent.action) {
            Intent.ACTION_VIEW -> intent.data?.let { uris.add(it) }
            Intent.ACTION_SEND -> {
                val stream = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
                } else {
                    intent.getParcelableExtra<Uri>(Intent.EXTRA_STREAM)
                }
                if (stream != null) uris.add(stream)
            }
            Intent.ACTION_SEND_MULTIPLE -> {
                val streams = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM, Uri::class.java)
                } else {
                    intent.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM)
                }
                streams?.let { uris.addAll(it) }
            }
        }
        if (uris.isEmpty()) {
            val clip = intent.clipData
            if (clip != null) {
                for (index in 0 until clip.itemCount) {
                    clip.getItemAt(index).uri?.let { uris.add(it) }
                }
            }
        }
        return uris.distinct()
    }

    private fun queryPdfDisplayName(uri: Uri): String? {
        try {
            contentResolver.query(
                uri,
                arrayOf(OpenableColumns.DISPLAY_NAME),
                null,
                null,
                null,
            )?.use { cursor ->
                if (cursor.moveToFirst()) {
                    val index = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                    if (index >= 0) return cursor.getString(index)
                }
            }
        } catch (_: Throwable) {
        }
        return uri.lastPathSegment?.substringAfterLast('/')
    }

    private fun sanitizePdfName(raw: String?): String {
        var name = (raw ?: "").replace('/', '_').replace('\\', '_').trim()
        if (name.isEmpty()) name = "Dokumen.pdf"
        if (!name.lowercase().endsWith(".pdf")) name += ".pdf"
        return name.take(160)
    }

    private fun copyPdfUriToInbox(uri: Uri) {
        val inbox = File(filesDir, "pdf_inbox").apply { mkdirs() }
        val key = UUID.randomUUID().toString().replace("-", "").take(16)
        val part = File(inbox, "$key.pdf.part")
        val target = File(inbox, "$key.pdf")
        val nameFile = File(inbox, "$key.name")
        val maxBytes = 200L * 1024 * 1024
        var total = 0L
        try {
            val input = contentResolver.openInputStream(uri)
                ?: throw IOException("Tidak bisa membaca file PDF")
            input.use { stream ->
                FileOutputStream(part).use { output ->
                    val buffer = ByteArray(64 * 1024)
                    while (true) {
                        val read = stream.read(buffer)
                        if (read < 0) break
                        total += read
                        if (total > maxBytes) throw IOException("File lebih dari 200 MB")
                        output.write(buffer, 0, read)
                    }
                }
            }
            if (total == 0L) throw IOException("File kosong")
            nameFile.writeText(sanitizePdfName(queryPdfDisplayName(uri)), Charsets.UTF_8)
            if (!part.renameTo(target)) throw IOException("Gagal menyiapkan file PDF")
        } catch (t: Throwable) {
            runCatching { part.delete() }
            runCatching { target.delete() }
            runCatching { nameFile.delete() }
            throw t
        }
    }

    private fun handleIncomingPdfIntent(intent: Intent?) {
        if (intent == null) return
        val uris = extractPdfUris(intent)
        if (uris.isEmpty()) return
        if (fullscreenView != null) exitFullscreen()
        pdfInboxExecutor.execute {
            var copied = 0
            for (uri in uris) {
                try {
                    copyPdfUriToInbox(uri)
                    copied++
                } catch (t: Throwable) {
                    Log.e(TAG, "Gagal membaca PDF $uri", t)
                    val message = t.message ?: t.javaClass.simpleName
                    runOnUiThread { Toast.makeText(this, "Gagal membaca PDF: $message", Toast.LENGTH_LONG).show() }
                }
            }
            if (copied > 0) {
                runOnUiThread {
                    pdfInboxPending = true
                    notifyPdfInboxIfReady()
                }
            }
        }
    }

    private fun notifyPdfInboxIfReady() {
        if (isFinishing || isDestroyed) return
        if (!webAppReady || !pdfInboxPending) return
        pdfInboxPending = false
        webView.evaluateJavascript(
            "window.__scrapixPdfInboxReady && window.__scrapixPdfInboxReady()",
            null,
        )
    }

    private fun extractSharedText(intent: Intent?): String? {
        if (intent == null || intent.action != Intent.ACTION_SEND) return null
        val type = intent.type ?: ""
        if (!type.startsWith("text/")) return null
        val text = intent.getStringExtra(Intent.EXTRA_TEXT)?.trim() ?: return null
        return text.take(4000).ifEmpty { null }
    }

    private fun handleIncomingShareIntent(intent: Intent?) {
        val text = extractSharedText(intent) ?: return
        pendingSharedText = text
        deliverSharedTextIfReady()
    }

    private fun isValidRoute(route: String): Boolean {
        if (!route.startsWith("#/")) return false
        if (route.length < 2 || route.length > 512) return false
        return route.none { it == '\n' || it == '\r' || it == '\u0000' }
    }

    private fun setPendingRoute(route: String?) {
        synchronized(routeLock) { pendingRoute = route }
    }

    private fun takePendingRoute(): String {
        synchronized(routeLock) {
            val route = pendingRoute ?: ""
            pendingRoute = null
            return route
        }
    }

    private fun handleIncomingRouteIntent(intent: Intent?) {
        val route = intent?.getStringExtra(NotificationHelper.EXTRA_OPEN_ROUTE)?.trim() ?: return
        if (!isValidRoute(route)) return
        setPendingRoute(route)
        deliverPendingRouteToWeb()
    }

    private fun deliverPendingRouteToWeb() {
        if (!webAppReady || isFinishing || isDestroyed || !::webView.isInitialized) return
        val route = synchronized(routeLock) { pendingRoute } ?: return
        runOnUiThread {
            if (!webAppReady || isFinishing || isDestroyed || !::webView.isInitialized) {
                return@runOnUiThread
            }
            webView.evaluateJavascript(
                "window.__scrapixOpenRoute && window.__scrapixOpenRoute(" +
                    JSONObject.quote(route) + ")",
                null,
            )
            synchronized(routeLock) {
                if (pendingRoute == route) pendingRoute = null
            }
        }
    }

    private fun deliverSharedTextIfReady() {
        val text = pendingSharedText ?: return
        if (!webAppReady || isFinishing || isDestroyed || !::webView.isInitialized) return
        pendingSharedText = null
        val js = "window.__scrapixSharedText && window.__scrapixSharedText(" +
            JSONObject.quote(text) + ")"
        runOnUiThread {
            if (!isFinishing && !isDestroyed && ::webView.isInitialized) {
                webView.evaluateJavascript(js, null)
            }
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun configureWebView() {
        webView.setBackgroundColor(Color.parseColor("#0a0a0b"))
        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            databaseEnabled = true
            allowFileAccess = false
            allowContentAccess = false
            cacheMode = WebSettings.LOAD_DEFAULT
            mediaPlaybackRequiresUserGesture = false
            setSupportZoom(false)
        }
        CookieManager.getInstance().setAcceptCookie(true)
        webView.addJavascriptInterface(AndroidBridge(), "ScrapixAndroid")
        MusicService.stateListener = { state ->
            runOnUiThread {
                if (webAppReady && !isFinishing && !isDestroyed && ::webView.isInitialized) {
                    webView.evaluateJavascript(
                        "window.__scrapixMusicState && window.__scrapixMusicState(" +
                            JSONObject.quote(state) + ")",
                        null,
                    )
                }
            }
        }

        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                val host = request?.url?.host ?: return true
                // Stay on our local server; don't navigate anywhere else inside the app.
                return !(host == "127.0.0.1" || host == "localhost")
            }

            override fun onPageFinished(view: WebView?, url: String?) {
                super.onPageFinished(view, url)
                if (!url.isNullOrEmpty() && url.startsWith(baseUrl)) {
                    webAppReady = true
                    notifyPdfInboxIfReady()
                    deliverSharedTextIfReady()
                }
            }
        }

        webView.webChromeClient = object : WebChromeClient() {
            override fun onShowCustomView(
                view: View?,
                requestedOrientation: Int,
                callback: CustomViewCallback?,
            ) {
                showFullscreen(view, callback)
            }

            override fun onShowCustomView(view: View?, callback: CustomViewCallback?) {
                showFullscreen(view, callback)
            }

            override fun onHideCustomView() {
                exitFullscreen()
            }

            override fun onShowFileChooser(
                webView: WebView?,
                filePathCallback: ValueCallback<Array<Uri>>?,
                fileChooserParams: FileChooserParams?,
            ): Boolean {
                this@MainActivity.filePathCallback?.onReceiveValue(null)
                this@MainActivity.filePathCallback = filePathCallback
                val intent = fileChooserParams?.createIntent()
                    ?: Intent(Intent.ACTION_GET_CONTENT).apply {
                        addCategory(Intent.CATEGORY_OPENABLE)
                        type = "*/*"
                    }
                if (fileChooserParams?.mode == WebChromeClient.FileChooserParams.MODE_OPEN_MULTIPLE) {
                    intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
                }
                return try {
                    startActivityForResult(intent, REQ_FILE_CHOOSER)
                    true
                } catch (e: ActivityNotFoundException) {
                    this@MainActivity.filePathCallback = null
                    Toast.makeText(this@MainActivity, "Tidak ada file picker", Toast.LENGTH_SHORT).show()
                    false
                }
            }

            override fun onConsoleMessage(consoleMessage: ConsoleMessage?): Boolean {
                Log.d(TAG, "js: ${consoleMessage?.message()}")
                return true
            }
        }

        webView.setDownloadListener { url, _, contentDisposition, mimetype, _ ->
            if (!isLocalUrl(url)) return@setDownloadListener
            val guessed = URLUtil.guessFileName(url, contentDisposition, mimetype)
            queueDownload(
                PendingDownload(url, sanitizeFilename(guessed), mimetype?.takeIf { it.isNotBlank() }),
                notify = true,
            )
        }
    }

    private fun startBackend() {
        Thread {
            try {
                PythonBootstrap.ensureStarted(applicationContext)
                val module = Python.getInstance().getModule("main_server")
                val outdir = File(filesDir, "downloads").apply { mkdirs() }.absolutePath
                val ffmpeg = File(applicationInfo.nativeLibraryDir, "libffmpeg.so").absolutePath
                val quickjs = File(applicationInfo.nativeLibraryDir, "libquickjs.so").absolutePath
                val rustFm = File(applicationInfo.nativeLibraryDir, "libscrapix_fm.so").absolutePath
                val storageRoot = Environment.getExternalStorageDirectory().absolutePath

                Thread {
                    try {
                        module.callAttr(
                            "run",
                            port,
                            outdir,
                            ffmpeg,
                            quickjs,
                            BuildConfig.BUILD_COMMIT,
                            rustFm,
                            storageRoot,
                        )
                    } catch (t: Throwable) {
                        serverError = t.message ?: t.toString()
                        Log.e(TAG, "Python server stopped", t)
                    }
                }.apply {
                    name = "scrapix-flask"
                    start()
                }

                if (waitForServer()) {
                    runOnUiThread {
                        if (!isFinishing && !isDestroyed) webView.loadUrl("$baseUrl/")
                    }
                } else {
                    runOnUiThread {
                        if (!isFinishing && !isDestroyed) {
                            showStartupError(serverError ?: "Server Python tidak merespons.")
                        }
                    }
                }
            } catch (t: Throwable) {
                Log.e(TAG, "Gagal memulai Python", t)
                runOnUiThread {
                    if (!isFinishing && !isDestroyed) {
                        showStartupError(t.message ?: t.toString())
                    }
                }
            }
        }.apply {
            name = "scrapix-start"
            start()
        }
    }

    private fun waitForServer(timeoutMs: Long = 30_000): Boolean {
        val deadline = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < deadline) {
            if (serverError != null) return false
            try {
                val conn = URL("$baseUrl/api/config").openConnection() as HttpURLConnection
                conn.connectTimeout = 400
                conn.readTimeout = 800
                conn.requestMethod = "GET"
                val code = conn.responseCode
                conn.disconnect()
                if (code == 200) return true
            } catch (_: Exception) {
                // Server still starting.
            }
            Thread.sleep(150)
        }
        return false
    }

    private fun showStartupError(message: String) {
        val escaped = message
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        val html = """
            <!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">
            <style>
            body{background:#0a0a0b;color:#f4f4f5;font-family:sans-serif;padding:24px;line-height:1.5}
            pre{white-space:pre-wrap;color:#fca5a5;font-size:13px}
            </style></head>
            <body>
            <h3>Scrapix gagal mulai</h3>
            <p>Server Python tidak merespons.</p>
            <pre>$escaped</pre>
            </body></html>
        """.trimIndent()
        webView.loadDataWithBaseURL(null, html, "text/html", "utf-8", null)
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQ_STORAGE) {
            storageRequestInFlight = false
            val queued = pendingDownloads.toList()
            pendingDownloads.clear()
            val granted = grantResults.isNotEmpty() &&
                grantResults[0] == PackageManager.PERMISSION_GRANTED
            if (granted) {
                queued.forEach { enqueueDownload(it, notify = false) }
            } else {
                queued.forEach {
                    notifySaveResult(it.callbackId, false, "Izin storage ditolak")
                }
                Toast.makeText(
                    this,
                    "Izin storage dibutuhkan untuk menyimpan ke Galeri",
                    Toast.LENGTH_LONG,
                ).show()
            }
        } else if (requestCode == REQ_NOTIFICATIONS) {
            // User answered the notification permission prompt; in-app toasts remain available.
        } else if (requestCode == REQ_TERMUX) {
            val granted = grantResults.isNotEmpty() &&
                grantResults[0] == PackageManager.PERMISSION_GRANTED
            if (!isFinishing && !isDestroyed && ::webView.isInitialized) {
                val js = "window.__scrapixTermuxPermission && " +
                    "window.__scrapixTermuxPermission(${if (granted) "true" else "false"})"
                webView.evaluateJavascript(js, null)
            }
        }
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (requestCode == REQ_FILE_CHOOSER) {
            val callback = filePathCallback
            filePathCallback = null
            callback?.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(resultCode, data))
            return
        }
        if (requestCode == REQ_LOGIN) {
            val ok = resultCode == RESULT_OK
            val message = data?.getStringExtra(LoginActivity.EXTRA_MESSAGE) ?: ""
            val js = "window.__scrapixLoginResult && window.__scrapixLoginResult(" +
                "${if (ok) "true" else "false"}, ${JSONObject.quote(message)})"
            if (!isFinishing && !isDestroyed) {
                webView.evaluateJavascript(js, null)
            }
            return
        }
        super.onActivityResult(requestCode, resultCode, data)
    }

    override fun onNewIntent(intent: Intent?) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleIncomingRouteIntent(intent)
        handleIncomingPdfIntent(intent)
        handleIncomingShareIntent(intent)
    }

    private var backPending = false

    @Suppress("DEPRECATION")
    private fun fallbackSystemBack() {
        if (::webView.isInitialized && webView.canGoBack()) {
            webView.goBack()
        } else {
            super.onBackPressed()
        }
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (fullscreenView != null) {
            exitFullscreen()
            return
        }
        if (!::webView.isInitialized) {
            fallbackSystemBack()
            return
        }
        if (backPending || isFinishing || isDestroyed) return
        backPending = true
        webView.evaluateJavascript(
            "(function(){try{return window.__scrapixHandleBack ? window.__scrapixHandleBack() : false}catch(e){return false}})()"
        ) { result ->
            backPending = false
            if (result == "true") return@evaluateJavascript
            if (!isFinishing && !isDestroyed) fallbackSystemBack()
        }
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus && (fullscreenView != null || playerFullscreenActive)) applyFullscreen(true)
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        if (fullscreenView != null || playerFullscreenActive) applyFullscreen(true)
    }

    override fun onPause() {
        appVisible = false
        webView.onPause()
        super.onPause()
    }

    override fun onResume() {
        super.onResume()
        appVisible = true
        webView.onResume()
        if (webAppReady) deliverPendingRouteToWeb()
    }

    override fun onDestroy() {
        webAppReady = false
        MusicService.stateListener = null
        runCatching {
            if (playerFullscreenActive) {
                playerFullscreenActive = false
                val restore = playerPreviousOrientation
                playerPreviousOrientation = null
                if (restore != null && !isFinishing && !isDestroyed) {
                    requestedOrientation = restore
                }
            }
        }
        runCatching { pdfInboxExecutor.shutdownNow() }
        runCatching { exitFullscreen() }
        runCatching {
            if (Python.isStarted()) {
                Thread {
                    runCatching {
                        Python.getInstance().getModule("main_server").callAttr("stop")
                    }
                }.start()
            }
        }
        webView.destroy()
        super.onDestroy()
    }
}

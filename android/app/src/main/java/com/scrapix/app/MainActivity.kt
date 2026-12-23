package com.scrapix.app

import android.annotation.SuppressLint
import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.ClipboardManager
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
import com.chaquo.python.android.AndroidPlatform
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.ServerSocket
import java.net.URL
import java.util.concurrent.CountDownLatch
import java.util.UUID
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

@Suppress("DEPRECATION")
class MainActivity : Activity() {

    companion object {
        private const val TAG = "Scrapix"
        private const val REQ_STORAGE = 1001
        private const val REQ_FILE_CHOOSER = 1002
        private const val REQ_LOGIN = 1003
    }

    private data class PendingDownload(
        val url: String,
        val filename: String,
        val mimetype: String?,
        val callbackId: String = "",
    )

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

    private val port: Int = ServerSocket(0).use { it.localPort }
    private val baseUrl: String = "http://127.0.0.1:$port"

    private lateinit var webView: WebView
    private lateinit var fullscreenOverlay: View
    private lateinit var fullscreenContent: ViewGroup
    private lateinit var fullscreenSubtitle: TextView
    private var fullscreenView: View? = null
    private var fullscreenCallback: WebChromeClient.CustomViewCallback? = null
    private var previousOrientation: Int? = null

    @Volatile
    private var latestSubtitle: String = ""
    private val pendingDownloads = ArrayDeque<PendingDownload>()
    private var storageRequestInFlight = false
    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private val downloadExecutor = Executors.newFixedThreadPool(2)
    private val pdfInboxExecutor = Executors.newSingleThreadExecutor()
    private var webAppReady = false
    private var pdfInboxPending = false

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
        handleIncomingPdfIntent(intent)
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

    private fun enqueueDownload(download: PendingDownload, notify: Boolean): Boolean {
        return try {
            downloadExecutor.execute {
                try {
                    val savedPath = saveDownloadFile(download)
                    Log.d(TAG, "Saved ${download.filename} to $savedPath")
                    notifySaveResult(download.callbackId, true, savedPath)
                    if (notify) toast("Tersimpan di $savedPath")
                } catch (t: Throwable) {
                    Log.e(TAG, "Gagal menyimpan ${download.filename}", t)
                    val message = t.message ?: t.javaClass.simpleName
                    notifySaveResult(download.callbackId, false, message)
                    toast("Gagal menyimpan ${download.filename}: $message")
                }
            }
            true
        } catch (t: Throwable) {
            Log.e(TAG, "Download gagal diproses", t)
            false
        }
    }

    private fun saveDownloadFile(download: PendingDownload): String {
        val conn = (URL(download.url).openConnection() as HttpURLConnection).apply {
            connectTimeout = 15000
            readTimeout = 60000
            requestMethod = "GET"
        }
        try {
            val code = conn.responseCode
            if (code != HttpURLConnection.HTTP_OK) throw IOException("HTTP $code")
            val mime = download.mimetype?.takeIf { it.isNotBlank() }
                ?: guessMime(download.filename)
            conn.inputStream.use { input ->
                return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    saveViaMediaStore(download.filename, mime, input)
                } else {
                    saveLegacy(download.filename, mime, input)
                }
            }
        } finally {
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

    private fun saveViaMediaStore(filename: String, mime: String, input: InputStream): String {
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
            out.use { input.copyTo(it) }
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
    private fun saveLegacy(filename: String, mime: String, input: InputStream): String {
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
        FileOutputStream(target).use { input.copyTo(it) }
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
        applyFullscreen(false)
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
                if (!Python.isStarted()) {
                    Python.start(AndroidPlatform(applicationContext))
                }
                val module = Python.getInstance().getModule("main_server")
                val outdir = File(filesDir, "downloads").apply { mkdirs() }.absolutePath
                val ffmpeg = File(applicationInfo.nativeLibraryDir, "libffmpeg.so").absolutePath

                Thread {
                    try {
                        module.callAttr("run", port, outdir, ffmpeg)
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
        handleIncomingPdfIntent(intent)
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (fullscreenView != null) {
            exitFullscreen()
        } else if (::webView.isInitialized && webView.canGoBack()) {
            webView.goBack()
        } else {
            super.onBackPressed()
        }
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus && fullscreenView != null) applyFullscreen(true)
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        if (fullscreenView != null) applyFullscreen(true)
    }

    override fun onPause() {
        webView.onPause()
        super.onPause()
    }

    override fun onResume() {
        super.onResume()
        webView.onResume()
    }

    override fun onDestroy() {
        webAppReady = false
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

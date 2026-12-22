package com.scrapix.app

import android.annotation.SuppressLint
import android.app.Activity
import android.app.DownloadManager
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.util.Log
import android.webkit.ConsoleMessage
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File
import java.net.HttpURLConnection
import java.net.ServerSocket
import java.net.URL

@Suppress("DEPRECATION")
class MainActivity : Activity() {

    companion object {
        private const val TAG = "Scrapix"
        private const val REQ_STORAGE = 1001
        private const val REQ_FILE_CHOOSER = 1002
    }

    private data class PendingDownload(
        val url: String,
        val filename: String,
        val mimetype: String?,
    )

    inner class AndroidBridge {
        @JavascriptInterface
        fun saveFile(url: String, filename: String, mime: String?): Boolean {
            if (!url.startsWith("$baseUrl/api/")) return false
            if (!queueDownload(
                    PendingDownload(url, sanitizeFilename(filename), mime?.takeIf { it.isNotBlank() }),
                    notify = false,
                )
            ) return false
            return true
        }
    }

    private val port: Int = ServerSocket(0).use { it.localPort }
    private val baseUrl: String = "http://127.0.0.1:$port"

    private lateinit var webView: WebView
    private val pendingDownloads = ArrayDeque<PendingDownload>()
    private var storageRequestInFlight = false
    private var filePathCallback: ValueCallback<Array<Uri>>? = null

    @Volatile
    private var serverError: String? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        webView = findViewById(R.id.webView)
        configureWebView()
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

    private fun enqueueDownload(download: PendingDownload, notify: Boolean): Boolean {
        return try {
            val request = DownloadManager.Request(Uri.parse(download.url))
                .setTitle(download.filename)
                .setDescription("Scrapix")
                .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                .setDestinationInExternalPublicDir(
                    Environment.DIRECTORY_DOWNLOADS,
                    "Scrapix/${download.filename}",
                )
                .setAllowedOverMetered(true)
                .setAllowedOverRoaming(true)
            if (!download.mimetype.isNullOrBlank()) request.setMimeType(download.mimetype)
            val dm = getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
            dm.enqueue(request)
            if (notify) {
                runOnUiThread {
                    Toast.makeText(
                        this,
                        "Menyimpan ${download.filename} ke Downloads/Scrapix",
                        Toast.LENGTH_SHORT,
                    ).show()
                }
            }
            true
        } catch (t: Throwable) {
            Log.e(TAG, "Download gagal di-enqueue", t)
            false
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

        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                val host = request?.url?.host ?: return true
                // Stay on our local server; don't navigate anywhere else inside the app.
                return !(host == "127.0.0.1" || host == "localhost")
            }
        }

        webView.webChromeClient = object : WebChromeClient() {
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
                Toast.makeText(
                    this,
                    "Izin storage dibutuhkan untuk menyimpan ke Downloads",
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
        super.onActivityResult(requestCode, resultCode, data)
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (::webView.isInitialized && webView.canGoBack()) {
            webView.goBack()
        } else {
            super.onBackPressed()
        }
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

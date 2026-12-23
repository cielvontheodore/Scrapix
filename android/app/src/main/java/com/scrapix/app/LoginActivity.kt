package com.scrapix.app

import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.graphics.Color
import android.os.Bundle
import android.util.Log
import android.webkit.CookieManager
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.TextView
import android.widget.Toast
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

@Suppress("DEPRECATION")
class LoginActivity : Activity() {

    companion object {
        const val EXTRA_SITE = "site"
        const val EXTRA_PORT = "port"
        const val EXTRA_MESSAGE = "message"
        private const val TAG = "Scrapix"

        data class CookieSource(val url: String, val domain: String)

        data class SiteConfig(
            val label: String,
            val startUrl: String,
            val cookieSources: List<CookieSource>,
            val allowedHosts: List<String>,
        )

        private val AUTH_HOSTS = listOf(
            "google.com", "gstatic.com", "googleusercontent.com",
            "recaptcha.net", "hcaptcha.com", "apple.com", "appleid.apple.com",
        )

        val SITES: Map<String, SiteConfig> = mapOf(
            "tiktok" to SiteConfig(
                label = "TikTok",
                startUrl = "https://www.tiktok.com/login",
                cookieSources = listOf(CookieSource("https://www.tiktok.com/", ".tiktok.com")),
                allowedHosts = listOf(
                    "tiktok.com", "tiktokv.com", "tiktokcdn.com",
                    "byteoversea.com", "ibytedtos.com", "facebook.com",
                ) + AUTH_HOSTS,
            ),
            "instagram" to SiteConfig(
                label = "Instagram",
                startUrl = "https://www.instagram.com/accounts/login/",
                cookieSources = listOf(CookieSource("https://www.instagram.com/", ".instagram.com")),
                allowedHosts = listOf(
                    "instagram.com", "cdninstagram.com", "facebook.com", "fbcdn.net",
                ) + AUTH_HOSTS,
            ),
            "x" to SiteConfig(
                label = "X",
                startUrl = "https://x.com/i/flow/login",
                cookieSources = listOf(
                    CookieSource("https://x.com/", ".x.com"),
                    CookieSource("https://twitter.com/", ".twitter.com"),
                ),
                allowedHosts = listOf("x.com", "twitter.com", "twimg.com") + AUTH_HOSTS,
            ),
            "facebook" to SiteConfig(
                label = "Facebook",
                startUrl = "https://m.facebook.com/login.php",
                cookieSources = listOf(CookieSource("https://www.facebook.com/", ".facebook.com")),
                allowedHosts = listOf("facebook.com", "fbcdn.net", "facebook.net", "messenger.com") + AUTH_HOSTS,
            ),
        )

        fun supports(site: String): Boolean = site.lowercase() in SITES
    }

    private lateinit var webView: WebView
    private lateinit var config: SiteConfig
    private var port: Int = 0

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val site = intent.getStringExtra(EXTRA_SITE)?.lowercase() ?: ""
        val cfg = SITES[site]
        if (cfg == null) {
            finish()
            return
        }
        config = cfg
        port = intent.getIntExtra(EXTRA_PORT, 0)
        setContentView(R.layout.activity_login)
        findViewById<TextView>(R.id.loginTitle).text = "Login ${config.label}"
        webView = findViewById(R.id.loginWebView)
        webView.setBackgroundColor(Color.parseColor("#0a0a0b"))
        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            databaseEnabled = true
            userAgentString = userAgentString?.replace("; wv", "") ?: userAgentString
            builtInZoomControls = false
            displayZoomControls = false
        }
        val cookies = CookieManager.getInstance()
        cookies.setAcceptCookie(true)
        cookies.setAcceptThirdPartyCookies(webView, true)
        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                val uri = request?.url ?: return true
                val scheme = uri.scheme?.lowercase()
                if (scheme != "http" && scheme != "https") return true
                val host = uri.host?.lowercase() ?: return true
                return !isAllowedHost(host)
            }
        }
        findViewById<Button>(R.id.loginCancel).setOnClickListener { finish() }
        findViewById<Button>(R.id.loginSave).setOnClickListener { saveCookies() }
        webView.loadUrl(config.startUrl)
    }

    private fun isAllowedHost(host: String): Boolean {
        for (allowed in config.allowedHosts) {
            if (host == allowed || host.endsWith(".$allowed")) return true
        }
        return false
    }

    private fun saveCookies() {
        val manager = CookieManager.getInstance()
        val seen = HashSet<String>()
        val lines = ArrayList<String>()
        for (source in config.cookieSources) {
            val raw = manager.getCookie(source.url) ?: continue
            for (part in raw.split(";")) {
                val item = part.trim()
                val eq = item.indexOf('=')
                if (eq <= 0) continue
                val name = item.substring(0, eq).trim()
                val value = item.substring(eq + 1).trim()
                    .replace("\t", "").replace("\n", "")
                if (name.isEmpty() || value.isEmpty()) continue
                if (!seen.add(name + "\u0000" + source.domain)) continue
                lines.add("${source.domain}\tTRUE\t/\tTRUE\t0\t$name\t$value")
            }
        }
        if (lines.isEmpty()) {
            Toast.makeText(this, "Belum ada cookies. Login dulu di halaman ini.", Toast.LENGTH_LONG).show()
            return
        }
        val text = "# Netscape HTTP Cookie File\n" + lines.joinToString("\n") + "\n"
        val saveButton = findViewById<Button>(R.id.loginSave)
        saveButton.isEnabled = false
        saveButton.text = "Menyimpan..."
        Thread {
            val result = postCookies(text)
            runOnUiThread {
                saveButton.isEnabled = true
                saveButton.text = "Simpan cookies"
                if (result.first) {
                    setResult(RESULT_OK, Intent().putExtra(EXTRA_MESSAGE, result.second))
                    finish()
                } else {
                    Toast.makeText(this, result.second, Toast.LENGTH_LONG).show()
                }
            }
        }.start()
    }

    private fun postCookies(text: String): Pair<Boolean, String> {
        return try {
            val conn = (URL("http://127.0.0.1:$port/api/cookies").openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                connectTimeout = 8000
                readTimeout = 8000
                doOutput = true
                setRequestProperty("Content-Type", "application/json")
            }
            val body = JSONObject().put("cookies", text).toString().toByteArray(Charsets.UTF_8)
            conn.outputStream.use { it.write(body) }
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val response = stream?.bufferedReader()?.use { it.readText() }.orEmpty()
            conn.disconnect()
            if (code in 200..299) {
                true to "Cookies tersimpan"
            } else {
                false to "Gagal menyimpan cookies (HTTP $code): ${response.take(160)}"
            }
        } catch (t: Throwable) {
            Log.e(TAG, "Login cookie upload failed", t)
            false to "Gagal menyimpan cookies: ${t.message ?: "error"}"
        }
    }
}

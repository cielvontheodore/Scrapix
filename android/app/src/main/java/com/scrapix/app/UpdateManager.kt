package com.scrapix.app

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.util.Log
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

object UpdateManager {
    private const val TAG = "ScrapixUpdate"
    const val APK_NAME = "Scrapix-update.apk"
    private const val APK_MIME = "application/vnd.android.package-archive"

    @Volatile
    private var busy = false
    private val mainHandler = Handler(Looper.getMainLooper())

    fun apkFile(context: Context): File = File(File(context.filesDir, "updates"), APK_NAME)

    fun buildInfo(context: Context): String {
        val info = JSONObject()
        try {
            val pkg = context.packageManager.getPackageInfo(context.packageName, 0)
            info.put("versionName", pkg.versionName ?: "")
            info.put("versionCode", if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) pkg.longVersionCode else 0L)
        } catch (t: Throwable) {
            info.put("versionName", "")
            info.put("versionCode", 0L)
        }
        info.put("commit", BuildConfig.BUILD_COMMIT)
        return info.toString()
    }

    private fun stateJson(
        status: String,
        downloaded: Long = -1L,
        total: Long = -1L,
        message: String = "",
        size: Long = -1L,
    ): String {
        val obj = JSONObject()
        obj.put("status", status)
        if (downloaded >= 0) obj.put("downloaded", downloaded)
        if (total >= 0) obj.put("total", total)
        if (size >= 0) obj.put("size", size)
        if (message.isNotEmpty()) obj.put("message", message)
        return obj.toString()
    }

    @Synchronized
    fun startDownload(context: Context, url: String, expectedDigest: String, emit: (String) -> Unit): Boolean {
        if (busy) {
            emit(stateJson("busy", message = "Download update masih berjalan."))
            return false
        }
        if (!url.startsWith("https://")) {
            emit(stateJson("error", message = "URL update tidak valid."))
            return false
        }
        busy = true
        val appContext = context.applicationContext
        val thread = Thread({
            var conn: HttpURLConnection? = null
            val dir = File(appContext.filesDir, "updates").apply { mkdirs() }
            val tmp = File(dir, "$APK_NAME.part")
            val outFile = File(dir, APK_NAME)
            try {
                var currentUrl = url
                var redirects = 0
                while (true) {
                    val connection = URL(currentUrl).openConnection() as HttpURLConnection
                    conn = connection
                    connection.instanceFollowRedirects = false
                    connection.connectTimeout = 15000
                    connection.readTimeout = 30000
                    connection.setRequestProperty("User-Agent", "Scrapix-Android-Updater")
                    connection.setRequestProperty("Accept", "application/octet-stream")
                    val code = connection.responseCode
                    if (code in 300..399) {
                        val location = connection.getHeaderField("Location")
                        connection.disconnect()
                        conn = null
                        if (location.isNullOrBlank() || redirects >= 6) {
                            throw IOException("Redirect update tidak valid.")
                        }
                        currentUrl = URL(URL(currentUrl), location).toString()
                        redirects++
                        continue
                    }
                    if (code != 200) {
                        connection.disconnect()
                        conn = null
                        throw IOException("HTTP $code")
                    }
                    val total = connection.contentLengthLong
                    tmp.delete()
                    outFile.delete()
                    connection.inputStream.use { input ->
                        FileOutputStream(tmp).use { output ->
                            val buffer = ByteArray(64 * 1024)
                            var downloaded = 0L
                            var lastEmit = 0L
                            while (true) {
                                val read = input.read(buffer)
                                if (read < 0) break
                                output.write(buffer, 0, read)
                                downloaded += read
                                val now = System.currentTimeMillis()
                                if (now - lastEmit >= 150) {
                                    lastEmit = now
                                    runCatching { emit(stateJson("downloading", downloaded, total)) }
                                }
                            }
                            output.flush()
                            runCatching { emit(stateJson("downloading", downloaded, total)) }
                        }
                    }
                    connection.disconnect()
                    conn = null
                    break
                }
                if (expectedDigest.isNotBlank()) {
                    verifyDigest(tmp, expectedDigest)
                }
                verifyPackage(appContext, tmp)
                if (outFile.exists()) outFile.delete()
                if (!tmp.renameTo(outFile)) {
                    throw IOException("Gagal menyimpan file update.")
                }
                runCatching { emit(stateJson("ready", size = outFile.length())) }
            } catch (t: Throwable) {
                Log.e(TAG, "Download update gagal", t)
                tmp.delete()
                val message = (t.message ?: t.toString()).take(200)
                runCatching { emit(stateJson("error", message = "Gagal download update: $message")) }
            } finally {
                runCatching { conn?.disconnect() }
                busy = false
            }
        }, "scrapix-update-download")
        thread.isDaemon = true
        thread.start()
        return true
    }

    private fun verifyDigest(file: File, expected: String) {
        val raw = expected.trim().lowercase()
        val want = if (raw.startsWith("sha256:")) raw.removePrefix("sha256:") else raw
        if (!Regex("^[0-9a-f]{64}$").matches(want)) return
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buffer = ByteArray(64 * 1024)
            while (true) {
                val read = input.read(buffer)
                if (read < 0) break
                digest.update(buffer, 0, read)
            }
        }
        val actual = digest.digest().joinToString("") {
            (it.toInt() and 0xff).toString(16).padStart(2, '0')
        }
        if (actual != want) {
            file.delete()
            throw IOException("Checksum update tidak cocok.")
        }
    }

    private fun verifyPackage(context: Context, file: File) {
        if (file.length() < 100_000L) {
            throw IOException("File update terlalu kecil.")
        }
        @Suppress("DEPRECATION")
        val info = context.packageManager.getPackageArchiveInfo(file.absolutePath, 0)
            ?: throw IOException("File update bukan APK yang valid.")
        if (info.packageName != context.packageName) {
            throw IOException("Package APK tidak cocok.")
        }
    }

    fun install(context: Context, emit: (String) -> Unit): Boolean {
        val appContext = context.applicationContext
        val apk = apkFile(appContext)
        if (!apk.isFile || apk.length() == 0L) {
            emit(stateJson("error", message = "File update belum tersedia."))
            return false
        }
        mainHandler.post {
            try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
                    !appContext.packageManager.canRequestPackageInstalls()
                ) {
                    val settings = Intent(
                        Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:${appContext.packageName}"),
                    ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    appContext.startActivity(settings)
                    emit(stateJson("need_permission", message = "Izinkan instalasi dari Scrapix, lalu tekan Install update lagi."))
                    return@post
                }
                val uri = Uri.parse("content://${appContext.packageName}.updatefileprovider/${apk.name}")
                val intent = Intent(Intent.ACTION_VIEW).apply {
                    setDataAndType(uri, APK_MIME)
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION)
                }
                appContext.startActivity(intent)
                emit(stateJson("installing"))
            } catch (t: Throwable) {
                Log.e(TAG, "Gagal membuka installer", t)
                emit(stateJson("error", message = "Gagal membuka installer: ${(t.message ?: t.toString()).take(160)}"))
            }
        }
        return true
    }
}

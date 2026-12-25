package com.scrapix.app

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.drawable.Icon
import android.os.Build
import android.util.Log
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

data class AnimeUpdate(
    val showId: String,
    val title: String,
    val episode: String,
    val cover: String,
) {
    companion object {
        private fun optString(obj: JSONObject, key: String): String =
            if (obj.isNull(key)) "" else obj.optString(key, "").trim()

        fun fromJson(obj: JSONObject): AnimeUpdate? {
            val title = optString(obj, "title")
            val showId = optString(obj, "show_id")
                .ifEmpty { optString(obj, "showId") }
                .ifEmpty { title }
            if (showId.isEmpty()) return null
            val episode = optString(obj, "episode").ifEmpty { "?" }
            val cover = optString(obj, "cover")
            return AnimeUpdate(
                showId = showId,
                title = title.ifEmpty { "Anime" },
                episode = episode,
                cover = cover,
            )
        }
    }
}

object NotificationHelper {

    const val EXTRA_OPEN_ROUTE = "open_route"

    const val CHANNEL_DOWNLOADS = "scrapix_downloads"
    const val CHANNEL_REMINDERS = "scrapix_reminders"
    const val CHANNEL_ANIME_UPDATES = "scrapix_anime_updates"

    private const val GROUP_ANIME_UPDATES = "scrapix_anime_updates"
    private const val TAG = "ScrapixNotify"

    private const val COLOR_GREEN = 0xFF22C55E.toInt()
    private const val COLOR_RED = 0xFFEF4444.toInt()
    private const val COLOR_AMBER = 0xFFFBBF24.toInt()

    @Volatile
    private var appIconCache: Bitmap? = null

    private fun manager(context: Context): NotificationManager? =
        context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager

    private fun canNotify(context: Context): Boolean {
        if (Build.VERSION.SDK_INT >= 33) {
            return context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) ==
                PackageManager.PERMISSION_GRANTED
        }
        return true
    }

    private fun ensureChannel(
        context: Context,
        id: String,
        name: String,
        description: String,
    ) {
        val mgr = manager(context) ?: return
        val channel = NotificationChannel(id, name, NotificationManager.IMPORTANCE_DEFAULT).apply {
            this.description = description
        }
        mgr.createNotificationChannel(channel)
    }

    @Synchronized
    fun appIconBitmap(context: Context): Bitmap {
        val cached = appIconCache
        if (cached != null && !cached.isRecycled) return cached
        val appContext = context.applicationContext ?: context
        val size = 256
        val bitmap = Bitmap.createBitmap(size, size, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(bitmap)
        val icon = runCatching { appContext.getDrawable(R.mipmap.ic_launcher) }.getOrNull()
            ?: runCatching {
                appContext.packageManager.getApplicationIcon(appContext.packageName)
            }.getOrNull()
        if (icon != null) {
            icon.setBounds(0, 0, size, size)
            icon.draw(canvas)
        } else {
            canvas.drawColor(Color.parseColor("#0e0e11"))
            val fg = runCatching {
                appContext.getDrawable(R.drawable.ic_launcher_foreground)
            }.getOrNull()
            if (fg != null) {
                fg.setBounds(0, 0, size, size)
                fg.draw(canvas)
            }
        }
        appIconCache = bitmap
        return bitmap
    }

    private fun stableId(vararg parts: String): Int =
        (parts.joinToString("|").hashCode() and 0x7fffffff)

    private fun requestCode(vararg parts: String): Int =
        (("scrapix:" + parts.joinToString(":")).hashCode() and 0x7fffffff)

    fun openRoutePendingIntent(
        context: Context,
        route: String,
        requestCode: Int = requestCode("route", route),
    ): PendingIntent {
        val appContext = context.applicationContext ?: context
        val intent = Intent(appContext, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            putExtra(EXTRA_OPEN_ROUTE, route)
        }
        return PendingIntent.getActivity(
            appContext,
            requestCode,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
    }

    fun postDownload(context: Context, title: String, message: String, ok: Boolean) {
        if (!canNotify(context)) return
        try {
            val appContext = context.applicationContext ?: context
            ensureChannel(
                appContext,
                CHANNEL_DOWNLOADS,
                "Download & konversi selesai",
                "Notifikasi saat download atau konversi selesai",
            )
            val mgr = manager(appContext) ?: return
            val cleanTitle = title.trim().ifEmpty { "Scrapix" }
            val cleanMessage = message.trim()
            val body = cleanMessage.ifEmpty { if (ok) "Selesai." else "Gagal." }
            val route = "#/history"
            val contentIntent = openRoutePendingIntent(
                appContext,
                route,
                requestCode("download", "content"),
            )
            val actionIntent = openRoutePendingIntent(
                appContext,
                route,
                requestCode("download", "action"),
            )
            val actionIcon = Icon.createWithResource(appContext, R.drawable.ic_stat_scrapix)
            val subText = if (
                cleanTitle.contains("konversi", ignoreCase = true) ||
                cleanMessage.contains("konversi", ignoreCase = true)
            ) {
                "Scrapix · Konversi"
            } else {
                "Scrapix · Download"
            }
            val notification = Notification.Builder(appContext, CHANNEL_DOWNLOADS)
                .setSmallIcon(R.drawable.ic_stat_scrapix)
                .setLargeIcon(appIconBitmap(appContext))
                .setContentTitle(cleanTitle)
                .setContentText(body)
                .setSubText(subText)
                .setColor(if (ok) COLOR_GREEN else COLOR_RED)
                .setStyle(Notification.BigTextStyle().bigText(body))
                .setContentIntent(contentIntent)
                .addAction(
                    Notification.Action.Builder(actionIcon, "Buka Riwayat", actionIntent).build(),
                )
                .setAutoCancel(true)
                .setOnlyAlertOnce(true)
                .build()
            mgr.notify(stableId("download", cleanTitle, cleanMessage), notification)
        } catch (t: Throwable) {
            Log.e(TAG, "Gagal menampilkan notifikasi download", t)
        }
    }

    fun postReminder(context: Context, title: String, message: String) {
        if (!canNotify(context)) return
        try {
            val appContext = context.applicationContext ?: context
            ensureChannel(
                appContext,
                CHANNEL_REMINDERS,
                "Pengingat catatan",
                "Notifikasi pengingat catatan",
            )
            val mgr = manager(appContext) ?: return
            val rawTitle = title.trim().ifEmpty { "Scrapix" }
            val formattedTitle = if (rawTitle.startsWith("Pengingat", ignoreCase = true)) {
                rawTitle
            } else {
                "Pengingat: $rawTitle"
            }
            val cleanMessage = message.trim()
            val body = cleanMessage.ifEmpty { rawTitle }
            val route = "#/notes"
            val contentIntent = openRoutePendingIntent(
                appContext,
                route,
                requestCode("reminder", "content"),
            )
            val actionIntent = openRoutePendingIntent(
                appContext,
                route,
                requestCode("reminder", "action"),
            )
            val actionIcon = Icon.createWithResource(appContext, R.drawable.ic_stat_scrapix)
            val notification = Notification.Builder(appContext, CHANNEL_REMINDERS)
                .setSmallIcon(R.drawable.ic_stat_scrapix)
                .setLargeIcon(appIconBitmap(appContext))
                .setContentTitle(formattedTitle)
                .setContentText(body)
                .setSubText("Scrapix · Pengingat")
                .setColor(COLOR_AMBER)
                .setStyle(Notification.BigTextStyle().bigText(body))
                .setContentIntent(contentIntent)
                .addAction(
                    Notification.Action.Builder(actionIcon, "Buka Catatan", actionIntent).build(),
                )
                .setAutoCancel(true)
                .build()
            mgr.notify(stableId("reminder", rawTitle, cleanMessage), notification)
        } catch (t: Throwable) {
            Log.e(TAG, "Gagal menampilkan notifikasi pengingat", t)
        }
    }

    fun postAnimeUpdates(context: Context, updates: List<AnimeUpdate>) {
        if (updates.isEmpty()) return
        if (!canNotify(context)) return
        try {
            val appContext = context.applicationContext ?: context
            ensureChannel(
                appContext,
                CHANNEL_ANIME_UPDATES,
                "Episode anime baru",
                "Notifikasi saat episode anime yang diikuti tayang",
            )
            val mgr = manager(appContext) ?: return
            val valid = updates.filter { it.showId.isNotBlank() }
            if (valid.isEmpty()) return
            val appIcon = appIconBitmap(appContext)
            for (update in valid) {
                postSingleAnimeUpdate(appContext, mgr, appIcon, update)
            }
            if (valid.size > 1) {
                postAnimeGroupSummary(appContext, mgr, appIcon, valid)
            }
        } catch (t: Throwable) {
            Log.e(TAG, "Gagal menampilkan notifikasi anime", t)
        }
    }

    private fun postSingleAnimeUpdate(
        context: Context,
        mgr: NotificationManager,
        appIcon: Bitmap,
        update: AnimeUpdate,
    ) {
        val cover = downloadCoverBitmap(update.cover) ?: appIcon
        val title = update.title.ifBlank { "Anime" }
        val detail = "Episode ${update.episode} baru sudah tayang"
        val route = "#/anime/show/${update.showId}"
        val contentIntent = openRoutePendingIntent(
            context,
            route,
            requestCode("anime", "content", update.showId),
        )
        val actionIntent = openRoutePendingIntent(
            context,
            route,
            requestCode("anime", "watch", update.showId),
        )
        val actionIcon = Icon.createWithResource(context, R.drawable.ic_stat_scrapix)
        val notification = Notification.Builder(context, CHANNEL_ANIME_UPDATES)
            .setSmallIcon(R.drawable.ic_stat_scrapix)
            .setLargeIcon(cover)
            .setContentTitle(title)
            .setContentText(detail)
            .setSubText("Scrapix · Anime")
            .setColor(COLOR_GREEN)
            .setStyle(Notification.BigTextStyle().bigText(detail))
            .setContentIntent(contentIntent)
            .addAction(
                Notification.Action.Builder(actionIcon, "Tonton", actionIntent).build(),
            )
            .setAutoCancel(true)
            .setGroup(GROUP_ANIME_UPDATES)
            .build()
        mgr.notify(stableId("anime", update.showId), notification)
    }

    private fun postAnimeGroupSummary(
        context: Context,
        mgr: NotificationManager,
        appIcon: Bitmap,
        updates: List<AnimeUpdate>,
    ) {
        val count = updates.size
        val summaryTitle = "$count anime punya episode baru"
        val inboxStyle = Notification.InboxStyle()
            .setBigContentTitle(summaryTitle)
            .setSummaryText("Scrapix · Anime")
        updates.take(6).forEach { update ->
            inboxStyle.addLine("${update.title}: Episode ${update.episode}")
        }
        if (count > 6) {
            inboxStyle.addLine("dan ${count - 6} lainnya")
        }
        val route = "#/anime"
        val contentIntent = openRoutePendingIntent(
            context,
            route,
            requestCode("anime", "summary", "content"),
        )
        val actionIntent = openRoutePendingIntent(
            context,
            route,
            requestCode("anime", "summary", "action"),
        )
        val actionIcon = Icon.createWithResource(context, R.drawable.ic_stat_scrapix)
        val notification = Notification.Builder(context, CHANNEL_ANIME_UPDATES)
            .setSmallIcon(R.drawable.ic_stat_scrapix)
            .setLargeIcon(appIcon)
            .setContentTitle(summaryTitle)
            .setContentText("${updates.first().title} dan lainnya")
            .setSubText("Scrapix · Anime")
            .setColor(COLOR_GREEN)
            .setStyle(inboxStyle)
            .setContentIntent(contentIntent)
            .addAction(
                Notification.Action.Builder(actionIcon, "Tonton", actionIntent).build(),
            )
            .setAutoCancel(true)
            .setGroup(GROUP_ANIME_UPDATES)
            .setGroupSummary(true)
            .setGroupAlertBehavior(Notification.GROUP_ALERT_CHILDREN)
            .build()
        mgr.notify(stableId("anime_summary"), notification)
    }

    private fun downloadCoverBitmap(rawUrl: String): Bitmap? {
        val urlString = rawUrl.trim()
        if (!urlString.startsWith("http://", ignoreCase = true) &&
            !urlString.startsWith("https://", ignoreCase = true)
        ) {
            return null
        }
        var connection: HttpURLConnection? = null
        return try {
            val parsed = URL(urlString)
            val conn = parsed.openConnection() as? HttpURLConnection ?: return null
            connection = conn
            conn.connectTimeout = 5000
            conn.readTimeout = 5000
            conn.instanceFollowRedirects = true
            conn.requestMethod = "GET"
            conn.connect()
            val code = conn.responseCode
            if (code !in 200..299) return null
            val decoded = conn.inputStream.use { input ->
                BitmapFactory.decodeStream(input)
            } ?: return null
            val maxSide = maxOf(decoded.width, decoded.height)
            if (maxSide > 512) {
                val scale = 512f / maxSide
                val width = maxOf(1, (decoded.width * scale).toInt())
                val height = maxOf(1, (decoded.height * scale).toInt())
                val scaled = Bitmap.createScaledBitmap(decoded, width, height, true)
                if (scaled !== decoded) decoded.recycle()
                scaled
            } else {
                decoded
            }
        } catch (t: Throwable) {
            Log.w(TAG, "Gagal memuat cover anime: $urlString", t)
            null
        } finally {
            runCatching { connection?.disconnect() }
        }
    }
}

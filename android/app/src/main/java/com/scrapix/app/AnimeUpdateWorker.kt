package com.scrapix.app

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.util.Log
import androidx.work.Constraints
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ListenableWorker
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequest
import androidx.work.WorkManager
import androidx.work.Worker
import androidx.work.WorkerParameters
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import org.json.JSONArray
import org.json.JSONObject
import java.util.Calendar
import java.util.concurrent.TimeUnit

internal object NetworkState {
    fun isWifiConnected(context: Context): Boolean {
        return try {
            val manager = context.getSystemService(Context.CONNECTIVITY_SERVICE)
                as? ConnectivityManager ?: return false
            val network = manager.activeNetwork ?: return false
            val capabilities = manager.getNetworkCapabilities(network) ?: return false
            capabilities.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
        } catch (t: Throwable) {
            Log.w("ScrapixAnimeWorker", "Gagal memeriksa koneksi Wi-Fi", t)
            false
        }
    }
}

internal object PythonBootstrap {
    @Synchronized
    fun ensureStarted(context: Context) {
        if (!Python.isStarted()) {
            Python.start(AndroidPlatform(context.applicationContext ?: context))
        }
    }
}

class AnimeUpdateWorker(
    appContext: Context,
    params: WorkerParameters,
) : Worker(appContext, params) {

    companion object {
        private const val TAG = "ScrapixAnimeWorker"
        private const val UNIQUE_NAME = "scrapix_anime_update_daily"

        fun schedule(context: Context) {
            try {
                val appContext = context.applicationContext ?: context
                val delayMs = initialDelayUntilNextSevenPm()
                val constraints = Constraints.Builder()
                    .setRequiredNetworkType(NetworkType.UNMETERED)
                    .build()
                val request = PeriodicWorkRequest.Builder(
                    AnimeUpdateWorker::class.java,
                    24,
                    TimeUnit.HOURS,
                )
                    .setInitialDelay(delayMs, TimeUnit.MILLISECONDS)
                    .setConstraints(constraints)
                    .addTag(TAG)
                    .build()
                WorkManager.getInstance(appContext).enqueueUniquePeriodicWork(
                    UNIQUE_NAME,
                    ExistingPeriodicWorkPolicy.UPDATE,
                    request,
                )
                Log.d(TAG, "Update anime dijadwalkan dalam ${delayMs / 60000L} menit")
            } catch (t: Throwable) {
                Log.e(TAG, "Gagal menjadwalkan update anime", t)
            }
        }

        private fun initialDelayUntilNextSevenPm(now: Long = System.currentTimeMillis()): Long {
            val calendar = Calendar.getInstance().apply {
                timeInMillis = now
                set(Calendar.HOUR_OF_DAY, 19)
                set(Calendar.MINUTE, 0)
                set(Calendar.SECOND, 0)
                set(Calendar.MILLISECOND, 0)
                if (timeInMillis <= now) {
                    add(Calendar.DAY_OF_YEAR, 1)
                }
            }
            return (calendar.timeInMillis - now).coerceAtLeast(0L)
        }
    }

    override fun doWork(): ListenableWorker.Result {
        if (!NetworkState.isWifiConnected(applicationContext)) {
            Log.d(TAG, "Menunda update anime: perangkat tidak terhubung ke Wi-Fi")
            return ListenableWorker.Result.retry()
        }
        return runCatching {
            PythonBootstrap.ensureStarted(applicationContext)
            val raw = Python.getInstance()
                .getModule("scrapix.anime_alerts")
                .callAttr("check_default_json", false)
                .toString()
            val root = JSONObject(raw)
            val ok = if (root.has("ok")) root.optBoolean("ok", true) else true
            if (!ok) {
                Log.w(TAG, "Backend anime alerts mengembalikan ok=false: ${root.optString("error")}")
                return@runCatching ListenableWorker.Result.retry()
            }
            val array = root.optJSONArray("updates") ?: JSONArray()
            val updates = ArrayList<AnimeUpdate>()
            for (index in 0 until array.length()) {
                val obj = array.optJSONObject(index) ?: continue
                val update = AnimeUpdate.fromJson(obj) ?: continue
                updates.add(update)
            }
            if (updates.isNotEmpty()) {
                NotificationHelper.postAnimeUpdates(applicationContext, updates)
            }
            ListenableWorker.Result.success()
        }.getOrElse { t ->
            Log.e(TAG, "Gagal memeriksa update anime", t)
            ListenableWorker.Result.retry()
        }
    }
}

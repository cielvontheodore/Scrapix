package com.scrapix.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.drawable.Icon
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.media.MediaMetadata
import android.media.MediaPlayer
import android.media.session.MediaSession
import android.media.session.PlaybackState
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.util.Locale
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

class MusicService : Service() {

    companion object {
        private const val TAG = "ScrapixMusic"
        private const val CHANNEL_ID = "scrapix_music"
        private const val CHANNEL_NAME = "Scrapix Music"
        private const val NOTIFICATION_ID = 4201

        private const val ACTION_PLAY_QUEUE = "com.scrapix.app.MusicService.ACTION_PLAY_QUEUE"
        private const val ACTION_PLAY = "com.scrapix.app.MusicService.ACTION_PLAY"
        private const val ACTION_PAUSE = "com.scrapix.app.MusicService.ACTION_PAUSE"
        private const val ACTION_TOGGLE = "com.scrapix.app.MusicService.ACTION_TOGGLE"
        private const val ACTION_NEXT = "com.scrapix.app.MusicService.ACTION_NEXT"
        private const val ACTION_PREVIOUS = "com.scrapix.app.MusicService.ACTION_PREVIOUS"
        private const val ACTION_SEEK = "com.scrapix.app.MusicService.ACTION_SEEK"
        private const val ACTION_SET_REPEAT = "com.scrapix.app.MusicService.ACTION_SET_REPEAT"
        private const val ACTION_STOP = "com.scrapix.app.MusicService.ACTION_STOP"

        private const val EXTRA_QUEUE = "queue_json"
        private const val EXTRA_INDEX = "index"
        private const val EXTRA_REPEAT = "repeat"
        private const val EXTRA_POSITION = "position_ms"

        @Volatile
        private var instance: MusicService? = null

        @Volatile
        private var sActive: Boolean = false

        @Volatile
        private var sPlaying: Boolean = false

        @Volatile
        private var sIndex: Int = -1

        @Volatile
        private var sPosition: Long = 0L

        @Volatile
        private var sDuration: Long = 0L

        @Volatile
        private var sTitle: String = ""

        @Volatile
        private var sArtist: String = ""

        @Volatile
        private var sAlbum: String = ""

        @Volatile
        private var sQueueLength: Int = 0

        @Volatile
        private var sRepeat: String = "none"

        @Volatile
        var stateListener: ((String) -> Unit)? = null

        fun playQueue(
            context: Context,
            queueJson: String,
            index: Int,
            repeatMode: String = "none",
        ) {
            sendCommand(context, ACTION_PLAY_QUEUE) {
                putExtra(EXTRA_QUEUE, queueJson)
                putExtra(EXTRA_INDEX, index)
                putExtra(EXTRA_REPEAT, repeatMode)
            }
        }

        fun play(context: Context) {
            sendCommand(context, ACTION_PLAY)
        }

        fun pause(context: Context) {
            sendCommand(context, ACTION_PAUSE)
        }

        fun toggle(context: Context) {
            sendCommand(context, ACTION_TOGGLE)
        }

        fun next(context: Context) {
            sendCommand(context, ACTION_NEXT)
        }

        fun previous(context: Context) {
            sendCommand(context, ACTION_PREVIOUS)
        }

        fun seek(context: Context, positionMs: Long) {
            sendCommand(context, ACTION_SEEK) {
                putExtra(EXTRA_POSITION, positionMs)
            }
        }

        fun setRepeat(context: Context, mode: String) {
            sendCommand(context, ACTION_SET_REPEAT) {
                putExtra(EXTRA_REPEAT, mode)
            }
        }

        fun stop(context: Context) {
            sendCommand(context, ACTION_STOP)
        }

        fun stateJson(): String {
            val json = JSONObject()
            json.put("active", sActive)
            json.put("playing", sPlaying)
            json.put("index", sIndex)
            json.put("position", sPosition)
            json.put("duration", sDuration)
            json.put("title", sTitle)
            json.put("artist", sArtist)
            json.put("album", sAlbum)
            json.put("queueLength", sQueueLength)
            json.put("repeat", sRepeat)
            return json.toString()
        }

        private fun sendCommand(
            context: Context,
            action: String,
            configure: Intent.() -> Unit = {},
        ) {
            val appContext = context.applicationContext ?: context
            val intent = Intent(appContext, MusicService::class.java).apply {
                this.action = action
                configure()
            }
            try {
                appContext.startService(intent)
            } catch (t: Throwable) {
                Log.e(TAG, "Unable to start MusicService for $action", t)
            }
        }
    }

    private data class Track(
        val url: String,
        val title: String,
        val artist: String,
        val album: String,
        val art: String,
    )

    private val mainHandler = Handler(Looper.getMainLooper())
    private val audioAttributes: AudioAttributes = AudioAttributes.Builder()
        .setUsage(AudioAttributes.USAGE_MEDIA)
        .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
        .build()

    private lateinit var notificationManager: NotificationManager
    private lateinit var audioManager: AudioManager
    private var mediaSession: MediaSession? = null
    private var mediaPlayer: MediaPlayer? = null

    private var artExecutor: ExecutorService = Executors.newSingleThreadExecutor()
    @Volatile
    private var artGeneration: Int = 0
    @Volatile
    private var serviceDestroyed: Boolean = false
    private var albumArt: Bitmap? = null
    private var fallbackArt: Bitmap? = null
    private var loadedArtUrl: String = ""

    private val displayArt: Bitmap?
        get() = albumArt ?: fallbackArt

    private var tracks: List<Track> = emptyList()
    private var currentIndex: Int = -1
    private var repeatMode: String = "none"
    private var isActive: Boolean = false
    private var isPlaying: Boolean = false
    private var positionMs: Long = 0L
    private var durationMs: Long = 0L
    private var currentTitle: String = ""
    private var currentArtist: String = ""
    private var currentAlbum: String = ""

    private var prepared: Boolean = false
    private var buffering: Boolean = false
    private var playWhenPrepared: Boolean = false
    private var pendingSeekMs: Long? = null
    private var playbackError: Boolean = false
    private var foregroundStarted: Boolean = false
    private var resumeOnFocusGain: Boolean = false
    private var focusRequest: AudioFocusRequest? = null

    private val progressTicker = object : Runnable {
        override fun run() {
            val player = mediaPlayer
            if (player == null || !isActive || !isPlaying || !prepared) return
            val pos = try {
                player.currentPosition.toLong()
            } catch (_: Throwable) {
                positionMs
            }
            positionMs = pos.coerceAtLeast(0L)
            sPosition = positionMs
            mainHandler.postDelayed(this, 250L)
        }
    }

    private val audioFocusListener = AudioManager.OnAudioFocusChangeListener { focusChange ->
        mainHandler.post { handleAudioFocusChange(focusChange) }
    }

    override fun onCreate() {
        super.onCreate()
        instance = this
        notificationManager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        audioManager = getSystemService(Context.AUDIO_SERVICE) as AudioManager
        createNotificationChannel()
        mediaSession = MediaSession(this, "ScrapixMusic").apply {
            @Suppress("DEPRECATION")
            setFlags(
                MediaSession.FLAG_HANDLES_MEDIA_BUTTONS or
                    MediaSession.FLAG_HANDLES_TRANSPORT_CONTROLS,
            )
            setCallback(object : MediaSession.Callback() {
                override fun onPlay() {
                    playInternal()
                }

                override fun onPause() {
                    pauseInternal()
                }

                override fun onSkipToNext() {
                    nextInternal()
                }

                override fun onSkipToPrevious() {
                    previousInternal()
                }

                override fun onSeekTo(pos: Long) {
                    seekInternal(pos)
                }

                override fun onStop() {
                    stopPlaybackInternal(stopService = true)
                }
            })
            isActive = false
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent == null) return START_NOT_STICKY

        when (intent.action) {
            ACTION_PLAY_QUEUE -> handlePlayQueue(intent)
            ACTION_PLAY -> playInternal()
            ACTION_PAUSE -> pauseInternal()
            ACTION_TOGGLE -> toggleInternal()
            ACTION_NEXT -> nextInternal()
            ACTION_PREVIOUS -> previousInternal()
            ACTION_SEEK -> seekInternal(intent.getLongExtra(EXTRA_POSITION, 0L))
            ACTION_SET_REPEAT -> setRepeatInternal(intent.getStringExtra(EXTRA_REPEAT) ?: "none")
            ACTION_STOP -> {
                stopPlaybackInternal(stopService = true)
                return START_NOT_STICKY
            }
        }

        if (!isActive && !foregroundStarted) {
            stopSelf(startId)
        }
        return START_NOT_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        serviceDestroyed = true
        artGeneration++
        mainHandler.removeCallbacksAndMessages(null)
        runCatching { artExecutor.shutdownNow() }
        val wasActive = isActive
        releaseMediaPlayer()
        abandonAudioFocus()
        isActive = false
        isPlaying = false
        playWhenPrepared = false
        resetStateFields()
        mediaSession?.let { session ->
            runCatching { session.setMetadata(null) }
            runCatching { session.isActive = false }
            runCatching { session.release() }
        }
        mediaSession = null
        albumArt = null
        fallbackArt = null
        loadedArtUrl = ""
        if (foregroundStarted) {
            runCatching { stopForeground(Service.STOP_FOREGROUND_REMOVE) }
            foregroundStarted = false
        }
        runCatching { notificationManager.cancel(NOTIFICATION_ID) }
        if (wasActive) {
            notifyState()
        } else {
            syncSnapshot()
        }
        if (instance === this) {
            instance = null
        }
        super.onDestroy()
    }

    private fun createNotificationChannel() {
        val channel = NotificationChannel(
            CHANNEL_ID,
            CHANNEL_NAME,
            NotificationManager.IMPORTANCE_LOW,
        ).apply {
            description = "Kontrol pemutaran musik"
            lockscreenVisibility = Notification.VISIBILITY_PUBLIC
            setShowBadge(false)
            setSound(null, null)
        }
        notificationManager.createNotificationChannel(channel)
    }

    private fun handlePlayQueue(intent: Intent) {
        val parsed = parseQueue(intent.getStringExtra(EXTRA_QUEUE) ?: "")
        if (parsed.isEmpty()) {
            Log.w(TAG, "Ignoring empty or invalid music queue")
            return
        }

        tracks = parsed
        repeatMode = normalizeRepeat(intent.getStringExtra(EXTRA_REPEAT))
        currentIndex = intent.getIntExtra(EXTRA_INDEX, 0).coerceIn(0, tracks.size - 1)
        isActive = true
        playbackError = false
        resumeOnFocusGain = false
        mediaSession?.isActive = true
        startTrack(currentIndex, autoPlay = true)
    }

    private fun parseQueue(raw: String): List<Track> {
        val result = ArrayList<Track>()
        try {
            val array = JSONArray(raw)
            for (i in 0 until array.length()) {
                val obj = array.optJSONObject(i) ?: continue
                val url = optString(obj, "url")
                if (!isHttpUrl(url)) continue
                val art = optString(obj, "art").let { if (isHttpUrl(it)) it else "" }
                result.add(
                    Track(
                        url = url,
                        title = optString(obj, "title").ifEmpty { "Unknown title" },
                        artist = optString(obj, "artist").ifEmpty { "Artis tidak diketahui" },
                        album = optString(obj, "album"),
                        art = art,
                    ),
                )
            }
        } catch (t: Throwable) {
            Log.w(TAG, "Invalid music queue JSON", t)
        }
        return result
    }

    private fun optString(obj: JSONObject, key: String): String {
        if (obj.isNull(key)) return ""
        return obj.optString(key, "").trim()
    }

    private fun isHttpUrl(value: String): Boolean {
        val lower = value.lowercase(Locale.ROOT)
        return lower.startsWith("http://") || lower.startsWith("https://")
    }

    private fun normalizeRepeat(mode: String?): String {
        val normalized = mode?.trim()?.lowercase(Locale.ROOT) ?: "none"
        return when (normalized) {
            "one", "all", "none" -> normalized
            else -> "none"
        }
    }

    private fun startTrack(index: Int, autoPlay: Boolean) {
        val track = tracks.getOrNull(index) ?: return
        stopProgressTicker()
        releaseMediaPlayer()
        currentIndex = index
        prepared = false
        buffering = true
        playbackError = false
        pendingSeekMs = null
        positionMs = 0L
        durationMs = 0L
        currentTitle = track.title
        currentArtist = track.artist
        currentAlbum = track.album
        isPlaying = autoPlay
        playWhenPrepared = autoPlay
        prepareArtwork(track)
        updateMediaSessionMetadata()
        setSessionState(if (autoPlay) PlaybackState.STATE_BUFFERING else PlaybackState.STATE_PAUSED, 0L)
        updateNotification()
        notifyState()

        val player = MediaPlayer()
        mediaPlayer = player
        player.setAudioAttributes(audioAttributes)
        player.setOnPreparedListener { mp ->
            handlePrepared(mp)
        }
        player.setOnCompletionListener { mp ->
            handleCompletion(mp)
        }
        player.setOnErrorListener { mp, what, extra ->
            handlePlayerError(mp, what, extra)
        }
        try {
            player.setDataSource(track.url)
            player.prepareAsync()
        } catch (t: Throwable) {
            handlePlaybackFailure(player, t)
        }
    }

    private fun handlePrepared(player: MediaPlayer) {
        if (player !== mediaPlayer) return
        prepared = true
        buffering = false
        durationMs = try {
            val value = player.duration
            if (value > 0) value.toLong() else 0L
        } catch (_: Throwable) {
            0L
        }

        val pending = pendingSeekMs
        pendingSeekMs = null
        if (pending != null && pending > 0L) {
            val target = if (durationMs > 0L) pending.coerceAtMost(durationMs) else pending
            try {
                player.seekTo(target, MediaPlayer.SEEK_CLOSEST)
            } catch (t: Throwable) {
                Log.w(TAG, "Pending seek failed", t)
            }
            positionMs = target
        } else {
            positionMs = 0L
        }

        updateMediaSessionMetadata()
        if (playWhenPrepared) {
            if (requestAudioFocus()) {
                try {
                    player.start()
                    isPlaying = true
                    setSessionState(PlaybackState.STATE_PLAYING, positionMs)
                    startProgressTicker()
                } catch (t: Throwable) {
                    handlePlaybackFailure(player, t)
                    return
                }
            } else {
                isPlaying = false
                playWhenPrepared = false
                setSessionState(PlaybackState.STATE_PAUSED, positionMs)
            }
        } else {
            isPlaying = false
            setSessionState(PlaybackState.STATE_PAUSED, positionMs)
        }
        updateNotification()
        notifyState()
    }

    private fun handleCompletion(player: MediaPlayer) {
        if (player !== mediaPlayer || !isActive) return
        val lastPosition = if (durationMs > 0L) durationMs else positionMs
        positionMs = lastPosition
        sPosition = lastPosition

        when (repeatMode) {
            "one" -> {
                try {
                    player.seekTo(0L, MediaPlayer.SEEK_CLOSEST)
                    if (requestAudioFocus()) {
                        player.start()
                        positionMs = 0L
                        isPlaying = true
                        playWhenPrepared = true
                        setSessionState(PlaybackState.STATE_PLAYING, 0L)
                        startProgressTicker()
                    } else {
                        positionMs = 0L
                        isPlaying = false
                        playWhenPrepared = false
                        stopProgressTicker()
                        setSessionState(PlaybackState.STATE_PAUSED, 0L)
                    }
                } catch (t: Throwable) {
                    handlePlaybackFailure(player, t)
                    return
                }
                updateNotification()
                notifyState()
            }
            "all" -> {
                val nextIndex = if (tracks.isEmpty()) 0 else (currentIndex + 1) % tracks.size
                startTrack(nextIndex, autoPlay = true)
            }
            else -> {
                val nextIndex = currentIndex + 1
                if (nextIndex < tracks.size) {
                    startTrack(nextIndex, autoPlay = true)
                } else {
                    stopPlaybackInternal(stopService = true)
                }
            }
        }
    }

    private fun handlePlayerError(player: MediaPlayer, what: Int, extra: Int): Boolean {
        if (player === mediaPlayer) {
            Log.e(TAG, "MediaPlayer error what=$what extra=$extra")
            handlePlaybackFailure(player, RuntimeException("MediaPlayer error $what/$extra"))
        }
        return true
    }

    private fun handlePlaybackFailure(player: MediaPlayer?, cause: Throwable) {
        if (player != null && player !== mediaPlayer) return
        Log.e(TAG, "Music playback failed", cause)
        stopProgressTicker()
        releaseMediaPlayer()
        abandonAudioFocus()
        prepared = false
        buffering = false
        playWhenPrepared = false
        playbackError = true
        isPlaying = false
        if (isActive) {
            setSessionState(PlaybackState.STATE_ERROR, positionMs)
            updateNotification()
            notifyState()
        }
    }

    private fun releaseMediaPlayer() {
        stopProgressTicker()
        prepared = false
        buffering = false
        val player = mediaPlayer
        mediaPlayer = null
        if (player != null) {
            runCatching { player.setOnPreparedListener(null) }
            runCatching { player.setOnCompletionListener(null) }
            runCatching { player.setOnErrorListener(null) }
            runCatching { player.reset() }
            runCatching { player.release() }
        }
    }

    private fun playInternal() {
        if (!isActive || tracks.isEmpty()) return
        resumeOnFocusGain = false

        if (playbackError) {
            startTrack(currentIndex.coerceIn(0, tracks.size - 1), autoPlay = true)
            return
        }

        val player = mediaPlayer
        if (player == null) {
            startTrack(currentIndex.coerceIn(0, tracks.size - 1), autoPlay = true)
            return
        }

        if (prepared) {
            if (isPlaying) return
            if (!requestAudioFocus()) {
                isPlaying = false
                playWhenPrepared = false
                setSessionState(PlaybackState.STATE_PAUSED, positionMs)
                updateNotification()
                notifyState()
                return
            }
            try {
                player.start()
                isPlaying = true
                playWhenPrepared = true
                setSessionState(PlaybackState.STATE_PLAYING, positionMs)
                startProgressTicker()
            } catch (t: Throwable) {
                handlePlaybackFailure(player, t)
                return
            }
        } else if (buffering) {
            playWhenPrepared = true
            isPlaying = true
            setSessionState(PlaybackState.STATE_BUFFERING, positionMs)
        } else {
            startTrack(currentIndex.coerceIn(0, tracks.size - 1), autoPlay = true)
            return
        }

        updateNotification()
        notifyState()
    }

    private fun pauseInternal(fromFocusLoss: Boolean = false) {
        if (!isActive) return
        if (!fromFocusLoss) {
            resumeOnFocusGain = false
        }
        playWhenPrepared = false
        val player = mediaPlayer
        if (player != null && prepared) {
            try {
                if (player.isPlaying) player.pause()
            } catch (_: Throwable) {
            }
            updatePositionFromPlayer()
        }
        isPlaying = false
        stopProgressTicker()
        setSessionState(PlaybackState.STATE_PAUSED, positionMs)
        updateNotification()
        notifyState()
    }

    private fun toggleInternal() {
        if (!isActive) return
        if (isPlaying) {
            pauseInternal()
        } else {
            playInternal()
        }
    }

    private fun nextInternal() {
        if (!isActive || tracks.isEmpty()) return
        val nextIndex = when {
            currentIndex + 1 < tracks.size -> currentIndex + 1
            repeatMode == "all" -> 0
            else -> -1
        }
        if (nextIndex >= 0) {
            startTrack(nextIndex, autoPlay = true)
        } else {
            stopPlaybackInternal(stopService = true)
        }
    }

    private fun previousInternal() {
        if (!isActive || tracks.isEmpty()) return
        val player = mediaPlayer
        val currentPosition = if (prepared && player != null) {
            try {
                player.currentPosition.toLong()
            } catch (_: Throwable) {
                positionMs
            }
        } else {
            positionMs
        }
        if (prepared && currentPosition > 3000L) {
            seekInternal(0L)
            return
        }
        val prevIndex = when {
            currentIndex > 0 -> currentIndex - 1
            repeatMode == "all" -> tracks.size - 1
            else -> -1
        }
        if (prevIndex >= 0) {
            startTrack(prevIndex, autoPlay = true)
        } else {
            seekInternal(0L)
        }
    }

    private fun seekInternal(position: Long) {
        if (!isActive) return
        val target = if (durationMs > 0L) {
            position.coerceIn(0L, durationMs)
        } else {
            position.coerceAtLeast(0L)
        }
        positionMs = target
        val player = mediaPlayer
        if (player != null && prepared) {
            try {
                player.seekTo(target, MediaPlayer.SEEK_CLOSEST)
            } catch (t: Throwable) {
                Log.w(TAG, "Seek failed", t)
            }
        } else {
            pendingSeekMs = target
        }
        setSessionState(currentSessionState(), target)
        notifyState()
    }

    private fun setRepeatInternal(mode: String) {
        repeatMode = normalizeRepeat(mode)
        notifyState()
        if (isActive) {
            setSessionState(currentSessionState(), positionMs)
        }
    }

    private fun stopPlaybackInternal(stopService: Boolean) {
        stopProgressTicker()
        releaseMediaPlayer()
        abandonAudioFocus()
        resetStateFields()
        mediaSession?.let { session ->
            runCatching { session.setMetadata(null) }
            runCatching { session.isActive = false }
        }
        setSessionState(PlaybackState.STATE_STOPPED, 0L)
        if (foregroundStarted) {
            runCatching { stopForeground(Service.STOP_FOREGROUND_REMOVE) }
            foregroundStarted = false
        }
        runCatching { notificationManager.cancel(NOTIFICATION_ID) }
        notifyState()
        if (stopService) {
            stopSelf()
        }
    }

    private fun resetStateFields() {
        tracks = emptyList()
        currentIndex = -1
        repeatMode = "none"
        isActive = false
        isPlaying = false
        positionMs = 0L
        durationMs = 0L
        currentTitle = ""
        currentArtist = ""
        currentAlbum = ""
        prepared = false
        buffering = false
        playWhenPrepared = false
        pendingSeekMs = null
        playbackError = false
        resumeOnFocusGain = false
        artGeneration++
        albumArt = null
        fallbackArt = null
        loadedArtUrl = ""
    }

    private fun updatePositionFromPlayer() {
        val player = mediaPlayer ?: return
        if (!prepared) return
        val pos = try {
            player.currentPosition.toLong()
        } catch (_: Throwable) {
            positionMs
        }
        positionMs = pos.coerceAtLeast(0L)
        sPosition = positionMs
    }

    private fun startProgressTicker() {
        mainHandler.removeCallbacks(progressTicker)
        mainHandler.postDelayed(progressTicker, 250L)
    }

    private fun stopProgressTicker() {
        mainHandler.removeCallbacks(progressTicker)
    }

    private fun currentSessionState(): Int {
        return when {
            !isActive -> PlaybackState.STATE_STOPPED
            playbackError -> PlaybackState.STATE_ERROR
            !isPlaying -> PlaybackState.STATE_PAUSED
            !prepared -> PlaybackState.STATE_BUFFERING
            else -> PlaybackState.STATE_PLAYING
        }
    }

    private fun setSessionState(state: Int, position: Long) {
        val session = mediaSession ?: return
        val actions = PlaybackState.ACTION_PLAY or
            PlaybackState.ACTION_PAUSE or
            PlaybackState.ACTION_PLAY_PAUSE or
            PlaybackState.ACTION_STOP or
            PlaybackState.ACTION_SKIP_TO_NEXT or
            PlaybackState.ACTION_SKIP_TO_PREVIOUS or
            PlaybackState.ACTION_SEEK_TO
        val speed = if (state == PlaybackState.STATE_PLAYING) 1f else 0f
        val playbackState = PlaybackState.Builder()
            .setActions(actions)
            .setState(state, position.coerceAtLeast(0L), speed)
            .build()
        session.setPlaybackState(playbackState)
    }

    private fun updateMediaSessionMetadata() {
        val session = mediaSession ?: return
        if (!isActive) {
            session.setMetadata(null)
            return
        }
        val builder = MediaMetadata.Builder()
            .putString(MediaMetadata.METADATA_KEY_TITLE, currentTitle)
            .putString(MediaMetadata.METADATA_KEY_ARTIST, currentArtist)
            .putString(MediaMetadata.METADATA_KEY_ALBUM, currentAlbum)
            .putLong(MediaMetadata.METADATA_KEY_DURATION, durationMs)
        val art = displayArt
        if (art != null) {
            builder.putBitmap(MediaMetadata.METADATA_KEY_ALBUM_ART, art)
            builder.putBitmap(MediaMetadata.METADATA_KEY_ART, art)
        }
        session.setMetadata(builder.build())
    }

    private fun updateNotification() {
        if (!isActive) return
        val notification = buildNotification()
        if (!foregroundStarted) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(
                    NOTIFICATION_ID,
                    notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK,
                )
            } else {
                startForeground(NOTIFICATION_ID, notification)
            }
            foregroundStarted = true
        } else {
            notificationManager.notify(NOTIFICATION_ID, notification)
        }
    }

    private fun buildNotification(): Notification {
        val previousIntent = servicePendingIntent(ACTION_PREVIOUS, 101)
        val toggleIntent = servicePendingIntent(ACTION_TOGGLE, 102)
        val nextIntent = servicePendingIntent(ACTION_NEXT, 103)
        val contentIntent = NotificationHelper.openRoutePendingIntent(
            this,
            "#/music",
            100,
        )

        val playPauseIcon = if (isPlaying) {
            android.R.drawable.ic_media_pause
        } else {
            android.R.drawable.ic_media_play
        }
        val playPauseTitle = if (isPlaying) "Pause" else "Play"
        val largeIcon = Icon.createWithBitmap(
            displayArt ?: NotificationHelper.appIconBitmap(this),
        )

        val actions = listOf(
            Notification.Action.Builder(
                Icon.createWithResource(this, android.R.drawable.ic_media_previous),
                "Previous",
                previousIntent,
            ).build(),
            Notification.Action.Builder(
                Icon.createWithResource(this, playPauseIcon),
                playPauseTitle,
                toggleIntent,
            ).build(),
            Notification.Action.Builder(
                Icon.createWithResource(this, android.R.drawable.ic_media_next),
                "Next",
                nextIntent,
            ).build(),
        )

        val style = Notification.MediaStyle().setShowActionsInCompactView(0, 1, 2)
        mediaSession?.sessionToken?.let { style.setMediaSession(it) }

        val builder = Notification.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_scrapix)
            .setColor(0xFF22C55E.toInt())
            .setContentTitle(currentTitle.ifEmpty { "Scrapix" })
            .setContentText(currentArtist.ifEmpty { "Artis tidak diketahui" })
            .setSubText(currentAlbum.ifBlank { "Scrapix Music" })
            .setLargeIcon(largeIcon)
            .setContentIntent(contentIntent)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .setCategory(Notification.CATEGORY_TRANSPORT)
            .setOnlyAlertOnce(true)
            .setOngoing(true)
            .setShowWhen(false)
            .setStyle(style)
        if (durationMs > 0L) {
            val duration = durationMs.coerceAtMost(Int.MAX_VALUE.toLong()).toInt()
            val position = positionMs.coerceIn(0L, durationMs).toInt()
            builder.setProgress(duration, position, !prepared)
        } else if (buffering) {
            builder.setProgress(0, 0, true)
        }
        for (action in actions) {
            builder.addAction(action)
        }
        return builder.build()
    }

    private fun servicePendingIntent(action: String, requestCode: Int): PendingIntent {
        val intent = Intent(this, MusicService::class.java).setAction(action)
        return PendingIntent.getService(
            this,
            requestCode,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
    }

    private fun prepareArtwork(track: Track) {
        artGeneration++
        val generation = artGeneration
        fallbackArt = MusicArtwork.fallback(applicationContext, track.url, track.title)
        val artUrl = track.art
        if (artUrl.isEmpty()) {
            albumArt = null
            loadedArtUrl = ""
            return
        }
        if (artUrl == loadedArtUrl && albumArt != null) {
            return
        }
        albumArt = null
        loadedArtUrl = ""

        try {
            artExecutor.execute {
                if (generation != artGeneration || serviceDestroyed) return@execute
                val bitmap = downloadArtwork(artUrl)
                mainHandler.post {
                    if (generation != artGeneration || serviceDestroyed) {
                        bitmap?.recycle()
                        return@post
                    }
                    if (bitmap != null) {
                        albumArt = bitmap
                        loadedArtUrl = artUrl
                    } else {
                        albumArt = null
                        loadedArtUrl = ""
                    }
                    updateMediaSessionMetadata()
                    updateNotification()
                    notifyState()
                }
            }
        } catch (t: Throwable) {
            Log.w(TAG, "Unable to queue artwork download", t)
        }
    }

    private fun downloadArtwork(url: String): Bitmap? {
        var connection: HttpURLConnection? = null
        return try {
            val parsed = URL(url)
            if (!isHttpUrl(parsed.toString())) return null
            val conn = parsed.openConnection() as? HttpURLConnection ?: return null
            connection = conn
            conn.connectTimeout = 5000
            conn.readTimeout = 5000
            conn.instanceFollowRedirects = true
            conn.requestMethod = "GET"
            conn.connect()
            val code = conn.responseCode
            if (code !in 200..299) return null
            conn.inputStream.use { input -> BitmapFactory.decodeStream(input) }
        } catch (t: Throwable) {
            Log.w(TAG, "Unable to download artwork", t)
            null
        } finally {
            runCatching { connection?.disconnect() }
        }
    }

    @Suppress("DEPRECATION")
    private fun requestAudioFocus(): Boolean {
        val manager = audioManager
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val request = focusRequest ?: AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN)
                .setAudioAttributes(audioAttributes)
                .setAcceptsDelayedFocusGain(false)
                .setWillPauseWhenDucked(false)
                .setOnAudioFocusChangeListener(audioFocusListener, mainHandler)
                .build()
                .also { focusRequest = it }
            return manager.requestAudioFocus(request) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED
        }
        return manager.requestAudioFocus(
            audioFocusListener,
            AudioManager.STREAM_MUSIC,
            AudioManager.AUDIOFOCUS_GAIN,
        ) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED
    }

    @Suppress("DEPRECATION")
    private fun abandonAudioFocus() {
        val manager = audioManager
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            focusRequest?.let { manager.abandonAudioFocusRequest(it) }
            focusRequest = null
        } else {
            manager.abandonAudioFocus(audioFocusListener)
        }
    }

    private fun handleAudioFocusChange(focusChange: Int) {
        if (serviceDestroyed) return
        when (focusChange) {
            AudioManager.AUDIOFOCUS_GAIN -> {
                mediaPlayer?.setVolume(1f, 1f)
                if (resumeOnFocusGain && isActive && !isPlaying && !playbackError) {
                    resumeOnFocusGain = false
                    playInternal()
                }
            }
            AudioManager.AUDIOFOCUS_LOSS -> {
                resumeOnFocusGain = false
                if (isActive) {
                    pauseInternal()
                }
                abandonAudioFocus()
            }
            AudioManager.AUDIOFOCUS_LOSS_TRANSIENT -> {
                if (isActive && (isPlaying || playWhenPrepared)) {
                    resumeOnFocusGain = true
                    pauseInternal(fromFocusLoss = true)
                } else {
                    resumeOnFocusGain = false
                }
            }
            AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK -> {
                mediaPlayer?.setVolume(0.3f, 0.3f)
            }
        }
    }

    private fun syncSnapshot() {
        sActive = isActive
        sPlaying = isPlaying
        sIndex = currentIndex
        sPosition = positionMs
        sDuration = durationMs
        sTitle = currentTitle
        sArtist = currentArtist
        sAlbum = currentAlbum
        sQueueLength = tracks.size
        sRepeat = repeatMode
    }

    private fun notifyState() {
        syncSnapshot()
        val listener = stateListener ?: return
        val json = try {
            stateJson()
        } catch (t: Throwable) {
            Log.w(TAG, "Unable to build music state", t)
            return
        }
        try {
            listener(json)
        } catch (t: Throwable) {
            Log.w(TAG, "Music state listener failed", t)
        }
    }
}

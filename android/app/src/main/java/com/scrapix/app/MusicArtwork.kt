package com.scrapix.app

import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.RadialGradient
import android.graphics.Shader
import android.graphics.Typeface
import android.util.LruCache

object MusicArtwork {

    private data class Palette(
        val start: Int,
        val middle: Int,
        val end: Int,
        val glow: Int,
    )

    private val palettes = listOf(
        // Emerald
        Palette(
            start = 0xFF091B13.toInt(),
            middle = 0xFF12452E.toInt(),
            end = 0xFF06120D.toInt(),
            glow = 0xFF86EFAC.toInt(),
        ),
        // Violet
        Palette(
            start = 0xFF171233.toInt(),
            middle = 0xFF4A3BC4.toInt(),
            end = 0xFF100B24.toInt(),
            glow = 0xFFC4B5FD.toInt(),
        ),
        // Sunset
        Palette(
            start = 0xFF251008.toInt(),
            middle = 0xFF8A3B17.toInt(),
            end = 0xFF3A1026.toInt(),
            glow = 0xFFFDBA74.toInt(),
        ),
        // Ocean
        Palette(
            start = 0xFF071924.toInt(),
            middle = 0xFF0D5377.toInt(),
            end = 0xFF06131C.toInt(),
            glow = 0xFF7DD3FC.toInt(),
        ),
    )

    private const val DEFAULT_SIZE = 512
    private const val MASCOT_COLOR = 0xFFF2FFF6.toInt()
    private const val VIEWPORT = 108f
    private const val MASCOT_BBOX_HEIGHT = 50.76f

    private val cache = LruCache<String, Bitmap>(8)

    fun fallback(context: Context, key: String, title: String): Bitmap {
        val appContext = context.applicationContext ?: context
        val seed = key.ifBlank { title }.ifBlank { "scrapix" }
        val paletteIndex = (seed.hashCode() and 0x7fffffff) % palettes.size
        return synchronized(this) {
            val cacheKey = "$paletteIndex:$DEFAULT_SIZE"
            cache.get(cacheKey)?.let { cached ->
                if (!cached.isRecycled) return@synchronized cached
            }
            val bitmap = render(appContext, paletteIndex, DEFAULT_SIZE)
            cache.put(cacheKey, bitmap)
            bitmap
        }
    }

    private fun render(context: Context, paletteIndex: Int, size: Int): Bitmap {
        val bitmap = Bitmap.createBitmap(size, size, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(bitmap)
        val palette = palettes[paletteIndex]
        drawBackground(canvas, palette, size)
        drawDiagonalTexture(canvas, size)
        drawVinylRings(canvas, size)
        drawMascot(context, canvas, size)
        drawWordmark(canvas, size)
        return bitmap
    }

    private fun withAlpha(color: Int, alpha: Int): Int =
        (color and 0x00FFFFFF) or ((alpha and 0xFF) shl 24)

    private fun drawBackground(canvas: Canvas, palette: Palette, size: Int) {
        val s = size.toFloat()
        val paint = Paint(Paint.ANTI_ALIAS_FLAG)
        paint.shader = LinearGradient(
            0f,
            0f,
            s,
            s,
            intArrayOf(palette.start, palette.middle, palette.end),
            floatArrayOf(0f, 0.55f, 1f),
            Shader.TileMode.CLAMP,
        )
        canvas.drawRect(0f, 0f, s, s, paint)

        paint.shader = RadialGradient(
            s * 0.70f,
            s * 0.26f,
            s * 0.62f,
            intArrayOf(
                withAlpha(palette.glow, 0x3A),
                withAlpha(palette.glow, 0x00),
            ),
            floatArrayOf(0f, 1f),
            Shader.TileMode.CLAMP,
        )
        canvas.drawRect(0f, 0f, s, s, paint)
    }

    private fun drawDiagonalTexture(canvas: Canvas, size: Int) {
        val s = size.toFloat()
        val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.WHITE
            alpha = 8
            style = Paint.Style.STROKE
            strokeWidth = s * 0.002f
        }
        val spacing = s / 22f
        canvas.save()
        canvas.rotate(45f, s / 2f, s / 2f)
        var x = -s
        while (x < s * 2f) {
            canvas.drawLine(x, -s, x, s * 2f, paint)
            x += spacing
        }
        canvas.restore()
    }

    private fun drawVinylRings(canvas: Canvas, size: Int) {
        val s = size.toFloat()
        val center = s / 2f
        val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.WHITE
            style = Paint.Style.STROKE
            strokeWidth = s * 0.0018f
        }
        var radius = s * 0.27f
        var index = 0
        while (radius < s * 0.495f) {
            paint.alpha = if (index % 2 == 0) 18 else 10
            canvas.drawCircle(center, center, radius, paint)
            radius += s * 0.026f
            index++
        }
    }

    private fun drawMascot(context: Context, canvas: Canvas, size: Int) {
        val drawable = runCatching {
            context.getDrawable(R.drawable.ic_launcher_foreground)?.mutate()
        }.getOrNull() ?: return
        val targetMascot = size * 0.50f
        val drawableSize = targetMascot * (VIEWPORT / MASCOT_BBOX_HEIGHT)
        val left = (size - drawableSize) / 2f
        val top = (size - drawableSize) / 2f
        drawable.setBounds(
            left.toInt(),
            top.toInt(),
            (left + drawableSize).toInt(),
            (top + drawableSize).toInt(),
        )
        drawable.setTintList(ColorStateList.valueOf(MASCOT_COLOR))
        drawable.draw(canvas)
    }

    private fun drawWordmark(canvas: Canvas, size: Int) {
        val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.WHITE
            alpha = 191
            textSize = size * 0.032f
            typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
            textAlign = Paint.Align.CENTER
            letterSpacing = 0.18f
            isSubpixelText = true
        }
        canvas.drawText("SCRAPIX MUSIC", size / 2f, size * 0.94f, paint)
    }
}

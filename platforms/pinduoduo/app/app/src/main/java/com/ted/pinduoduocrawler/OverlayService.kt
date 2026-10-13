package com.ted.pinduoduocrawler

import android.app.Service
import android.content.Intent
import android.graphics.PixelFormat
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.view.Gravity
import android.view.LayoutInflater
import android.view.View
import android.view.WindowManager
import android.widget.TextView

/**
 * 悬浮状态条 —— 纯显示，**完全穿透触摸**。
 *
 * 为什么不做可点击的控制面板：
 * 悬浮条压在拼多多底部操作栏上，只要它自己接收触摸，爬虫点
 * 「更多 / 查看钱款」就会失效。而带 FLAG_NOT_TOUCHABLE 的窗口
 * 触摸会穿透到下层，视觉上遮住不影响点击，所以这里只做展示，
 * 控制一律走电脑端的 HTTP 接口（monitor.py）。
 *
 * 状态和最近日志在条内一起显示，不需要展开，也就没有
 * 「可触摸区域 = 挡住拼多多」的两难。
 */
class OverlayService : Service() {

    private val handler = Handler(Looper.getMainLooper())
    private var wm: WindowManager? = null
    private var view: View? = null
    private var statusView: TextView? = null
    private var logView: TextView? = null
    private var lastStatus = ""

    private val tick = object : Runnable {
        override fun run() {
            refresh()
            handler.postDelayed(this, 500)
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        if (view != null) return
        wm = getSystemService(WINDOW_SERVICE) as WindowManager

        val v = LayoutInflater.from(this).inflate(R.layout.overlay_bar, null)
        view = v
        statusView = v.findViewById(R.id.phase)
        logView = v.findViewById(R.id.header)

        val params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.MATCH_PARENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            overlayType(),
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE,
            PixelFormat.TRANSLUCENT
        ).apply {
            // 放底部：顶部要留给拼多多的 tab 栏与搜索框
            gravity = Gravity.BOTTOM or Gravity.START
            x = 0
            y = 0
        }
        runCatching { wm?.addView(v, params) }
            .onFailure { CrawlerState.log("!! 悬浮条添加失败: ${it.message}") }

        handler.post(tick)
    }

    override fun onDestroy() {
        handler.removeCallbacksAndMessages(null)
        runCatching { view?.let { wm?.removeView(it) } }
        super.onDestroy()
    }

    private fun overlayType() =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O)
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
        else @Suppress("DEPRECATION") WindowManager.LayoutParams.TYPE_PHONE

    private fun refresh() {
        val s = CrawlerState
        s.accessibilityAlive = CrawlerService.instance != null

        val status = buildString {
            append(if (s.running) "●" else "○").append(" 拼多多订单爬虫")
            if (s.side.isNotEmpty()) append(" ").append(s.side)
            append("  已抓").append(s.collected).append(" 待抓").append(s.queued)
            if (!s.accessibilityAlive) append("  [无障碍未开]")
        }
        if (status != lastStatus) {
            lastStatus = status
            statusView?.text = status
        }
        logView?.text = s.recentLogs(2).joinToString("\n")
    }
}

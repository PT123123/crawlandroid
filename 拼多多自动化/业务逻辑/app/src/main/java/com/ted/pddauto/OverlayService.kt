package com.ted.pddauto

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
 * 悬浮状态条 —— 纯显示，触摸完全穿透。
 *
 * 和订单采集器一样：条子一旦接收触摸，拼多多结果页下面的卡片就点不动了，
 * 所以这里不放任何按钮，启停、改旋钮、拉数据全部走电脑端 console.py。
 *
 * 屏上就能读出跑到哪一步：当前关键词、词完成度、封顶时间还剩几分钟、
 * 卡片/详情/扩展计数、写盘积压，以及最近一行日志。
 */
class OverlayService : Service() {

    private val handler = Handler(Looper.getMainLooper())
    private var wm: WindowManager? = null
    private var root: View? = null
    private var phaseView: TextView? = null
    private var detailView: TextView? = null
    private var logView: TextView? = null
    private var lastPhase = ""
    private var lastDetail = ""
    private var lastLog = ""

    private val tick = object : Runnable {
        override fun run() {
            refresh()
            handler.postDelayed(this, 600)
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        ensureView()
        return START_STICKY
    }

    private fun ensureView() {
        if (root != null) return
        wm = getSystemService(WINDOW_SERVICE) as WindowManager
        val v = LayoutInflater.from(this).inflate(R.layout.overlay_bar, null)
        phaseView = v.findViewById(R.id.phase)
        detailView = v.findViewById(R.id.detail)
        logView = v.findViewById(R.id.header)
        root = v
        val params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.MATCH_PARENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            overlayType(),
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE,
            PixelFormat.TRANSLUCENT
        ).apply {
            // 放底部：顶部要留给拼多多的搜索框和排序 tab
            gravity = Gravity.BOTTOM or Gravity.START
        }
        runCatching { wm?.addView(v, params) }
            .onFailure { AutoState.log("!! 悬浮条添加失败 ${it.message}") }
        handler.post(tick)
    }

    private fun overlayType(): Int =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
        } else {
            @Suppress("DEPRECATION")
            WindowManager.LayoutParams.TYPE_PHONE
        }

    private fun refresh() {
        val s = AutoState
        s.accessibilityAlive = AutoService.instance != null
        val phase = buildString {
            append(if (s.running) "●" else "○").append(" 拼多多自动化 ")
            append(s.phase)
            if (s.keyword.isNotEmpty()) append("｜").append(s.keyword)
            append("｜词 ").append(s.keywordsDone).append('/').append(s.keywordTotal())
            append('(').append(s.keywordPercent()).append("%)")
            val left = s.minutesLeft()
            if (left >= 0) append("｜剩 ").append(left).append(" 分")
            if (!s.accessibilityAlive) append("｜[无障碍未开]")
        }
        val detail = buildString {
            append("卡片 ").append(s.cardsSeen).append(" 过筛 ").append(s.cardsPassed)
            append("｜详情 ").append(s.detailsDone).append("｜扩展 ").append(s.expansionsFound)
            append("｜待采 ").append(s.keywordsPending)
            append("｜写队列 ").append(s.writeQueueBacklog)
            append("｜已跑 ").append(s.elapsedMinutes()).append(" 分")
            if (s.lastError.isNotEmpty()) append("\n！").append(s.lastError.take(70))
        }
        val log = s.recentLogs(1).firstOrNull().orEmpty().take(120)
        // 文案没变就不赋值：TextView 重设文本会触发重新测量，条子会跟着抖
        if (phase != lastPhase) {
            lastPhase = phase
            phaseView?.text = phase
        }
        if (detail != lastDetail) {
            lastDetail = detail
            detailView?.text = detail
        }
        if (log != lastLog) {
            lastLog = log
            logView?.text = log
        }
    }

    override fun onDestroy() {
        handler.removeCallbacksAndMessages(null)
        runCatching { root?.let { wm?.removeView(it) } }
        root = null
        phaseView = null
        detailView = null
        logView = null
        super.onDestroy()
    }
}

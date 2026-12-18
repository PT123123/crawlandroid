package com.ted.xhscrawler

import android.app.Service
import android.content.Intent
import android.graphics.PixelFormat
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.view.Gravity
import android.view.LayoutInflater
import android.view.View
import android.view.WindowManager
import android.widget.TextView

/**
 * 悬浮进度条：只展示，不接收触摸（FLAG_NOT_TOUCHABLE），里面没有按钮。
 *
 * 一眼能看出：当前关键词/笔记、篇数进度、评论条数与展开次数、最近一行状态；
 * 出错时整条变红并把错误顶到第一行。启停和改参数全部走电脑端控制口。
 */
class OverlayService : Service() {

    private var view: View? = null
    private lateinit var windowManager: WindowManager
    private val handler = Handler(Looper.getMainLooper())

    private lateinit var phaseView: TextView
    private lateinit var detailView: TextView
    private lateinit var headerView: TextView

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        windowManager = getSystemService(WINDOW_SERVICE) as WindowManager
        val params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.MATCH_PARENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN or
                WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
            PixelFormat.TRANSLUCENT
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            y = 0
        }
        val inflated = LayoutInflater.from(this).inflate(R.layout.overlay_bar, null)
        phaseView = inflated.findViewById(R.id.phase)
        detailView = inflated.findViewById(R.id.detail)
        headerView = inflated.findViewById(R.id.header)
        view = inflated
        runCatching { windowManager.addView(inflated, params) }
        handler.removeCallbacks(paint)
        handler.post(paint)
    }

    private val paint = object : Runnable {
        override fun run() {
            runCatching { render() }
            handler.postDelayed(this, 800)
        }
    }

    private fun render() {
        val state = CrawlerState
        val error = state.lastError
        val running = state.running
        val icon = when {
            error.isNotEmpty() -> "✕"
            state.paused -> "Ⅱ"
            running -> "▶"
            else -> "○"
        }
        val phaseText = buildString {
            append(icon).append(' ')
            if (state.keyword.isEmpty()) append("小红书采集") else append(state.keyword)
            append("  ").append(state.phase)
        }
        phaseView.text = phaseText
        phaseView.setTextColor(
            when {
                error.isNotEmpty() -> 0xFFFF5555.toInt()
                state.paused -> 0xFFFFC107.toInt()
                running -> 0xFF7CFC00.toInt()
                else -> 0xFFBBBBBB.toInt()
            }
        )
        val note = state.noteTitle.take(18)
        detailView.text = buildString {
            append("篇 ").append(state.notesDone).append('/').append(state.notesTarget)
            if (note.isNotEmpty()) append("  「").append(note).append("」")
            append("   评论 ").append(state.commentsCollected).append('/').append(state.commentsExpected)
            append("  展开 ").append(state.repliesExpanded)
            append("  词 ").append(state.keywordsDone).append(" 待").append(state.keywordsPending)
            if (state.stuckBeats >= 40) append("  卡").append(state.stuckBeats)
            if (state.minutesLeft() >= 0) append("  剩").append(state.minutesLeft()).append("m")
        }
        val logs = state.recentLogs(1)
        headerView.text = when {
            error.isNotEmpty() -> error
            logs.isNotEmpty() -> logs.last()
            else -> "等待电脑端 /start"
        }
        headerView.setTextColor(if (error.isNotEmpty()) 0xFFFF8888.toInt() else 0xFF9AA0A6.toInt())
    }

    override fun onDestroy() {
        handler.removeCallbacks(paint)
        view?.let { runCatching { windowManager.removeView(it) } }
        view = null
        super.onDestroy()
    }
}

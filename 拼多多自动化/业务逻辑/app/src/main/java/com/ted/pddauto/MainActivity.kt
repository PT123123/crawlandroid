package com.ted.pddauto

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.view.Gravity
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity

/**
 * 装机后的检查面板：确认无障碍服务已连上、控制端口已监听、暂存目录在哪。
 *
 * 日常驱动在电脑端 console.py，这里只补三件手机上才能做的事——
 * 开无障碍、开悬浮窗授权、把控制服务拉起来。
 */
class MainActivity : AppCompatActivity() {

    private val handler = Handler(Looper.getMainLooper())
    private lateinit var statusView: TextView

    private val refresh = object : Runnable {
        override fun run() {
            statusView.text = buildStatus()
            handler.postDelayed(this, 1000)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        startService(Intent(this, ControlService::class.java))

        val column = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(36, 36, 36, 36)
        }
        statusView = TextView(this).apply {
            textSize = 14f
            setLineSpacing(0f, 1.25f)
        }
        column.addView(statusView)
        column.addView(button("开启无障碍服务") {
            runCatching { startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)) }
                .onFailure { toast("打不开无障碍设置：${it.message}") }
        })
        column.addView(button("授权并显示悬浮条") {
            if (!Settings.canDrawOverlays(this)) {
                startActivity(
                    Intent(
                        Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                        Uri.parse("package:$packageName")
                    )
                )
                toast("授权后再点一次")
            } else {
                startService(Intent(this, OverlayService::class.java))
            }
        })
        column.addView(button("停止采集") {
            AutoService.instance?.stopSearch("手机界面停止") ?: toast("无障碍服务还没连上")
        })
        column.addView(button("收起悬浮条") {
            stopService(Intent(this, OverlayService::class.java))
        })
        setContentView(ScrollView(this).apply {
            addView(column)
            isVerticalScrollBarEnabled = true
        })
    }

    private fun button(label: String, onClick: () -> Unit): Button =
        Button(this).apply {
            text = label
            isAllCaps = false
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = 16 }
            setOnClickListener { onClick() }
        }

    private fun buildStatus(): String {
        val accessibilityOn = enabledAccessibilityServices().contains(packageName)
        val lines = mutableListOf<String>()
        lines.add("拼多多自动化")
        lines.add("无障碍服务：" + if (AutoService.instance != null) "已连接" else if (accessibilityOn) "已勾选，等服务拉起" else "未开启")
        lines.add("采集状态：${AutoState.phase}｜运行 ${if (AutoState.running) "是" else "否"}｜暂停 ${if (AutoState.paused) "是" else "否"}")
        lines.add("控制端口：${ControlService.PORT}（电脑端 adb forward 后访问）")
        lines.add("电脑侧命令：python 拼多多自动化/业务逻辑/console.py status")
        lines.add("暂存目录：${AutoStore.base(this).absolutePath}")
        lines.add("进度：词 ${AutoState.keywordsDone}/${AutoState.keywordsDone + AutoState.keywordsPending}｜卡片 ${AutoState.cardsSeen}（过筛 ${AutoState.cardsPassed}）｜详情 ${AutoState.detailsDone}｜扩展 ${AutoState.expansionsFound}")
        lines.add("写队列积压：${AutoState.writeQueueBacklog} 行")
        if (AutoState.lastError.isNotEmpty()) lines.add("最近错误：${AutoState.lastError}")
        val logs = AutoState.recentLogs(12)
        if (logs.isNotEmpty()) {
            lines.add("")
            lines.add("最近日志：")
            lines.addAll(logs)
        }
        return lines.joinToString("\n")
    }

    private fun enabledAccessibilityServices(): List<String> {
        val raw = Settings.Secure.getString(contentResolver, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES).orEmpty()
        return raw.split(':').filter { it.isNotEmpty() }
    }

    private fun Context.toast(text: CharSequence) {
        Toast.makeText(this, text, Toast.LENGTH_SHORT).apply { setGravity(Gravity.BOTTOM, 0, 120) }.show()
    }

    override fun onResume() {
        super.onResume()
        handler.post(refresh)
    }

    override fun onPause() {
        handler.removeCallbacks(refresh)
        super.onPause()
    }
}

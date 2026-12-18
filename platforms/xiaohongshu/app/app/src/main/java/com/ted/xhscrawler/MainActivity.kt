package com.ted.xhscrawler

import android.content.Intent
import android.graphics.Color
import android.os.Bundle
import android.provider.Settings
import android.view.Gravity
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity

/**
 * 只做两件事：引导开无障碍、确认悬浮条权限。
 * 采集本身由无障碍服务 + 电脑端控制口驱动，这里没有「开始」按钮。
 */
class MainActivity : AppCompatActivity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val column = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(48, 96, 48, 48)
            setBackgroundColor(Color.parseColor("#111111"))
        }
        column.addView(
            TextView(this).apply {
                text = "小红书笔记/评论采集\n\n控制端口 ${ControlService.PORT}（电脑端 adb forward tcp:18779 tcp:8779）"
                setTextColor(Color.WHITE)
                textSize = 16f
            }
        )
        column.addView(
            Button(this).apply {
                text = "打开无障碍设置"
                setOnClickListener {
                    startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
                }
            },
            LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = 32 }
        )
        column.addView(
            Button(this).apply {
                text = "显示/隐藏悬浮条"
                setOnClickListener {
                    if (Settings.canDrawOverlays(this@MainActivity)) {
                        startService(Intent(this@MainActivity, OverlayService::class.java))
                    } else {
                        startActivity(
                            Intent(
                                Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                                android.net.Uri.parse("package:$packageName")
                            )
                        )
                    }
                }
            }
        )
        column.addView(
            TextView(this).apply {
                text = "电脑端：monitor.py status / start / watch\n数据目录：Documents/xhs_note"
                setTextColor(Color.parseColor("#9AA0A6"))
                textSize = 12f
            },
            LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = 28 }
        )
        column.gravity = Gravity.START
        setContentView(column)
    }
}

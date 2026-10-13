package com.ted.xianyucrawler

import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.os.Environment
import android.provider.Settings
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import java.io.File

/**
 * 控制台。只做三件事：开权限、启停爬取、看结果文件。
 *
 * 悬浮窗与 HTTP 控制端口由无障碍服务在连接时自动拉起，
 * 这里只提供手动兜底入口。
 */
class MainActivity : AppCompatActivity() {

    private lateinit var status: TextView
    private lateinit var filesView: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(48, 64, 48, 48)
            setBackgroundColor(Color.WHITE)
        }

        root.addView(TextView(this).apply {
            text = "闲鱼订单爬虫"
            textSize = 24f
            setTextColor(Color.BLACK)
        })

        root.addView(TextView(this).apply {
            text = "抓取「我卖出的」与「我买到的」全部订单：编号、交易快照、" +
                "支付宝交易号、收货地址，以及下单/付款/发货/成交时间。"
            textSize = 14f
            setTextColor(Color.DKGRAY)
            setPadding(0, 32, 0, 32)
        })

        root.addView(Button(this).apply {
            text = "1. 开启无障碍服务"
            setOnClickListener {
                runCatching { startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)) }
                    .onFailure { toast("请到 设置 → 无障碍 手动开启") }
            }
        })

        root.addView(Button(this).apply {
            text = "2. 开启悬浮窗与控制端口"
            setOnClickListener { ensureOverlayPermissionThenStart() }
        })

        root.addView(Button(this).apply {
            text = "3. 开始爬取"
            setOnClickListener {
                val svc = CrawlerService.instance
                if (svc == null) {
                    toast("请先开启无障碍服务")
                } else {
                    ensureSupportServices()
                    toast("开始爬取，期间请勿操作手机")
                    svc.start()
                    update()
                }
            }
        })

        root.addView(Button(this).apply {
            text = "4. 停止"
            setOnClickListener {
                CrawlerService.instance?.stop()
                toast("已停止")
                update()
            }
        })

        status = TextView(this).apply {
            textSize = 15f
            setTextColor(Color.BLACK)
            setPadding(0, 48, 0, 0)
        }
        root.addView(status)

        filesView = TextView(this).apply {
            textSize = 12f
            setTextColor(Color.GRAY)
            setPadding(0, 24, 0, 0)
        }
        root.addView(filesView)

        setContentView(root)
        update()
    }

    override fun onResume() {
        super.onResume()
        update()
    }

    /** 有悬浮窗权限就直接起服务，没有就先申请（申请前起服务会加不上窗口） */
    private fun ensureOverlayPermissionThenStart() {
        if (!Settings.canDrawOverlays(this)) {
            toast("请先允许悬浮窗权限，返回后再点一次")
            startActivity(
                Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName"))
            )
            return
        }
        ensureSupportServices()
        toast("悬浮窗与控制端口已启动")
    }

    private fun ensureSupportServices() {
        runCatching { startService(Intent(this, OverlayService::class.java)) }
        runCatching { startService(Intent(this, ControlService::class.java)) }
    }

    private fun update() {
        val svc = CrawlerService.instance
        status.text = buildString {
            append("无障碍服务：").append(if (svc != null) "已连接" else "未开启")
            append("\n悬浮窗权限：")
                .append(if (Settings.canDrawOverlays(this@MainActivity)) "已允许" else "未允许")
            append("\n控制端口：").append(ControlService.PORT)
                .append("（电脑端 adb forward tcp:").append(ControlService.PORT)
                .append(" tcp:").append(ControlService.PORT).append("）")
            append("\n状态：").append(CrawlerState.phase)
            if (CrawlerState.side.isNotEmpty()) append(" / ").append(CrawlerState.side)
            append("　已抓取 ").append(CrawlerState.collected)
            append("　待抓 ").append(CrawlerState.queued)
            if (CrawlerState.lastError.isNotEmpty()) {
                append("\n最近错误：").append(CrawlerState.lastError)
            }
        }
        status.setTextColor(if (svc != null) Color.parseColor("#1B8E3C") else Color.RED)

        val dir = File(
            Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOCUMENTS),
            "xianyu_crawler"
        )
        val files = dir.listFiles()?.sortedByDescending { it.lastModified() }.orEmpty()
        filesView.text = if (files.isEmpty()) "尚无结果文件"
        else files.joinToString("\n") { "${it.name}  (${it.length()} B)" }
    }

    private fun toast(m: String) = Toast.makeText(this, m, Toast.LENGTH_LONG).show()
}
package com.ted.pinduoduocrawler

import android.content.Intent
import android.graphics.Color
import android.os.Bundle
import android.provider.Settings
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity

class MainActivity : AppCompatActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val layout = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(40, 56, 40, 40); setBackgroundColor(Color.WHITE) }
        layout.addView(TextView(this).apply { text = "拼多多订单采集"; textSize = 24f; setTextColor(Color.BLACK) })
        layout.addView(TextView(this).apply {
            text = "先在拼多多打开「我的订单 / 全部订单」，再开始扫描。采集期间保持列表在前台且不要手动操作。"
            textSize = 15f; setTextColor(Color.DKGRAY); setPadding(0, 24, 0, 24)
        })
        layout.addView(Button(this).apply { text = "开启无障碍服务"; setOnClickListener { startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)) } })
        layout.addView(Button(this).apply { text = "开始扫描当前订单列表"; setOnClickListener {
            val svc = CrawlerService.instance
            if (svc == null) android.widget.Toast.makeText(this@MainActivity, "请先开启本应用的无障碍服务", android.widget.Toast.LENGTH_LONG).show()
            else svc.start()
        } })
        layout.addView(Button(this).apply { text = "停止"; setOnClickListener { CrawlerService.instance?.stop() } })
        setContentView(layout)
    }
}

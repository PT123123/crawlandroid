package com.ted.xhscrawler

import java.net.HttpURLConnection
import java.net.URL

/**
 * 同一块屏上的其它采集器探针。
 *
 * 订单采集器 8777、拼多多搜索采集 8778、本工程 8779，三者都在点同一块屏幕；
 * 同时跑会互相抢页面，所以开跑前先问一句，避免把别人的流程点乱。
 */
object PeerProbe {

    fun busyCrawler(): String? {
        val peers = listOf(
            8777 to "订单采集器",
            8778 to "拼多多搜索采集"
        )
        for ((port, name) in peers) {
            val running = runCatching {
                val connection = (URL("http://127.0.0.1:$port/status").openConnection() as HttpURLConnection).apply {
                    connectTimeout = 400
                    readTimeout = 600
                    requestMethod = "GET"
                }
                val body = connection.inputStream.bufferedReader().use { it.readText() }
                connection.disconnect()
                Regex("\"running\"\\s*:\\s*true").containsMatchIn(body)
            }.getOrDefault(false)
            if (running) return name
        }
        return null
    }
}

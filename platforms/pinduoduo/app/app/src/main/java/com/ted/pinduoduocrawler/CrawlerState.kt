package com.ted.pinduoduocrawler

import java.util.ArrayDeque

/**
 * 进程内共享状态。悬浮窗（Activity）与无障碍服务同属一个进程，
 * 用单例互相传值；电脑端通过 HTTP 读同一份状态。
 */
object CrawlerState {

    @Volatile var phase: String = "空闲"
    @Volatile var side: String = ""
    @Volatile var collected: Int = 0
    @Volatile var queued: Int = 0
    @Volatile var running: Boolean = false
    @Volatile var accessibilityAlive: Boolean = false
    @Volatile var lastError: String = ""
    @Volatile var outFile: String = ""

    private const val MAX_LOG = 300
    private val logs = ArrayDeque<String>()
    private val lock = Any()

    fun log(line: String) {
        val entry = "${java.text.SimpleDateFormat("HH:mm:ss", java.util.Locale.US)
            .format(java.util.Date())} $line"
        synchronized(lock) {
            logs.addLast(entry)
            while (logs.size > MAX_LOG) logs.removeFirst()
        }
    }

    fun recentLogs(n: Int): List<String> =
        synchronized(lock) { logs.toList().takeLast(n) }

    fun snapshot(): String {
        val body = buildString {
            append('{')
            append("\"phase\":").append(OrderRecord.quote(phase)).append(',')
            append("\"side\":").append(OrderRecord.quote(side)).append(',')
            append("\"collected\":").append(collected).append(',')
            append("\"queued\":").append(queued).append(',')
            append("\"running\":").append(running).append(',')
            append("\"accessibility_alive\":").append(accessibilityAlive).append(',')
            append("\"last_error\":").append(OrderRecord.quote(lastError)).append(',')
            append("\"out_file\":").append(OrderRecord.quote(outFile)).append(',')
            append("\"logs\":[")
            recentLogs(60).forEachIndexed { i, l ->
                if (i > 0) append(',')
                append(OrderRecord.quote(l))
            }
            append("]")
            append('}')
        }
        return body
    }
}

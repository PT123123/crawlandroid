package com.example.crawler

import android.app.Service
import android.content.Intent
import android.os.IBinder
import android.util.Log
import java.io.BufferedReader
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket

/**
 * 极简 HTTP 控制端 —— 手机端与 PC 端之间唯一的观测/控制通道。
 *
 *   GET /status      -> 状态快照 JSON（阶段、计数、是否在跑、最近日志）
 *   GET /screen      -> 当前页面的无障碍节点树（排查问题的唯一可靠手段）
 *   GET /start       -> 启动
 *   GET /stop        -> 停止
 *   GET /tail?n=40   -> 最近日志（纯文本）
 *
 * PC 侧接线：
 *     adb forward tcp:8777 tcp:8777
 *     curl http://127.0.0.1:8777/status
 *
 * 只监听设备回环，数据走 USB/adb 通道，不经过网络，也不对外网开放。
 *
 * 设计要点（都是踩坑换来的）：
 *  1. 用最朴素的 ServerSocket，不引框架 —— 少一层依赖少一层坑。
 *  2. 幂等判据只用 `running` **一个**变量。曾经写成
 *     `if (server == null && running.compareAndSet(...))`，
 *     线程正常退出时只复位了 running、没清 server，
 *     于是下次进来看到 server != null 直接跳过，**端口从此再也起不来**。
 *     这种「观测通道自己挂掉」的问题极难发现 —— 应用还活着，只是没人监听了。
 *  3. `reuseAddress = true`，避免 TIME_WAIT 期间 bind 失败。
 */
class ControlService : Service() {

    private val running = java.util.concurrent.atomic.AtomicBoolean(false)
    private var server: ServerSocket? = null
    @Volatile private var stopRequested = false

    override fun onBind(intent: Intent?): IBinder? = null

    /** 每次被 startService 调用都会走到这里；必须幂等，因为看护任务会重复拉起 */
    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        ensureListening()
        return START_STICKY
    }

    @Synchronized
    private fun ensureListening() {
        if (!running.compareAndSet(false, true)) return

        Thread {
            runCatching {
                server = ServerSocket().apply {
                    reuseAddress = true
                    bind(InetSocketAddress(PORT))
                }
                Log.i(TAG, "控制端口已监听 $PORT")
                CrawlerState.log("控制端口已监听 $PORT")

                while (!stopRequested) {
                    val client = server?.accept() ?: break
                    runCatching { client.use { handle(it) } }
                        .onFailure { Log.e(TAG, "处理请求失败", it) }
                }
            }.onFailure {
                Log.e(TAG, "控制端口失败", it)
                CrawlerState.log("!! 控制端口失败: ${it.javaClass.simpleName}: ${it.message}")
            }

            // 线程退出：两个字段**一起**复位，保证之后还能重新监听
            runCatching { server?.close() }
            server = null
            running.set(false)
        }.apply { isDaemon = true }.start()
    }

    private fun handle(client: Socket) {
        val reader = BufferedReader(client.getInputStream().reader(Charsets.UTF_8))
        val request = reader.readLine() ?: return
        val target = request.split(" ").getOrNull(1) ?: "/"
        val path = target.substringBefore("?")
        val query = target.substringAfter("?", "")

        val body = when {
            path == "/status" -> CrawlerState.snapshot()

            // 排查页面问题的唯一可靠手段：
            // uiautomator dump 对 Flutter / WebView 几乎无效，
            // 任何时候要"看看现在页面上有什么"，都走这里。
            path == "/screen" -> CrawlerService.instance?.dumpScreen()
                ?: """{"error":"accessibility service not connected"}"""

            path == "/start" -> {
                val svc = CrawlerService.instance
                if (svc == null) """{"ok":false,"error":"service not connected"}"""
                else { svc.start(); """{"ok":true}""" }
            }

            path == "/stop" -> { CrawlerService.instance?.stop(); """{"ok":true}""" }

            path == "/tail" -> {
                val n = query.split("&").firstOrNull { it.startsWith("n=") }
                    ?.removePrefix("n=")?.toIntOrNull() ?: 40
                CrawlerState.recentLogs(n).joinToString("\n")
            }

            else -> """{"ok":false,"error":"unknown path"}"""
        }

        val payload = body.toByteArray(Charsets.UTF_8)
        client.getOutputStream().apply {
            write(("HTTP/1.1 200 OK\r\nContent-Type: application/json; charset=utf-8\r\n"
                + "Content-Length: ${payload.size}\r\nConnection: close\r\n\r\n").toByteArray())
            write(payload)
            flush()
        }
    }

    /** 有意不关端口：监听与 Service 生命周期解耦，服务被回收也不影响 PC 端连接 */
    override fun onDestroy() {
        super.onDestroy()
    }

    companion object {
        const val PORT = 8777
        private const val TAG = "Crawler"
    }
}


/**
 * 进程内共享状态。无障碍服务、悬浮窗、控制端口同属一个进程，用单例互相传值；
 * PC 端通过 HTTP 读同一份状态。
 *
 * 日志用环形缓冲，只保留最近若干条 —— 长跑时不能让日志无限增长。
 */
object CrawlerState {

    @Volatile var phase: String = "空闲"
    @Volatile var side: String = ""
    @Volatile var collected: Int = 0
    @Volatile var running: Boolean = false
    @Volatile var lastError: String = ""

    private const val MAX_LOG = 300
    private val logs = java.util.ArrayDeque<String>()
    private val lock = Any()

    fun log(line: String) {
        val entry = "${java.text.SimpleDateFormat("HH:mm:ss", java.util.Locale.US)
            .format(java.util.Date())} $line"
        synchronized(lock) {
            logs.addLast(entry)
            while (logs.size > MAX_LOG) logs.removeFirst()
        }
    }

    fun recentLogs(n: Int): List<String> = synchronized(lock) { logs.toList().takeLast(n) }

    /** 给 PC 端的状态快照。JSON 手工拼，注意字符串要自己带引号并转义 */
    fun snapshot(): String = buildString {
        append('{')
        append("\"phase\":").append(quote(phase)).append(',')
        append("\"side\":").append(quote(side)).append(',')
        append("\"collected\":").append(collected).append(',')
        append("\"running\":").append(running).append(',')
        append("\"last_error\":").append(quote(lastError)).append(',')
        append("\"logs\":[")
        recentLogs(60).forEachIndexed { i, l ->
            if (i > 0) append(',')
            append(quote(l))
        }
        append("]}")
    }

    /** 注意：返回的字符串**自带外层引号**。曾经只转义不加引号，拼出过 `"side":,` 这种坏 JSON */
    fun quote(s: String?): String {
        if (s == null) return "null"
        val sb = StringBuilder("\"")
        for (c in s) when (c) {
            '"' -> sb.append("\\\"")
            '\\' -> sb.append("\\\\")
            '\n' -> sb.append("\\n")
            '\r' -> sb.append("\\r")
            '\t' -> sb.append("\\t")
            else -> if (c < ' ') sb.append("\\u%04x".format(c.code)) else sb.append(c)
        }
        return sb.append('"').toString()
    }
}

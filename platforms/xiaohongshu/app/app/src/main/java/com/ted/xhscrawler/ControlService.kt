package com.ted.xhscrawler

import android.app.Service
import android.content.Intent
import android.os.IBinder
import android.util.Log
import java.io.BufferedReader
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.URLDecoder
import java.util.concurrent.atomic.AtomicBoolean

/**
 * 电脑端 adb forward 进来的控制端口（只绑本机回环，由电脑侧 forward 暴露）。
 *
 *   GET  /status                 状态快照（含配置、进度、卡拍计数）
 *   GET  /health                 控制端口/无障碍是否在线
 *   GET  /start?keyword=ESP32|单片机&notes_per_keyword=3
 *   GET  /stop  /pause  /resume
 *   GET  /retry                  深链重开当前关键词的结果页
 *   GET  /skip-note              放弃当前笔记，回结果列表
 *   GET  /next-keyword           结束当前关键词，换下一个
 *   GET  /screen                 当前页节点树（由采集节拍产出）
 *   GET  /tail?n=80              最近日志
 *   GET  /knobs                  读配置；POST /knobs 写配置（key=value 文本）
 *   GET  /seeds                  写种子关键词；POST /seeds 每行一个
 *   POST /enqueue                插队追加关键词（每行一个或用 | 分隔）
 *
 * 与订单采集器（8777）、拼多多搜索采集（8778）端口不同，但都操作屏幕；
 * 启动前电脑端 monitor.py 会先探另外两个端口。
 */
class ControlService : Service() {

    private val listening = AtomicBoolean(false)
    private var server: ServerSocket? = null
    @Volatile private var stopRequested = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        ensureListening()
        return START_STICKY
    }

    @Synchronized
    private fun ensureListening() {
        if (!listening.compareAndSet(false, true)) return
        Thread {
            runCatching {
                server = ServerSocket().apply {
                    reuseAddress = true
                    bind(InetSocketAddress(PORT))
                }
                Log.i(CrawlerService.TAG, "控制端口已监听 $PORT")
                CrawlerState.log("控制端口已监听 $PORT")
                while (!stopRequested) {
                    val client = server?.accept() ?: break
                    // 半开连接（浏览器预连接、客户端超时退出）不能把单线程 accept 循环卡死。
                    runCatching {
                        client.use {
                            it.soTimeout = 5_000
                            handle(it)
                        }
                    }.onFailure { Log.e(CrawlerService.TAG, "处理请求失败", it) }
                }
            }.onFailure {
                if (!stopRequested) {
                    Log.e(CrawlerService.TAG, "控制端口失败", it)
                    CrawlerState.log("!! 控制端口失败 ${it.javaClass.simpleName}: ${it.message}")
                }
            }
            runCatching { server?.close() }
            server = null
            listening.set(false)
        }.apply { isDaemon = true }.start()
    }

    private fun handle(client: Socket) {
        val reader = BufferedReader(client.getInputStream().reader(Charsets.UTF_8))
        val requestLine = reader.readLine() ?: return
        val parts = requestLine.split(" ")
        if (parts.size < 2) return
        val method = parts[0].uppercase()
        val target = parts[1]
        val path = target.substringBefore("?")
        val params = parseQuery(target.substringAfter("?", ""))
        val body = if (method == "POST") readBody(reader) else ""
        val svc = CrawlerService.instance
        val text = when (path) {
            "/status" -> svc?.statusJson() ?: CrawlerState.snapshot(Config().toJson())
            "/health" -> Json.line(
                listOf(
                    "ok" to Json.bool(true),
                    "accessibility_alive" to Json.bool(CrawlerState.accessibilityAlive),
                    "service_attached" to Json.bool(svc != null),
                    "control_port" to Json.num(PORT)
                )
            )
            "/screen" -> svc?.requestScreenDump() ?: Json.line(
                listOf("ok" to Json.bool(false), "error" to Json.str("accessibility service not connected"))
            )
            "/tail" -> CrawlerState.recentLogs(params["n"]?.toIntOrNull() ?: 60).joinToString("\n")
            "/knobs" -> if (method == "POST") svc?.saveKnobs(body) ?: noService()
            else svc?.knobsJson() ?: Config().toJson()
            "/seeds" -> svc?.saveSeeds(body) ?: noService()
            "/enqueue" -> svc?.enqueue(body) ?: noService()
            "/start" -> svc?.startSearch(params) ?: noService()
            "/stop" -> {
                svc?.stop(params["reason"].orEmpty().ifEmpty { "电脑端停止" })
                Json.line(listOf("ok" to Json.bool(true), "phase" to Json.str(CrawlerState.phase)))
            }
            "/pause" -> {
                svc?.pause(); Json.line(listOf("ok" to Json.bool(true), "paused" to Json.bool(true)))
            }
            "/resume" -> {
                svc?.resume(); Json.line(listOf("ok" to Json.bool(true), "paused" to Json.bool(false)))
            }
            "/retry" -> svc?.retryCurrent()?.let { Json.line(listOf("ok" to Json.bool(it == "ok"), "message" to Json.str(it))) }
                ?: noService()
            "/skip-note" -> svc?.skipNote()?.let { Json.line(listOf("ok" to Json.bool(it == "ok"), "message" to Json.str(it))) }
                ?: noService()
            "/next-keyword" -> svc?.nextKeyword()?.let { Json.line(listOf("ok" to Json.bool(it == "ok"), "message" to Json.str(it))) }
                ?: noService()
            else -> Json.line(listOf("ok" to Json.bool(false), "error" to Json.str("unknown path $path")))
        }
        val payload = text.toByteArray(Charsets.UTF_8)
        client.getOutputStream().apply {
            write(
                ("HTTP/1.1 200 OK\r\nContent-Type: application/json; charset=utf-8\r\n" +
                    "Content-Length: ${payload.size}\r\nConnection: close\r\n\r\n").toByteArray()
            )
            write(payload)
            flush()
        }
    }

    private fun noService(): String =
        Json.line(listOf("ok" to Json.bool(false), "error" to Json.str("无障碍服务未连接")))

    private fun parseQuery(raw: String): Map<String, String> =
        raw.split('&').mapNotNull { pair ->
            if (pair.isBlank()) return@mapNotNull null
            val key = pair.substringBefore('=').ifEmpty { return@mapNotNull null }
            val value = pair.substringAfter('=', "")
            key to URLDecoder.decode(value, "UTF-8")
        }.toMap()

    private fun readBody(reader: BufferedReader): String {
        // 必须把请求头整段读完（到空行为止）再读正文，否则正文会从剩下的头字段开始读。
        var length = -1
        while (true) {
            val line = reader.readLine() ?: return ""
            if (line.isBlank()) break
            if (line.startsWith("Content-Length", ignoreCase = true)) {
                length = line.substringAfter(':').trim().toIntOrNull() ?: -1
            }
        }
        if (length <= 0 || length > 512 * 1024) return ""
        val buffer = CharArray(length)
        var read = 0
        while (read < length) {
            val step = reader.read(buffer, read, length - read)
            if (step < 0) break
            read += step
        }
        return String(buffer, 0, read)
    }

    override fun onDestroy() {
        stopRequested = true
        runCatching { server?.close() }
        server = null
        listening.set(false)
        super.onDestroy()
    }

    companion object { const val PORT = 8779 }
}

package com.ted.pddauto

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
 * 与订单采集器不同端口（8778 / 8777），两台服务可以共存；
 * 但两边都会操作拼多多页面，所以启动前控制端要先问一次对方是否在跑。
 *
 *   GET /status                     状态快照（含配置与关键词队列）
 *   GET /start?keyword=充电宝|手机支架&mode=full&max_products_per_keyword=3
 *   GET /stop  /pause  /resume
 *   GET /enqueue?keyword=...&source=manual&parent=...&depth=1
 *   GET /clear                      丢弃未开跑的扩展词
 *   GET /knobs                      读配置
 *   POST /knobs                     写配置（key=value 文本）
 *   POST /targets                   定向补采清单（一行一个标题片段）
 *   GET /screen                     当前页节点树（由采集节拍产出）
 *   GET /tail?n=80                  最近日志
 *   GET /queue                      关键词队列
 *   GET /overlay                    显示悬浮进度条；/overlay?off=1 收起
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

    /**
     * 监听线程退出时必须把 server 一起清掉，
     * 否则下次进来看到句柄还在就直接跳过，端口从此再也起不来（观测通道自己先挂）。
     */
    @Synchronized
    private fun ensureListening() {
        if (!listening.compareAndSet(false, true)) return
        Thread {
            runCatching {
                server = ServerSocket().apply {
                    reuseAddress = true
                    bind(InetSocketAddress(PORT))
                }
                Log.i(AutoService.TAG, "控制端口已监听 $PORT")
                AutoState.log("控制端口已监听 $PORT")
                while (!stopRequested) {
                    val client = server?.accept() ?: break
                    runCatching { client.use { handle(it) } }
                        .onFailure { Log.e(AutoService.TAG, "处理请求失败", it) }
                }
            }.onFailure {
                // 服务销毁时主动 close 会让 accept 抛 SocketException，那不是故障。
                if (!stopRequested) {
                    Log.e(AutoService.TAG, "控制端口失败", it)
                    AutoState.log("!! 控制端口失败 ${it.javaClass.simpleName}: ${it.message}")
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
        val svc = AutoService.instance
        val text = when (path) {
            "/status" -> svc?.statusJson() ?: AutoState.snapshot(Config().toJson(), "[]")
            "/health" -> Json.line(
                listOf(
                    "ok" to Json.bool(true),
                    "accessibility_alive" to Json.bool(AutoState.accessibilityAlive),
                    "service_attached" to Json.bool(svc != null),
                    "control_port" to Json.num(PORT)
                )
            )
            "/screen" -> requestDump()
            "/tail" -> AutoState.recentLogs(params["n"]?.toIntOrNull() ?: 60).joinToString("\n")
            "/queue" -> svc?.queueJson() ?: "[]"
            "/knobs" -> if (method == "POST") svc?.saveKnobs(body) ?: noService() else svc?.knobsJson() ?: Config().toJson()
            "/targets" -> if (method == "POST") svc?.saveTargets(body) ?: noService() else noService()
            "/start" -> svc?.startSearch(params) ?: noService()
            "/stop" -> {
                svc?.stopSearch(params["reason"].orEmpty().ifEmpty { "电脑端停止" })
                Json.line(listOf("ok" to Json.bool(true), "phase" to Json.str(AutoState.phase)))
            }
            "/pause" -> { svc?.pause(); Json.line(listOf("ok" to Json.bool(true))) }
            "/resume" -> { svc?.resume(); Json.line(listOf("ok" to Json.bool(true))) }
            "/enqueue" -> {
                val words = params["keyword"]?.split('|')?.filter { it.isNotBlank() }.orEmpty()
                svc?.enqueue(words, params["source"].orEmpty().ifEmpty { "manual" },
                    params["parent"].orEmpty(), params["depth"]?.toIntOrNull() ?: 1)
                    ?.let { Json.line(listOf("ok" to Json.bool(true), "result" to Json.str(it))) } ?: noService()
            }
            "/clear" -> svc?.clearQueue() ?: noService()
            "/overlay" -> {
                val intent = Intent(this, OverlayService::class.java)
                val shown = if (params["off"] == "1") {
                    stopService(intent)
                    "已收起"
                } else {
                    runCatching { startService(intent) }
                        .onFailure { AutoState.log("!! 悬浮条启动失败 ${it.message}") }
                    "已显示"
                }
                Json.line(listOf("ok" to Json.bool(true), "overlay" to Json.str(shown)))
            }
            "/order-crawler" -> probeOrderCrawler()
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

    /** 节点树由采集节拍产出，控制端只等结果，不去跨线程摸无障碍树。 */
    private fun requestDump(): String {
        val svc = AutoService.instance ?: return Json.line(
            listOf("ok" to Json.bool(false), "error" to Json.str("accessibility service not connected"))
        )
        return svc.requestScreenDump()
    }

    /** 订单采集器（com.ted.pinduoduocrawler）在同一台设备的 8777 上；它跑着就抢屏。 */
    private fun probeOrderCrawler(): String = runCatching {
        val result = java.net.URL("http://127.0.0.1:8777/status").let { url ->
            url.openConnection().apply { connectTimeout = 700; readTimeout = 700 }.getInputStream()
                .use { it.readBytes().toString(Charsets.UTF_8) }
        }
        val running = result.contains("\"running\":true")
        Json.line(
            listOf(
                "reachable" to Json.bool(true),
                "order_crawler_running" to Json.bool(running),
                "raw" to Json.str(result.take(600))
            )
        )
    }.getOrElse {
        Json.line(
            listOf(
                "reachable" to Json.bool(false),
                "order_crawler_running" to Json.bool(false),
                "error" to Json.str(it.javaClass.simpleName)
            )
        )
    }

    private fun parseQuery(raw: String): Map<String, String> =
        raw.split('&').mapNotNull { pair ->
            if (pair.isBlank()) return@mapNotNull null
            val key = pair.substringBefore('=').ifEmpty { return@mapNotNull null }
            val value = pair.substringAfter('=', "")
            key to URLDecoder.decode(value, "UTF-8")
        }.toMap()

    private fun readBody(reader: BufferedReader): String {
        val lengthLine = generateSequence { reader.readLine() }
            .takeWhile { it.isNotBlank() }
            .firstOrNull { it.startsWith("Content-Length", ignoreCase = true) }
        val length = lengthLine?.substringAfter(':')?.trim()?.toIntOrNull() ?: return ""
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

    companion object { const val PORT = 8778 }
}

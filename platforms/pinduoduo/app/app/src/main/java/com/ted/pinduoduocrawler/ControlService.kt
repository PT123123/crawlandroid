package com.ted.pinduoduocrawler

import android.app.Service
import android.content.Intent
import android.os.IBinder
import android.util.Log
import java.io.BufferedReader
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.atomic.AtomicBoolean

/**
 * 极简 HTTP 控制端，供电脑端通过 adb forward 远程监控与启停。
 *
 *   GET /status          -> CrawlerState.snapshot()  JSON
 *   GET /start           -> 启动爬取
 *   GET /stop            -> 停止爬取
 *   GET /tail?n=40       -> 最近日志（纯文本，便于 tail -f）
 *
 * 用法：adb forward tcp:8777 tcp:8777
 */
class ControlService : Service() {

    private val running = AtomicBoolean(false)
    private var server: ServerSocket? = null
    @Volatile private var stopRequested = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        ensureListening()
        return android.app.Service.START_STICKY
    }

    /**
     * 保证监听线程在跑。
     *
     * 幂等判据只用 `running` 一个变量——早先用「`server == null`」一起判断，
     * 结果线程正常退出时只复位了 `running`、没清 `server`，
     * 下次进来看到 `server != null` 就直接跳过，**端口从此再也起不来**。
     * 这种「观测通道自己挂掉」的问题极难发现（应用还活着，只是没人监听了）。
     */
    @Synchronized
    private fun ensureListening() {
        if (!running.compareAndSet(false, true)) return
        Thread {
            runCatching {
                server = ServerSocket().apply {
                    // 允许在 TIME_WAIT 期间重新绑定，避免「Address already in use」
                    reuseAddress = true
                    bind(java.net.InetSocketAddress(PORT))
                }
                Log.i("PddCrawler", "控制端口已监听 $PORT")
                CrawlerState.log("控制端口已监听 $PORT")
                while (!stopRequested) {
                    val client = server?.accept() ?: break
                    runCatching { client.use { handle(it) } }
                        .onFailure { Log.e("PddCrawler", "处理请求失败", it) }
                }
            }.onFailure {
                Log.e("PddCrawler", "控制端口失败", it)
                CrawlerState.log("!! 控制端口失败: ${it.javaClass.simpleName}: ${it.message}")
            }
            // 线程退出：两个字段一起复位，保证下次能重新监听
            runCatching { server?.close() }
            server = null
            running.set(false)
        }.apply { isDaemon = true }.start()
    }

    override fun onCreate() {
        super.onCreate()
        Log.i("PddCrawler", "ControlService.onCreate")
        // 不调用 startForeground：普通服务不适用（见 CrawlerService.launchSupportServices）
        // 端口监听放在 onStartCommand，保证每次被拉起都能恢复监听
    }

    private fun handle(client: Socket) {
        val reader = BufferedReader(client.getInputStream().reader(Charsets.UTF_8))
        val request = reader.readLine() ?: return
        val path = request.split(" ").getOrNull(1)?.substringBefore("?") ?: "/"
        val query = request.split(" ").getOrNull(1)?.substringAfter("?", "") ?: ""

        val body = when {
            path == "/status" -> CrawlerState.snapshot()
            path == "/screen" -> CrawlerService.instance?.dumpScreen()
                ?: "{\"error\":\"accessibility service not connected\"}"
            path == "/start" -> {
                val svc = CrawlerService.instance
                if (svc == null) "{\"ok\":false,\"error\":\"accessibility service not connected\"}"
                else { svc.start(repair = query.split("&").any { it == "mode=repair" }); "{\"ok\":true}" }
            }
            path == "/stop" -> { CrawlerService.instance?.stop(); "{\"ok\":true}" }
            path == "/tail" -> {
                val n = query.split("&").firstOrNull { it.startsWith("n=") }
                    ?.removePrefix("n=")?.toIntOrNull() ?: 40
                CrawlerState.recentLogs(n).joinToString("\n")
            }
            else -> "{\"ok\":false,\"error\":\"unknown path\"}"
        }

        val payload = body.toByteArray(Charsets.UTF_8)
        client.getOutputStream().apply {
            write(("HTTP/1.1 200 OK\r\nContent-Type: application/json; charset=utf-8\r\n"
                + "Content-Length: ${payload.size}\r\nConnection: close\r\n\r\n").toByteArray())
            write(payload)
            flush()
        }
    }

    override fun onDestroy() {
        // 必须把 running 复位：服务被系统回收后重建时，
        // compareAndSet(false, true) 若因为旧实例留下 running=true 而失败，
        // 新实例就永远不会重新 bind 端口 —— 表现为**端口静默失效、电脑端连不上**，
        // 排查时极容易被误判成手机掉线或应用崩溃。
        stopRequested = true
        runCatching { server?.close() }
        server = null
        running.set(false)
        super.onDestroy()
    }

    companion object { const val PORT = 8777 }
}

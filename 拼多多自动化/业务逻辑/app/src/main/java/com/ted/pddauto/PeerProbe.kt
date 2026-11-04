package com.ted.pddauto

/**
 * 同机邻居探测：拼多多订单采集器（com.ted.pinduoduocrawler）在自己的 8777 上开着控制口。
 *
 * 两个采集器都要动拼多多的页面，同时跑只会互相踩；这里只读它的状态，不写不改。
 */
object PeerProbe {
    private const val ORDER_PORT = 8777

    fun orderCrawlerStatus(timeoutMs: Int = 700): Pair<Boolean, String> = runCatching {
        val connection = java.net.URL("http://127.0.0.1:$ORDER_PORT/status").openConnection()
        connection.connectTimeout = timeoutMs
        connection.readTimeout = timeoutMs
        val body = connection.getInputStream().use { it.readBytes().toString(Charsets.UTF_8) }
        true to body
    }.getOrElse { false to it.javaClass.simpleName }

    fun orderCrawlerRunning(): Boolean {
        val (reachable, body) = orderCrawlerStatus()
        return reachable && Regex("\"running\"\\s*:\\s*true").containsMatchIn(body)
    }
}

package com.ted.pddauto

import java.util.ArrayDeque
import java.util.Locale

/**
 * 进程内共享状态：无障碍服务、悬浮条、HTTP 控制端读同一份数据。
 *
 * 所有字段都是 @Volatile 的标量或字符串快照，读取端不加锁也不做 I/O，
 * 这样控制端轮询永远不会拖慢采集节拍。
 */
object AutoState {
    @Volatile var phase: String = "空闲"
    @Volatile var keyword: String = ""
    @Volatile var running: Boolean = false
    @Volatile var paused: Boolean = false
    @Volatile var accessibilityAlive: Boolean = false
    @Volatile var lastError: String = ""
    @Volatile var session: String = ""
    @Volatile var outDir: String = ""

    @Volatile var listScreens: Int = 0
    @Volatile var cardsSeen: Int = 0
    @Volatile var cardsPassed: Int = 0
    @Volatile var detailsDone: Int = 0
    @Volatile var keywordsDone: Int = 0
    @Volatile var keywordsPending: Int = 0
    @Volatile var expansionsFound: Int = 0
    @Volatile var writeQueueBacklog: Int = 0
    @Volatile var startedAtMs: Long = 0L
    @Volatile var runtimeLimitMin: Int = 0

    /** 控制端要屏幕快照时只置位，遍历仍由主线程节拍完成。 */
    @Volatile var dumpRequested: Boolean = false
    @Volatile var dumpResult: String = ""

    private const val MAX_LOG = 400
    private val logs = ArrayDeque<String>()
    private val lock = Any()

    fun log(line: String) {
        val entry = "${java.text.SimpleDateFormat("HH:mm:ss", Locale.US).format(java.util.Date())} $line"
        synchronized(lock) {
            logs.addLast(entry)
            while (logs.size > MAX_LOG) logs.removeFirst()
        }
    }

    fun recentLogs(n: Int): List<String> = synchronized(lock) { logs.toList().takeLast(n) }

    fun elapsedMinutes(): Int =
        if (startedAtMs == 0L) 0 else ((System.currentTimeMillis() - startedAtMs) / 60000L).toInt()

    /** 到封顶时间还剩几分钟；没设上限返回 -1，悬浮条就不显示这一段。 */
    fun minutesLeft(): Int =
        if (startedAtMs == 0L || runtimeLimitMin <= 0) -1 else (runtimeLimitMin - elapsedMinutes()).coerceAtLeast(0)

    /** 词完成度按「已采完 + 待采 + 正在采这一个」算分母。 */
    fun keywordTotal(): Int = keywordsDone + keywordsPending + if (running) 1 else 0

    fun keywordPercent(): Int {
        val total = keywordTotal()
        return if (total == 0) 0 else keywordsDone * 100 / total
    }

    fun snapshot(configJson: String, queueJson: String): String = Json.line(
        listOf(
            "phase" to Json.str(phase),
            "keyword" to Json.str(keyword),
            "running" to Json.bool(running),
            "paused" to Json.bool(paused),
            "accessibility_alive" to Json.bool(accessibilityAlive),
            "last_error" to Json.str(lastError),
            "session" to Json.str(session),
            "out_dir" to Json.str(outDir),
            "list_screens_dumped" to Json.num(listScreens),
            "cards_seen" to Json.num(cardsSeen),
            "cards_passed_screening" to Json.num(cardsPassed),
            "details_done" to Json.num(detailsDone),
            "keywords_done" to Json.num(keywordsDone),
            "keywords_pending" to Json.num(keywordsPending),
            "expansion_keywords_found" to Json.num(expansionsFound),
            "writer_backlog_lines" to Json.num(writeQueueBacklog),
            "elapsed_minutes" to Json.num(elapsedMinutes()),
            "minutes_left" to Json.num(minutesLeft()),
            "keywords_total" to Json.num(keywordTotal()),
            "keyword_percent" to Json.num(keywordPercent()),
            "config" to configJson,
            "queue" to queueJson,
            "logs" to Json.array(recentLogs(40))
        )
    )
}

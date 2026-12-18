package com.ted.xhscrawler

import java.util.ArrayDeque
import java.util.Locale

/**
 * 进程内共享状态：无障碍服务、悬浮条、HTTP 控制端读同一份数据。
 *
 * 所有字段都是 @Volatile 的标量或字符串快照，读取端不加锁也不做 I/O，
 * 这样控制端轮询永远不会拖慢采集节拍。
 *
 * `progressAt` / `stuckBeats` 是给电脑端 monitor.py 判断「流程是否卡住」用的：
 * 任何一次有效进展都会刷新 progressAt；同一个阶段连续多少拍没有进展记在 stuckBeats。
 */
object CrawlerState {
    @Volatile var phase: String = "空闲"
    /** 稳定的阶段名（不含计数），电脑端拿它判断「同一个阶段停了多久」。 */
    @Volatile var phaseKey: String = "IDLE"
    @Volatile var keyword: String = ""
    @Volatile var noteTitle: String = ""
    @Volatile var running: Boolean = false
    @Volatile var paused: Boolean = false
    @Volatile var accessibilityAlive: Boolean = false
    @Volatile var lastError: String = ""
    @Volatile var session: String = ""
    @Volatile var outDir: String = ""
    /** 前台是不是小红书；电脑端看到 false 就知道有人把 App 切走了。 */
    @Volatile var foreground: Boolean = false
    @Volatile var progressAt: Long = 0L
    @Volatile var stuckBeats: Int = 0

    @Volatile var notesDone: Int = 0
    @Volatile var notesTarget: Int = 0
    @Volatile var cardsSeen: Int = 0
    @Volatile var listScreens: Int = 0
    @Volatile var commentsCollected: Int = 0
    @Volatile var commentsExpected: Int = 0
    @Volatile var commentScreens: Int = 0
    @Volatile var repliesExpanded: Int = 0
    @Volatile var notesWithoutComments: Int = 0
    @Volatile var notesIncomplete: Int = 0
    @Volatile var keywordsDone: Int = 0
    @Volatile var keywordsPending: Int = 0
    @Volatile var writeQueueBacklog: Int = 0
    @Volatile var startedAtMs: Long = 0L
    @Volatile var runtimeLimitMin: Int = 0

    /** 控制端要屏幕快照时只置位，遍历仍由主线程节拍完成。 */
    @Volatile var dumpRequested: Boolean = false
    @Volatile var dumpResult: String = ""

    private const val MAX_LOG = 300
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

    fun minutesLeft(): Int =
        if (startedAtMs == 0L || runtimeLimitMin <= 0) -1 else (runtimeLimitMin - elapsedMinutes()).coerceAtLeast(0)

    fun markProgress() {
        progressAt = System.currentTimeMillis()
        stuckBeats = 0
    }

    fun markStuck() {
        stuckBeats++
    }

    fun keywordPercent(): Int =
        if (notesTarget <= 0) 0 else (notesDone * 100 / notesTarget).coerceIn(0, 100)

    fun snapshot(configJson: String): String = Json.line(
        listOf(
            "phase" to Json.str(phase),
            "phase_key" to Json.str(phaseKey),
            "keyword" to Json.str(keyword),
            "note_title" to Json.str(noteTitle),
            "running" to Json.bool(running),
            "paused" to Json.bool(paused),
            "accessibility_alive" to Json.bool(accessibilityAlive),
            "foreground" to Json.bool(foreground),
            "last_error" to Json.str(lastError),
            "session" to Json.str(session),
            "out_dir" to Json.str(outDir),
            "progress_at" to Json.num(progressAt),
            "stuck_beats" to Json.num(stuckBeats),
            "notes_done" to Json.num(notesDone),
            "notes_target" to Json.num(notesTarget),
            "note_percent" to Json.num(keywordPercent()),
            "cards_seen" to Json.num(cardsSeen),
            "list_screens" to Json.num(listScreens),
            "comments_collected" to Json.num(commentsCollected),
            "comments_expected" to Json.num(commentsExpected),
            "comment_screens" to Json.num(commentScreens),
            "replies_expanded" to Json.num(repliesExpanded),
            "notes_without_comments" to Json.num(notesWithoutComments),
            "notes_incomplete" to Json.num(notesIncomplete),
            "keywords_done" to Json.num(keywordsDone),
            "keywords_pending" to Json.num(keywordsPending),
            "writer_backlog_lines" to Json.num(writeQueueBacklog),
            "elapsed_minutes" to Json.num(elapsedMinutes()),
            "minutes_left" to Json.num(minutesLeft()),
            "config" to configJson,
            "logs" to Json.array(recentLogs(20))
        )
    )
}

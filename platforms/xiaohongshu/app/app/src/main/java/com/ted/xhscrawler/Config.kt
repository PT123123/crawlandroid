package com.ted.xhscrawler

import java.io.File

/**
 * 采集参数（旋钮）。设备侧只保留一份纯文本 `key=value`，
 * 电脑端读同一份文件即可复现本轮配置。
 */
data class Config(
    /** 每个关键词最多采几篇笔记。 */
    val notesPerKeyword: Int = 20,
    /** 结果页最多滚几屏找新笔记；到顶就换关键词。 */
    val listMaxScreens: Int = 12,
    /** 结果页一次滚多少（占列表高度比例）。两列瀑布流 0.55 屏留足重叠。 */
    val listScrollRatio: Double = 0.55,
    val listScrollMs: Long = 700,
    /** 每篇笔记最多收多少条评论（含二级回复）。 */
    val commentsPerNote: Int = 100,
    /** 评论页最多滚几屏；到底或不再增长会提前结束。 */
    val commentMaxScreens: Int = 20,
    /** 评论页一次滚多少（占评论容器高度比例）。 */
    val commentScrollRatio: Double = 0.60,
    /** 评论页停放次数：连续几屏没有新评论也没可展开的回复就算到底。 */
    val commentStagnantScreens: Int = 3,
    /** 是否展开「展开 N 条回复」。 */
    val expandReplies: Boolean = true,
    /** 是否进评论区；关掉就只采笔记正文。 */
    val openComments: Boolean = true,
    /** 滚完到开读之间至少等几拍，新条目要一两拍才绑定文字。 */
    val settleBeats: Int = 3,
    /** 结果页排序：综合 / 最新 / 真实测评，空=不改。 */
    val sortBy: String = "",
    val maxRuntimeMinutes: Int = 180,
    val pollIntervalMs: Long = 550,
    val startPaused: Boolean = false
) {
    fun toJson(): String = Json.line(
        listOf(
            "notes_per_keyword" to Json.num(notesPerKeyword),
            "list_max_screens" to Json.num(listMaxScreens),
            "list_scroll_ratio" to Json.num(listScrollRatio),
            "list_scroll_ms" to Json.num(listScrollMs),
            "comments_per_note" to Json.num(commentsPerNote),
            "comment_max_screens" to Json.num(commentMaxScreens),
            "comment_scroll_ratio" to Json.num(commentScrollRatio),
            "comment_stagnant_screens" to Json.num(commentStagnantScreens),
            "expand_replies" to Json.bool(expandReplies),
            "open_comments" to Json.bool(openComments),
            "settle_beats" to Json.num(settleBeats),
            "sort_by" to Json.str(sortBy),
            "max_runtime_minutes" to Json.num(maxRuntimeMinutes),
            "poll_interval_ms" to Json.num(pollIntervalMs),
            "start_paused" to Json.bool(startPaused)
        )
    )

    fun toProperties(): String = buildString {
        appendLine("notes_per_keyword=$notesPerKeyword")
        appendLine("list_max_screens=$listMaxScreens")
        appendLine("list_scroll_ratio=$listScrollRatio")
        appendLine("list_scroll_ms=$listScrollMs")
        appendLine("comments_per_note=$commentsPerNote")
        appendLine("comment_max_screens=$commentMaxScreens")
        appendLine("comment_scroll_ratio=$commentScrollRatio")
        appendLine("comment_stagnant_screens=$commentStagnantScreens")
        appendLine("expand_replies=$expandReplies")
        appendLine("open_comments=$openComments")
        appendLine("settle_beats=$settleBeats")
        appendLine("sort_by=$sortBy")
        appendLine("max_runtime_minutes=$maxRuntimeMinutes")
        appendLine("poll_interval_ms=$pollIntervalMs")
    }

    fun applied(params: Map<String, String>): Config {
        var next = this
        fun str(key: String): String? = params[key]?.takeIf { it.isNotEmpty() }
        fun int(key: String): Int? = str(key)?.toIntOrNull()
        fun dbl(key: String): Double? = str(key)?.toDoubleOrNull()
        fun bool(key: String): Boolean? = str(key)?.let { it == "1" || it.equals("true", true) }
        int("notes_per_keyword")?.let { next = next.copy(notesPerKeyword = it.coerceIn(1, 200)) }
        int("list_max_screens")?.let { next = next.copy(listMaxScreens = it.coerceIn(1, 80)) }
        dbl("list_scroll_ratio")?.let { next = next.copy(listScrollRatio = it.coerceIn(0.20, 0.90)) }
        int("list_scroll_ms")?.let { next = next.copy(listScrollMs = it.coerceIn(300, 1600).toLong()) }
        int("comments_per_note")?.let { next = next.copy(commentsPerNote = it.coerceIn(0, 500)) }
        int("comment_max_screens")?.let { next = next.copy(commentMaxScreens = it.coerceIn(1, 80)) }
        dbl("comment_scroll_ratio")?.let { next = next.copy(commentScrollRatio = it.coerceIn(0.20, 0.90)) }
        int("comment_stagnant_screens")?.let { next = next.copy(commentStagnantScreens = it.coerceIn(1, 10)) }
        bool("expand_replies")?.let { next = next.copy(expandReplies = it) }
        bool("open_comments")?.let { next = next.copy(openComments = it) }
        int("settle_beats")?.let { next = next.copy(settleBeats = it.coerceIn(1, 12)) }
        str("sort_by")?.let { next = next.copy(sortBy = it) }
        int("max_runtime_minutes")?.let { next = next.copy(maxRuntimeMinutes = it.coerceIn(1, 720)) }
        int("poll_interval_ms")?.let { next = next.copy(pollIntervalMs = it.toLong()) }
        bool("start_paused")?.let { next = next.copy(startPaused = it) }
        return next
    }

    companion object {
        fun load(file: File): Config {
            if (!file.exists()) return Config()
            val params = LinkedHashMap<String, String>()
            runCatching {
                file.readLines(Charsets.UTF_8).forEach { raw ->
                    val line = raw.trim()
                    if (line.isEmpty() || line.startsWith("#")) return@forEach
                    val cut = line.indexOf('=')
                    if (cut > 0) params[line.substring(0, cut).trim()] = line.substring(cut + 1).trim()
                }
            }
            return Config().applied(params)
        }
    }
}

/** 小红书里会用到的固定文案。 */
object Words {
    const val AD = "广告"
    val SORT_TABS = listOf("综合", "可购买", "最新", "真实测评")
    val RISK_MARKERS = listOf("安全验证", "拖动滑块", "请完成验证", "网络异常", "登录后查看", "你访问的页面不见了")
    val COMMENT_HEADER = Regex("共\\s*([0-9]+)\\s*条评论")
    val EXPAND_REPLY = Regex("展开\\s*([0-9]+)\\s*条回复")
    /** 评论元信息：`05-28 湖南 回复` / `昨天 12:30 广东 回复` / `回复了 ...`。 */
    val COMMENT_META = Regex("^.{0,24}?\\s*回复$")
    /** 评论区里长得像评论但不是评论的固定文案：输入框占位、作者互动标记。 */
    val COMMENT_NOISE = setOf("说点什么...", "说点什么", "作者赞过", "作者置顶", "置顶")
}

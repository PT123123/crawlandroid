package com.ted.pddauto

import java.io.File

/**
 * 采集参数（旋钮）。设备侧只保留一份纯文本 `key=value`，
 * 免掉 JSON 解析器；电脑端读同一份文件即可复现本轮配置。
 */
data class Config(
    val mode: String = "full",              // full / expand / focus
    val sortBy: String = "",               // 综合 / 销量 / 价格 / 品牌，空=不改排序
    val maxProductsPerKeyword: Int = 5,
    val detailMaxScreens: Int = 8,
    val listMaxScreens: Int = 24,
    /** 结果页一次滚多少（占列表容器高度的比例）。0.35 ≈ 两列瀑布流走一行，留 65% 重叠。 */
    val listScrollRatio: Double = 0.35,
    /** 慢拖时长：松手时速度接近零，不留惯性。 */
    val listScrollMs: Long = 700,
    /** 滚完到开读之间至少等几拍；新条目要一两拍才绑定出文字。 */
    val listSettleBeats: Int = 3,
    val priceMin: Double = 0.0,
    val priceMax: Double = 9999999.0,
    val minTotalSales: Int = 0,
    val skipAd: Boolean = true,
    val mustContain: List<String> = emptyList(),
    val excludeAny: List<String> = emptyList(),
    val expansionEnabled: Boolean = true,
    /** 入口页的「最近搜索 / 搜索发现」：那是这台设备的历史和平台热搜，跟本轮关键词无关。 */
    val expansionHistory: Boolean = false,
    val expansionMaxDepth: Int = 2,
    val expansionMaxPerSource: Int = 6,
    val expansionMaxQueue: Int = 200,
    val maxRuntimeMinutes: Int = 120,
    val pollIntervalMs: Long = 550,
    val startPaused: Boolean = false
) {
    fun toJson(): String = Json.line(
        listOf(
            "mode" to Json.str(mode),
            "sort_by" to Json.str(sortBy),
            "max_products_per_keyword" to Json.num(maxProductsPerKeyword),
            "detail_max_screens" to Json.num(detailMaxScreens),
            "list_max_screens" to Json.num(listMaxScreens),
            "list_scroll_ratio" to Json.num(listScrollRatio),
            "list_scroll_ms" to Json.num(listScrollMs.toInt()),
            "list_settle_beats" to Json.num(listSettleBeats),
            "price_min" to Json.num(priceMin),
            "price_max" to Json.num(priceMax),
            "min_total_sales" to Json.num(minTotalSales),
            "skip_ad" to Json.bool(skipAd),
            "must_contain" to Json.array(mustContain),
            "exclude_any" to Json.array(excludeAny),
            "expansion_enabled" to Json.bool(expansionEnabled),
            "expansion_history" to Json.bool(expansionHistory),
            "expansion_max_depth" to Json.num(expansionMaxDepth),
            "expansion_max_per_source" to Json.num(expansionMaxPerSource),
            "expansion_max_queue" to Json.num(expansionMaxQueue),
            "max_runtime_minutes" to Json.num(maxRuntimeMinutes),
            "poll_interval_ms" to Json.num(pollIntervalMs.toInt()),
            "start_paused" to Json.bool(startPaused)
        )
    )

    fun toProperties(): String = buildString {
        appendLine("mode=$mode")
        appendLine("sort_by=$sortBy")
        appendLine("max_products_per_keyword=$maxProductsPerKeyword")
        appendLine("detail_max_screens=$detailMaxScreens")
        appendLine("list_max_screens=$listMaxScreens")
        appendLine("list_scroll_ratio=$listScrollRatio")
        appendLine("list_scroll_ms=$listScrollMs")
        appendLine("list_settle_beats=$listSettleBeats")
        appendLine("price_min=$priceMin")
        appendLine("price_max=$priceMax")
        appendLine("min_total_sales=$minTotalSales")
        appendLine("skip_ad=$skipAd")
        appendLine("must_contain=${mustContain.joinToString("|")}")
        appendLine("exclude_any=${excludeAny.joinToString("|")}")
        appendLine("expansion_enabled=$expansionEnabled")
        appendLine("expansion_history=$expansionHistory")
        appendLine("expansion_max_depth=$expansionMaxDepth")
        appendLine("expansion_max_per_source=$expansionMaxPerSource")
        appendLine("expansion_max_queue=$expansionMaxQueue")
        appendLine("max_runtime_minutes=$maxRuntimeMinutes")
        appendLine("poll_interval_ms=$pollIntervalMs")
    }

    fun applied(params: Map<String, String>): Config {
        var next = this
        fun str(key: String): String? = params[key]?.takeIf { it.isNotEmpty() }
        fun int(key: String): Int? = str(key)?.toIntOrNull()
        fun dbl(key: String): Double? = str(key)?.toDoubleOrNull()
        fun bool(key: String): Boolean? = str(key)?.let { it == "1" || it.equals("true", true) }
        fun list(key: String): List<String>? =
            params[key]?.split('|')?.map { it.trim() }?.filter { it.isNotEmpty() }
        str("mode")?.let { if (it in setOf("full", "expand", "focus")) next = next.copy(mode = it) }
        str("sort_by")?.let { next = next.copy(sortBy = it) }
        int("max_products_per_keyword")?.let { next = next.copy(maxProductsPerKeyword = it) }
        int("detail_max_screens")?.let { next = next.copy(detailMaxScreens = it) }
        int("list_max_screens")?.let { next = next.copy(listMaxScreens = it) }
        dbl("list_scroll_ratio")?.let { next = next.copy(listScrollRatio = it.coerceIn(0.12, 0.60)) }
        int("list_scroll_ms")?.let { next = next.copy(listScrollMs = it.coerceIn(300, 1600).toLong()) }
        int("list_settle_beats")?.let { next = next.copy(listSettleBeats = it.coerceIn(1, 12)) }
        dbl("price_min")?.let { next = next.copy(priceMin = it) }
        dbl("price_max")?.let { next = next.copy(priceMax = it) }
        int("min_total_sales")?.let { next = next.copy(minTotalSales = it) }
        bool("skip_ad")?.let { next = next.copy(skipAd = it) }
        list("must_contain")?.let { next = next.copy(mustContain = it) }
        list("exclude_any")?.let { next = next.copy(excludeAny = it) }
        bool("expansion_enabled")?.let { next = next.copy(expansionEnabled = it) }
        bool("expansion_history")?.let { next = next.copy(expansionHistory = it) }
        int("expansion_max_depth")?.let { next = next.copy(expansionMaxDepth = it) }
        int("expansion_max_per_source")?.let { next = next.copy(expansionMaxPerSource = it) }
        int("expansion_max_queue")?.let { next = next.copy(expansionMaxQueue = it) }
        int("max_runtime_minutes")?.let { next = next.copy(maxRuntimeMinutes = it) }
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

/** 采集流程里用到的字符串常量。 */
object Words {
    const val AD = "广告"
    val SORT_TABS = listOf("综合", "销量", "价格", "品牌", "筛选")
    val ENTRY_LABELS = setOf("最近搜索", "历史搜索", "搜索发现", "更多", "近期热搜", "热搜榜")
    val RISK_MARKERS = listOf("安全验证", "拖动滑块", "验证码", "登录才能继续", "访问验证")
    val DETAIL_CTA = listOf("立即拼单", "去拼单", "马上抢", "发起拼单", "立即参与万人团", "加入购物车")
}

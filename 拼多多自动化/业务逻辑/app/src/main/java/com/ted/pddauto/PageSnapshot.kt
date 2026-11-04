package com.ted.pddauto

import android.graphics.Rect
import android.view.accessibility.AccessibilityNodeInfo

enum class PageKind { LIST, ENTRY, DETAIL, OTHER }

/** 卡片最下面那一行（价 + 销量）被列表底缘裁掉时往下多读多少像素。 */
private const val PRICE_ROW_SLACK = 480

/**
 * 一次遍历得到的页面快照。
 *
 * 节拍里每个周期只走一次树，判定、卡片、联想词、原始 dump 都复用这份扁平结果；
 * 保留父下标是因为拼多多把「下拉联想」画在「最近搜索 / 搜索发现」正上方，
 * bounds 完全重叠，只有靠祖先链才能把它们分开。
 */
data class Flat(
    val node: AccessibilityNodeInfo,
    val index: Int,
    val parent: Int,
    val cls: String,
    val text: String,
    val desc: String,
    val rid: String,
    val rect: Rect,
    val clickable: Boolean,
    val scrollable: Boolean
) {
    val readable: String get() = text.ifEmpty { desc }
}

class PageSnapshot private constructor(
    val packageName: String,
    val activity: String,
    val width: Int,
    val height: Int,
    val flat: List<Flat>,
    childrenOf: Map<Int, List<Int>>
) {
    private val children: Map<Int, List<Int>> = childrenOf
    private val bareNumber = Regex("^[¥￥]?([0-9]+(?:\\.[0-9]{1,2})?)元?$")
    val allTexts: List<String> = flat.flatMap { listOf(it.text, it.desc) }.filter { it.isNotEmpty() }
    val visibleText: String = allTexts.joinToString("\n")

    fun flatAt(index: Int): Flat? = flat.getOrNull(index)

    fun descendantsOf(rootIndex: Int): List<Flat> {
        if (rootIndex < 0 || rootIndex >= flat.size) return emptyList()
        val out = ArrayList<Flat>()
        val stack = ArrayDeque<Int>()
        stack.addLast(rootIndex)
        while (stack.isNotEmpty()) {
            val current = stack.removeLast()
            flatAt(current)?.let(out::add)
            children[current]?.forEach(stack::addLast)
        }
        return out
    }

    fun ancestorsOf(index: Int): List<Int> {
        val chain = ArrayList<Int>()
        var cursor = flatAt(index)?.parent ?: return chain
        var guard = 0
        while (cursor >= 0 && cursor < flat.size && guard++ < 64) {
            chain.add(cursor)
            cursor = flatAt(cursor)?.parent ?: break
        }
        return chain
    }

    /** 文本节点所在的可点击容器；拼多多常把可点击位放在外层 FrameLayout。 */
    fun clickableSelfOrAncestor(start: Flat, minHeight: Int = 120): Flat? {
        var current: Flat? = start
        for (step in 0 until 8) {
            val candidate = current ?: return null
            if (candidate.clickable && candidate.rect.height() >= minHeight) return candidate
            current = flatAt(candidate.parent)
        }
        return null
    }

    private fun firstByText(marker: String): Flat? = flat.firstOrNull { it.readable == marker }

    fun findByRid(suffix: String): List<Flat> = flat.filter { it.rid == suffix }

    // ---- 页面判定 ----
    val isSearchResult: Boolean
        get() {
            val titles = findByRid("tv_title").count { it.rect.height() in 20..140 }
            val tabs = Words.SORT_TABS.count { tab -> allTexts.any { it == tab } }
            return titles >= 2 && (tabs >= 2 || allTexts.any { it == Words.AD })
        }

    val isSearchEntry: Boolean
        get() = flat.any { it.cls.contains("EditText") } &&
            (allTexts.any { it == "搜索" } || allTexts.any { it == "搜索发现" })

    val isDetail: Boolean
        get() {
            val cta = Words.DETAIL_CTA.any { call -> allTexts.any { it.contains(call) } }
            val section = allTexts.any { it == "顶部工具栏" } || allTexts.any { it == "商品详情" }
            val pager = Regex("[0-9]+/[0-9]+").containsMatchIn(visibleText)
            return cta && (section || pager)
        }

    val riskBlocked: String?
        get() = Words.RISK_MARKERS.firstOrNull { marker -> allTexts.any { it.contains(marker) } }

    fun pageKind(): PageKind = when {
        isSearchResult -> PageKind.LIST
        isDetail -> PageKind.DETAIL
        isSearchEntry -> PageKind.ENTRY
        else -> PageKind.OTHER
    }

    // ---- 结果页卡片 ----
    private fun verticalScroller(): Flat? =
        flat.filter { it.scrollable && !it.cls.contains("HorizontalScrollView") && it.rect.height() > 900 }
            .maxByOrNull { it.rect.width().toLong() * it.rect.height().toLong() }

    fun listContainer(): Flat? {
        val scroller = verticalScroller() ?: return null
        return if (findByRid("tv_title").size >= 2) scroller else null
    }

    private data class Region(val handle: Flat?, val rect: Rect)

    fun cards(): List<ListCard> {
        val container = listContainer() ?: return emptyList()
        val direct = children[container.index].orEmpty().mapNotNull(::flatAt)
            .filter { it.rect.height() > 400 }
        val regions = if (direct.isNotEmpty()) {
            direct.map { Region(it, it.rect) }
        } else {
            // 版本差异：卡片不是列表容器直接子节点时，按标题行纵向切带。
            // 必须分列切：两列瀑布流里右列的标题往往比左列那张的价行还高，
            // 不分列的话本卡的带子在价行之前就被邻列标题截断，读成无价。
            val half = (container.rect.left + container.rect.right) / 2
            val titles = findByRid("tv_title").filter { it.rect.width() > 0 }
            listOf(true, false).flatMap { isLeftColumn ->
                val column = titles
                    .filter { if (isLeftColumn) it.rect.left < half else it.rect.left >= half }
                    .sortedBy { it.rect.top }
                column.mapIndexed { index, title ->
                    // 列内最后一张卡的价行常压在列表底缘之下十几到两百像素
                    // （实机见过容器底 2530、标题 top=2289、价行 top=2583）。
                    // 无障碍树照样报得出那一格，截在底缘就等于每张卡最下面那行读成无价。
                    val bottom = column.getOrNull(index + 1)?.rect?.top?.minus(8)
                        ?: container.rect.bottom + PRICE_ROW_SLACK
                    val left = if (isLeftColumn) container.rect.left else half
                    val right = if (isLeftColumn) half else container.rect.right
                    Region(null, Rect(left, title.rect.top - 60, right, bottom))
                }
            }
        }
        val out = ArrayList<ListCard>()
        for (region in regions) {
            if (region.rect.height() < 300) continue
            // RecyclerView 会把还没进屏的条目也报进树里（坐标在屏幕外），
            // 这种卡点不到，进队列只会让回找白滚十几轮。
            if (region.rect.top >= height || region.rect.bottom <= 0) continue
            val scope = region.handle?.let { handle ->
                // 卡片贴着列表底缘时父 rect 的 bottom 被裁短，标题和价行的 top 反而更大：
                // 实机见过父 bottom=2530、价行 top=2796。照父 rect 硬截就把价行挡在卡外，
                // 读成无价，价格下限对这张卡形同不存在。
                // 只放宽子树这一支（子节点必属本卡，不会串到隔壁卡）。
                val slack = if (region.rect.bottom >= container.rect.bottom - 40) PRICE_ROW_SLACK else 0
                descendantsOf(handle.index).filter {
                    it.rect.bottom > region.rect.top && it.rect.top < region.rect.bottom + slack
                }
            } ?: flat.filter { it.rect.top >= region.rect.top && it.rect.top < region.rect.bottom }
            buildCard(region, scope)?.let(out::add)
        }
        return out.sortedWith(compareBy({ it.rect.top }, { it.rect.left }))
    }

    private fun buildCard(region: Region, scope: List<Flat>): ListCard? {
        val titleNode = scope.firstOrNull { it.rid == "tv_title" } ?: return null
        val shortTitle = titleNode.text.ifEmpty { titleNode.desc }
        val fullTitle = titleNode.desc.ifEmpty { shortTitle }
        if (fullTitle.isBlank()) return null
        val priceText = cardPriceText(scope)
        val titleBottom = titleNode.rect.bottom
        val priceTop = priceYenNode(scope)?.rect?.top ?: (titleBottom + 220)
        val tags = scope.asSequence()
            .filter { it.rect.top >= titleBottom - 4 && it.rect.bottom <= priceTop + 60 }
            .map { it.readable }
            .filter { it.isNotEmpty() && it != shortTitle && it != fullTitle && it != Words.AD }
            .distinct()
            .toList()
        val clickTarget = region.handle
            ?.takeIf { it.clickable }
            ?: clickableSelfOrAncestor(titleNode, minHeight = 60)
            ?: titleNode
        return ListCard(
            shortTitle = shortTitle,
            fullTitle = fullTitle,
            key = TextUtil.keyPart(fullTitle),
            priceText = priceText,
            price = TextUtil.price(priceText),
            salesText = scope.firstOrNull {
                it.readable.contains("总售") || it.readable.contains("已抢") || it.readable.contains("热销")
            }?.readable.orEmpty(),
            tags = tags,
            isAd = scope.any { it.text == Words.AD },
            rect = region.rect,
            clickTarget = clickTarget
        )
    }

    /** 卡片区里带 ¥ 的那个格子；价区被拆成「¥ | 78.8」时它只剩一个符号。 */
    private fun priceYenNode(scope: List<Flat>): Flat? =
        scope.firstOrNull { it.readable.contains('¥') || it.readable.contains('￥') }

    /**
     * 卡片价格的原文。
     *
     * 搜索卡的价区在无障碍树里常拆成「11.11券后」「¥」「78.8」三个格子；
     * 只取带 ¥ 那一格的话拿到的是光杆符号，初筛的价格区间等于没设。
     * 同一行的判据取 top 差 40：数字格比 ¥ 格高，实机上稳定差 13px 左右。
     */
    private fun cardPriceText(scope: List<Flat>): String {
        val yen = priceYenNode(scope)
            ?: return scope.firstOrNull { bareNumber.matches(it.readable) }?.readable.orEmpty()
        if (TextUtil.price(yen.readable) != null) return yen.readable
        val row = scope.filter {
            it != yen &&
                it.rect.top in (yen.rect.top - 40)..(yen.rect.top + 40) &&
                it.rect.left >= yen.rect.left &&
                bareNumber.matches(it.readable) &&
                TextUtil.price(it.readable) != null
        }
        return row.minByOrNull { it.rect.left }?.let { "${yen.readable} ${it.readable}" }.orEmpty()
    }

    // ---- 搜索入口页 ----
    fun editBox(): Flat? = flat.firstOrNull { it.cls.contains("EditText") }

    fun submitButton(): Flat? {
        val bar = editBox()?.rect
        return flat.firstOrNull {
            it.clickable && it.readable == "搜索" && bar != null && it.rect.left >= bar.right - 12
        } ?: flat.firstOrNull { it.clickable && it.readable == "搜索" }
    }

    fun clearButton(): Flat? = flat.firstOrNull { it.desc == "清除搜索" }

    /** 包住「最近搜索」标签和它下面词条的最小结点，用来把历史区整块排除掉。 */
    private fun sectionContainer(label: Flat): Int {
        var cursor = label.parent
        var guard = 0
        while (cursor >= 0 && cursor < flat.size && guard++ < 24) {
            val below = descendantsOf(cursor)
                .count { it.rect.top > label.rect.bottom && (it.text.isNotEmpty() || it.desc.isNotEmpty()) }
            if (below >= 2) return cursor
            cursor = flatAt(cursor)?.parent ?: return label.parent
        }
        return label.parent
    }

    private fun excludedEntryIndices(): Set<Int> {
        val excluded = HashSet<Int>()
        listOfNotNull(firstByText("最近搜索"), firstByText("历史搜索"), firstByText("搜索发现")).forEach { label ->
            val section = sectionContainer(label)
            if (section >= 0) descendantsOf(section).forEach { excluded.add(it.index) }
            excluded.add(label.index)
        }
        return excluded
    }

    /**
     * 下拉联想词。
     *
     * 与历史/发现区 bounds 重叠，所以按「祖先链相交」排除，不按坐标切带；
     * 再要求与输入词有共同前缀，避免把角标、按钮读成关键词。
     */
    fun suggestionRows(keyword: String): List<String> {
        val bar = editBox()?.rect ?: return emptyList()
        val excluded = excludedEntryIndices()
        val stem = keyword.take(3)
        return flat.asSequence()
            .filter { it.index !in excluded }
            .filter { it.rect.top >= bar.bottom - 12 }
            .filter { it.text.isNotEmpty() && it.rid in setOf("pdd", "") }
            .filter { it.readable !in Words.ENTRY_LABELS && it.readable != "热" && it.readable != Words.AD }
            .map { it.text }
            .filter { it.length in 2..40 }
            .filter { stem.isEmpty() || it.contains(stem) || keyword.contains(it.take(2)) }
            .distinct()
            .toList()
    }

    fun hotWords(): List<String> = findByRid("tv_content").map { it.text }.filter { it.length in 2..30 }

    fun historyWords(): List<String> {
        val label = firstByText("最近搜索") ?: firstByText("历史搜索") ?: return emptyList()
        val section = sectionContainer(label)
        if (section < 0) return emptyList()
        return descendantsOf(section)
            .map { it.text }
            .filter { it.length in 2..30 && it != "更多" && it !in Words.ENTRY_LABELS }
            .distinct()
    }

    // ---- 排序 / 属性筛选 ----
    fun sortTabs(): List<Flat> = flat.filter { it.clickable && Words.SORT_TABS.contains(it.readable) }

    /** 结果页属性 chips（小米 / 支持快充 / 电量数字显示…），关键词扩展的第二条通道。 */
    fun filterChips(): List<String> {
        val tabTop = sortTabs().map { it.rect.top }.minOrNull() ?: return emptyList()
        return flat.filter {
            it.rect.top in (tabTop + 60)..(tabTop + 300) &&
                it.text.isNotEmpty() && it.rect.height() in 30..160 &&
                !Words.SORT_TABS.contains(it.text) && it.text !in Words.ENTRY_LABELS
        }.map { it.text }.distinct().toList()
    }

    // ---- 详情页滚动容器 ----
    fun detailScroller(): Flat? =
        flat.filter { it.scrollable && !it.cls.contains("HorizontalScrollView") && it.rect.height() > 600 }
            .maxByOrNull { it.rect.width().toLong() * it.rect.height().toLong() }

    /** 稳定签名：只取有文案的节点，用来判断「滚了但页面没变」。 */
    fun signature(): String {
        val joined = flat.filter { it.text.isNotEmpty() || it.desc.isNotEmpty() }
            .joinToString("|") { "${it.rect.top},${it.rect.left},${it.readable.take(24)}" }
        return "${joined.length}:${joined.hashCode()}"
    }

    /**
     * 这一屏出现的文案集合，不看坐标。
     * 详情页用它算「相比已采过的屏，新增了几条文案」：
     * 拼多多的图文详情是一整张长图，滚进去以后坐标一直在动、文字却一条不多，
     * 只按签名判变化的话会把同一段图片连采五六帧。
     */
    fun readableTexts(): Set<String> = flat.mapNotNull { node ->
        node.readable.takeIf { it.isNotEmpty() && it.length >= 2 }
    }.toSet()

    fun dumpJson(): String {
        val nodes = flat.take(1200).joinToString(prefix = "[", postfix = "]") { f ->
            Json.line(
                listOf(
                    "i" to Json.num(f.index),
                    "p" to Json.num(f.parent),
                    "c" to Json.str(f.cls.substringAfterLast('.')),
                    "r" to Json.str(f.rid),
                    "b" to Json.str("${f.rect.left},${f.rect.top},${f.rect.right},${f.rect.bottom}"),
                    "t" to Json.str(f.text),
                    "d" to Json.str(f.desc),
                    "k" to Json.bool(f.clickable),
                    "s" to Json.bool(f.scrollable)
                )
            )
        }
        return Json.line(
            listOf(
                "package" to Json.str(packageName),
                "activity" to Json.str(activity),
                "size" to Json.str("${width}x$height"),
                "nodes" to nodes
            )
        )
    }

    companion object {
        fun build(root: AccessibilityNodeInfo?, width: Int = 0, height: Int = 0): PageSnapshot {
            val flat = ArrayList<Flat>(512)
            val childMap = HashMap<Int, MutableList<Int>>()
            var packageName = ""
            var activity = ""
            fun walk(node: AccessibilityNodeInfo?, parentIndex: Int) {
                if (node == null || flat.size >= 1200) return
                if (packageName.isEmpty()) packageName = node.packageName?.toString().orEmpty()
                if (activity.isEmpty()) activity = node.className?.toString().orEmpty()
                val rect = Rect().also { node.getBoundsInScreen(it) }
                val entry = Flat(
                    node = node,
                    index = flat.size,
                    parent = parentIndex,
                    cls = node.className?.toString().orEmpty(),
                    text = TextUtil.normalize(node.text),
                    desc = TextUtil.normalize(node.contentDescription),
                    rid = node.viewIdResourceName?.substringAfterLast('/')?.toString().orEmpty(),
                    rect = rect,
                    clickable = node.isClickable,
                    scrollable = node.isScrollable
                )
                if (parentIndex >= 0) childMap.getOrPut(parentIndex) { ArrayList() }.add(entry.index)
                flat.add(entry)
                for (i in 0 until node.childCount) walk(node.getChild(i), entry.index)
            }
            walk(root, -1)
            return PageSnapshot(
                packageName = packageName,
                activity = activity,
                width = width,
                height = height,
                flat = flat,
                childrenOf = childMap
            )
        }
    }
}

/** 结果页卡片：初筛只用这几项，其余字段留给电脑端从原始 dump 里解析。 */
data class ListCard(
    val shortTitle: String,
    val fullTitle: String,
    val key: String,
    val priceText: String,
    val price: Double?,
    val salesText: String,
    val tags: List<String>,
    val isAd: Boolean,
    val rect: Rect,
    val clickTarget: Flat
) {
    private val salesPatterns = listOf(
        Regex("全店总售\\s*([0-9]+(?:\\.[0-9]{1,2})?\\s*万?)"),
        Regex("总售\\s*([0-9]+(?:\\.[0-9]{1,2})?\\s*万?)"),
        Regex("已抢\\s*([0-9]+(?:\\.[0-9]{1,2})?\\s*万?)"),
        Regex("([0-9]+(?:\\.[0-9]{1,2})?\\s*万)人下单"),
        Regex("([0-9]+(?:\\.[0-9]{1,2})?\\s*万)人收藏")
    )

    /** 列表页能看到的最大销量口径；口径名一起返回，分析时不混用。 */
    fun salesHint(): Pair<Int, String>? {
        val pool = listOf(salesText) + tags
        for (text in pool) for (pattern in salesPatterns) {
            val match = pattern.find(text) ?: continue
            val value = TextUtil.chineseCount(match.groupValues[1]) ?: continue
            return value to pattern.pattern
        }
        return null
    }

    fun toJson(rank: Int, verdict: Screening.Verdict): String = Json.line(
        listOf(
            "rank" to Json.num(rank),
            "title" to Json.str(fullTitle),
            "title_visible" to Json.str(shortTitle),
            "card_key" to Json.str(key),
            "price_text" to Json.str(priceText),
            "price" to Json.num(price),
            "sales_text" to Json.str(salesText),
            "sales_count" to Json.num(salesHint()?.first),
            "sales_pattern" to Json.str(salesHint()?.second.orEmpty()),
            "tags" to Json.array(tags),
            "is_ad" to Json.bool(isAd),
            "bounds" to Json.str("${rect.left},${rect.top},${rect.right},${rect.bottom}"),
            "screening" to verdict.toJson()
        )
    )
}

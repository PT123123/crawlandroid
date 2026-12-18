package com.ted.xhscrawler

import android.graphics.Rect
import android.view.accessibility.AccessibilityNodeInfo

/** 搜索结果里的一张笔记卡；初筛不用字段，采完详情再补。 */
data class NoteCard(
    val title: String,
    val isAd: Boolean,
    val rect: Rect,
    val clickIndex: Int
) {
    val key: String get() = title.trim()
}

/** 笔记详情页上的几个关键数字。 */
data class NoteStats(
    val likes: String = "",
    val collects: String = "",
    val comments: String = "",
    val commentButtonIndex: Int = -1
)

/**
 * 一次遍历得到的页面快照。
 *
 * 节拍里每个周期只走一次树，页面判定、卡片、评论、原始 dump 都复用这份扁平结果；
 * 保留父下标是因为评论区要靠「同一容器内作者/正文/元信息」的相对位置解析。
 */
class PageSnapshot private constructor(
    val packageName: String,
    val width: Int,
    val height: Int,
    val flat: List<NodeRec>,
    val nodes: List<AccessibilityNodeInfo>,
    private val children: Map<Int, List<Int>>
) {
    val allTexts: List<String> = flat.flatMap { listOf(it.text, it.desc) }.filter { it.isNotEmpty() }
    val visibleText: String = allTexts.joinToString("\n")

    fun nodeAt(index: Int): AccessibilityNodeInfo? = nodes.getOrNull(index)
    fun recAt(index: Int): NodeRec? = flat.getOrNull(index)

    fun descendantsOf(rootIndex: Int): List<NodeRec> {
        if (rootIndex < 0 || rootIndex >= flat.size) return emptyList()
        val out = ArrayList<NodeRec>()
        val stack = ArrayDeque<Int>()
        stack.addLast(rootIndex)
        var guard = 0
        while (stack.isNotEmpty() && guard++ < 4000) {
            val current = stack.removeLast()
            flat.getOrNull(current)?.let(out::add)
            children[current]?.forEach(stack::addLast)
        }
        return out
    }

    private fun firstByText(text: String): NodeRec? = flat.firstOrNull { it.readable == text }

    // ---- 页面判定 ----
    val isXhs: Boolean get() = packageName.contains("xingin", ignoreCase = true)

    val isComments: Boolean get() = flat.any { it.text.isNotEmpty() && Words.COMMENT_HEADER.containsMatchIn(it.text) }

    val isSearchResult: Boolean
        get() {
            val back = flat.any { it.desc == "返回" }
            val tabs = listOf("全部", "用户", "商品").count { tab -> flat.any { it.text == tab } }
            return back && tabs >= 2 && listContainer() != null && cards().size >= 2
        }

    val isNoteDetail: Boolean
        get() = !isComments && noteAuthor().isNotEmpty() && bottomBarTop() > 0

    val riskBlocked: String?
        get() = Words.RISK_MARKERS.firstOrNull { marker -> allTexts.any { it.contains(marker) } }

    // ---- 结果页 ----
    private fun verticalScrollers(): List<NodeRec> = flat.filter {
        it.scrollable &&
            !it.cls.contains("HorizontalScrollView") &&
            !it.cls.contains("ViewPager") &&
            it.height > 600 &&
            it.left < width && it.right > 0
    }

    fun listContainer(): NodeRec? {
        val scrollers = verticalScrollers().filter { children[it.index].orEmpty().size >= 2 }
        val recyclers = scrollers.filter { it.cls.endsWith("RecyclerView") }
        val pool = if (recyclers.isNotEmpty()) recyclers else scrollers
        return pool.maxByOrNull { it.width.toLong() * it.height.toLong() }
    }

    fun cards(): List<NoteCard> {
        val container = listContainer()
        val fromContainer = container?.let { parent ->
            children[parent.index].orEmpty().mapNotNull { flat.getOrNull(it)?.let(::cardOf) }
        }.orEmpty()
        if (fromContainer.size >= 2) return fromContainer.sortedWith(CARD_ORDER)
        // 小红书把部分卡片标成「对无障碍不重要」，树被压平时按几何形状兜底。
        return flat.asSequence()
            .filter { it.clickable && it.height >= 400 && it.width > width * 0.3 && it.width < width * 0.6 }
            .filter { it.top < height && it.bottom > 0 }
            .mapNotNull { cardOf(it) }
            .toList()
            .sortedWith(CARD_ORDER)
    }

    private fun cardOf(child: NodeRec): NoteCard? {
        if (child.height < 400) return null
        // 通栏的会场/活动 banner 不是笔记卡（两列瀑布流单卡宽度约为屏宽一半）。
        if (child.width >= width * 0.60) return null
        if (child.top >= height || child.bottom <= 0) return null
        val scope = descendantsOf(child.index)
        val isAd = scope.any { it.text == Words.AD }
        val title = scope.asSequence()
            .filter { it.text.length >= 6 && it.text != Words.AD }
            .filter { !it.text.all { ch -> ch.isDigit() || ch == '.' } }
            .minByOrNull { it.top }
            ?.text
            ?: return null
        val target = if (child.clickable) child
        else scope.filter { it.clickable && it.height >= 200 }.minByOrNull { it.top } ?: child
        return NoteCard(
            title = title,
            isAd = isAd,
            rect = Rect(child.left, child.top, child.right, child.bottom),
            clickIndex = target.index
        )
    }

    private val CARD_ORDER = compareBy<NoteCard>({ it.rect.top }, { it.rect.left })

    fun sortTabs(): List<NodeRec> =
        flat.filter { it.clickable && Words.SORT_TABS.contains(it.text) }

    /** 评论区为空：页面显示「还没有评论哦 / 抢首评」，不会出现「共 N 条评论」头部。 */
    fun noComments(): Boolean = flat.any {
        it.text.contains("还没有评论") || it.text == "抢首评"
    }

    /** 结果页顶部搜索框里的当前关键词，用来确认深链真的换了词。 */
    fun searchKeyword(): String = searchBox()?.text.orEmpty()

    /** 结果页顶部的搜索框（显示当前关键词）。 */
    fun searchBox(): NodeRec? = flat.firstOrNull {
        it.cls.endsWith("TextView") &&
            it.clickable &&
            it.text.isNotEmpty() &&
            it.text != "搜索" &&
            it.text.length <= 30 &&
            !Words.SORT_TABS.contains(it.text) &&
            it.top in 100..320 &&
            it.left in 100..820
    }

    /** 搜索输入页的输入框。 */
    fun searchEdit(): NodeRec? = flat.firstOrNull {
        it.cls.endsWith("EditText") && it.top < 420 && it.width > 200
    }

    /** 首页/输入页的「搜索」按钮（文本或描述是搜索）。 */
    fun searchButton(): NodeRec? = flat.firstOrNull {
        it.clickable && it.top < 420 &&
            (it.text == "搜索" || it.desc == "搜索")
    }

    /** 首页右上角的搜索入口（无文字、只有「搜索」描述的情况）。 */
    fun searchEntry(): NodeRec? = flat.firstOrNull {
        it.clickable && it.desc == "搜索" && it.top < 420
    }

    // ---- 笔记详情 ----
    fun noteAuthor(): String = flat.firstOrNull { it.rid == "nickNameTV" }?.text.orEmpty()

    private fun bottomBarTop(): Int =
        flat.filter { it.cls.endsWith("Button") && it.desc.startsWith("点赞") }.minOfOrNull { it.top } ?: -1

    private fun noteTexts(): List<NodeRec> {
        val author = flat.firstOrNull { it.rid == "nickNameTV" } ?: return emptyList()
        val barTop = bottomBarTop().let { if (it < 0) height else it }
        // 正文经常被屏底裁掉（bottom 顶到屏幕高度），不能拿 bottom 和底部工具栏比；只按顶部判断。
        return flat.filter {
            it.cls.endsWith("TextView") &&
                it.text.isNotEmpty() &&
                it.top > author.bottom &&
                it.top < barTop &&
                it.left <= (width * 0.10).toInt() &&
                it.text != "关注"
        }.sortedBy { it.top }
    }

    fun noteTitle(): String = noteTexts().firstOrNull()?.text.orEmpty()

    fun noteBody(): String = noteTexts().drop(1).joinToString("\n") { it.text }

    fun noteStats(): NoteStats {
        fun numberOf(prefix: String): String =
            flat.firstOrNull { it.cls.endsWith("Button") && it.desc.startsWith(prefix) }
                ?.desc?.removePrefix(prefix)?.trim().orEmpty()
        val commentButton = flat.firstOrNull { it.cls.endsWith("Button") && it.desc.startsWith("评论") }
        return NoteStats(
            likes = numberOf("点赞"),
            collects = numberOf("收藏"),
            comments = numberOf("评论"),
            commentButtonIndex = commentButton?.index ?: -1
        )
    }

    // ---- 评论区 ----
    fun commentScan(fallbackLevel1: String): CommentScan {
        // 详情页把笔记和评论放在同一个 RecyclerView 里，滚过一屏后容器 bounds 会被裁成
        // 「top 大于 bottom」的负高度；可视区一律按屏幕算，不能再信容器。
        // 底边用整屏高度：正文是读节点文本、不是识屏，被底部操作条压住的完整节点仍然是完整内容；
        // 真正滚出屏幕的节点会被列表回收成负高度，由节点自身 bounds 挡掉。
        val bottom = height
        return CommentRules.parse(flat, children, width, 0, bottom, fallbackLevel1)
    }

    // ---- 通用 ----
    fun signature(): String {
        val joined = flat.filter { it.text.isNotEmpty() || it.desc.isNotEmpty() }
            .joinToString("|") { "${it.top},${it.left},${it.readable.take(24)}" }
        return "${joined.length}:${joined.hashCode()}"
    }

    fun readableTexts(): Set<String> = flat.mapNotNull { node ->
        node.readable.takeIf { it.isNotEmpty() && it.length >= 2 }
    }.toSet()

    fun dumpJson(): String {
        val list = flat.take(1200).joinToString(prefix = "[", postfix = "]") { f ->
            Json.line(
                listOf(
                    "i" to Json.num(f.index),
                    "p" to Json.num(f.parent),
                    "c" to Json.str(f.cls),
                    "r" to Json.str(f.rid),
                    "b" to Json.str("${f.left},${f.top},${f.right},${f.bottom}"),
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
                "size" to Json.str("${width}x$height"),
                "comments" to Json.bool(isComments),
                "search_result" to Json.bool(isSearchResult),
                "note_detail" to Json.bool(isNoteDetail),
                "nodes" to list
            )
        )
    }

    companion object {
        fun build(root: AccessibilityNodeInfo?, width: Int, height: Int): PageSnapshot {
            val flat = ArrayList<NodeRec>(512)
            val nodes = ArrayList<AccessibilityNodeInfo>(512)
            val childMap = HashMap<Int, MutableList<Int>>()
            var packageName = ""
            fun walk(node: AccessibilityNodeInfo?, parentIndex: Int) {
                if (node == null || flat.size >= 1200) return
                if (packageName.isEmpty()) packageName = node.packageName?.toString().orEmpty()
                val rect = Rect().also { node.getBoundsInScreen(it) }
                val index = flat.size
                flat.add(
                    NodeRec(
                        index = index,
                        parent = parentIndex,
                        cls = node.className?.toString().orEmpty().substringAfterLast('.'),
                        rid = node.viewIdResourceName?.substringAfterLast('/')?.toString().orEmpty(),
                        text = node.text?.toString().orEmpty().trim(),
                        desc = node.contentDescription?.toString().orEmpty().trim(),
                        left = rect.left,
                        top = rect.top,
                        right = rect.right,
                        bottom = rect.bottom,
                        clickable = node.isClickable,
                        scrollable = node.isScrollable
                    )
                )
                nodes.add(node)
                if (parentIndex >= 0) childMap.getOrPut(parentIndex) { ArrayList() }.add(index)
                for (i in 0 until node.childCount) walk(node.getChild(i), index)
            }
            walk(root, -1)
            return PageSnapshot(packageName, width, height, flat, nodes, childMap)
        }
    }
}

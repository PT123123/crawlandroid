package com.ted.pinduoduocrawler

import android.accessibilityservice.AccessibilityService
import android.graphics.Rect
import android.view.accessibility.AccessibilityNodeInfo

/**
 * 无障碍节点操作的薄封装：遍历、查找、点按、滚动。
 *
 * 从 CrawlerService 里抽出来，让状态机只关心「现在该做什么」，
 * 不必每次都重复写 findAllNodes / performAction 这类样板。
 */
class Nodes(private val service: AccessibilityService) {

    fun root(): AccessibilityNodeInfo? = service.rootInActiveWindow

    /** 深度优先收集全部节点（含无 desc 的容器） */
    fun all(): List<AccessibilityNodeInfo> {
        val out = ArrayList<AccessibilityNodeInfo>()
        collect(root(), out)
        return out
    }

    private fun collect(node: AccessibilityNodeInfo?, out: MutableList<AccessibilityNodeInfo>) {
        if (node == null) return
        out.add(node)
        for (i in 0 until node.childCount) collect(node.getChild(i), out)
    }

    /** 所有可读文本（desc 优先，没有则取 text），保持树的顺序 */
    fun texts(): List<String> {
        val out = ArrayList<String>()
        for (n in all()) {
            val v = TextClean.normalize(n.contentDescription)
                .ifEmpty { TextClean.normalize(n.text) }
            if (v.isNotEmpty()) out.add(v)
        }
        return out
    }

    fun findText(predicate: (String) -> Boolean): AccessibilityNodeInfo? =
        all().firstOrNull { predicate(normalizedText(it)) }

    fun normalizedText(n: AccessibilityNodeInfo): String =
        TextClean.normalize(n.contentDescription)
            .ifEmpty { TextClean.normalize(n.text) }

    fun hasText(predicate: (String) -> Boolean): Boolean = texts().any(predicate)

    /** 节点的屏幕坐标，无效时返回 null */
    fun boundsOf(predicate: (String) -> Boolean): Rect? {
        val n = findText(predicate) ?: return null
        return rectOf(n)
    }

    /**
     * 所有匹配节点的屏幕坐标。
     *
     * 详情页里「订单编号」会同时出现在大容器和内容行上，
     * 调用方通常还要按尺寸再筛一层（见 expandOrderInfo）。
     */
    fun boundsListOf(predicate: (String) -> Boolean): List<Rect> =
        all().filter { predicate(normalizedText(it)) }.mapNotNull { rectOf(it) }

    /**
     * 在所有匹配节点里取**面积最大**的那个的坐标。
     *
     * 同一个文本会散在多个节点上（图标的 content-desc、标签行、值行），
     * 要定位「信息块」这种大容器就得按面积挑。
     */
    fun largestBoundsOf(predicate: (String) -> Boolean): Rect? =
        boundsListOf(predicate).maxByOrNull { it.width() * it.height() }

    private fun rectOf(n: AccessibilityNodeInfo): Rect? {
        val r = Rect()
        n.getBoundsInScreen(r)
        return if (r.width() > 0 && r.height() > 0) r else null
    }

    fun centerX(): Int = service.resources.displayMetrics.widthPixels / 2

    fun screenHeight(): Int = service.resources.displayMetrics.heightPixels
}

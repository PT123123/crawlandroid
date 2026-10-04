package com.example.crawler

import android.accessibilityservice.AccessibilityService
import android.graphics.Rect
import android.view.accessibility.AccessibilityNodeInfo

/**
 * 无障碍节点操作的薄封装：遍历、查找、坐标、点击、滚动。
 *
 * 抽出来的目的是让状态机只关心「现在该做什么」，
 * 不必每次都重复写 findAllNodes / performAction / getBoundsInScreen 这类样板。
 */
class Nodes(private val service: AccessibilityService) {

    fun root(): AccessibilityNodeInfo? = service.rootInActiveWindow

    /** 深度优先收集全部节点。顺序是**保序**的，很多解析依赖这一点 */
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

    /**
     * 所有可读文本，保持树的顺序。
     *
     * desc 优先，没有则取 text —— 同一个值可能放在任一字段里，
     * 取决于目标 App 的实现。
     *
     * 关键：标签和值通常是相邻的两项，所以「保序」比什么都重要：
     *   [..., "订单编号：", "1234567890", "收货地址：", "某某省...", ...]
     */
    fun texts(): List<String> {
        val out = ArrayList<String>()
        for (n in all()) {
            val v = normalizedText(n)
            if (v.isNotEmpty()) out.add(v)
        }
        return out
    }

    fun findText(predicate: (String) -> Boolean): AccessibilityNodeInfo? =
        all().firstOrNull { predicate(normalizedText(it)) }

    fun hasText(predicate: (String) -> Boolean): Boolean = texts().any(predicate)

    fun normalizedText(n: AccessibilityNodeInfo): String =
        TextClean.normalize(n.contentDescription)
            .ifEmpty { TextClean.normalize(n.text) }

    fun boundsOf(predicate: (String) -> Boolean): Rect? {
        val n = findText(predicate) ?: return null
        return rectOf(n)
    }

    /**
     * 所有匹配节点的坐标。
     *
     * 同一个文本会散在多个节点上（图标的 content-desc、标签行、值行），
     * 调用方通常还要再按尺寸筛一层，比如「挑那个大的容器节点」。
     */
    fun boundsListOf(predicate: (String) -> Boolean): List<Rect> =
        all().filter { predicate(normalizedText(it)) }.mapNotNull { rectOf(it) }

    /**
     * 匹配节点里**面积最大**的那个的坐标。
     *
     * 反面教材：取「第一个」匹配节点。曾经因此把卡片里的状态行
     * 当成了标题节点，算出的点击坐标落在状态行上 —— 表现是「点了没反应」。
     */
    fun largestBoundsOf(predicate: (String) -> Boolean): Rect? =
        boundsListOf(predicate).maxByOrNull { it.width() * it.height() }

    private fun rectOf(n: AccessibilityNodeInfo): Rect? {
        val r = Rect()
        n.getBoundsInScreen(r)
        return if (r.width() > 0 && r.height() > 0) r else null
    }

    fun width(): Int = service.resources.displayMetrics.widthPixels
    fun height(): Int = service.resources.displayMetrics.heightPixels
}


/**
 * 文本清洗。
 *
 * 目标 App 常往 contentDescription 里插零宽字符做防爬：
 * U+200B / U+200C / U+200D / U+FEFF / U+2060 / 软连字符 U+00AD。
 * 视觉上看不出来，但字符串比较、正则全都会失配。
 *
 * 症状：数值看起来完全正确，正则就是匹配不上；
 * 或者同一个值被拆成两段（"1234 5678"），拼接前必须先清洗。
 */
object TextClean {
    private val ZERO_WIDTH = Regex("[\\u200B-\\u200D\\uFEFF\\u2060\\u00AD]")
    private val WHITESPACE = Regex("[\\s\\u00A0\\u3000]+")

    fun normalize(raw: CharSequence?): String {
        if (raw.isNullOrEmpty()) return ""
        return ZERO_WIDTH.replace(raw.toString(), "")
            .replace(WHITESPACE, " ")
            .trim()
    }

    /** 去掉所有空白，用于那些可能被拆成多段的编号类值 */
    fun squeeze(raw: CharSequence?): String =
        normalize(raw).replace(" ", "").replace(":", "").replace("：", "")
}

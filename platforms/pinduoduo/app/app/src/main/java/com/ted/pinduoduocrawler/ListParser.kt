package com.ted.pinduoduocrawler

import android.graphics.Rect
import android.view.accessibility.AccessibilityNodeInfo

/** Current Pinduoduo tablet list: each card is a sequence anchored by its clickable order-status row. */
object ListParser {
    data class Card(
        val shop: String,
        val status: String,
        val title: String,
        val amount: String,
        val top: Int,
        val visitKey: String,
        val statusNode: AccessibilityNodeInfo
    )

    private data class Entry(val text: String, val node: AccessibilityNodeInfo, val bounds: Rect)

    fun cards(root: AccessibilityNodeInfo?): List<Card> {
        val entries = ArrayList<Entry>()
        fun walk(n: AccessibilityNodeInfo?) {
            if (n == null) return
            val text = TextClean.normalize(n.contentDescription).ifEmpty { TextClean.normalize(n.text) }
            if (text.isNotEmpty()) {
                val bounds = Rect().also { n.getBoundsInScreen(it) }
                if (bounds.height() > 0) entries.add(Entry(text, n, bounds))
            }
            for (i in 0 until n.childCount) walk(n.getChild(i))
        }
        walk(root)

        val statuses = entries.filter { it.text.startsWith("订单状态：") || it.text.startsWith("订单状态:") }
            .distinctBy { "${it.bounds.top}|${it.text}" }
            .sortedBy { it.bounds.top }
        return statuses.mapIndexed { index, statusEntry ->
            val top = statusEntry.bounds.top
            val end = statuses.getOrNull(index + 1)?.bounds?.top ?: Int.MAX_VALUE
            val region = entries.filter { it.bounds.top >= top && it.bounds.top < end }
            val shop = region.firstOrNull { it.text.startsWith("店铺名称：") || it.text.startsWith("店铺名称:") }
                ?.text?.substringAfterAny("：", ":").orEmpty()
            val titleLine = region.firstOrNull { it.text.startsWith("商品名称：") || it.text.startsWith("商品名称:") }
                ?.text?.substringAfterAny("：", ":").orEmpty()
            val titleEnd = Regex("[,，]\\s*单价[:：]").find(titleLine)?.range?.first ?: titleLine.length
            val title = titleLine.substring(0, titleEnd).trim()
            val amountPattern = Regex("实付[:：]?\\s*[¥￥,:：]?\\s*([0-9]+(?:\\.[0-9]{1,2})?)")
            val standaloneAmount = Regex("^[¥￥]?\\s*([0-9]+(?:\\.[0-9]{1,2})?)\\s*元?$")
            var amount = ""
            for (i in region.indices) {
                val line = region[i].text
                val sameLine = amountPattern.find(line)
                if (sameLine != null) { amount = sameLine.groupValues[1]; break }
                if (line.matches(Regex("实付[:：]?"))) {
                    val next = region.getOrNull(i + 1)?.text.orEmpty()
                    amount = standaloneAmount.matchEntire(next)?.groupValues?.get(1).orEmpty()
                    if (amount.isEmpty() && next.matches(Regex("[¥￥]"))) {
                        amount = region.getOrNull(i + 2)?.text?.let { standaloneAmount.matchEntire(it)?.groupValues?.get(1) }.orEmpty()
                    }
                    if (amount.isNotEmpty()) break
                }
            }
            val status = statusEntry.text.substringAfterAny("：", ":").trim()
            val key = "$shop|$title|$status|$amount|$top"
            Card(shop, status, title, amount, top, key, statusEntry.node)
        }.filter { it.title.isNotEmpty() || it.shop.isNotEmpty() }
    }

    private fun String.substringAfterAny(vararg delimiters: String): String {
        val i = delimiters.map { indexOf(it) }.filter { it >= 0 }.minOrNull() ?: return this
        return substring(i + 1)
    }
}

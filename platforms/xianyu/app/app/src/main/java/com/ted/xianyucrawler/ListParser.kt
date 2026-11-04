package com.ted.xianyucrawler

import android.view.accessibility.AccessibilityNodeInfo

/**
 * 解析闲鱼订单列表的卡片。
 *
 * 卡片结构（实测）：
 *   View      desc="订单信息"                          ← 卡片容器，以此为切分锚点
 *     ├─ ImageView desc="tbNick_p986l, tbNick_p986l"   ← 对方头像/昵称
 *     ├─ View      desc="交易成功, 交易成功"             ← 状态
 *     ├─ View      desc="铠侠rc20 ssd…, 铠侠rc20 ssd…"  ← 标题（重复两遍）
 *     ├─ Button    desc="¥" / "553" / ".00"             ← 金额拆成三段
 *     └─ View      desc="更多，按钮, 更多"
 *
 * 昵称节点是 ImageView，标题节点是普通 View —— 这是区分二者的可靠依据。
 */
object ListParser {

    private val STATUS_PREFIX = listOf(
        "交易成功", "交易关闭", "交易中", "待付款", "等待买家付款", "待发货",
        "待收货", "待评价", "退款中", "退款成功", "退款关闭", "已取消"
    )

    internal fun isStatusText(text: String): Boolean = STATUS_PREFIX.any { text.startsWith(it) }

    data class Card(
        val status: String,
        val counterparty: String,
        val title: String,
        val amount: String,
        val bounds: android.graphics.Rect,
        /** 标题节点位置：点这里最可靠——卡片容器不可点，底部按钮会误触 */
        val titleBounds: android.graphics.Rect?
    )

    private fun collectInto(node: AccessibilityNodeInfo?, out: MutableList<Card>) {
        if (node == null) return
        if (TextClean.normalize(node.contentDescription) == "订单信息") {
            buildCard(node)?.let { out.add(it) }
        }
        for (i in 0 until node.childCount) collectInto(node.getChild(i), out)
    }

    fun collectCards(root: AccessibilityNodeInfo?): List<Card> {
        val cards = ArrayList<Card>()
        collectInto(root, cards)
        cards.sortBy { it.bounds.top }
        return cards
    }

    /**
     * 在卡片里找出正文等于 target 的节点。
     *
     * 同一个文本可能出现在多个节点上（标题行、状态行、金额段都会重复
     * 商品名），取**面积最大**的那个——标题节点最宽最高，其余都是窄条，
     * 靠这个把它们区分开。选错会让点击坐标算到状态行上，点了不跳转。
     */
    private fun findNodeByText(node: AccessibilityNodeInfo, target: String): AccessibilityNodeInfo? {
        val head = target.substringBefore(',').trim()
        val hits = ArrayList<AccessibilityNodeInfo>()
        fun walk(n: AccessibilityNodeInfo) {
            val d = TextClean.normalize(n.contentDescription)
            if (d.isNotEmpty() && d.substringBefore(',').trim() == head) hits.add(n)
            for (i in 0 until n.childCount) n.getChild(i)?.let { walk(it) }
        }
        walk(node)
        return hits.maxByOrNull { n ->
            val r = android.graphics.Rect().also { n.getBoundsInScreen(it) }
            r.width() * r.height()
        }
    }

    private fun buildCard(cardNode: AccessibilityNodeInfo): Card? {
        var status = ""
        var counterparty = ""
        var title = ""
        val amountParts = ArrayList<String>()

        // 直接递归拿节点，靠 className 区分昵称(ImageView)与标题(其它)
        fun walk(n: AccessibilityNodeInfo) {
            val d = TextClean.normalize(n.contentDescription)
            if (d.isNotEmpty() && d != "订单信息") {
                val head = d.substringBefore(',').trim()
                val isImage = n.className?.contains("ImageView") == true
                when {
                    d.contains("按钮") -> Unit
                    isStatusText(head) && status.isEmpty() -> status = head
                    head.startsWith("¥") || head.startsWith("￥") -> amountParts.add(head)
                    isImage && counterparty.isEmpty() && !head.startsWith("¥") ->
                        counterparty = head
                    head.isNotEmpty() && !head.startsWith("¥") && title.isEmpty() &&
                        !isStatusText(head) ->
                        title = head
                }
            }
            for (i in 0 until n.childCount) n.getChild(i)?.let { walk(it) }
        }
        walk(cardNode)

        val amount = amountParts.joinToString("").replace(",", "")
        val bounds = android.graphics.Rect().also { cardNode.getBoundsInScreen(it) }
        val titleBounds = if (title.isNotEmpty()) {
            findNodeByText(cardNode, title)?.let {
                android.graphics.Rect().also { r -> it.getBoundsInScreen(r) }
            }
        } else null
        if (title.isEmpty() && counterparty.isEmpty()) return null
        return Card(status, counterparty, title, amount, bounds, titleBounds)
    }
}

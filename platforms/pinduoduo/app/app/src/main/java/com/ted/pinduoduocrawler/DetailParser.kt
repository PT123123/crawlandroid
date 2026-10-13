package com.ted.pinduoduocrawler

import android.view.accessibility.AccessibilityNodeInfo

object DetailParser {
    // Pinduoduo displays order numbers like 261011-195496517200420.
    // Older PDD detail pages prefix the same identifier with "PO-".
    private val orderNo = Regex("(?:订单编号|订单号)\\s*[:：]?\\s*(?:PO\\s*[-_]\\s*)?([0-9]{6}-[0-9]{8,})")
    private val amount = Regex("实付[:：]?\\s*[¥￥,:：]?\\s*([0-9]+(?:\\.[0-9]{1,2})?)")
    private val standaloneAmount = Regex("^[¥￥]?\\s*([0-9]+(?:\\.[0-9]{1,2})?)\\s*元?$")
    private val goodsPrice = Regex("单价[:：]?\\s*[¥￥]?\\s*([0-9]+(?:\\.[0-9]{1,2})?)")
    private val date = "20[0-9]{2}[-年./][0-9]{1,2}[-月./][0-9]{1,2}日?\\s+[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?"
    private val orderTime = Regex("下单时间[:：]?\\s*($date)")
    private val payTime = Regex("(?:支付时间|付款时间)[:：]?\\s*($date)")
    private val shipTime = Regex("发货时间[:：]?\\s*($date)")
    private val completeTime = Regex("(?:完成时间|成交时间)[:：]?\\s*($date)")
    private val address = Regex("(?:收货地址|地址)[:：]?\\s*([^,，;；\\n]+)")
    private val sensitive = Regex("收货人信息|联系方式|收货地址|收件人|联系电话|电话号码|电话[:：]|邮政编码|地址[:：]|1[3-9][0-9]{9}")

    fun findOrderNo(lines: List<String>): String? {
        val text = lines.joinToString("\n") { TextClean.normalize(it) }
        return orderNo.find(text)?.groupValues?.get(1)
    }

    fun parse(lines: List<String>, card: ListParser.Card): OrderRecord {
        val normalized = lines.map(TextClean::normalize).filter(String::isNotEmpty).distinct()
        val visibleText = normalized.joinToString("\n")
        val orderNumber = findOrderNo(normalized).orEmpty()
        val detailAmount = explicitAmount(normalized)
        val actualOrderTime = orderTime.find(visibleText)?.groupValues?.get(1).orEmpty()
        val actualPayTime = payTime.find(visibleText)?.groupValues?.get(1).orEmpty()
        val inferredDate = Regex("^([0-9]{2})([0-9]{2})([0-9]{2})-")
            .find(orderNumber)?.let { "20${it.groupValues[1]}-${it.groupValues[2]}-${it.groupValues[3]}" }.orEmpty()
        val addressValue = normalized.firstNotNullOfOrNull { address.find(it)?.groupValues?.get(1)?.trim() }.orEmpty()
        val raw = normalized.filterNot { sensitive.containsMatchIn(it) }.joinToString("\n")
        val productLine = normalized.firstOrNull { it.startsWith("商品名称：") || it.startsWith("商品名称:") }.orEmpty()
        val productInfo = productLine.substringAfterAny("：", ":")
        val productEnd = Regex("[,，]\\s*单价[:：]").find(productInfo)?.range?.first ?: productInfo.length
        val title = productInfo.substring(0, productEnd).trim().ifEmpty { card.title }
        val statusLine = normalized.firstOrNull {
            it.startsWith("订单状态：") || it.startsWith("订单状态:") ||
                it.matches(Regex("(待付款|待发货|打包中|待收货|已签收|交易成功|已完成|退款中|已取消)(?:[，, ].*)?"))
        }
        val status = statusLine?.substringAfterAny("：", ":")?.trim().orEmpty().ifEmpty { card.status }
        val payment = normalized.firstOrNull { it.startsWith("支付方式：") || it.startsWith("支付方式:") }
            ?.substringAfterAny("：", ":")?.trim().orEmpty()
        return OrderRecord(
            // Keep the order number from the original visible text. A combined
            // order/address row can be excluded from rawDetail for privacy.
            orderNo = orderNumber,
            shop = card.shop,
            title = title,
            status = status,
            amount = detailAmount ?: card.amount,
            goodsPrice = goodsPrice.find(visibleText)?.groupValues?.get(1).orEmpty(),
            orderTime = actualOrderTime,
            payTime = actualPayTime,
            shipTime = shipTime.find(visibleText)?.groupValues?.get(1).orEmpty(),
            completeTime = completeTime.find(visibleText)?.groupValues?.get(1).orEmpty(),
            paymentMethod = payment,
            shippingAddress = addressValue,
            rawDetail = raw,
            amountSource = when {
                detailAmount != null -> "订单详情"
                card.amount.isNotBlank() -> "订单列表实付字段"
                else -> "未采到"
            },
            orderTimeSource = if (actualOrderTime.isNotBlank()) "订单详情" else "详情未采到",
            orderDateInferred = inferredDate,
            payTimeSource = if (actualPayTime.isNotBlank()) "订单详情" else "详情未采到"
        )
    }

    /** Never let a missing value after “实付” consume a recommendation price on a later row. */
    private fun explicitAmount(lines: List<String>): String? {
        for (index in lines.indices) {
            val line = lines[index]
            amount.find(line)?.let { return it.groupValues[1] }
            if (line.matches(Regex("实付[:：]?"))) {
                val next = lines.getOrNull(index + 1).orEmpty()
                standaloneAmount.matchEntire(next)?.let { return it.groupValues[1] }
                if (next.matches(Regex("[¥￥]"))) {
                    lines.getOrNull(index + 2)?.let { standaloneAmount.matchEntire(it)?.let { match -> return match.groupValues[1] } }
                }
            }
        }
        return null
    }

    fun visibleTexts(root: AccessibilityNodeInfo?): List<String> {
        val out = ArrayList<String>()
        fun walk(n: AccessibilityNodeInfo?) {
            if (n == null) return
            TextClean.normalize(n.contentDescription).ifEmpty { TextClean.normalize(n.text) }
                .takeIf { it.isNotEmpty() }?.let(out::add)
            for (i in 0 until n.childCount) walk(n.getChild(i))
        }
        walk(root)
        return out
    }

    private fun String.substringAfterAny(vararg delimiters: String): String {
        val i = delimiters.map { indexOf(it) }.filter { it >= 0 }.minOrNull() ?: return this
        return substring(i + 1)
    }
}

package com.ted.xianyucrawler

/**
 * 闲鱼在 content-desc 中插入零宽字符（U+200B 等）作为防爬手段。
 * 所有从节点读到的文本都必须先经过 normalize() 才能解析。
 */
object TextClean {
    private val ZERO_WIDTH = Regex("[\\u200B-\\u200D\\uFEFF\\u2060\\u00AD]")
    private val WHITESPACE = Regex("[\\s\\u00A0\\u3000]+")

    /** 去掉零宽字符、统一空白 */
    fun normalize(raw: CharSequence?): String {
        if (raw.isNullOrEmpty()) return ""
        return ZERO_WIDTH.replace(raw.toString(), "")
            .replace(WHITESPACE, " ")
            .trim()
    }
}

/** 一条订单的归档记录 */
data class OrderRecord(
    val side: String,                 // "卖出" / "买入"
    val status: String,               // 交易成功 / 交易关闭，有退款 ...
    val title: String,
    val amount: String,               // 列表展示价
    val counterparty: String,         // 买家/卖家昵称
    val orderNo: String,              // 1 编号
    val snapshot: String,             // 2 交易快照
    val alipayTradeNo: String,        // 3 支付宝交易号
    val shippingAddress: String,      // 4 收货地址
    val orderTime: String,            // 5 下单时间
    val payTime: String,              // 6 付款时间
    val shipTime: String,             // 7 发货时间
    val dealTime: String,             // 8 成交时间
    val rawDetail: String,            // 详情页原始文本，便于复核
    val missingReason: String         // 缺失字段的如实说明，空表示字段完整
) {
    fun toJson(): String = buildString {
        append('{')
        kv("side", side); append(',')
        kv("status", status); append(',')
        kv("title", title); append(',')
        kv("amount", amount); append(',')
        kv("counterparty", counterparty); append(',')
        kv("order_no", orderNo); append(',')
        kv("snapshot", snapshot); append(',')
        kv("alipay_trade_no", alipayTradeNo); append(',')
        kv("shipping_address", shippingAddress); append(',')
        kv("order_time", orderTime); append(',')
        kv("pay_time", payTime); append(',')
        kv("ship_time", shipTime); append(',')
        kv("deal_time", dealTime); append(',')
        kv("raw_detail", rawDetail); append(',')
        kv("missing_reason", missingReason)
        append('}')
    }

    private fun StringBuilder.kv(k: String, v: String) {
        append('"').append(k).append("\":")
        append(quote(v))
    }

    companion object {
        /** 返回带外层引号的合法 JSON 字符串，空串也必须产出 "\"\"" */
        fun quote(s: String): String {
            val sb = StringBuilder(s.length + 10)
            sb.append('"')
            for (ch in s) when (ch) {
                '"' -> sb.append("\\\"")
                '\\' -> sb.append("\\\\")
                '\n' -> sb.append("\\n")
                '\r' -> sb.append("\\r")
                '\t' -> sb.append("\\t")
                else -> if (ch < ' ') sb.append("\\u%04x".format(ch.code)) else sb.append(ch)
            }
            sb.append('"')
            return sb.toString()
        }
    }
}
package com.ted.pinduoduocrawler

data class OrderRecord(
    val orderNo: String,
    val shop: String,
    val title: String,
    val status: String,
    val amount: String,
    val goodsPrice: String,
    val orderTime: String,
    val payTime: String,
    val shipTime: String,
    val completeTime: String,
    val paymentMethod: String,
    val shippingAddress: String,
    val rawDetail: String,
    val amountSource: String,
    val orderTimeSource: String,
    val orderDateInferred: String,
    val payTimeSource: String
) {
    fun toJson(): String = listOf(
        "platform" to "拼多多", "order_no" to orderNo, "shop" to shop,
        "title" to title, "status" to status, "amount" to amount, "goods_price" to goodsPrice,
        "order_time" to orderTime, "pay_time" to payTime, "ship_time" to shipTime,
        "complete_time" to completeTime, "payment_method" to paymentMethod,
        "shipping_address" to shippingAddress,
        "amount_source" to amountSource, "order_time_source" to orderTimeSource,
        "order_date_inferred" to orderDateInferred, "pay_time_source" to payTimeSource,
        "raw_detail" to rawDetail
    ).joinToString(prefix = "{", postfix = "}") { (k, v) -> "${quote(k)}:${quote(v)}" }

    companion object {
        fun quote(s: String): String = buildString {
            append('"')
            s.forEach { ch -> when (ch) {
                '"' -> append("\\\""); '\\' -> append("\\\\")
                '\n' -> append("\\n"); '\r' -> append("\\r"); '\t' -> append("\\t")
                else -> if (ch < ' ') append("\\u%04x".format(ch.code)) else append(ch)
            } }
            append('"')
        }
    }
}

object TextClean {
    private val whitespace = Regex("[\\s\\u00A0\\u3000]+")
    fun normalize(raw: CharSequence?): String = raw?.toString()?.replace(whitespace, " ")?.trim().orEmpty()
}

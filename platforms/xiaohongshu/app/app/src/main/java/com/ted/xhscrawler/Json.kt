package com.ted.xhscrawler

/**
 * 设备侧只做「写」，不解析 JSON：配置和种子走 query / 纯文本行。
 * 少一个手写解析器，也少一类崩溃面。
 */
object Json {
    fun quote(value: String): String = buildString {
        append('"')
        value.forEach { ch ->
            when (ch) {
                '"' -> append("\\\"")
                '\\' -> append("\\\\")
                '\n' -> append("\\n")
                '\r' -> append("\\r")
                '\t' -> append("\\t")
                else -> if (ch < ' ') append("\\u%04x".format(ch.code)) else append(ch)
            }
        }
        append('"')
    }

    /** 有序字段拼一行 JSON；空值也写出去，方便下游区分「没采到」和「没这个字段」。 */
    fun line(fields: List<Pair<String, String>>): String =
        fields.joinToString(prefix = "{", postfix = "}") { (k, v) -> "${quote(k)}:$v" }

    fun str(value: String): String = quote(value)
    fun num(value: Int): String = value.toString()
    fun num(value: Long): String = value.toString()
    fun num(value: Double?): String = value?.toString() ?: "null"
    fun num(value: Int?): String = value?.toString() ?: "null"
    fun bool(value: Boolean): String = value.toString()
    fun array(values: List<String>): String = values.joinToString(prefix = "[", postfix = "]") { quote(it) }
}

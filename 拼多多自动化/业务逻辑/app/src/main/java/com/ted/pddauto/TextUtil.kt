package com.ted.pddauto

import java.util.Locale

/** 节点文案清洗与数字解析：只处理可见文本，不做业务判断。 */
object TextUtil {
    private val whitespace = Regex("[\\s\\u00A0\\u3000]+")
    private val iconGlyph = Regex("[\\ue000-\\uf8ff\\ufdc0-\\uffff]")

    fun normalize(raw: CharSequence?): String =
        raw?.toString()?.replace(iconGlyph, " ")?.replace(whitespace, " ")?.trim().orEmpty()

    /** 「3.2万」「500万+」「866」统一成 Int，认不出来返回 null。 */
    fun chineseCount(raw: CharSequence?): Int? {
        val text = normalize(raw)
        val match = Regex("([0-9]+(?:\\.[0-9]{1,2})?)\\s*(亿|万|千)?").find(text) ?: return null
        val value = match.groupValues[1].toDoubleOrNull() ?: return null
        val unit = when (match.groupValues[2]) {
            "亿" -> 100_000_000.0
            "万" -> 10_000.0
            "千" -> 1_000.0
            else -> 1.0
        }
        return (value * unit).toInt()
    }

    /**
     * 「¥39.76」「78.8」「¥ 59 起」里的价格。
     *
     * 只认紧跟 ¥ 的数字，或者整串就是一个裸数字。
     * 之前那个可选 ¥ 的写法会把「11.11券后¥39.76」读成 11.11——促销标抢先命中了。
     */
    fun price(raw: CharSequence?): Double? {
        val text = normalize(raw)
        Regex("[¥￥]\\s*([0-9]+(?:\\.[0-9]{1,2})?)").find(text)?.groupValues?.get(1)?.toDoubleOrNull()
            ?.let { return it }
        return Regex("^[¥￥]?([0-9]+(?:\\.[0-9]{1,2})?)元?$").matchEntire(text)?.groupValues?.get(1)?.toDoubleOrNull()
    }

    fun keyPart(text: String): String = text.lowercase(Locale.ROOT)

    private val promoWords = listOf(
        "大促", "回头客", "运力", "保障", "补贴", "秒杀", "券后", "包邮", "正品", "假一赔十",
        "只换不修", "先用后付", "无理由", "限购", "新品", "热销", "好评", "自营", "旗舰店", "官方"
    )

    /**
     * 结果页的属性 chip 能不能当扩展词。
     *
     * 那一行既放「支持快充 / 电芯类型」这类真属性，也混着「11.11大促 / 回头客好店」
     * 这类促销标；后者拼进关键词搜出来是噪声，所以按长度和促销词黑名单挡掉。
     */
    fun attributeLike(text: String): Boolean {
        val clean = normalize(text)
        if (clean.length !in 2..10) return false
        if (clean.contains('.') || clean.contains('-')) return false
        if (promoWords.any { clean.contains(it) }) return false
        return !Regex("^[0-9]+$").matches(clean)
    }
}

package com.ted.pddauto

/**
 * 搜索页初步筛查：只回答「这张卡片值不值得点开」。
 *
 * 判定按硬过滤做（价格区间、销量下限、广告位、必含/排除词、定向清单），
 * 打分和排序留给电脑端——那里改权重要重跑就行，设备端每改一次都要重新装机。
 * 价格或销量没解析出来时不排除，只记一条原因，避免把渲染慢误判成低质商品。
 */
object Screening {
    data class Verdict(val pass: Boolean, val reasons: List<String>) {
        fun toJson(): String = Json.line(
            listOf(
                "pass" to Json.bool(pass),
                "reasons" to Json.array(reasons)
            )
        )
    }

    fun judge(card: ListCard, config: Config, targets: List<String>): Verdict {
        val reasons = ArrayList<String>()
        if (config.mode == "focus") {
            val hit = targets.firstOrNull { card.fullTitle.contains(it, ignoreCase = true) }
            return if (hit != null) {
                Verdict(true, listOf("定向清单命中：${hit.take(24)}"))
            } else {
                Verdict(false, listOf("不在定向清单内"))
            }
        }
        if (card.isAd) {
            if (config.skipAd) return Verdict(false, listOf("广告位已排除"))
            reasons.add("广告位（配置允许）")
        }
        val price = card.price
        when {
            price == null -> reasons.add("价格未解析，不按价格排除")
            price < config.priceMin -> return Verdict(false, reasons + "到手价 %.2f 低于下限 %.2f".format(price, config.priceMin))
            price > config.priceMax -> return Verdict(false, reasons + "到手价 %.2f 高于上限 %.2f".format(price, config.priceMax))
            else -> reasons.add("到手价 %.2f 在区间内".format(price))
        }
        card.salesHint()?.let { (count, pattern) ->
            if (count < config.minTotalSales) {
                return Verdict(false, reasons + "销量 $count 低于下限 ${config.minTotalSales}（口径 $pattern）")
            }
            reasons.add("销量 $count（口径 ${pattern.take(18)}）")
        } ?: reasons.add("列表页未给出销量")
        if (config.mustContain.isNotEmpty()) {
            val hit = config.mustContain.firstOrNull { card.fullTitle.contains(it, ignoreCase = true) }
            if (hit == null) return Verdict(false, reasons + "未命中必含词 ${config.mustContain.joinToString("/")}")
            reasons.add("命中必含词 $hit")
        }
        config.excludeAny.firstOrNull { card.fullTitle.contains(it, ignoreCase = true) }?.let {
            return Verdict(false, reasons + "命中排除词 $it")
        }
        return Verdict(true, reasons + "通过初筛")
    }
}

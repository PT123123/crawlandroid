package com.ted.xianyucrawler

/**
 * 从订单详情页的节点序列里解析字段。
 *
 * 实测闲鱼订单详情是 WebView，无障碍服务能读到完整内容，
 * 且「标签」和「值」通常是两个独立节点：
 *   [--] TextView  订单信息
 *   [--] TextView  买家昵称：
 *   [--] TextView  示例买家
 *   [--] TextView  订单编号：
 *   [--] TextView  9000000000000000002
 *   [--] TextView  交易时间：
 *   [--] TextView  2026-03-12 00:43:33
 *   [--] TextView  成交价 (买家未付款)
 *   [--] TextView  ¥1428.60
 *
 * 字段名随订单状态变化：未付款订单只有「交易时间」，
 * 已完成订单才有「下单时间/付款时间/发货时间/成交时间」。所以解析
 * 要兼容「值在下一节点」「值在同一节点（冒号后）」「整块文本」三种形态。
 */
object DetailParser {

    data class Parsed(
        val status: String,
        val title: String,
        val amount: String,
        val orderNo: String,
        val snapshot: String,
        val alipayTradeNo: String,
        val shippingAddress: String,
        val orderTime: String,
        val payTime: String,
        val shipTime: String,
        val dealTime: String
    )

    private val LABELS = listOf(
        "订单编号" to "orderNo",
        "支付宝交易号" to "alipay",
        "收货地址" to "address",
        "下单时间" to "orderTime",
        "交易时间" to "orderTime",   // 未付款订单只有交易时间
        "付款时间" to "payTime",
        "发货时间" to "shipTime",
        "成交时间" to "dealTime",
        "交易快照" to "snapshot",
        // 下面两个只用于「消费」掉值，避免被当成标题
        "买家昵称" to "buyer",
        "卖家昵称" to "seller"
    )
    private const val TIME_PAT = "\\d{4}-\\d{2}-\\d{2}\\s+\\d{2}:\\d{2}:\\d{2}"
    private val TIME = Regex(TIME_PAT)
    private val PRICE = Regex("[¥￥]\\s*([0-9]+(?:\\.[0-9]+)?)")
    private val STATUSES = listOf(
        "交易成功", "交易关闭", "交易中", "待付款", "待发货",
        "待收货", "待评价", "退款中", "已取消", "等待买家付款"
    )
    private val SKIP_PREFIX = listOf(
        "订单", "买家", "卖家", "成交", "商品", "运费", "交易", "支付",
        "收货", "下单", "付款", "发货", "复制", "闲鱼", "热门", "取消",
        "修改", "继续", "暂不", "温馨", "如因", "将面临", "¥", "￥",
        // 详情页里的推广/操作文案，不是商品名
        "你觉得", "去表态", "还能卖", "一键转卖", "查看宝贝", "评价",
        "预估", "恭喜", "宝贝", "联系", "查看钱款", "去评价"
    )

    fun parse(nodes: List<String>): Parsed {
        val clean = nodes.map { TextClean.normalize(it) }.filter { it.isNotEmpty() }
        val values = HashMap<String, String>()

        for ((i, raw) in clean.withIndex()) {
            for ((label, field) in LABELS) {
                if (!raw.startsWith(label)) continue
                val inline = raw.removePrefix(label)
                    .trimStart('：', ':', ' ', '\u00A0').trim()
                val value = if (inline.isNotEmpty()) inline
                else clean.getOrNull(i + 1)?.takeIf { it != "复制" }.orEmpty()
                if (value.isNotEmpty() && !values.containsKey(field)) values[field] = value
            }
        }

        val joined = clean.joinToString(" ")
        fun pick(field: String, re: Regex): String =
            values[field].orEmpty().ifEmpty {
                re.find(joined)?.groupValues?.get(1).orEmpty()
            }

        val orderNo = pick("orderNo", Regex("订单编号[：:\\s]*([0-9]{8,})"))
        // 支付宝交易号：取「支付宝交易号」标签后、到「复制」或下一个标签为止的数字串。
        // **不能用 20 开头过滤**：已付款订单是 2026010100000000000000000001 这种
        // （20 + 年份 + 24 位），但未付款 / 已关闭的订单闲鱼展示的是另一套号，
        // 形如 11110000000000000000000000101、11020000000000000000000000202。
        // 早先按 ^20[0-9]{23,26}$ 校验，结果把这批订单的交易号整片丢掉，
        // 而且它们在页面上明明白白写着「支付宝交易号」，没有任何歧义。
        val alipay = splitTradeNo(joined)
        val orderTime = pick("orderTime", Regex("(?:下单时间|交易时间)[：:\\s]*($TIME_PAT)"))
        val payTime = pick("payTime", Regex("付款时间[：:\\s]*($TIME_PAT)"))
        val shipTime = pick("shipTime", Regex("发货时间[：:\\s]*($TIME_PAT)"))
        val dealTime = pick("dealTime", Regex("成交时间[：:\\s]*($TIME_PAT)"))

        // 收货地址：展开后的信息块是「收货地址 <地址文本> 复制」的连排形式，
        // 取标签之后、下一个标签（买家昵称/下单时间…）之前的文本。
        val address = Regex(
            "收货地址\\s*([\\u4e00-\\u9fa5A-Za-z0-9\\s*\\-]{4,60}?)\\s*(?=复制|买家昵称|卖家昵称|下单时间|付款时间|交易时间)"
        ).find(joined)?.groupValues?.get(1)?.trim()
            ?.replace(Regex("\\s+"), " ")
            .orEmpty()

        val status = STATUSES.firstOrNull { joined.contains(it) }.orEmpty()

        // 金额：优先「成交价」之后的值
        val amount = run {
            val i = clean.indexOfFirst { it.startsWith("成交价") }
            val candidate = if (i >= 0) clean.getOrNull(i + 1).orEmpty()
            else clean.firstOrNull { it.startsWith("¥") || it.startsWith("￥") }.orEmpty()
            (PRICE.find(candidate) ?: PRICE.find(joined))
                ?.groupValues?.get(1)?.let { "¥$it" }.orEmpty()
        }

        // 标题：树里第一个商品名节点。
        // 注意排除已被「买家昵称/卖家昵称」等消费掉的值，否则会把对方昵称当标题。
        val consumed = values.values.toSet()
        val title = clean.firstOrNull { s ->
            s.length in 4..80 && s.any { it.code > 127 } &&
                SKIP_PREFIX.none { s.startsWith(it) } && !s.contains("复制") &&
                s !in STATUSES && !TIME.matches(s) && s !in consumed
        }.orEmpty()

        return Parsed(
            status = status,
            title = title,
            amount = amount,
            orderNo = orderNo,
            snapshot = values["snapshot"].orEmpty(),
            alipayTradeNo = alipay,
            shippingAddress = address.ifEmpty { values["address"].orEmpty() },
            orderTime = orderTime,
            payTime = payTime,
            shipTime = shipTime,
            dealTime = dealTime
        )
    }

    /**
     * 从详情页文本里取出支付宝交易号。
     *
     * 值的位置是确定的：紧跟在「支付宝交易号」标签之后，到「复制」或下一个标签为止。
     * 详情页里它偶尔会被零宽字符/空格拆开显示，所以把这段区间内的非数字全部去掉再拼起来。
     *
     * **只校验长度（20~32 位），不校验前缀。**
     * 已付款订单形如 `2026010100000000000000000001`（20 + 年份 + 24 位），
     * 但未付款 / 已关闭的订单闲鱼展示的是另一套号，形如
     * `11110000000000000000000000101`、`11020000000000000000000000202`。
     * 早先按 `^20[0-9]{23,26}$` 校验，把这批订单的交易号整片丢掉了。
     */
    private fun splitTradeNo(text: String): String {
        val i = text.indexOf("支付宝交易号")
        if (i < 0) return ""
        var tail = text.substring(i + "支付宝交易号".length)
        for (stop in listOf("复制", "商家订单号", "收货地址", "下单时间", "买家昵称")) {
            val j = tail.indexOf(stop)
            if (j > 0) tail = tail.substring(0, j)
        }
        val digits = Regex("\\D").replace(tail, "")
        return if (digits.length in 20..32) digits else ""
    }

    /** 用整块文本解析（兼容非 WebView 的详情页形态） */
    fun parse(raw: CharSequence?): Parsed = parse(listOf(TextClean.normalize(raw)))

    /**
     * 解析「查看钱款」打开的支付宝账单页。
     *
     * 实测该页无障碍可读，未展开时上半部分已经是：
     *   账单详情 / 支出65元 / 支付时间 2026-04-29 20:56:52 / 付款方式 花呗
     *   商品说明 MCHOSE迈从Ace 60 Pro 磁轴键盘 / 更多
     * 展开「更多」后追加：
     *   创建时间      2026-02-10 20:50:23   <- 下单时间，不是付款时间
     *   订单号        2026010100000000000000000001   <- 支付宝交易号
     *   商家订单号     T200P9000000000000000003       <- 含闲鱼订单编号
     *
     * 付款时间取「支付时间」而不是「创建时间」：后者是交易创建时刻，
     * 实测与闲鱼详情页的「下单时间」相同，用作付款时间会差一分钟左右。
     *
     * 「商家订单号」里也含「订单号」三个字，必须用整节点精确匹配
     * 「订单号」才能拿到真正的支付宝交易号。
     */
    data class AlipayInfo(
        val tradeNo: String,      // 支付宝交易号
        val payTime: String,      // 支付时间（即付款时间）
        val merchantOrderNo: String,
        val amount: String
    )

    fun parseAlipay(nodes: List<String>): AlipayInfo {
        val clean = nodes.map { TextClean.normalize(it) }.filter { it.isNotEmpty() }
        val joined = clean.joinToString(" ")
        fun valueAfterExact(label: String): String {
            val i = clean.indexOfFirst { it.trim() == label }
            if (i < 0) return ""
            return clean.drop(i + 1).firstOrNull { it.isNotBlank() }.orEmpty()
        }
        // 支付宝交易号：「订单号」这个标签必须整节点精确匹配，
        // 因为「商家订单号」里也含「订单号」三个字。
        // 同样只校验长度不校验前缀（理由见 splitTradeNo）。
        val TRADE_RE = Regex("^[0-9]{20,32}$")
        val tradeNo = sequenceOf(
            valueAfterExact("订单号"),
            Regex("支付宝交易号[^0-9]*([0-9]{20,32})").find(joined)?.groupValues?.get(1)
                .orEmpty()
        ).firstOrNull { TRADE_RE.matches(it) }.orEmpty()
        val payTime = valueAfterExact("支付时间")
            .ifEmpty { valueAfterExact("付款时间") }
            .ifEmpty { TIME.find(joined)?.value.orEmpty() }
        val merchant = valueAfterExact("商家订单号")
        val amount = clean.firstOrNull { Regex("^[0-9]+(\\.[0-9]+)?元$").matches(it) }.orEmpty()
        return AlipayInfo(tradeNo, payTime, merchant, amount)
    }

    /**
     * 汇总缺失字段的真实原因。
     * 不同状态的订单披露的字段不同：未付款只有交易时间；
     * 退款/关闭订单不展示支付宝交易号与收货地址。
     */
    fun missingReason(p: Parsed): String {
        val missing = buildList {
            if (p.orderNo.isEmpty()) add("编号")
            if (p.snapshot.isEmpty()) add("交易快照(闲鱼仅提供说明文案,凭证需在页面单独下载)")
            if (p.alipayTradeNo.isEmpty()) add("支付宝交易号")
            if (p.shippingAddress.isEmpty()) add("收货地址")
            if (p.orderTime.isEmpty()) add("下单时间")
            if (p.payTime.isEmpty()) add("付款时间")
            if (p.shipTime.isEmpty()) add("发货时间")
            if (p.dealTime.isEmpty()) add("成交时间")
        }
        return if (missing.isEmpty()) "" else "缺失:" + missing.joinToString(",")
    }
}
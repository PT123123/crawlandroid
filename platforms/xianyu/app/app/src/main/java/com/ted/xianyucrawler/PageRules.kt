package com.ted.xianyucrawler

/**
 * 闲鱼页面的识别与导航。
 *
 * 页面的判定依据都来自实测：
 *  - 订单列表：有 6 个「第 N 个标签，共 6 个」tab
 *  - 订单详情：含「订单编号」，且没有 tab
 *  - 支付宝账单：含「商家订单号」或「账单详情」
 *  - 闲鱼账单：含「收入」和「年」（按月分组的收入汇总）
 *  - 我的页：含「我的交易」
 *
 * 「订单信息」这个节点在列表卡片和详情页里都出现，不能用来区分两者。
 */
enum class Page {
    ORDER_LIST, ORDER_DETAIL, ALIPAY_BILL, XY_BILL, MINE, HOME,
    PRODUCT, PROFILE, EDIT_PROFILE, GONE, OTHER, NOT_XY
}

object PageRules {

    fun classify(texts: List<String>, pkg: String?): Page {
        val has = { s: String -> texts.any { it.contains(s) } }
        val tabCount = texts.count { it.contains("个标签") }

        return when {
            tabCount >= 3 -> Page.ORDER_LIST
            has("商家订单号") || has("账单详情") -> Page.ALIPAY_BILL
            has("订单编号") -> Page.ORDER_DETAIL
            has("收入") && has("年") -> Page.XY_BILL
            has("我的交易") -> Page.MINE
            has("已被删除") || has("宝贝不存在") -> Page.GONE
            has("编辑资料") -> Page.EDIT_PROFILE
            has("立即购买") || has("聊一聊") -> Page.PRODUCT
            has("粉丝") && has("关注") -> Page.PROFILE
            has("鱼力值") || has("我的收藏") -> Page.HOME
            pkg != null && "alipay" in pkg -> Page.ALIPAY_BILL
            pkg != null && "idlefish" in pkg -> Page.OTHER
            else -> Page.NOT_XY
        }
    }

    /** 中文名，用于日志 */
    fun label(p: Page): String = when (p) {
        Page.ORDER_LIST -> "订单列表"
        Page.ORDER_DETAIL -> "订单详情"
        Page.ALIPAY_BILL -> "支付宝账单"
        Page.XY_BILL -> "闲鱼账单"
        Page.MINE -> "我的页"
        Page.HOME -> "闲鱼首页"
        Page.PRODUCT -> "商品详情(跑偏)"
        Page.PROFILE -> "个人主页(跑偏)"
        Page.EDIT_PROFILE -> "资料编辑(跑偏)"
        Page.GONE -> "宝贝已下架(跑偏)"
        Page.OTHER -> "闲鱼其它页"
        Page.NOT_XY -> "非闲鱼应用"
    }

    /** 是不是「停在详情页/其它页」这种需要退回列表的状态 */
    fun needsReturnToList(p: Page): Boolean = p in setOf(
        Page.ORDER_DETAIL, Page.ALIPAY_BILL, Page.XY_BILL,
        Page.PRODUCT, Page.PROFILE, Page.EDIT_PROFILE, Page.GONE, Page.OTHER
    )
}
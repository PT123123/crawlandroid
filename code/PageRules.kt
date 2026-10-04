package com.example.crawler

/**
 * 页面识别 —— 「现在在哪一页」。
 *
 * 两条铁律：
 *
 * **1. 不要用 `rootInActiveWindow().packageName` 判断页面。**
 *    在国产 ROM 下这个 API 可能返回系统窗口；
 *    更坑的是页面切换的瞬间它可能给你一个**过期的答案** ——
 *    你会基于过期信息做决策，现象完全没法推理。
 *
 * **2. 特征必须"排他"。**
 *    曾经用「包含『订单编号』」来判断订单详情页，
 *    但**列表页的卡片描述里也带着订单编号**，于是列表页被误判成详情页。
 *    后来换成「列表页有 6 个『第 N 个标签』tab、详情页没有」这个排他特征才稳。
 *
 * 页面名和特征都要换成你自己目标 App 的。
 */
enum class Page {
    /** 目标 App 的首页 */
    HOME,

    /** 「我的」这类个人中心 */
    MINE,

    /** 列表页 */
    LIST,

    /** 详情页 */
    DETAIL,

    /** 中途页：既不是列表也不是详情（常见于跨应用跳转后退回一半） */
    MIDWAY,

    /** 不在目标 App 里 */
    NOT_TARGET
}

object PageRules {

    /**
     * 核心判据：用一组**排他**文本特征分类。
     *
     * @param texts 当前页面的全部可读文本（`Nodes.texts()`）
     */
    fun classify(texts: List<String>): Page = when {
        // 列表页的排他特征：一组带序号的 tab。
        // 用「个标签」这种结构性文案比用业务词稳，因为业务词可能出现在别处。
        texts.any { it.contains("个标签") } -> Page.LIST

        // 「我的」页
        texts.any { it.contains("我的交易") } -> Page.MINE

        // 详情页：挑一个只在详情页出现的标签。
        // ⚠️ 一定要确认这个串**不会**在列表卡片里出现，否则会误判。
        texts.any { it.contains("成交时间") || it.contains("交易快照") } -> Page.DETAIL

        // 首页
        texts.any { it.contains("发布") && it.contains("消息") } -> Page.HOME

        texts.isEmpty() -> Page.MIDWAY

        else -> Page.NOT_TARGET
    }

    /** 人类可读的页面名，用于日志 */
    fun label(p: Page): String = when (p) {
        Page.HOME -> "首页"
        Page.MINE -> "我的"
        Page.LIST -> "列表页"
        Page.DETAIL -> "详情页"
        Page.MIDWAY -> "过渡/中间页"
        Page.NOT_TARGET -> "非目标应用"
    }

    /**
     * 这个页面是不是「进了死胡同」——既读不到列表也读不到详情，原地打转。
     *
     * 常见于跨应用跳转（比如点「查看详情」跳去另一个 App）之后只退了一半。
     * 遇到这种情况应该**重新导航回已知状态**，而不是继续在原地重试。
     */
    fun needsRenavigate(p: Page): Boolean =
        p == Page.MIDWAY || p == Page.NOT_TARGET
}

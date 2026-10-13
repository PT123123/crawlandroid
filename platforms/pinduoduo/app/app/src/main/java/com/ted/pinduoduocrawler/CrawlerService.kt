package com.ted.pinduoduocrawler

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.content.Intent
import android.graphics.Path
import android.graphics.Rect
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import java.io.File
import java.util.Locale
import org.json.JSONObject

/** Scans the Pinduoduo "My Orders / All" list, opens each order, and stores detail snapshots. */
class CrawlerService : AccessibilityService() {
    private enum class Phase { WAIT_LIST, WAIT_DETAIL, WAIT_RETURN }

    private val handler = Handler(Looper.getMainLooper())
    private var phase = Phase.WAIT_LIST
    private var outFile: File? = null
    private var logFile: File? = null
    private var failureFile: File? = null
    private var pendingCard: ListParser.Card? = null
    private val visitedCards = HashSet<String>()
    private val seenOrderNos = HashSet<String>()
    private var waitRounds = 0
    private var returnRetries = 0
    private var expandedMoreInfo = false
    private var moreInfoProbeRounds = 0
    private var expandedAddress = false
    private val pendingDetailLines = LinkedHashSet<String>()
    private var repairOnly = false
    private val repairTitleAttempts = LinkedHashMap<String, Int>()
    private val existingOrderNos = HashSet<String>()
    private var detailScrollRounds = 0
    private var unchangedDetailRounds = 0
    private var lastDetailPageSignature = ""
    private var lastListSignature = ""
    private var stagnantListRounds = 0
    @Volatile private var running = false

    override fun onServiceConnected() {
        instance = this
        CrawlerState.accessibilityAlive = true
        runCatching { startService(Intent(this, ControlService::class.java)) }
        log("无障碍服务已连接")
    }

    override fun onInterrupt() = Unit
    override fun onAccessibilityEvent(event: AccessibilityEvent?) = Unit
    override fun onDestroy() {
        running = false
        instance = null
        CrawlerState.accessibilityAlive = false
        super.onDestroy()
    }

    fun start(repair: Boolean = false) {
        if (running) return
        repairTitleAttempts.clear()
        existingOrderNos.clear()
        if (repair) {
            val targetFile = Store.repairTargetsFile(this)
            runCatching {
                targetFile.readLines(Charsets.UTF_8).forEach { line ->
                    val target = JSONObject(line)
                    val title = target.optString("title")
                    val attempts = target.optInt("attempts", 1)
                    if (title.isNotBlank() && attempts > 0) {
                        val key = titleKey(title)
                        repairTitleAttempts[key] = (repairTitleAttempts[key] ?: 0) + attempts
                    }
                }
                Store.knownOrderNosFile(this).readLines(Charsets.UTF_8)
                    .map(String::trim).filter(String::isNotEmpty).forEach(existingOrderNos::add)
            }.onFailure {
                CrawlerState.lastError = "补采目标清单读取失败：${it.javaClass.simpleName}"
                CrawlerState.phase = "补采未启动"
                return
            }
            if (repairTitleAttempts.isEmpty()) {
                CrawlerState.lastError = "补采目标清单为空"
                CrawlerState.phase = "补采未启动"
                return
            }
        }
        running = true
        repairOnly = repair
        outFile = Store.ordersFile(this)
        logFile = Store.logFile(this)
        failureFile = Store.failuresFile(this)
        visitedCards.clear()
        seenOrderNos.clear()
        pendingCard = null
        waitRounds = 0
        returnRetries = 0
        expandedMoreInfo = false
        moreInfoProbeRounds = 0
        expandedAddress = false
        pendingDetailLines.clear()
        detailScrollRounds = 0
        unchangedDetailRounds = 0
        lastDetailPageSignature = ""
        lastListSignature = ""
        stagnantListRounds = 0
        phase = Phase.WAIT_LIST
        CrawlerState.running = true
        CrawlerState.phase = "等待拼多多订单列表"
        CrawlerState.collected = 0
        CrawlerState.queued = 0
        CrawlerState.lastError = ""
        CrawlerState.outFile = outFile?.absolutePath.orEmpty()
        log(if (repairOnly) "开始按历史漏项标题查漏补缺，${repairTitleAttempts.size} 个标题，最多 ${repairTitleAttempts.values.sum()} 笔" else "开始扫描拼多多「我的订单 / 全部」")
        handler.removeCallbacks(tick)
        handler.post(tick)
    }

    fun stop() {
        running = false
        handler.removeCallbacks(tick)
        CrawlerState.running = false
        CrawlerState.phase = "已停止"
        log("已停止")
    }

    private val tick = object : Runnable {
        override fun run() {
            if (!running) return
            val root = rootInActiveWindow
            val packageName = root?.packageName?.toString().orEmpty()
            if (root == null || !packageName.contains("pinduoduo", ignoreCase = true)) {
                CrawlerState.phase = "请切到拼多多订单列表"
                handler.postDelayed(this, 800)
                return
            }
            when (phase) {
                Phase.WAIT_LIST -> scanList(root)
                Phase.WAIT_DETAIL -> readDetail(root)
                Phase.WAIT_RETURN -> waitForList(root)
            }
            if (running) handler.postDelayed(this, 650)
        }
    }

    private fun scanList(root: AccessibilityNodeInfo) {
        val cards = ListParser.cards(root)
        if (cards.isEmpty()) {
            val labels = DetailParser.visibleTexts(root)
            if (labels.any { it.contains("没找到订单") && it.contains("试试切换账号") }) {
                stop()
                CrawlerState.phase = "扫描结束（已到订单列表底部）"
                log("订单列表底部已确认")
                return
            }
            CrawlerState.phase = "未识别订单列表，等待页面"
            return
        }
        CrawlerState.phase = "扫描订单列表"
        CrawlerState.queued = cards.size
        val next = cards.firstOrNull { card ->
            card.visitKey !in visitedCards &&
                (!repairOnly || (repairTitleAttempts[titleKey(card.title)] ?: 0) > 0)
        }
        if (next == null && repairOnly) {
            cards.filter { it.visitKey !in visitedCards }.forEach { visitedCards.add(it.visitKey) }
            if (repairTitleAttempts.isEmpty()) {
                stop()
                CrawlerState.phase = "历史漏项标题查补完成"
                log("所有历史漏项标题均已处理")
                return
            }
        }
        if (next != null) {
            pendingCard = next
            if (repairOnly) consumeRepairTarget(next)
            expandedMoreInfo = false
            moreInfoProbeRounds = 0
            expandedAddress = false
            pendingDetailLines.clear()
            detailScrollRounds = 0
            unchangedDetailRounds = 0
            lastDetailPageSignature = ""
            waitRounds = 0
            phase = Phase.WAIT_DETAIL
            if (!click(next.statusNode)) {
                recordFailure(next, "订单状态行点击失败")
                log("状态行无法点击：${next.status} / ${next.title.take(36)}")
                visitedCards.add(next.visitKey)
                pendingCard = null
                phase = Phase.WAIT_LIST
            } else {
                log("打开订单：${next.status} / ${next.title.take(48)}")
            }
            return
        }

        val signature = cards.joinToString("|") { it.visitKey.substringBeforeLast('|') }
        if (signature == lastListSignature) stagnantListRounds++
        else {
            lastListSignature = signature
            stagnantListRounds = 0
        }
        if (stagnantListRounds >= 5) {
            stop()
            CrawlerState.phase = "扫描结束（列表连续多轮无新订单）"
            return
        }
        val scrollable = findListScroller(root)
        if (scrollable == null || !scrollable.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD)) {
            stagnantListRounds++
            if (stagnantListRounds >= 5) {
                stop()
                CrawlerState.phase = "扫描结束（列表到底）"
            }
        }
    }

    private fun readDetail(root: AccessibilityNodeInfo) {
        val card = pendingCard ?: run { phase = Phase.WAIT_LIST; return }
        val lines = DetailParser.visibleTexts(root)
        pendingDetailLines.addAll(lines)
        val orderNo = DetailParser.findOrderNo(pendingDetailLines.toList())
        if (repairOnly && orderNo != null && orderNo in existingOrderNos) {
            log("标题候选对应订单已在原始数据中，跳过展开：${orderNo}")
            beginReturn()
            return
        }
        val moreInfo = findMoreInfoDisclosure(root)
        if (moreInfo != null && !expandedMoreInfo) {
            expandedMoreInfo = true
            waitRounds = 0
            if (!click(moreInfo)) log("无法展开订单信息，继续读取当前详情")
            else {
                CrawlerState.phase = "展开更多订单信息"
                log("已点击更多订单信息区域")
                return
            }
        }
        if (moreInfo == null && !expandedMoreInfo && moreInfoProbeRounds < 3) {
            // Some layouts expose the order number or disclosure row only after the WebView settles.
            moreInfoProbeRounds++
            CrawlerState.phase = "等待订单信息展开控件 ($moreInfoProbeRounds/3)"
            return
        }
        if (moreInfo == null && !expandedMoreInfo) {
            expandedMoreInfo = true
            log("未识别到订单信息展开控件，按当前可见详情继续读取")
        }
        if (orderNo == null) {
            val signature = lines.joinToString("|")
            if (detailScrollRounds > 0 && signature == lastDetailPageSignature) {
                unchangedDetailRounds++
                if (unchangedDetailRounds >= 3) {
                    failCurrentDetail(card, "详情多次滚动后仍未读到订单编号")
                    return
                }
                if (gestureScrollDetail(root)) {
                    detailScrollRounds++
                    CrawlerState.phase = "手势下滑查找订单编号 ($unchangedDetailRounds/3)"
                    log("无障碍滚动未改变详情内容，改用手势继续下滑")
                    return
                }
            } else {
                unchangedDetailRounds = 0
            }
            if (detailScrollRounds >= 24) {
                failCurrentDetail(card, "订单详情滚动上限后仍未读到订单编号")
                return
            }
            lastDetailPageSignature = signature
            val scroller = findDetailScroller(root)
            if (scroller != null && scroller.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD)) {
                detailScrollRounds++
                CrawlerState.phase = "下滑查找订单编号 ($detailScrollRounds)"
                log("订单号尚未显示，下滑订单详情区域 ($detailScrollRounds)")
                return
            }
            waitRounds++
            CrawlerState.phase = "等待订单详情渲染 ($waitRounds/24)"
            if (waitRounds >= 24) failCurrentDetail(card, "等待详情超时，未读到订单编号")
            return
        }
        if (!expandedAddress) {
            val addressExpand = findAddressExpand(root)
            expandedAddress = true
            if (addressExpand != null) {
                waitRounds = 0
                if (click(addressExpand)) {
                    CrawlerState.phase = "展开收货地址"
                    log("已展开收货信息区域")
                    return
                }
                log("收货信息区域无法点击，继续读取当前详情")
            }
        }
        val signature = lines.joinToString("|")
        if (detailScrollRounds > 0 && signature == lastDetailPageSignature) {
            log("订单详情滚动后内容未变，按已到底处理")
            saveCurrentOrder(card)
            return
        }
        if (detailScrollRounds >= 24) {
            log("订单详情已达滚动上限，保存已读取内容")
            saveCurrentOrder(card)
            return
        }
        lastDetailPageSignature = signature
        val scroller = findDetailScroller(root)
        if (scroller != null && scroller.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD)) {
            detailScrollRounds++
            CrawlerState.phase = "下滑读取订单详情 ($detailScrollRounds)"
            log("已下滑订单详情区域 ($detailScrollRounds)")
            return
        }
        saveCurrentOrder(card)
    }

    private fun failCurrentDetail(card: ListParser.Card, reason: String) {
        CrawlerState.lastError = "$reason：${card.title.take(40)}"
        recordFailure(card, reason)
        log("!! ${CrawlerState.lastError}")
        visitedCards.add(card.visitKey)
        beginReturn()
    }

    private fun consumeRepairTarget(card: ListParser.Card) {
        val key = titleKey(card.title)
        val remaining = (repairTitleAttempts[key] ?: 0) - 1
        if (remaining > 0) repairTitleAttempts[key] = remaining else repairTitleAttempts.remove(key)
    }

    private fun gestureScrollDetail(root: AccessibilityNodeInfo): Boolean {
        val scroller = findDetailScroller(root) ?: return false
        val rect = Rect().also { scroller.getBoundsInScreen(it) }
        if (rect.isEmpty || rect.height() < 400) return false
        val x = rect.exactCenterX()
        val startY = (rect.bottom - 160).coerceAtMost(rect.bottom - 20).toFloat()
        val endY = (rect.top + 180).coerceAtLeast(rect.top + 20).toFloat()
        val path = Path().apply {
            moveTo(x, startY)
            lineTo(x, endY)
        }
        val gesture = GestureDescription.Builder()
            .addStroke(GestureDescription.StrokeDescription(path, 0, 420))
            .build()
        return dispatchGesture(gesture, null, null)
    }

    private fun saveCurrentOrder(card: ListParser.Card) {
        val record = DetailParser.parse(pendingDetailLines.toList(), card)
        if (record.orderNo.isBlank()) {
            CrawlerState.lastError = "订单详情编号为空，已跳过：${card.title.take(40)}"
            log("!! ${CrawlerState.lastError}")
        } else if (seenOrderNos.add(record.orderNo)) {
            Store.append(outFile!!, record.toJson())
            CrawlerState.collected = seenOrderNos.size
            log("已保存 ${record.orderNo} / ${record.status} / ${record.title.take(36)}")
        } else log("订单已采过，跳过重复编号 ${record.orderNo}")
        if (repairOnly && record.orderNo.isNotBlank()) existingOrderNos.add(record.orderNo)
        beginReturn()
    }

    private fun recordFailure(card: ListParser.Card, reason: String) {
        val json = listOf(
            "reason" to reason,
            "shop" to card.shop,
            "title" to card.title,
            "status" to card.status,
            "list_top" to card.top.toString(),
            "visit_key" to card.visitKey
        ).joinToString(prefix = "{", postfix = "}") { (key, value) ->
            "${OrderRecord.quote(key)}:${OrderRecord.quote(value)}"
        }
        failureFile?.let { Store.append(it, json) }
    }

    private fun findDetailScroller(root: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        val candidates = ArrayList<Pair<AccessibilityNodeInfo, Int>>()
        fun walk(node: AccessibilityNodeInfo?) {
            if (node == null) return
            val rect = Rect().also { node.getBoundsInScreen(it) }
            val className = node.className?.toString().orEmpty()
            if (node.isScrollable && !className.contains("HorizontalScrollView") &&
                rect.height() > rect.width() / 2 && rect.height() > 400
            ) candidates.add(node to (rect.width() * rect.height()))
            for (i in 0 until node.childCount) walk(node.getChild(i))
        }
        walk(root)
        return candidates.maxByOrNull { it.second }?.first
    }

    private fun beginReturn() {
        phase = Phase.WAIT_RETURN
        waitRounds = 0
        returnRetries = 0
        expandedMoreInfo = false
        moreInfoProbeRounds = 0
        expandedAddress = false
        performGlobalAction(GLOBAL_ACTION_BACK)
    }

    private fun titleKey(title: String): String = TextClean.normalize(title).lowercase(Locale.ROOT)

    private fun waitForList(root: AccessibilityNodeInfo) {
        if (ListParser.cards(root).isNotEmpty()) {
            pendingCard?.let { visitedCards.add(it.visitKey) }
            pendingCard = null
            phase = Phase.WAIT_LIST
            waitRounds = 0
            returnRetries = 0
            if (repairOnly && repairTitleAttempts.isEmpty()) {
                stop()
                CrawlerState.phase = "历史漏项标题查补完成"
                log("所有历史漏项标题均已处理")
            }
            return
        }
        waitRounds++
        CrawlerState.phase = "返回订单列表 ($waitRounds/8)"
        if (waitRounds >= 8 && returnRetries < 1) {
            returnRetries++
            waitRounds = 0
            performGlobalAction(GLOBAL_ACTION_BACK)
        } else if (waitRounds >= 16) {
            CrawlerState.lastError = "无法返回订单列表，已暂停采集"
            stop()
        }
    }

    private fun click(node: AccessibilityNodeInfo): Boolean {
        if (node.isClickable && node.performAction(AccessibilityNodeInfo.ACTION_CLICK)) return true
        val rect = Rect().also { node.getBoundsInScreen(it) }
        if (rect.isEmpty) return false
        val path = Path().apply { moveTo(rect.exactCenterX(), rect.exactCenterY()) }
        return dispatchGesture(
            GestureDescription.Builder().addStroke(GestureDescription.StrokeDescription(path, 0, 80)).build(),
            null,
            null
        )
    }

    /** Some PDD order states collapse the recipient/address block behind its own “展开” control. */
    private fun findAddressExpand(root: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        fun descendantExpand(node: AccessibilityNodeInfo?): AccessibilityNodeInfo? {
            if (node == null) return null
            val text = TextClean.normalize(node.contentDescription).ifEmpty { TextClean.normalize(node.text) }
            if (text == "展开" && node.isClickable) return node
            for (i in 0 until node.childCount) {
                descendantExpand(node.getChild(i))?.let { return it }
            }
            return null
        }
        fun walk(node: AccessibilityNodeInfo?): AccessibilityNodeInfo? {
            if (node == null) return null
            val text = TextClean.normalize(node.contentDescription).ifEmpty { TextClean.normalize(node.text) }
            if (text.contains("收货人信息") || text.contains("收货地址")) {
                descendantExpand(node)?.let { return it }
            }
            for (i in 0 until node.childCount) walk(node.getChild(i))?.let { return it }
            return null
        }
        return walk(root)
    }

    /** Find the disclosure text, then climb to its clickable container; PDD often splits these nodes. */
    private fun findMoreInfoDisclosure(root: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        fun clickableAncestor(node: AccessibilityNodeInfo?): AccessibilityNodeInfo? {
            var current = node
            for (depth in 0 until 8) {
                val candidate = current ?: return null
                val rect = Rect().also { candidate.getBoundsInScreen(it) }
                if (candidate.isClickable && rect.height() in 24..900) return candidate
                current = candidate.parent
            }
            return null
        }
        fun findDirect(node: AccessibilityNodeInfo?): AccessibilityNodeInfo? {
            if (node == null) return null
            val ownText = TextClean.normalize(node.contentDescription).ifEmpty { TextClean.normalize(node.text) }
            if (isMoreOrderInfo(ownText)) {
                clickableAncestor(node)?.let { return it }
                val rect = Rect().also { node.getBoundsInScreen(it) }
                if (!rect.isEmpty && rect.height() in 24..300) return node
            }
            for (i in 0 until node.childCount) findDirect(node.getChild(i))?.let { return it }
            return null
        }
        findDirect(root)?.let { return it }

        // Fallback for labels split across sibling text nodes inside a clickable button.
        var best: AccessibilityNodeInfo? = null
        var bestArea = Long.MAX_VALUE
        fun walk(node: AccessibilityNodeInfo?): String {
            if (node == null) return ""
            val ownText = TextClean.normalize(node.contentDescription).ifEmpty { TextClean.normalize(node.text) }
            val parts = ArrayList<String>()
            if (ownText.isNotEmpty()) parts.add(ownText)
            for (i in 0 until node.childCount) {
                val childText = walk(node.getChild(i))
                if (childText.isNotEmpty()) parts.add(childText)
            }
            val combined = parts.distinct().joinToString(" ")
            val rect = Rect().also { node.getBoundsInScreen(it) }
            val height = rect.height()
            if (node.isClickable && height in 24..900 && isMoreOrderInfo(combined)) {
                val area = rect.width().toLong() * height.toLong()
                if (area < bestArea) {
                    best = node
                    bestArea = area
                }
            }
            return combined
        }
        walk(root)
        return best
    }

    /** PDD varies this disclosure label across order states and app versions. */
    private fun isMoreOrderInfo(text: String): Boolean {
        val indicatesMore = text.contains("更多") || text.contains("查看") || text.contains("展开") || text.contains("详情")
        val indicatesOrderInfo = text.contains("订单") || text.contains("优惠") || text.contains("信息")
        return indicatesMore && indicatesOrderInfo && !text.contains("物流")
    }

    private fun findListScroller(root: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        var recycler: AccessibilityNodeInfo? = null
        fun walk(node: AccessibilityNodeInfo?) {
            if (node == null || recycler != null) return
            if (node.isScrollable && node.className?.contains("RecyclerView") == true) {
                recycler = node
                return
            }
            for (i in 0 until node.childCount) walk(node.getChild(i))
        }
        walk(root)
        return recycler ?: findScrollable(root)
    }

    private fun findScrollable(root: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        if (root.isScrollable && root.className?.contains("HorizontalScrollView") != true) return root
        for (i in 0 until root.childCount) root.getChild(i)?.let { findScrollable(it)?.let { hit -> return hit } }
        return null
    }

    fun dumpScreen(): String {
        val root = rootInActiveWindow
        val nodes = ArrayList<String>()
        fun walk(node: AccessibilityNodeInfo?, depth: Int) {
            if (node == null || nodes.size >= 1600) return
            val value = TextClean.normalize(node.contentDescription).ifEmpty { TextClean.normalize(node.text) }
            val rect = Rect().also { node.getBoundsInScreen(it) }
            nodes.add(
                "{\"depth\":$depth,\"class\":${OrderRecord.quote(node.className?.toString().orEmpty())}," +
                    "\"text\":${OrderRecord.quote(value)},\"clickable\":${node.isClickable}," +
                    "\"scrollable\":${node.isScrollable},\"bounds\":\"${rect.left},${rect.top},${rect.right},${rect.bottom}\"}"
            )
            for (i in 0 until node.childCount) walk(node.getChild(i), depth + 1)
        }
        walk(root, 0)
        return "{\"package\":${OrderRecord.quote(root?.packageName?.toString().orEmpty())}," +
            "\"nodes\":[${nodes.joinToString(",") }]}"
    }

    private fun log(message: String) {
        Log.i("PddCrawler", message)
        CrawlerState.log(message)
        logFile?.let { Store.append(it, message) }
    }

    companion object { @Volatile var instance: CrawlerService? = null }
}

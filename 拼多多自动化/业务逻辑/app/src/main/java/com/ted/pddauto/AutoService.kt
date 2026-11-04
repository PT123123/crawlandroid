package com.ted.pddauto

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.content.Intent
import android.graphics.Path
import android.graphics.Rect
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import java.io.File

/**
 * 拼多多「关键词 → 搜索页初筛 → 商品详情」自动化状态机。
 *
 * 三条硬约束：
 * - 一个节拍只做一件事（读页 / 滚动 / 点击 / 置位），任何地方都不 sleep；等渲染靠跨周期计数。
 * - 落盘交给 AutoStore 的写线程，节拍只往队列塞一行；电脑拔掉线采集照跑。
 * - 原始证据（整屏节点树）先落地，字段解析在电脑端做；改解析不必重新装机。
 */
class AutoService : AccessibilityService() {

    private enum class Phase {
        IDLE, OPEN_LIST, SETTLE_LIST, SETTLE_SCROLL, SCAN_LIST, OPEN_CARD, SETTLE_DETAIL, READ_DETAIL,
        BACK_TO_LIST, ENTRY_OPEN, ENTRY_SETTLE, ENTRY_TYPE, ENTRY_SUGGEST
    }

    private val handler = Handler(Looper.getMainLooper())
    private var phase = Phase.IDLE
    private var config = Config()
    private var screensFile: File? = null
    private var eventsFile: File? = null
    private var keywordFile: File? = null
    private var logFile: File? = null
    private var stateFile: File? = null
    private var targets: List<String> = emptyList()

    private val pool = KeywordPool { keyword, source, parent, depth, status, note ->
        keywordFile?.let { file ->
            AutoStore.append(
                file,
                Json.line(
                    listOf(
                        "ts" to Json.str(AutoStore.clock()),
                        "keyword" to Json.str(keyword),
                        "source" to Json.str(source),
                        "parent" to Json.str(parent),
                        "depth" to Json.num(depth),
                        "status" to Json.str(status),
                        "note" to Json.str(note)
                    )
                )
            )
        }
    }

    private var screenSeq = 0
    private var stateSeq = 0
    private var lastScreenSignature = ""
    private var lastDumpSignature = ""
    private var lastListSignature = ""
    private var settleRounds = 0
    private var scanRounds = 0
    /** 慢滚后的等待节拍数与签名，用来确认列表真的停下来才开始读。 */
    private var settleBeats = 0
    private var settleStartSignature = ""
    private var settlePreviousSignature = ""
    private var settleUsedBeats = 0
    /** 内容稳定之后该回哪个阶段：正常回扫描，回找时回「点开这张卡」。 */
    private var settleNextPhase = Phase.SCAN_LIST
    /** 上一次扫描时每张卡的 top 坐标；本次用同名卡的位移量出「这一滚走了多少像素」。 */
    private var scanAnchors = HashMap<String, Int>()
    private var lastScrollPx = 0
    private var stagnantRounds = 0
    private var huntRounds = 0
    private var huntForward = true
    private var huntLastSignature = ""
    private var huntStuck = 0
    private var detailScreens = 0
    private var detailUnchanged = 0
    private val detailTextSeen = HashSet<String>()
    private var backRounds = 0
    private var foregroundRounds = 0
    private var detailsForKeyword = 0
    private var startAtMs = 0L
    private var sortByApplied = false
    private var expansionDone = true
    private var entryStageTried = false
    private var chipsHarvested = false
    private val visitedKeys = HashSet<String>()
    private val cardsLogged = HashSet<String>()
    private val openQueue = ArrayDeque<String>()
    /** 卡片在第几屏过筛：回找时决定往上滚还是往下滚，别往反方向空滚。 */
    private val cardRounds = HashMap<String, Int>()
    private var currentEntryText = ""

    @Volatile private var running = false
    @Volatile private var pauseRequested = false

    override fun onServiceConnected() {
        instance = this
        AutoState.accessibilityAlive = true
        AutoStore.base(this)
        runCatching { startService(Intent(this, ControlService::class.java)) }
        config = Config.load(AutoStore.configFile(this))
        logFile = AutoStore.logFile(this)
        stateFile = AutoStore.stateFile(this)
        AutoState.outDir = AutoStore.base(this).absolutePath
        handler.removeCallbacks(tick)
        handler.post(tick)
        log("无障碍服务已连接，控制端口 ${ControlService.PORT}，暂存目录 ${AutoState.outDir}")
    }

    override fun onInterrupt() = Unit
    override fun onAccessibilityEvent(event: AccessibilityEvent?) = Unit

    override fun onDestroy() {
        running = false
        instance = null
        AutoState.accessibilityAlive = false
        handler.removeCallbacks(tick)
        super.onDestroy()
    }

    // ---- 对外动作（控制端线程调用，不在采集节拍上） ----
    fun start(keywords: List<String>, params: Map<String, String>): String {
        if (running) return "已在运行"
        config = Config.load(AutoStore.configFile(this)).applied(params)
        writeNow(AutoStore.configFile(this), config.toProperties())
        targets = readLines(AutoStore.targetsFile(this))
        val session = AutoStore.stamp()
        screensFile = AutoStore.screensFile(this, session)
        eventsFile = AutoStore.eventsFile(this, session)
        keywordFile = AutoStore.keywordsFile(this)
        logFile = AutoStore.logFile(this)
        stateFile = AutoStore.stateFile(this)
        AutoState.session = session
        AutoState.outDir = AutoStore.base(this).absolutePath

        val seeds = (readLines(AutoStore.seedsFile(this)) + keywords).filter { it.isNotBlank() }
            .let { if (params["fresh"] == "1") keywords.distinct() else it }
        writeNow(AutoStore.seedsFile(this), seeds.joinToString("\n"))
        if (params["fresh"] == "1") pool.resetDone()
        seeds.forEach { pool.add(it, "seed", "", 0, config.expansionMaxQueue) }
        if (pool.nextPending(config.expansionMaxDepth) == null) return "关键词队列为空：给我一个 --keyword 或写进暂存目录 seeds.txt"

        resetRun()
        running = true
        pauseRequested = config.startPaused
        AutoState.running = true
        AutoState.paused = pauseRequested
        AutoState.lastError = ""
        AutoState.keywordsPending = pool.pendingCount()
        setPhase("准备搜索")
        log("开始：模式 ${config.mode}，队列 ${pool.pendingCount()} 个关键词，每词最多开 ${config.maxProductsPerKeyword} 个详情，扩展=${config.expansionEnabled}")
        event("session_start", listOf("mode" to Json.str(config.mode), "config" to config.toJson(), "queue" to pool.snapshotJson()))
        handler.removeCallbacks(tick)
        handler.post(tick)
        return "ok"
    }

    fun stop(reason: String = "电脑端停止") {
        if (!running) return
        running = false
        AutoState.running = false
        setPhase("已停止")
        event("session_stop", listOf("reason" to Json.str(reason)))
        val flushed = AutoStore.flush()
        log("已停止（$reason）；${AutoStore.stats()}${if (flushed) "" else "，落盘等待超时"}")
    }

    fun pause() {
        pauseRequested = true
        AutoState.paused = true
        setPhase("已暂停")
        log("已暂停")
    }

    fun resume() {
        pauseRequested = false
        AutoState.paused = false
        log("已继续")
    }

    fun enqueue(raw: List<String>, source: String, parent: String, depth: Int): String =
        raw.joinToString(",") { keyword -> "$keyword=${pool.add(keyword, source, parent, depth, config.expansionMaxQueue)}" }

    fun setTargets(lines: List<String>) {
        writeNow(AutoStore.targetsFile(this), lines.joinToString("\n"))
        targets = lines.filter { it.isNotBlank() }
        log("定向清单 ${targets.size} 条")
    }

    /** 丢弃还没开跑的扩展词；当前关键词这一轮照常收尾。 */
    fun clearQueue(): String {
        val dropped = pool.clearPending()
        AutoState.keywordsPending = pool.pendingCount()
        log("已清空待采队列（$dropped 个关键词）")
        return Json.line(listOf("ok" to Json.bool(true), "dropped" to Json.num(dropped)))
    }

    // ---- 控制端读写的门面（都在控制线程上执行，不占采集节拍） ----
    fun statusJson(): String = AutoState.snapshot(config.toJson(), pool.snapshotJson())

    fun queueJson(): String = pool.snapshotJson()

    fun knobsJson(): String = config.toJson()

    fun saveKnobs(body: String): String {
        val params = body.split('\n').mapNotNull { line ->
            val cut = line.indexOf('=')
            if (cut <= 0) null else line.substring(0, cut).trim() to line.substring(cut + 1).trim()
        }.toMap()
        config = Config.load(AutoStore.configFile(this)).applied(params)
        writeNow(AutoStore.configFile(this), config.toProperties())
        log("配置已更新（运行中下一轮生效）")
        return config.toJson()
    }

    fun saveTargets(body: String): String {
        val lines = body.split('\n').map { it.trim() }.filter { it.isNotEmpty() }
        setTargets(lines)
        return Json.line(listOf("ok" to Json.bool(true), "targets" to Json.num(lines.size)))
    }

    fun startSearch(params: Map<String, String>): String {
        val keywords = (params["keyword"] ?: params["keywords"] ?: "")
            .split('|', '，', ',')
            .map { it.trim() }
            .filter { it.isNotEmpty() }
        if (keywords.isEmpty() && readLines(AutoStore.seedsFile(this)).isEmpty()) {
            return Json.line(listOf("ok" to Json.bool(false), "error" to Json.str("没有关键词：--keyword 或暂存目录 seeds.txt 至少给一个")))
        }
        if (params["force"] != "1" && PeerProbe.orderCrawlerRunning()) {
            AutoState.lastError = "拼多多订单采集器正在运行，两个采集器会抢同一个页面"
            return Json.line(listOf("ok" to Json.bool(false), "error" to Json.str(AutoState.lastError)))
        }
        val message = start(keywords, params)
        return Json.line(
            listOf(
                "ok" to Json.bool(message == "ok"),
                "message" to Json.str(message),
                "phase" to Json.str(AutoState.phase),
                "pending" to Json.num(pool.pendingCount())
            )
        )
    }

    fun stopSearch(reason: String) = stop(reason)

    /**
     * 节点树快照交给采集节拍产出：控制线程只置位和等结果，
     * 不跨线程去摸无障碍树（那会让节拍和读屏互相卡）。
     */
    fun requestScreenDump(): String {
        AutoState.dumpResult = ""
        AutoState.dumpRequested = true
        val deadline = System.currentTimeMillis() + 4_000
        while (AutoState.dumpRequested && System.currentTimeMillis() < deadline) {
            runCatching { Thread.sleep(60) }
        }
        return AutoState.dumpResult.ifEmpty {
            Json.line(
                listOf(
                    "ok" to Json.bool(false),
                    "error" to Json.str(if (pauseRequested) "已暂停，节拍不产快照" else "节拍 4 秒内未产出快照")
                )
            )
        }
    }

    private fun resetRun() {
        screenSeq = 0
        stateSeq = 0
        lastScreenSignature = ""
        lastDumpSignature = ""
        lastListSignature = ""
        settleRounds = 0
        scanRounds = 0
        stagnantRounds = 0
        huntRounds = 0
        detailScreens = 0
        detailUnchanged = 0
        detailTextSeen.clear()
        backRounds = 0
        foregroundRounds = 0
        detailsForKeyword = 0
        sortByApplied = false
        expansionDone = !config.expansionEnabled
        entryStageTried = false
        chipsHarvested = false
        visitedKeys.clear()
        cardsLogged.clear()
        openQueue.clear()
        cardRounds.clear()
        scanAnchors.clear()
        settleBeats = 0
        settleStartSignature = ""
        settlePreviousSignature = ""
        settleUsedBeats = 0
        lastScrollPx = 0
        startAtMs = System.currentTimeMillis()
        AutoState.startedAtMs = startAtMs
        AutoState.runtimeLimitMin = config.maxRuntimeMinutes
        AutoState.cardsSeen = 0
        AutoState.cardsPassed = 0
        AutoState.detailsDone = 0
        AutoState.listScreens = 0
        AutoState.expansionsFound = 0
        AutoState.keywordsDone = 0
        phase = Phase.IDLE
    }

    // ---- 节拍 ----
    private val tick = object : Runnable {
        override fun run() {
            if (AutoState.dumpRequested) {
                AutoState.dumpResult = snapshot().dumpJson()
                AutoState.dumpRequested = false
            }
            if (!running) {
                // 空闲也保留这条循环：电脑端停采时仍要能读当前页面节点树排查。
                handler.postDelayed(this, 700)
                return
            }
            if (pauseRequested) {
                handler.postDelayed(this, 900)
                return
            }
            if (System.currentTimeMillis() - startAtMs > config.maxRuntimeMinutes * 60_000L) {
                stop("达到最长运行时间 ${config.maxRuntimeMinutes} 分钟")
                return
            }
            val page = snapshot()
            val onPinduoduo = page.packageName.contains("pinduoduo", ignoreCase = true)
            // OPEN_LIST 和 IDLE 本来就是靠深链把拼多多拉到前台的，不能被「前台不是拼多多」挡住；
            // 其余阶段要在别人家的页面上点卡片才是真的跑偏。
            if (!onPinduoduo && phase != Phase.IDLE && phase != Phase.OPEN_LIST) {
                foregroundRounds++
                setPhase("前台不是拼多多，等待中（$foregroundRounds）")
                if (foregroundRounds >= 60) {
                    AutoState.lastError = "前台连续 60 轮不是拼多多，已暂停；先确认没有别的操作占住屏幕"
                    pause()
                }
                handler.postDelayed(this, config.pollIntervalMs)
                return
            }
            if (onPinduoduo) foregroundRounds = 0
            val risk = if (onPinduoduo) page.riskBlocked else null
            if (risk != null) {
                dump("risk", page)
                AutoState.lastError = "页面出现风控文案「$risk」，已暂停；人工处理后用 resume 继续"
                pause()
                handler.postDelayed(this, config.pollIntervalMs)
                return
            }
            when (phase) {
                Phase.IDLE -> beginKeyword()
                Phase.OPEN_LIST -> openList()
                Phase.SETTLE_LIST -> settleList(page)
                Phase.SETTLE_SCROLL -> settleScroll(page)
                Phase.SCAN_LIST -> scanList(page)
                Phase.OPEN_CARD -> openCard(page)
                Phase.SETTLE_DETAIL -> settleDetail(page)
                Phase.READ_DETAIL -> readDetail(page)
                Phase.BACK_TO_LIST -> backToList(page)
                Phase.ENTRY_OPEN -> entryOpen(page)
                Phase.ENTRY_SETTLE -> entrySettle(page)
                Phase.ENTRY_TYPE -> entryType(page)
                Phase.ENTRY_SUGGEST -> entrySuggest(page)
            }
            if (running) handler.postDelayed(this, config.pollIntervalMs)
        }
    }

    private fun snapshot(): PageSnapshot =
        PageSnapshot.build(rootInActiveWindow, resources.displayMetrics.widthPixels, resources.displayMetrics.heightPixels)

    private fun beginKeyword() {
        val entry = pool.nextPending(config.expansionMaxDepth)
        if (entry == null) {
            stop("关键词队列已跑完")
            return
        }
        pool.mark(entry, KeywordPool.Status.RUNNING)
        AutoState.keyword = entry.keyword
        AutoState.keywordsPending = pool.pendingCount()
        AutoState.keywordsDone = pool.doneCount()
        settleRounds = 0
        scanRounds = 0
        stagnantRounds = 0
        huntRounds = 0
        detailsForKeyword = 0
        sortByApplied = false
        expansionDone = !config.expansionEnabled
        entryStageTried = false
        chipsHarvested = false
        visitedKeys.clear()
        cardsLogged.clear()
        openQueue.clear()
        cardRounds.clear()
        scanAnchors.clear()
        settleBeats = 0
        settleStartSignature = ""
        settlePreviousSignature = ""
        settleUsedBeats = 0
        lastScrollPx = 0
        lastListSignature = ""
        lastScreenSignature = ""
        lastDumpSignature = ""
        setPhase("搜索「${entry.keyword}」")
        log("关键词「${entry.keyword}」（来源 ${entry.source}，深度 ${entry.depth}）")
        event(
            "keyword_start",
            keywordFields(entry.keyword) + listOf("source" to Json.str(entry.source), "depth" to Json.num(entry.depth))
        )
        phase = Phase.OPEN_LIST
    }

    private fun openList() {
        if (AutoState.keyword.isBlank()) {
            phase = Phase.IDLE
            return
        }
        openSearchResult(AutoState.keyword)
        settleRounds = 0
        lastListSignature = ""
        phase = Phase.SETTLE_LIST
    }

    private fun settleList(page: PageSnapshot) {
        if (page.isSearchResult) {
            if (config.sortBy.isNotEmpty() && !sortByApplied) {
                val tab = page.sortTabs().firstOrNull { it.readable == config.sortBy }
                if (tab != null && click(tab)) {
                    sortByApplied = true
                    settleRounds = 0
                    log("已按「${config.sortBy}」重排搜索结果")
                    return
                }
                sortByApplied = true
                log("没找到「${config.sortBy}」排序入口，沿用当前排序")
            }
            settleRounds++
            if (settleRounds < 3) return
            scanRounds = 0
            stagnantRounds = 0
            lastScreenSignature = ""
            lastListSignature = ""
            phase = Phase.SCAN_LIST
            return
        }
        settleRounds++
        if (settleRounds == 6) dump("list_missing", page)
        if (settleRounds >= 12) {
            AutoState.lastError = "搜索结果页未渲染：${AutoState.keyword}"
            event("keyword_failed", keywordFields(AutoState.keyword) + listOf("reason" to Json.str("搜索结果页超时")))
            failCurrentKeyword("搜索结果页超时")
            return
        }
        if (page.isSearchEntry || page.isDetail || page.visibleText.contains("返回首页")) {
            performGlobalAction(GLOBAL_ACTION_BACK)
        }
    }

    private fun scanList(page: PageSnapshot) {
        val cards = page.cards()
        if (cards.isEmpty()) {
            stagnantRounds++
            setPhase("搜索结果为空，换页重试（$stagnantRounds）")
            if (stagnantRounds >= 3) finishListStage() else scrollList(page)
            return
        }
        val fresh = cards.count { it.key !in cardsLogged }
        val anchors = HashMap<String, Int>()
        cards.forEach { card -> anchors[card.key] = card.rect.top }
        // 用两屏都出现的同名卡当锚点，量这一滚实际走了多少像素（取中位数，避开底缘半露卡）
        val shared = anchors.keys.count { scanAnchors.containsKey(it) }
        val deltas = anchors.mapNotNull { (key, top) -> scanAnchors[key]?.let { it - top } }.sorted()
        val movedPx = if (deltas.isEmpty()) -1 else deltas[deltas.size / 2]
        scanAnchors = anchors
        if (config.expansionEnabled && !chipsHarvested && config.mode != "expand") {
            chipsHarvested = true
            val chips = page.filterChips().filter { TextUtil.attributeLike(it) }
            chips.forEach { chip -> offerExpansion("${AutoState.keyword} $chip", "chip", AutoState.keyword) }
            if (chips.isNotEmpty()) log("结果页属性 chip ${chips.size} 条进入扩展队列")
        }
        cards.forEachIndexed { index, card ->
            if (card.key in cardsLogged) return@forEachIndexed
            cardsLogged.add(card.key)
            val verdict = Screening.judge(card, config, targets)
            AutoState.cardsSeen++
            event("card_seen", keywordFields(AutoState.keyword) + listOf("card" to card.toJson(index, verdict)))
            if (card.key in visitedKeys) return@forEachIndexed
            visitedKeys.add(card.key)
            if (!verdict.pass) {
                log("初筛排除：${card.shortTitle.take(28)} ← ${verdict.reasons.lastOrNull().orEmpty()}")
                return@forEachIndexed
            }
            AutoState.cardsPassed++
            if (config.mode != "expand" && openQueue.size < config.maxProductsPerKeyword) {
                openQueue.addLast(card.key)
                cardRounds[card.key] = scanRounds + 1
                log("初筛通过：${card.shortTitle.take(28)}（第 ${scanRounds + 1} 屏，${card.priceText.take(24)}）")
            }
        }
        scanRounds++
        AutoState.listScreens = scanRounds
        dump("list", page)
        val signature = page.signature()
        if (signature == lastListSignature) stagnantRounds++ else stagnantRounds = 0
        lastListSignature = signature
        val box = page.listContainer()?.rect
        event(
            "list_scan", keywordFields(AutoState.keyword) + listOf(
                "round" to Json.num(scanRounds),
                "screen_size" to Json.str("${page.width}x${page.height}"),
                "container" to Json.str(box?.let { "${it.left},${it.top},${it.right},${it.bottom}" } ?: ""),
                "cards" to Json.num(cards.size),
                "fresh" to Json.num(fresh),
                "overlap" to Json.num(shared),
                "scroll_px" to Json.num(movedPx),
                "want_px" to Json.num(lastScrollPx),
                "settle_beats" to Json.num(settleUsedBeats)
            )
        )
        if (movedPx > 0 && box != null && movedPx > (box.height() * 0.55)) {
            log("这一滚走了 ${movedPx}px（屏高 ${box.height()}），比设定的慢滚步长大，中间有漏读风险")
        }
        // 队列满了也继续把这一页滑完：剩下的商品照样看一眼，只是不再多开详情。
        val enough = config.mode == "expand" ||
            scanRounds >= config.listMaxScreens ||
            stagnantRounds >= 3
        if (enough) finishListStage() else scrollList(page)
    }

    /** 慢滚之后先等内容长出来：新条目要一两拍才绑定文字，抢读会把空档当成「没有商品」。 */
    private fun settleScroll(page: PageSnapshot) {
        settleBeats++
        val signature = page.signature()
        if (signature == settleStartSignature) {
            // 手势没推动列表（被拦截或落点不在容器上）：退回整屏滚一次，别把「没动」当列表到底
            if (settleBeats >= 4) {
                log("慢滚 $settleBeats 拍没移动，退回整屏滚一次")
                page.listContainer()?.node?.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD)
                settleBeats = 0
                settleStartSignature = page.signature()
                settlePreviousSignature = ""
                lastScrollPx = page.listContainer()?.rect?.height() ?: lastScrollPx
            }
            return
        }
        val stable = signature == settlePreviousSignature
        settlePreviousSignature = signature
        if (stable && settleBeats >= config.listSettleBeats || settleBeats >= config.listSettleBeats * 3) {
            settleUsedBeats = settleBeats
            phase = settleNextPhase
        }
    }

    /** 列表阶段结束：先补关键词扩展，再逐个开详情。 */
    private fun finishListStage() {
        if (config.mode != "expand" && !expansionDone && !entryStageTried) {
            entryStageTried = true
            phase = Phase.ENTRY_OPEN
            return
        }
        expansionDone = true
        phase = if (openQueue.isEmpty()) Phase.IDLE else Phase.OPEN_CARD
        if (phase == Phase.IDLE) finishKeyword("本轮没有通过初筛的商品")
    }

    private fun openCard(page: PageSnapshot) {
        val key = openQueue.firstOrNull()
        if (key == null) {
            finishKeyword("本关键词详情已采完")
            return
        }
        val cards = page.cards()
        val card = cards.firstOrNull { it.key == key }
        if (card == null) {
            huntRounds++
            setPhase("在列表里回找商品（$huntRounds）")
            if (huntRounds == 1) {
                // 扫描是从上往下滚的，过筛那张多半在视野上方；只朝下滚就永远追不上它。
                huntForward = (cardRounds[key] ?: scanRounds) >= scanRounds
                huntLastSignature = page.signature()
                huntStuck = 0
                dump("hunt", page)
                log("回找：那张在第 ${cardRounds[key] ?: 0} 屏，先往${if (huntForward) "下" else "上"}滚")
            }
            // 慢滚一步只有 0.35 屏，回找同样步数要走三倍的轮数才够覆盖当初扫过的距离
            if (huntRounds >= config.listMaxScreens * 3) {
                openQueue.removeFirst()
                huntRounds = 0
                event(
                    "card_gone",
                    keywordFields(AutoState.keyword) + listOf(
                        "card_key" to Json.str(key),
                        "seen_round" to Json.num(cardRounds[key] ?: -1),
                        "cards_on_screen" to Json.num(cards.size)
                    )
                )
                log("列表里已找不到该商品，跳过（当屏 ${cards.size} 张）")
                phase = if (openQueue.isEmpty()) Phase.IDLE else Phase.OPEN_CARD
                if (phase == Phase.IDLE) finishKeyword("详情队列已清空")
                return
            }
            val signature = page.signature()
            if (signature == huntLastSignature) huntStuck++ else huntStuck = 0
            huntLastSignature = signature
            // 往上滚到头了（连续两轮画面没变）就掉头朝下找
            if (huntStuck >= 2 && !huntForward) huntForward = true
            if (huntForward) scrollList(page, next = Phase.OPEN_CARD) else scrollListBack(page)
            return
        }
        huntRounds = 0
        huntStuck = 0
        if (!click(card.clickTarget)) {
            openQueue.removeFirst()
            event("card_click_failed", keywordFields(AutoState.keyword) + listOf("card_key" to Json.str(key)))
            log("卡片无法点击，跳过：${card.shortTitle.take(24)}")
            phase = if (openQueue.isEmpty()) Phase.IDLE else Phase.OPEN_CARD
            if (phase == Phase.IDLE) finishKeyword("详情队列已清空")
            return
        }
        detailScreens = 0
        detailUnchanged = 0
        detailTextSeen.clear()
        settleRounds = 0
        lastScreenSignature = ""
        phase = Phase.SETTLE_DETAIL
        setPhase("打开商品详情")
        log("打开详情：${card.shortTitle.take(32)}")
        event("detail_open", keywordFields(AutoState.keyword) + listOf("card_key" to Json.str(key), "title" to Json.str(card.fullTitle)))
    }

    private fun settleDetail(page: PageSnapshot) {
        if (page.isDetail) {
            settleRounds++
            if (settleRounds >= 3) {
                lastScreenSignature = ""
                detailScreens = 0
                detailUnchanged = 0
                phase = Phase.READ_DETAIL
            }
            return
        }
        settleRounds++
        if (settleRounds >= 16) {
            event("detail_failed", keywordFields(AutoState.keyword) + listOf("reason" to Json.str("详情页未渲染"), "card_key" to Json.str(openQueue.firstOrNull().orEmpty())))
            dump("detail_timeout", page)
            openQueue.removeFirstOrNull()
            backRounds = 0
            phase = Phase.BACK_TO_LIST
            performGlobalAction(GLOBAL_ACTION_BACK)
        }
    }

    private fun readDetail(page: PageSnapshot) {
        val texts = page.readableTexts()
        val gained = texts.count { it !in detailTextSeen }
        if (gained > 0) {
            detailTextSeen.addAll(texts)
            detailScreens++
            detailUnchanged = 0
            dump("detail", page)
        } else {
            detailUnchanged++
        }
        setPhase("读取商品详情 ${AutoState.keyword}（$detailScreens/${config.detailMaxScreens}）")
        val scroller = page.detailScroller()
        val scrolled = scroller?.node?.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD) == true || gestureScroll(page, backward = false)
        val finished = detailScreens >= config.detailMaxScreens ||
            detailUnchanged >= 4 ||
            (!scrolled && detailScreens >= 2)
        if (!finished) return
        detailsForKeyword++
        AutoState.detailsDone++
        event(
            "detail_done",
            keywordFields(AutoState.keyword) + listOf(
                "card_key" to Json.str(openQueue.firstOrNull().orEmpty()),
                "screens" to Json.num(detailScreens)
            )
        )
        log("详情读完（$detailScreens 屏）")
        openQueue.removeFirstOrNull()
        backRounds = 0
        phase = Phase.BACK_TO_LIST
        performGlobalAction(GLOBAL_ACTION_BACK)
    }

    private fun backToList(page: PageSnapshot) {
        if (page.isSearchResult) {
            scanRounds = 0
            stagnantRounds = 0
            phase = if (openQueue.isEmpty()) Phase.IDLE else Phase.OPEN_CARD
            if (phase == Phase.IDLE) finishKeyword("本关键词详情已采完")
            return
        }
        backRounds++
        setPhase("返回搜索结果列表（$backRounds）")
        if (backRounds == 1 || backRounds == 10) performGlobalAction(GLOBAL_ACTION_BACK)
        if (backRounds >= 20) {
            event("return_list_failed", keywordFields(AutoState.keyword) + listOf("queue_left" to Json.num(openQueue.size)))
            settleRounds = 0
            phase = Phase.OPEN_LIST
        }
    }

    // ---- 关键词扩展：入口页历史/热词 + 输入后的下拉联想 + 结果页属性 chip ----
    private fun entryOpen(page: PageSnapshot) {
        val header = page.flat.firstOrNull { it.clickable && it.desc == "搜索" && it.rect.height() in 60..220 }
        if (header == null || !click(header)) {
            expansionDone = true
            log("没能进入搜索入口页，跳过本轮关键词扩展")
            phase = if (openQueue.isEmpty()) Phase.IDLE else Phase.OPEN_CARD
            if (phase == Phase.IDLE) finishKeyword("扩展未执行")
            return
        }
        currentEntryText = AutoState.keyword
        settleRounds = 0
        lastScreenSignature = ""
        setPhase("进入搜索入口页")
        phase = Phase.ENTRY_SETTLE
    }

    private fun entrySettle(page: PageSnapshot) {
        if (!page.isSearchEntry) {
            settleRounds++
            if (settleRounds >= 8) {
                expansionDone = true
                AutoState.lastError = "搜索入口页未出现，本轮跳过扩展"
                dump("entry_timeout", page)
                settleRounds = 0
                // 停在哪个页面不确定，重开深链比在错误页上继续点更稳。
                phase = Phase.OPEN_LIST
            }
            return
        }
        dump("entry", page)
        if (config.expansionHistory) {
            val history = page.historyWords()
            val hot = page.hotWords()
            (history + hot).forEach { word -> offerExpansion(word, if (word in history) "history" else "hot", currentEntryText) }
            setPhase("入口页历史/热词 ${history.size + hot.size} 条")
        } else {
            // 实测：入口页这两栏收进来 42 条，把 12 个词的量跑成 8 个不相干的词。
            log("入口页「最近搜索/搜索发现」不收（与本轮关键词无关），要收用 --expansion-history")
        }
        phase = Phase.ENTRY_TYPE
    }

    private fun entryType(page: PageSnapshot) {
        val box = page.editBox()
        if (box == null) {
            log("入口页没有输入框，跳过联想词")
            expansionDone = true
            settleRounds = 0
            phase = Phase.OPEN_LIST
            return
        }
        page.clearButton()?.let { click(it) }
        if (!setText(box, currentEntryText)) {
            log("输入框无法写入关键词，跳过联想词")
            expansionDone = true
            settleRounds = 0
            phase = Phase.OPEN_LIST
            return
        }
        settleRounds = 0
        lastScreenSignature = ""
        setPhase("输入关键词，等待联想词")
        phase = Phase.ENTRY_SUGGEST
    }

    private fun entrySuggest(page: PageSnapshot) {
        if (!page.isSearchEntry) {
            expansionDone = true
            settleRounds = 0
            phase = Phase.OPEN_LIST
            return
        }
        settleRounds++
        if (settleRounds < 3) return
        dump("suggest", page)
        val suggestions = page.suggestionRows(currentEntryText)
        suggestions.forEach { offerExpansion(it, "suggest", currentEntryText) }
        log("关键词扩展：联想 ${suggestions.size} 条，待采队列 ${pool.pendingCount()}")
        event(
            "expansion",
            keywordFields(currentEntryText) + listOf(
                "suggest" to Json.array(suggestions),
                "pending_now" to Json.num(pool.pendingCount())
            )
        )
        val submit = page.submitButton()
        if (submit != null && click(submit)) {
            expansionDone = true
            settleRounds = 0
            lastListSignature = ""
            phase = Phase.SETTLE_LIST
        } else {
            expansionDone = true
            settleRounds = 0
            phase = Phase.OPEN_LIST
        }
    }

    private fun offerExpansion(word: String, source: String, parentKeyword: String) {
        val clean = TextUtil.normalize(word)
        if (clean.isBlank() || TextUtil.keyPart(clean) == TextUtil.keyPart(parentKeyword)) return
        if (source == "chip" || source == "history" || source == "hot") {
            if (!TextUtil.attributeLike(clean)) return
        }
        val depth = (pool.depthOf(parentKeyword) ?: 0) + 1
        if (depth > config.expansionMaxDepth) return
        if (pool.childCount(parentKeyword) >= config.expansionMaxPerSource) return
        val result = pool.add(clean, source, parentKeyword, depth, config.expansionMaxQueue)
        if (result == "new" || result == "queued") {
            AutoState.expansionsFound++
            log("扩展关键词（$source，深度 $depth）：$clean")
        }
    }

    private fun finishKeyword(reason: String) {
        val keyword = AutoState.keyword
        pool.entryOf(keyword)?.let { pool.mark(it, KeywordPool.Status.DONE, reason) }
        AutoState.keywordsDone = pool.doneCount()
        AutoState.keywordsPending = pool.pendingCount()
        event(
            "keyword_done",
            keywordFields(keyword) + listOf(
                "reason" to Json.str(reason),
                "cards_seen" to Json.num(visitedKeys.size),
                "cards_passed" to Json.num(detailsForKeyword + openQueue.size),
                "details_done" to Json.num(detailsForKeyword)
            )
        )
        log("关键词「$keyword」结束：$reason")
        setPhase("关键词收尾")
        phase = Phase.IDLE
    }

    private fun failCurrentKeyword(reason: String) {
        pool.entryOf(AutoState.keyword)?.let { pool.mark(it, KeywordPool.Status.FAILED, reason) }
        AutoState.keywordsPending = pool.pendingCount()
        phase = Phase.IDLE
    }

    // ---- 页面操作 ----
    private fun openSearchResult(keyword: String) {
        val uri = Uri.parse(
            "pinduoduo://com.xunmeng.pinduoduo/search_result.html?search_key=${Uri.encode(keyword)}"
        )
        val launched = runCatching {
            startActivity(
                Intent(Intent.ACTION_VIEW, uri)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
            )
        }
        launched.exceptionOrNull()?.let { error ->
            AutoState.lastError = "深链打开搜索失败：${error.javaClass.simpleName}"
            log("!! ${AutoState.lastError}")
        }
    }

    /**
     * 结果页慢滚：一次只走容器高度的一小段（默认 0.35 ≈ 两列瀑布流的一行），滚完先进 SETTLE_SCROLL。
     *
     * 不再首选容器的 ACTION_SCROLL_FORWARD：它一出手就是整屏（实测相邻两屏中位位移 2530px /
     * 列表高 2560px，221 对相邻屏里 54 对一张卡都不重叠），中间那些商品从来没进过 dump。
     */
    private fun scrollList(page: PageSnapshot, next: Phase = Phase.SCAN_LIST) {
        val container = page.listContainer() ?: return
        lastScrollPx = (container.rect.height() * config.listScrollRatio).toInt()
        settleNextPhase = next
        if (!gestureScroll(page, backward = false)) {
            container.node.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD)
            lastScrollPx = container.rect.height()
        }
        settleBeats = 0
        settleStartSignature = page.signature()
        settlePreviousSignature = ""
        phase = Phase.SETTLE_SCROLL
    }

    /** 回找用的反向慢滚：走同样一小段，同样等内容稳定，免得一滚就滚过头。 */
    private fun scrollListBack(page: PageSnapshot, next: Phase = Phase.OPEN_CARD) {
        val container = page.listContainer() ?: return
        lastScrollPx = -(container.rect.height() * config.listScrollRatio).toInt()
        settleNextPhase = next
        if (!gestureScroll(page, backward = true)) {
            container.node.performAction(AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD)
            lastScrollPx = -container.rect.height()
        }
        settleBeats = 0
        settleStartSignature = page.signature()
        settlePreviousSignature = ""
        phase = Phase.SETTLE_SCROLL
    }

    private fun gestureScroll(page: PageSnapshot, backward: Boolean): Boolean =
        gestureScroll(page, backward, config.listScrollRatio)

    private fun gestureScroll(page: PageSnapshot, backward: Boolean, ratio: Double): Boolean {
        val target = page.listContainer() ?: page.detailScroller() ?: return false
        val rect: Rect = target.rect
        if (rect.height() < 400) return false
        val x = rect.exactCenterX()
        // 拖多长就走多远，居中起收；两头各留 90px，不给状态栏和底部工具条吃掉
        val travel = (rect.height() * ratio).toFloat().coerceAtMost(rect.height() - 180f)
        val centerY = (rect.top + rect.bottom) / 2f
        val down = centerY + travel / 2f
        val up = centerY - travel / 2f
        val path = Path().apply {
            if (backward) {
                moveTo(x, up)
                lineTo(x, down)
            } else {
                moveTo(x, down)
                lineTo(x, up)
            }
        }
        // 慢描：松手时速度接近零，不留惯性，否则一屏飞过去两三屏，中间的文字根本没进 dump
        return dispatchGesture(
            GestureDescription.Builder()
                .addStroke(GestureDescription.StrokeDescription(path, 0, config.listScrollMs))
                .build(),
            null, null
        )
    }

    private fun click(target: Flat): Boolean {
        if (target.clickable && target.node.performAction(AccessibilityNodeInfo.ACTION_CLICK)) return true
        val rect = target.rect
        if (rect.isEmpty) return false
        val path = Path().apply { moveTo(rect.exactCenterX(), rect.exactCenterY()) }
        return dispatchGesture(
            GestureDescription.Builder().addStroke(GestureDescription.StrokeDescription(path, 0, 90)).build(),
            null, null
        )
    }

    private fun setText(target: Flat, text: String): Boolean {
        val arguments = Bundle().apply {
            putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text)
        }
        return runCatching { target.node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, arguments) }
            .getOrDefault(false)
    }

    // ---- 落盘 ----
    private fun writeNow(file: File, text: String) {
        runCatching { file.writeText(text, Charsets.UTF_8) }
            .onFailure { log("!! 写 ${file.name} 失败：${it.javaClass.simpleName}") }
    }

    private fun readLines(file: File): List<String> =
        runCatching { file.readLines(Charsets.UTF_8).map { it.trim() }.filter { it.isNotEmpty() } }
            .getOrDefault(emptyList())

    private fun keywordFields(keyword: String): List<Pair<String, String>> =
        listOf("ts" to Json.str(AutoStore.clock()), "keyword" to Json.str(keyword))

    private fun dump(page: String, snapshot: PageSnapshot) {
        val signature = snapshot.signature()
        if (page in setOf("list", "detail", "suggest", "entry") && signature == lastDumpSignature) return
        lastDumpSignature = signature
        screenSeq++
        val id = "${AutoState.session}-$screenSeq"
        screensFile?.let { file ->
            AutoStore.append(
                file,
                Json.line(
                    listOf(
                        "screen_id" to Json.str(id),
                        "ts" to Json.str(AutoStore.clock()),
                        "page" to Json.str(page),
                        "keyword" to Json.str(AutoState.keyword),
                        "entry_text" to Json.str(currentEntryText),
                        "card_key" to Json.str(openQueue.firstOrNull().orEmpty()),
                        "detail_screen" to Json.num(if (page == "detail") detailScreens else 0),
                        "mode" to Json.str(config.mode),
                        "screen" to snapshot.dumpJson()
                    )
                )
            )
        }
    }

    private fun event(type: String, fields: List<Pair<String, String>>) {
        eventsFile?.let { file -> AutoStore.append(file, Json.line(listOf("type" to Json.str(type)) + fields)) }
    }

    /** 状态快照每 8 个节拍落一次盘；写盘在 AutoStore 线程，节拍不等待。 */
    private fun setPhase(text: String) {
        AutoState.phase = text
        stateSeq++
        if (stateSeq % 8 != 0) return
        stateFile?.let { file ->
            AutoStore.appendText(
                file,
                AutoState.snapshot(config.toJson(), pool.snapshotJson())
            )
        }
    }

    private fun log(message: String) {
        Log.i(TAG, message)
        AutoState.log(message)
        logFile?.let { AutoStore.append(it, "${AutoStore.clock()} $message") }
    }

    companion object {
        const val TAG = "PddAuto"
        @Volatile var instance: AutoService? = null
    }
}

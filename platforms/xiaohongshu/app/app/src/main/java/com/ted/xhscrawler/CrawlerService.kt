package com.ted.xhscrawler

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.content.Intent
import android.graphics.Path
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import java.io.File

/**
 * 小红书「关键词 → 搜索结果 → 笔记详情 → 评论展开」自动化状态机。
 *
 * 三条硬约束：
 * - 一个节拍只做一件事（读页 / 滚动 / 点击 / 置位），任何地方都不 sleep；等渲染靠跨周期计数。
 * - 落盘交给 Store 的写线程，节拍只往队列塞一行；电脑拔掉线采集照跑。
 * - 原始证据（整屏节点树）先落地，字段解析在电脑端做；改解析不必重新装机。
 *
 * 评论按「层级 + 作者 + 正文 + 时间地区」去重；二级回复靠同屏最近的一级评论接父子关系。
 */
class CrawlerService : AccessibilityService() {

    private enum class Phase {
        IDLE, OPEN_SEARCH, SEARCH_INPUT, SEARCH_SUBMIT, SETTLE_LIST, SCAN_LIST, SETTLE_SCROLL,
        OPEN_NOTE, SETTLE_NOTE, SETTLE_COMMENTS, COMMENT_SCAN, COMMENT_SETTLE, BACK_TO_LIST
    }

    private val handler = Handler(Looper.getMainLooper())
    private var phase = Phase.IDLE
    private var config = Config()

    private var notesFile: File? = null
    private var commentsFile: File? = null
    private var screensFile: File? = null
    private var eventsFile: File? = null
    private var logFile: File? = null
    private var stateFile: File? = null

    private val keywordQueue = ArrayDeque<String>()
    private val visitedCards = LinkedHashSet<String>()
    private val writtenNoteTitles = LinkedHashSet<String>()
    private val commentKeys = LinkedHashSet<String>()
    private val expandedParents = HashSet<String>()
    private val expandTries = HashMap<String, Int>()
    private val noteBodyLines = LinkedHashSet<String>()

    private var screenSeq = 0
    private var lastDumpSignature = ""
    private var lastScreenSignature = ""
    private var settleBeats = 0
    private var settleNext = Phase.SCAN_LIST
    private var scrollScreens = 0
    private var stagnantScreens = 0
    private var lastListSignature = ""

    private var notesForKeyword = 0
    private var currentCard: NoteCard? = null
    private var currentTitle = ""
    private var currentAuthor = ""
    private var currentStats = NoteStats()

    private var commentExpected = 0
    private var commentScreens = 0
    private var commentStagnant = 0
    private var fallbackLevel1 = ""
    private var repliesExpandedForNote = 0

    private var backRounds = 0
    private var foregroundRounds = 0
    private var startAtMs = 0L
    private var consecutiveKeywordFailures = 0
    private var searchRetries = 0
    private var deeplinkDelay = 0
    private var searchUiBacks = 0

    @Volatile private var running = false
    @Volatile private var pauseRequested = false
    @Volatile private var skipNoteRequested = false
    @Volatile private var nextKeywordRequested = false

    companion object {
        const val TAG = "xhs-crawler"
        @Volatile var instance: CrawlerService? = null
    }

    // ---- 生命周期 ----
    override fun onServiceConnected() {
        instance = this
        CrawlerState.accessibilityAlive = true
        Store.base(this)
        runCatching { startService(Intent(this, ControlService::class.java)) }
        config = Config.load(Store.configFile(this))
        logFile = Store.logFile(this)
        stateFile = Store.stateFile(this)
        CrawlerState.outDir = Store.base(this).absolutePath
        handler.removeCallbacks(tick)
        handler.post(tick)
        log("无障碍服务已连接，控制端口 ${ControlService.PORT}，暂存目录 ${CrawlerState.outDir}")
    }

    override fun onInterrupt() = Unit
    override fun onAccessibilityEvent(event: AccessibilityEvent?) = Unit

    override fun onDestroy() {
        running = false
        instance = null
        CrawlerState.accessibilityAlive = false
        handler.removeCallbacks(tick)
        super.onDestroy()
    }

    // ---- 对外动作（控制端线程调用） ----
    fun start(keywords: List<String>, params: Map<String, String>): String {
        if (running) return "已在运行"
        config = Config.load(Store.configFile(this)).applied(params)
        writeNow(Store.configFile(this), config.toProperties())
        val seeds = (readLines(Store.seedsFile(this)) + keywords)
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .distinct()
        keywordQueue.clear()
        (if (params["fresh"] == "1") keywords else seeds)
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .distinct()
            .forEach { keywordQueue.addLast(it) }
        writeNow(Store.seedsFile(this), seeds.joinToString("\n"))
        if (keywordQueue.isEmpty()) return "关键词队列为空：给我一个 --keyword 或写进暂存目录 seeds.txt"

        val session = Store.stamp()
        notesFile = Store.notesFile(this, session)
        commentsFile = Store.commentsFile(this, session)
        screensFile = Store.screensFile(this, session)
        eventsFile = Store.eventsFile(this, session)
        CrawlerState.session = session

        resetRun()
        running = true
        pauseRequested = config.startPaused
        CrawlerState.running = true
        CrawlerState.paused = pauseRequested
        CrawlerState.lastError = ""
        CrawlerState.keywordsPending = keywordQueue.size
        CrawlerState.notesTarget = config.notesPerKeyword
        setPhase("准备搜索")
        log("开始：每词最多 ${config.notesPerKeyword} 篇，每篇最多 ${config.commentsPerNote} 条评论，展开回复=${config.expandReplies}")
        event("session_start", listOf("config" to config.toJson(), "keywords" to Json.array(seeds)))
        handler.removeCallbacks(tick)
        handler.post(tick)
        return "ok"
    }

    fun startSearch(params: Map<String, String>): String {
        val keywords = (params["keyword"] ?: params["keywords"] ?: "")
            .split('|', '，', ',')
            .map { it.trim() }
            .filter { it.isNotEmpty() }
        if (keywords.isEmpty() && readLines(Store.seedsFile(this)).isEmpty()) {
            return Json.line(
                listOf("ok" to Json.bool(false), "error" to Json.str("没有关键词：--keyword 或暂存目录 seeds.txt 至少给一个"))
            )
        }
        if (params["force"] != "1") {
            val busy = PeerProbe.busyCrawler()
            if (busy != null) {
                CrawlerState.lastError = "$busy 正在运行，两个采集器会抢同一块屏幕"
                return Json.line(listOf("ok" to Json.bool(false), "error" to Json.str(CrawlerState.lastError)))
            }
        }
        val message = start(keywords, params)
        return Json.line(
            listOf(
                "ok" to Json.bool(message == "ok"),
                "message" to Json.str(message),
                "phase" to Json.str(CrawlerState.phase),
                "pending" to Json.num(keywordQueue.size)
            )
        )
    }

    fun stop(reason: String = "电脑端停止") {
        if (!running) return
        running = false
        CrawlerState.running = false
        setPhase("已停止")
        event("session_stop", listOf("reason" to Json.str(reason)))
        val flushed = Store.flush()
        log("已停止（$reason）；${Store.stats()}${if (flushed) "" else "，落盘等待超时"}")
    }

    fun pause(note: String = "") {
        pauseRequested = true
        CrawlerState.paused = true
        if (note.isNotEmpty()) CrawlerState.lastError = note
        setPhase("已暂停")
        log("已暂停${if (note.isEmpty()) "" else "：$note"}")
    }

    fun resume() {
        pauseRequested = false
        CrawlerState.paused = false
        CrawlerState.lastError = ""
        searchRetries = 0
        consecutiveKeywordFailures = 0
        CrawlerState.markProgress()
        log("已继续")
    }

    /** 放弃当前笔记，退回结果列表。 */
    fun skipNote(): String {
        if (!running) return "未在运行"
        skipNoteRequested = true
        log("电脑端要求跳过当前笔记")
        return "ok"
    }

    /** 结束当前关键词，直接换下一个。 */
    fun nextKeyword(): String {
        if (!running) return "未在运行"
        nextKeywordRequested = true
        log("电脑端要求切换关键词")
        return "ok"
    }

    /** 采集停在奇怪页面上时，重新用深链拉回结果页。 */
    fun retryCurrent(): String {
        if (!running) return "未在运行，先 /start"
        pauseRequested = false
        CrawlerState.paused = false
        skipNoteRequested = false
        backRounds = 0
        settleBeats = 0
        searchUiBacks = 0
        searchRetries = 0
        phase = Phase.OPEN_SEARCH
        setPhase("重新打开搜索结果")
        log("电脑端要求重试当前关键词")
        return "ok"
    }

    fun statusJson(): String = CrawlerState.snapshot(config.toJson())

    fun knobsJson(): String = config.toJson()

    fun saveKnobs(body: String): String {
        val params = parseLines(body)
        config = Config.load(Store.configFile(this)).applied(params)
        writeNow(Store.configFile(this), config.toProperties())
        log("配置已更新（下一轮生效）")
        return config.toJson()
    }

    fun saveSeeds(body: String): String {
        val lines = body.split('\n').map { it.trim() }.filter { it.isNotEmpty() }
        writeNow(Store.seedsFile(this), lines.joinToString("\n"))
        log("关键词清单 ${lines.size} 条")
        return Json.line(listOf("ok" to Json.bool(true), "keywords" to Json.num(lines.size)))
    }

    fun enqueue(body: String): String {
        val lines = body.split('\n', '|').map { it.trim() }.filter { it.isNotEmpty() }
        lines.forEach { if (it !in keywordQueue) keywordQueue.addLast(it) }
        CrawlerState.keywordsPending = keywordQueue.size
        return Json.line(listOf("ok" to Json.bool(true), "pending" to Json.num(keywordQueue.size)))
    }

    /** 节点树由采集节拍产出：控制线程只置位和等结果，不跨线程摸无障碍树。 */
    fun requestScreenDump(): String {
        CrawlerState.dumpResult = ""
        CrawlerState.dumpRequested = true
        val deadline = System.currentTimeMillis() + 4_000
        while (System.currentTimeMillis() < deadline) {
            if (!CrawlerState.dumpRequested && CrawlerState.dumpResult.isNotEmpty()) break
            try {
                Thread.sleep(60)
            } catch (e: InterruptedException) {
                break
            }
        }
        return CrawlerState.dumpResult.ifEmpty {
            Json.line(listOf("ok" to Json.bool(false), "error" to Json.str("没有取到当前页面节点树")))
        }
    }

    // ---- 节拍 ----
    private val tick = object : Runnable {
        override fun run() {
            if (CrawlerState.dumpRequested) {
                CrawlerState.dumpResult = snapshot().dumpJson()
                CrawlerState.dumpRequested = false
            }
            if (!running) {
                handler.postDelayed(this, 700)
                return
            }
            if (pauseRequested) {
                handler.postDelayed(this, 700)
                return
            }
            if (nextKeywordRequested) {
                nextKeywordRequested = false
                finishKeyword("电脑端切词", failed = false)
                handler.postDelayed(this, config.pollIntervalMs)
                return
            }
            if (System.currentTimeMillis() - startAtMs > config.maxRuntimeMinutes * 60_000L) {
                stop("达到最长运行时间 ${config.maxRuntimeMinutes} 分钟")
                return
            }
            val page = snapshot()
            CrawlerState.foreground = page.isXhs
            if (!page.isXhs && phase != Phase.IDLE && phase != Phase.OPEN_SEARCH) {
                foregroundRounds++
                CrawlerState.phase = "前台不是小红书，等待中（$foregroundRounds）"
                CrawlerState.markStuck()
                if (foregroundRounds >= 40) {
                    pause("前台连续 40 轮不是小红书；先确认没有别的操作占住屏幕")
                }
                handler.postDelayed(this, config.pollIntervalMs)
                return
            }
            if (page.isXhs) foregroundRounds = 0
            val risk = if (page.isXhs) page.riskBlocked else null
            if (risk != null) {
                dump("risk", page)
                pause("页面出现风控/异常文案「$risk」，已暂停；确认后 /resume 或 /retry")
                handler.postDelayed(this, config.pollIntervalMs)
                return
            }
            if (skipNoteRequested) {
                skipNoteRequested = false
                if (phase in notePhases) {
                    log("跳过当前笔记")
                    backRounds = 0
                    phase = Phase.BACK_TO_LIST
                }
            }
            val progressBefore = CrawlerState.progressAt
            CrawlerState.phaseKey = phase.name
            when (phase) {
                Phase.IDLE -> beginKeyword()
                Phase.OPEN_SEARCH -> openSearch(page)
                Phase.SEARCH_INPUT -> searchInput(page)
                Phase.SEARCH_SUBMIT -> searchSubmit(page)
                Phase.SETTLE_LIST -> settleList(page)
                Phase.SCAN_LIST -> scanList(page)
                Phase.SETTLE_SCROLL -> settleScroll(page)
                Phase.OPEN_NOTE -> openNote(page)
                Phase.SETTLE_NOTE -> settleNote(page)
                Phase.SETTLE_COMMENTS -> settleComments(page)
                Phase.COMMENT_SCAN -> commentScan(page)
                Phase.COMMENT_SETTLE -> commentSettle(page)
                Phase.BACK_TO_LIST -> backToList(page)
            }
            if (CrawlerState.progressAt == progressBefore) CrawlerState.markStuck()
            if (running && !pauseRequested && CrawlerState.stuckBeats >= 240) {
                pause("同一阶段 ${CrawlerState.stuckBeats} 拍没有任何进展，自动停下等电脑端排查（/retry 重开）")
                return
            }
            if (running) handler.postDelayed(this, config.pollIntervalMs)
        }
    }

    private val notePhases = setOf(
        Phase.OPEN_NOTE, Phase.SETTLE_NOTE,
        Phase.SETTLE_COMMENTS, Phase.COMMENT_SCAN, Phase.COMMENT_SETTLE
    )

    private fun snapshot(): PageSnapshot = PageSnapshot.build(
        rootInActiveWindow,
        resources.displayMetrics.widthPixels,
        resources.displayMetrics.heightPixels
    )

    // ---- 关键词 / 结果页 ----
    private fun beginKeyword() {
        val keyword = keywordQueue.removeFirstOrNull()
        if (keyword == null) {
            stop("关键词队列已跑完")
            return
        }
        CrawlerState.keyword = keyword
        CrawlerState.keywordsPending = keywordQueue.size
        visitedCards.clear()
        writtenNoteTitles.clear()
        notesForKeyword = 0
        CrawlerState.notesDone = 0
        CrawlerState.notesTarget = config.notesPerKeyword
        CrawlerState.cardsSeen = 0
        CrawlerState.listScreens = 0
        CrawlerState.commentsCollected = 0
        CrawlerState.commentsExpected = 0
        CrawlerState.commentScreens = 0
        CrawlerState.repliesExpanded = 0
        scrollScreens = 0
        stagnantScreens = 0
        lastListSignature = ""
        searchRetries = 0
        searchUiBacks = 0
        setPhase("搜索「$keyword」")
        log("关键词「$keyword」")
        event("keyword_start", keywordFields() + listOf("notes_target" to Json.num(config.notesPerKeyword)))
        CrawlerState.markProgress()
        phase = Phase.OPEN_SEARCH
    }

    /**
     * 进搜索结果页。
     *
     * 从无障碍服务里 `startActivity("xhsdiscover://search/result?...")` 在 XHS 已被切到
     * 后台/详情页时会被系统拦掉，页面根本不动（换关键词必失败）。所以优先走界面：
     * 找到搜索入口 → 输入框 → 点「搜索」，深链只作为兜底。
     */
    private fun openSearch(page: PageSnapshot) {
        if (deeplinkDelay > 0) {
            deeplinkDelay--
            return
        }
        if (CrawlerState.keyword.isBlank()) {
            phase = Phase.IDLE
            return
        }
        if (page.searchEdit() != null) {
            settleBeats = 0
            phase = Phase.SEARCH_INPUT
            return
        }
        // 结果页要先点顶部搜索框进输入页：点右边的「搜索」按钮只会拿旧关键词再搜一遍，
        // 关键词永远换不掉，最后整批笔记都被记到新关键词名下。
        val entry = if (page.isSearchResult) {
            page.searchBox() ?: page.searchButton()
        } else {
            page.searchButton() ?: page.searchEntry()
        }
        if (entry != null && click(page, entry)) {
            settleBeats = 0
            phase = Phase.SEARCH_INPUT
            return
        }
        if (searchUiBacks++ < 6) {
            back()
            return
        }
        back()
        log("找不到搜索入口，改用深链")
        deepLink()
        settleBeats = 0
        phase = Phase.SETTLE_LIST
    }

    /** 搜索输入页：把目标关键词写进输入框，再交给下一拍点「搜索」。 */
    private fun searchInput(page: PageSnapshot) {
        val keyword = CrawlerState.keyword
        val edit = page.searchEdit()
        if (edit == null) {
            settleBeats++
            if (settleBeats >= 6) {
                log("搜索输入框没出现，改用深链")
                deepLink()
                settleBeats = 0
                phase = Phase.SETTLE_LIST
            }
            return
        }
        val node = page.nodeAt(edit.index)
        if (node == null) {
            phase = Phase.OPEN_SEARCH
            return
        }
        node.performAction(AccessibilityNodeInfo.ACTION_FOCUS)
        val args = Bundle().apply {
            putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, keyword)
        }
        val typed = node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
        log(if (typed) "输入关键词「$keyword」" else "!! 输入框写入失败，试试点「搜索」")
        settleBeats = 0
        phase = Phase.SEARCH_SUBMIT
        CrawlerState.markProgress()
    }

    private fun searchSubmit(page: PageSnapshot) {
        settleBeats++
        if (settleBeats < 2) return
        val button = page.searchButton()
        if (button != null && click(page, button)) {
            setPhase("等待搜索结果")
            settleBeats = 0
            phase = Phase.SETTLE_LIST
            CrawlerState.markProgress()
            return
        }
        if (settleBeats >= 6) {
            log("没找到「搜索」按钮，改用深链")
            deepLink()
            settleBeats = 0
            phase = Phase.SETTLE_LIST
        }
    }

    private fun deepLink() {
        val keyword = CrawlerState.keyword
        val failed = runCatching {
            startActivity(
                Intent(Intent.ACTION_VIEW, Uri.parse("xhsdiscover://search/result?keyword=${Uri.encode(keyword)}"))
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
            )
        }.exceptionOrNull()
        if (failed != null) log("!! 深链打开搜索失败：${failed.javaClass.simpleName}")
    }

    private fun settleList(page: PageSnapshot) {
        if (page.isSearchResult) {
            val shown = page.searchKeyword()
            if (shown.isNotEmpty() && shown != CrawlerState.keyword) {
                if (searchRetries >= 4) {
                    // 换了几次还是旧词：宁可放弃这个词，也不能把旧关键词的笔记算到新关键词头上。
                    searchRetries = 0
                    consecutiveKeywordFailures++
                    event(
                        "keyword_failed",
                        keywordFields() + listOf("reason" to Json.str("关键词未切换，页面停在「$shown」"))
                    )
                    log("关键词没换成「${CrawlerState.keyword}」，页面还停在「$shown」")
                    if (consecutiveKeywordFailures >= 3) {
                        pause("连续 3 个关键词都没切换成功；检查小红书搜索页是否被拦住")
                        return
                    }
                    finishKeyword("关键词切换失败", failed = true)
                    return
                }
                searchRetries++
                log("结果页还停在「$shown」，从顶部搜索框重新搜「${CrawlerState.keyword}」")
                searchUiBacks = 0
                settleBeats = 0
                phase = Phase.OPEN_SEARCH
                return
            }
            searchRetries = 0
            if (config.sortBy.isNotEmpty() && settleBeats == 0) {
                val tab = page.sortTabs().firstOrNull { it.text == config.sortBy }
                if (tab != null && click(page, tab)) {
                    settleBeats = 1
                    log("已切到「${config.sortBy}」排序")
                    return
                }
            }
            settleBeats++
            if (settleBeats < config.settleBeats) return
            listScreensReset()
            phase = Phase.SCAN_LIST
            return
        }
        settleBeats++
        if (settleBeats == 5 && (page.isNoteDetail || page.isComments)) back()
        // 冷启动时第一篇搜索结果常常要 8 秒以上才出卡片，中途重走一遍搜索界面兜底。
        if (settleBeats == 10 && searchRetries < 1) {
            searchRetries++
            log("结果页还没渲染，重新走搜索界面")
            searchUiBacks = 0
            settleBeats = 0
            phase = Phase.OPEN_SEARCH
            return
        }
        if (settleBeats >= 20) {
            consecutiveKeywordFailures++
            event("keyword_failed", keywordFields() + listOf("reason" to Json.str("搜索结果页未渲染")))
            log("搜索结果页未渲染：${CrawlerState.keyword}")
            if (consecutiveKeywordFailures >= 3) {
                pause("连续 3 个关键词都没打开搜索结果页；检查小红书是否被切走或需要登录")
                return
            }
            finishKeyword("搜索结果页超时", failed = true)
        }
    }

    private fun listScreensReset() {
        scrollScreens = 0
        stagnantScreens = 0
        lastListSignature = ""
        settleBeats = 0
    }

    private fun scanList(page: PageSnapshot) {
        if (page.isComments || page.isNoteDetail) {
            backRounds = 0
            phase = Phase.BACK_TO_LIST
            return
        }
        if (notesForKeyword >= config.notesPerKeyword) {
            finishKeyword("已采满 ${config.notesPerKeyword} 篇", failed = false)
            return
        }
        val cards = page.cards()
        CrawlerState.cardsSeen = visitedCards.size + cards.count { it.key !in visitedCards }
        val fresh = cards.filter { !it.isAd && it.key !in visitedCards && it.title !in writtenNoteTitles }
        val pick = fresh.firstOrNull()
        if (pick != null) {
            visitedCards.add(pick.key)
            currentCard = pick
            settleBeats = 0
            setPhase("打开笔记 ${notesForKeyword + 1}/${config.notesPerKeyword}")
            event("note_open", keywordFields() + listOf("title" to Json.str(pick.title), "ad" to Json.bool(pick.isAd)))
            phase = Phase.OPEN_NOTE
            return
        }
        val signature = page.signature()
        if (signature == lastListSignature) stagnantScreens++ else stagnantScreens = 0
        lastListSignature = signature
        if (notesForKeyword >= config.notesPerKeyword) {
            finishKeyword("已采满 ${config.notesPerKeyword} 篇", failed = false)
            return
        }
        if (scrollScreens >= config.listMaxScreens || stagnantScreens >= 3) {
            finishKeyword("结果页已扫完（${scrollScreens} 屏 / 新卡 ${visitedCards.size} 张）", failed = false)
            return
        }
        dump("list", page)
        if (!scrollList(page, config.listScrollRatio)) {
            finishKeyword("结果页滚不动了", failed = false)
            return
        }
        scrollScreens++
        CrawlerState.listScreens = scrollScreens
        settleBeats = 0
        lastScreenSignature = page.signature()
        settleNext = Phase.SCAN_LIST
        phase = Phase.SETTLE_SCROLL
        CrawlerState.markProgress()
    }

    private fun settleScroll(page: PageSnapshot) {
        settleBeats++
        val signature = page.signature()
        val stable = signature == lastScreenSignature
        if (settleBeats >= config.settleBeats && stable || settleBeats >= config.settleBeats * 3) {
            phase = settleNext
            settleBeats = 0
            return
        }
        if (signature != lastScreenSignature) {
            lastScreenSignature = signature
            CrawlerState.markProgress()
        }
    }

    // ---- 笔记详情 ----
    private fun openNote(page: PageSnapshot) {
        val card = currentCard
        if (card == null) {
            phase = Phase.SCAN_LIST
            return
        }
        val live = page.cards().firstOrNull { it.key == card.key } ?: run {
            log("列表里找不到这张卡，跳过：${card.title.take(24)}")
            phase = Phase.SCAN_LIST
            return
        }
        val target = page.recAt(live.clickIndex)
        if (target == null || !click(page, target)) {
            log("卡片点不动，跳过：${card.title.take(24)}")
            phase = Phase.SCAN_LIST
            return
        }
        currentTitle = card.title
        currentAuthor = ""
        currentStats = NoteStats()
        noteBodyLines.clear()
        commentKeys.clear()
        expandedParents.clear()
        expandTries.clear()
        repliesExpandedForNote = 0
        settleBeats = 0
        lastScreenSignature = ""
        CrawlerState.noteTitle = card.title
        phase = Phase.SETTLE_NOTE
        CrawlerState.markProgress()
    }

    private fun settleNote(page: PageSnapshot) {
        if (!page.isNoteDetail && !page.isComments) {
            settleBeats++
            if (settleBeats >= 12) {
                event("note_open_failed", keywordFields() + listOf("title" to Json.str(currentTitle)))
                log("笔记详情没打开：${currentTitle.take(24)}")
                backRounds = 0
                phase = Phase.BACK_TO_LIST
            }
            return
        }
        settleBeats++
        if (settleBeats < 2) return
        captureNote(page)
        if (!config.openComments) {
            writeNote("只采正文", complete = true)
            backRounds = 0
            phase = Phase.BACK_TO_LIST
            return
        }
        // 小红书详情页把评论接在笔记正文下面，同屏就能看到「共 N 条评论」。
        if (page.isComments) {
            enterCommentsPage()
            return
        }
        val rec = page.recAt(page.noteStats().commentButtonIndex)
        if (rec != null && click(page, rec)) {
            settleBeats = 0
            lastScreenSignature = ""
            phase = Phase.SETTLE_COMMENTS
            setPhase("打开评论区")
            CrawlerState.markProgress()
            return
        }
        CrawlerState.notesWithoutComments++
        writeNote("no_comment_entry", complete = false)
        backRounds = 0
        phase = Phase.BACK_TO_LIST
    }

    private fun captureNote(page: PageSnapshot) {
        val title = page.noteTitle()
        if (title.isNotEmpty()) currentTitle = title
        val author = page.noteAuthor()
        if (author.isNotEmpty()) currentAuthor = author
        currentStats = page.noteStats()
        val body = page.noteBody()
        body.split('\n').map { it.trim() }.filter { it.isNotEmpty() }.forEach { noteBodyLines.add(it) }
        CrawlerState.noteTitle = currentTitle
        dump("note", page)
        if (currentStats.comments.isNotEmpty()) {
            commentExpected = currentStats.comments.toIntOrNull() ?: commentExpected
            CrawlerState.commentsExpected = commentExpected
        }
        CrawlerState.markProgress()
    }

    // ---- 评论区 ----
    private fun enterCommentsPage() {
        settleBeats = 0
        commentScreens = 0
        commentStagnant = 0
        fallbackLevel1 = ""
        lastScreenSignature = ""
        phase = Phase.COMMENT_SCAN
        setPhase("读取评论")
        CrawlerState.markProgress()
    }

    private fun settleComments(page: PageSnapshot) {
        if (page.isComments) {
            settleBeats++
            if (settleBeats >= 2) enterCommentsPage()
            return
        }
        if (page.noComments()) {
            CrawlerState.notesWithoutComments++
            writeNote("没有评论", complete = true)
            backRounds = 0
            phase = Phase.BACK_TO_LIST
            return
        }
        settleBeats++
        if (settleBeats >= 10) {
            CrawlerState.notesWithoutComments++
            writeNote("comment_panel_timeout", complete = false)
            backRounds = 0
            phase = Phase.BACK_TO_LIST
        }
    }

    private fun commentScan(page: PageSnapshot) {
        // 评论头部「共 N 条评论」滚出屏幕后会被列表回收，不能再拿 isComments 判断是否还在评论区。
        // 真正回到结果页时才收尾，并且把已经采到的评论写进笔记记录，避免整篇白采。
        if (page.isSearchResult) {
            writeNote("已退回结果列表", complete = false)
            backRounds = 0
            phase = Phase.BACK_TO_LIST
            return
        }
        val scan = page.commentScan(fallbackLevel1)
        fallbackLevel1 = scan.lastLevel1Key
        if (scan.total != null && scan.total > 0) {
            commentExpected = scan.total
            CrawlerState.commentsExpected = commentExpected
        }
        val cap = config.commentsPerNote
        var added = 0
        for (item in scan.items) {
            if (commentKeys.size >= cap) break
            if (!commentKeys.add(item.key)) continue
            added++
            writeComment(item)
        }
        CrawlerState.commentsCollected = commentKeys.size
        if (added > 0) {
            commentStagnant = 0
            CrawlerState.markProgress()
        } else if (scan.items.isNotEmpty() && page.signature() == lastScreenSignature) {
            // 只有「滚动没生效、页面还停在原地」才算停滞；一屏里全是上一屏的重复评论是正常的
            // （评论行很高时相邻两屏会重叠），不能因此提前放弃，否则 46 条只采到 1 条就收工。
            commentStagnant++
        }
        dump("comments", page)

        // 先展开可见的二级回复，一次只点一个，等页面稳定后再重扫。
        if (config.expandReplies && commentKeys.size < cap) {
            val candidate = scan.expands.firstOrNull { button ->
                button.parentKey.isNotBlank() &&
                    button.parentKey !in expandedParents &&
                    (expandTries[button.parentKey] ?: 0) < 2
            }
            if (candidate != null) {
                expandTries[candidate.parentKey] = (expandTries[candidate.parentKey] ?: 0) + 1
                val rec = page.recAt(candidate.index)
                if (rec != null && click(page, rec)) {
                    repliesExpandedForNote++
                    CrawlerState.repliesExpanded++
                    log("展开回复：${candidate.text}（${candidate.parentKey.take(20)}）")
                    event("comment_expand", keywordFields() + listOf("text" to Json.str(candidate.text)))
                    settleBeats = 0
                    lastScreenSignature = page.signature()
                    settleNext = Phase.COMMENT_SCAN
                    phase = Phase.COMMENT_SETTLE
                    return
                }
            }
        }

        val reachedCap = commentKeys.size >= cap
        val reachedTotal = commentExpected in 1..cap && commentKeys.size >= commentExpected
        val stagnant = commentStagnant >= config.commentStagnantScreens
        val screenLimit = commentScreens >= config.commentMaxScreens
        if (reachedCap || reachedTotal || stagnant || screenLimit) {
            val reason = when {
                reachedCap -> "达到每篇上限 $cap"
                reachedTotal -> "对齐评论总数 $commentExpected"
                stagnant -> "评论不再增长"
                else -> "评论屏数上限"
            }
            writeNote(reason, complete = !stagnant && !screenLimit)
            backRounds = 0
            phase = Phase.BACK_TO_LIST
            return
        }
        if (!scrollList(page, config.commentScrollRatio)) {
            writeNote("评论滚不动", complete = false)
            backRounds = 0
            phase = Phase.BACK_TO_LIST
            return
        }
        commentScreens++
        CrawlerState.commentScreens = commentScreens
        settleBeats = 0
        lastScreenSignature = page.signature()
        settleNext = Phase.COMMENT_SCAN
        phase = Phase.COMMENT_SETTLE
    }

    private fun commentSettle(page: PageSnapshot) {
        settleBeats++
        val signature = page.signature()
        val stable = signature == lastScreenSignature
        if ((settleBeats >= 2 && stable) || settleBeats >= 6) {
            if (!stable) CrawlerState.markProgress()
            phase = settleNext
            settleBeats = 0
            return
        }
        if (!stable) {
            lastScreenSignature = signature
            CrawlerState.markProgress()
        }
    }

    // ---- 返回 / 收尾 ----
    private fun backToList(page: PageSnapshot) {
        if (page.isSearchResult) {
            backRounds = 0
            settleBeats = 0
            lastListSignature = ""
            phase = Phase.SCAN_LIST
            return
        }
        backRounds++
        if (backRounds in setOf(1, 4, 8)) back()
        if (backRounds >= 12) {
            log("回不到搜索结果页，重新用深链打开")
            backRounds = 0
            settleBeats = 0
            phase = Phase.OPEN_SEARCH
        }
    }

    private fun finishKeyword(reason: String, failed: Boolean) {
        if (!failed) consecutiveKeywordFailures = 0
        event(
            "keyword_done",
            keywordFields() + listOf(
                "reason" to Json.str(reason),
                "cards" to Json.num(visitedCards.size),
                "notes" to Json.num(notesForKeyword),
                "failed" to Json.bool(failed)
            )
        )
        log("关键词「${CrawlerState.keyword}」结束：$reason")
        CrawlerState.keywordsDone++
        CrawlerState.keywordsPending = keywordQueue.size
        CrawlerState.noteTitle = ""
        setPhase("关键词收尾")
        phase = Phase.IDLE
    }

    // ---- 页面操作 ----
    private fun click(page: PageSnapshot, rec: NodeRec): Boolean {
        val node = page.nodeAt(rec.index)
        if (node != null && node.performAction(AccessibilityNodeInfo.ACTION_CLICK)) return true
        if (rec.width <= 0 || rec.height <= 0) return false
        val x = rec.cx.toFloat()
        val y = rec.cy.toFloat()
        if (y <= 0 || y >= page.height) return false
        val path = Path().apply { moveTo(x, y) }
        return dispatchGesture(
            GestureDescription.Builder()
                .addStroke(GestureDescription.StrokeDescription(path, 0, 90))
                .build(),
            null, null
        )
    }

    private fun scrollList(page: PageSnapshot, ratio: Double): Boolean {
        val container = page.listContainer()
        // 详情/评论页滚过一屏后容器高度会变成负数，这时按屏幕坐标滚。
        val usable = container != null && container.height in 300..(page.height + 200) && container.top < page.height
        val x = if (usable) container!!.cx.toFloat() else page.width / 2f
        val height = if (usable) container!!.height else page.height
        if (height < 400) return false
        val travel = (height * ratio).toFloat().coerceAtMost(height - 300f)
        val centerY = if (usable) container!!.cy.toFloat() else page.height * 0.55f
        val down = centerY + travel / 2f
        val up = centerY - travel / 2f
        val path = Path().apply {
            moveTo(x, down)
            lineTo(x, up)
        }
        val ok = dispatchGesture(
            GestureDescription.Builder()
                .addStroke(GestureDescription.StrokeDescription(path, 0, config.listScrollMs))
                .build(),
            null, null
        )
        if (!ok && usable) {
            page.nodeAt(container!!.index)?.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD)
        }
        return true
    }

    private fun back() {
        performGlobalAction(GLOBAL_ACTION_BACK)
    }

    // ---- 落盘 ----
    private fun writeComment(item: CommentItem) {
        val line = Json.line(
            listOf(
                "ts" to Json.str(Store.clock()),
                "session" to Json.str(CrawlerState.session),
                "keyword" to Json.str(CrawlerState.keyword),
                "note_key" to Json.str(currentTitle),
                "note_author" to Json.str(currentAuthor),
                "level" to Json.num(item.level),
                "parent_key" to Json.str(item.parentKey),
                "author" to Json.str(item.author),
                "content" to Json.str(item.content),
                "meta" to Json.str(item.meta),
                "like" to Json.str(item.likeText)
            )
        )
        commentsFile?.let { Store.append(it, line) }
    }

    private fun writeNote(reason: String, complete: Boolean) {
        if (currentTitle.isNotBlank() && !writtenNoteTitles.add(currentTitle)) {
            log("同一篇笔记已经写过，跳过重复记录：${currentTitle.take(24)}")
            return
        }
        if (complete) CrawlerState.markProgress() else CrawlerState.notesIncomplete++
        notesForKeyword++
        CrawlerState.notesDone = notesForKeyword
        val record = Json.line(
            listOf(
                "ts" to Json.str(Store.clock()),
                "session" to Json.str(CrawlerState.session),
                "keyword" to Json.str(CrawlerState.keyword),
                "note_key" to Json.str(currentTitle),
                "title" to Json.str(currentTitle),
                "author" to Json.str(currentAuthor),
                "body" to Json.str(noteBodyLines.joinToString("\n")),
                "likes" to Json.str(currentStats.likes),
                "collects" to Json.str(currentStats.collects),
                "comment_total_shown" to Json.str(currentStats.comments),
                "comments_expected" to Json.num(commentExpected),
                "comments_collected" to Json.num(commentKeys.size),
                "replies_expanded" to Json.num(repliesExpandedForNote),
                "comment_screens" to Json.num(commentScreens),
                "complete" to Json.bool(complete),
                "reason" to Json.str(reason)
            )
        )
        notesFile?.let { Store.append(it, record) }
        event(
            "note_done",
            keywordFields() + listOf(
                "title" to Json.str(currentTitle),
                "comments" to Json.num(commentKeys.size),
                "expected" to Json.num(commentExpected),
                "complete" to Json.bool(complete),
                "reason" to Json.str(reason)
            )
        )
        log("笔记完成：${currentTitle.take(24)}｜评论 ${commentKeys.size}/$commentExpected｜$reason")
    }

    private fun dump(page: String, snapshot: PageSnapshot) {
        val signature = snapshot.signature()
        if (page in setOf("list", "note", "comments") && signature == lastDumpSignature) return
        lastDumpSignature = signature
        screenSeq++
        val id = "${CrawlerState.session}-$screenSeq"
        screensFile?.let { file ->
            Store.append(
                file,
                Json.line(
                    listOf(
                        "id" to Json.str(id),
                        "page" to Json.str(page),
                        "ts" to Json.str(Store.clock()),
                        "keyword" to Json.str(CrawlerState.keyword),
                        "note" to Json.str(currentTitle),
                        "signature" to Json.str(signature),
                        "dump" to snapshot.dumpJson()
                    )
                )
            )
        }
    }

    private fun event(kind: String, fields: List<Pair<String, String>>) {
        eventsFile?.let { file ->
            Store.append(file, Json.line(listOf("ts" to Json.str(Store.clock()), "event" to Json.str(kind)) + fields))
        }
    }

    private fun keywordFields(): List<Pair<String, String>> =
        listOf("keyword" to Json.str(CrawlerState.keyword), "session" to Json.str(CrawlerState.session))

    private fun setPhase(text: String) {
        CrawlerState.phase = text
        logFile?.let { Store.append(it, "${Store.clock()} $text") }
    }

    private fun log(line: String) {
        CrawlerState.log(line)
        Log.i(TAG, line)
    }

    private fun resetRun() {
        visitedCards.clear()
        writtenNoteTitles.clear()
        commentKeys.clear()
        expandedParents.clear()
        expandTries.clear()
        noteBodyLines.clear()
        startAtMs = System.currentTimeMillis()
        CrawlerState.startedAtMs = startAtMs
        CrawlerState.runtimeLimitMin = config.maxRuntimeMinutes
        CrawlerState.notesDone = 0
        CrawlerState.cardsSeen = 0
        CrawlerState.listScreens = 0
        CrawlerState.commentsCollected = 0
        CrawlerState.commentsExpected = 0
        CrawlerState.commentScreens = 0
        CrawlerState.repliesExpanded = 0
        CrawlerState.notesWithoutComments = 0
        CrawlerState.notesIncomplete = 0
        CrawlerState.keywordsDone = 0
        CrawlerState.stuckBeats = 0
        CrawlerState.progressAt = startAtMs
        scrollScreens = 0
        stagnantScreens = 0
        settleBeats = 0
        backRounds = 0
        consecutiveKeywordFailures = 0
        phase = Phase.IDLE
    }

    private fun writeNow(file: File, text: String) {
        runCatching { file.writeText(text, Charsets.UTF_8) }
            .onFailure { log("!! 写 ${file.name} 失败：${it.javaClass.simpleName}") }
    }

    private fun readLines(file: File): List<String> =
        runCatching { file.readLines(Charsets.UTF_8).map { it.trim() }.filter { it.isNotEmpty() } }
            .getOrDefault(emptyList())

    private fun parseLines(body: String): Map<String, String> = body.split('\n').mapNotNull { line ->
        val cut = line.indexOf('=')
        if (cut <= 0) null else line.substring(0, cut).trim() to line.substring(cut + 1).trim()
    }.toMap()
}

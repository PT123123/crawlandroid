package com.ted.xianyucrawler

import android.accessibilityservice.AccessibilityService
import android.content.Intent
import android.graphics.Rect
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import java.util.Locale

/**
 * 闲鱼订单爬虫。
 *
 * 状态机把「做什么」和「怎么做」分开：
 *  - 本类只负责编排阶段、决定下一步去哪
 *  - 节点读取/查找/点按在 Nodes
 *  - 页面识别规则在 PageRules
 *  - 字段解析在 DetailParser / ListParser
 *
 * 几个关键约定（都是踩过坑之后定下来的）：
 *  - 同一时刻只允许一个待执行阶段：go() 会取消上一次排的任务，
 *    否则两个 doScan 并发跑会让停滞计数错乱，表现为「刚滚动就判定到底」。
 *  - 每个阶段有自己的等待计数，不共用 waitRounds——共用会互相污染，
 *    典型症状是「支付宝页已展开但读不到交易号就提前放弃」。
 *  - 离开详情页必须走 doReturnToList() 确认回到列表：从支付宝只退一层
 *    会停在中间页，既读不到卡片也不会前进，只会原地打转。
 */
class CrawlerService : AccessibilityService() {

    private val handler = Handler(Looper.getMainLooper())
    private val nodes by lazy { Nodes(this) }
    private var wakeLock: android.os.PowerManager.WakeLock? = null

    private var logFile: java.io.File? = null
    private var outFile: java.io.File? = null

    // ---- 已完成的集合（跨轮次保留）----
    /** 已抓到的订单编号，防重复写入 */
    private val seenOrderNos = HashSet<String>()
    /** 每张卡的重试次数（卡片对象每轮扫描会重建，必须按 key 记录） */
    private val retryByKey = HashMap<String, Int>()
    /** 每张卡已尝试展开信息块的次数 */
    private val expandTries = HashMap<String, Int>()
    /** 已入队或已处理的卡片 key */
    private val done = HashSet<String>()
    // ---- 本轮流程状态 ----
    private enum class Phase {
        WAIT_XIANYU, GO_MINE, PICK_TAB_ALL, WAIT_LIST, SCAN_LIST,
        OPEN_DETAIL, READ_DETAIL, OPEN_ALIPAY, READ_ALIPAY,
        BACK_LIST, NEXT_SIDE, DONE
    }

    private var phase = Phase.WAIT_XIANYU
    /** 当前侧：卖出 / 买入 */
    private var side = "卖出"
    /** 本轮要进的侧：「我卖出的」/「我买到的」 */
    private var pendingSide = SELL_ENTRY
    private var queue = ArrayList<ListParser.Card>()
    private var pendingClick: ListParser.Card? = null

    // ---- 导航 ----
    /** 到「我的」页的尝试次数，超过就强重启闲鱼 */
    private var mineAttempts = 0
    /** 回列表的尝试次数 */
    private var backTries = 0
    /** 回列表后需要继续重试的卡片 key */
    private var retryAfterReturn: String? = null
    /** 等闲鱼渲染出来的轮次 */
    private var launchWait = 0
    /** 等订单列表渲染出来的轮次 */
    private var listWait = 0

    // ---- 列表扫描 ----
    /** 上一轮扫描的卡片指纹，用于判断列表是否已经静止 */
    private var lastScanSig = ""
    /** 滚动前的卡片指纹，用来确认滚动是否真的生效 */
    private var preScrollSig = ""
    /** 是否有一笔滚动等着被确认 */
    private var pendingScrollCheck = false
    /** 连续多少次滚动没生效（手势被丢） */
    private var scrollMisses = 0
    private var scrollRounds = 0
    /** 连续多少轮滚动都没有新卡片/新进展 */
    private var stagnantScrolls = 0
    /** 连续多少轮读不到卡片 */
    private var emptyRounds = 0
    /** 当前屏已入队的卡片，避免同屏重复 */
    private val seenOnScreen = HashSet<String>()

    // ---- 详情页 ----
    /** 详情页节点数，用于判断渲染是否稳定 */
    private var detailLastCount = -1
    private var detailStableRounds = 0
    /** 点卡片后等待「离开列表页」的轮数 */
    private var clickWaitRounds = 0
    private var detailWaitRounds = 0
    private var pendingDetailNodes: List<String> = emptyList()
    private var pendingParsed: DetailParser.Parsed? = null
    /** 从支付宝返回后需要多退一层才能回到订单列表 */
    private var needFullReturn = false

    // ---- 支付宝页 ----
    private var alipayRead = false
    private var alipayExpanded = false
    private var alipaySettle = 0
    private var alipayWait = 0
    private var alipayTradeNo = ""
    private var alipayPayTime = ""
    /** 点「查看钱款」的尝试次数：详情页按钮是异步渲染的，要给几轮等待 */
    private var openAlipayTries = 0

    private var failCount = 0
    @Volatile private var running = false

    override fun onServiceConnected() {
        super.onServiceConnected()
        instance = this
        wakeLock = (getSystemService(POWER_SERVICE) as android.os.PowerManager)
            .newWakeLock(android.os.PowerManager.PARTIAL_WAKE_LOCK, "xianyu:crawler")
        // 无障碍服务一连上就把悬浮窗和控制端口拉起，用户无需手动点
        CrawlerState.accessibilityAlive = true
        launchSupportServices()
        // 控制端口是唯一的远程观测通道（日志、节点树、启停全靠它）。
        // 它一旦静默失效，排查能力直接归零，而且「应用还活着、只是没人监听」
        // 这种状态极易被误判成手机掉线。所以定期重新 startService 兜底，
        // onStartCommand 是幂等的。
        handler.postDelayed(portWatchdog, PORT_WATCHDOG_MS)
        log("服务已连接")
    }

    private val portWatchdog = object : Runnable {
        override fun run() {
            runCatching { startService(Intent(this@CrawlerService, ControlService::class.java)) }
            handler.postDelayed(this, PORT_WATCHDOG_MS)
        }
    }

    /**
     * 拉起悬浮窗与控制端口。
     *
     * 用普通 startService 而不是 startForegroundService：
     * Android 12+ 禁止后台启动前台服务，而系统在 5 秒后会以
     * ForegroundServiceDidNotStartInTimeException 杀掉整个进程
     * （这个异常是异步抛的，代码里 catch 不到）。无障碍服务本身
     * 由系统绑定常驻，同进程的普通服务不会被回收，不需要前台状态。
     */
    private fun launchSupportServices() {
        // 控制端口与悬浮窗都是普通服务，可能被系统回收；
        // 每次开始爬取前都确保它们在跑（onStartCommand 幂等）。
        ensureService(ControlService::class.java)
        ensureService(OverlayService::class.java)
    }

    private fun ensureService(cls: Class<*>) {
        runCatching {
            startService(Intent(this, cls))
            log("已确保 ${cls.simpleName} 运行")
        }.onFailure {
            log("!! 启动 ${cls.simpleName} 失败: ${it.message}")
        }
    }

    override fun onDestroy() {
        running = false
        instance = null
        handler.removeCallbacks(portWatchdog)
        runCatching { if (wakeLock?.isHeld == true) wakeLock?.release() }
        super.onDestroy()
    }

    override fun onInterrupt() {}

    /** 事件只用于唤醒主线程刷新节点，流程本身由状态机主动驱动 */
    override fun onAccessibilityEvent(event: AccessibilityEvent?) = Unit

    override fun onUnbind(intent: Intent?): Boolean {
        running = false
        return super.onUnbind(intent)
    }

    fun start() {
        if (running) { log("已在运行，忽略"); return }
        running = true
        outFile = Store.ordersFile(this)
        logFile = Store.logFile(this)
        CrawlerState.running = true
        CrawlerState.phase = "启动中"
        CrawlerState.side = ""
        CrawlerState.collected = 0
        CrawlerState.lastError = ""
        CrawlerState.outFile = outFile?.absolutePath ?: ""
        log("开始爬取 -> ${outFile?.name}")
        launchSupportServices()   // 确保控制端口与悬浮窗在线
        pendingSide = SELL_ENTRY
        side = SIDE_SELL
        queue = ArrayList()
        failCount = 0
        resetForNewSide()
        runCatching { wakeLock?.acquire(6 * 60 * 60 * 1000L) }
            .onFailure { log("!! 保活失败(不影响爬取): ${it.message}") }
        go(Phase.WAIT_XIANYU)
    }

    /** 切侧时重置与列表位置相关的计数 */
    private fun resetForNewSide() {
        scrollRounds = 0
        stagnantScrolls = 0
        emptyRounds = 0
        lastScanSig = ""
        preScrollSig = ""
        pendingScrollCheck = false
        scrollMisses = 0
        seenOnScreen.clear()
        mineAttempts = 0
        queue = ArrayList()
        failCount = 0
    }

    fun stop() {
        running = false
        handler.removeCallbacksAndMessages(MAIN_TOK)
        handler.removeCallbacksAndMessages(LAUNCH_TOK)
        launchPending = false
        runCatching { if (wakeLock?.isHeld == true) wakeLock?.release() }
        CrawlerState.running = false
        CrawlerState.phase = "已停止"
        log("已停止")
    }

    private fun log(msg: String) {
        Log.i(TAG, msg)
        CrawlerState.log(msg)
        logFile?.let { Store.append(it, "${ts()} $msg") }
    }

    private fun ts() = java.text.SimpleDateFormat("HH:mm:ss", Locale.US).format(java.util.Date())

    private fun root(): AccessibilityNodeInfo? = rootInActiveWindow

    private fun findAllNodes(): List<AccessibilityNodeInfo> = nodes.all()

    /** 当前页面类型。判断依据见 PageRules。 */
    private fun currentPage(): Page =
        PageRules.classify(nodes.texts(), root()?.packageName?.toString())

    private fun pageLabel() = PageRules.label(currentPage())

    /** 调试接口：把无障碍服务当前看到的全部节点导成 JSON，供电脑端分析 */
    fun dumpScreen(): String {
        val sb = StringBuilder()
        sb.append("{\"package\":")
        sb.append(OrderRecord.quote(root()?.packageName?.toString() ?: ""))
        sb.append(",\"page\":").append(OrderRecord.quote(pageLabel()))
        sb.append(",\"nodes\":[")
        var first = true
        for (n in findAllNodes()) {
            val d = TextClean.normalize(n.contentDescription)
            val t = TextClean.normalize(n.text)
            if (d.isEmpty() && t.isEmpty()) continue
            val r = Rect()
            n.getBoundsInScreen(r)
            if (!first) sb.append(',')
            first = false
            sb.append('{')
            sb.append("\"desc\":").append(OrderRecord.quote(d)).append(',')
            sb.append("\"text\":").append(OrderRecord.quote(t)).append(',')
            sb.append("\"cls\":").append(OrderRecord.quote(n.className?.toString() ?: ""))
                .append(',')
            sb.append("\"clickable\":").append(n.isClickable).append(',')
            sb.append("\"scrollable\":").append(n.isScrollable).append(',')
            sb.append("\"bounds\":[").append(r.left).append(',').append(r.top)
                .append(',').append(r.right).append(',').append(r.bottom).append(']')
            sb.append('}')
        }
        sb.append("]}")
        return sb.toString()
    }

    /** 把闲鱼强杀重启，回到干净状态。用于跑偏后自愈。 */
    private fun launchXianyu() {
        if (launchPending) return
        launchPending = true
        runCatching {
            val am = getSystemService(ACTIVITY_SERVICE) as android.app.ActivityManager
            am.killBackgroundProcesses(XIANYU_PKG)
        }
        // 用独立 token：这个回调不能被紧随其后的 go(WAIT_XIANYU) 取消掉，
        // 否则闲鱼根本不会被拉起来，状态机会一直等到超时。
        handler.postAtTime({
            launchPending = false
            val i = packageManager.getLaunchIntentForPackage(XIANYU_PKG)
            if (i == null) { fail("未安装闲鱼"); return@postAtTime }
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            runCatching { startActivity(i) }
                .onFailure { fail("拉起闲鱼失败: ${it.message}") }
            log("已重启闲鱼")
        }, LAUNCH_TOK, android.os.SystemClock.uptimeMillis() + 800)
        log("强制重启闲鱼")
    }

    /**
     * 按 desc/text 前缀找节点并用坐标点按。
     *
     * 闲鱼是 Flutter 自绘，对无障碍 ACTION_CLICK 经常无响应，
     * 必须走真实触摸（dispatchGesture）。支付宝等原生页面的按钮文字
     * 放在 text 里而不是 desc，所以两个字段都要匹配。
     */
    private fun tapNodeByDesc(prefix: String): Boolean {
        val r = nodes.boundsOf { it.startsWith(prefix) } ?: return false
        tapAt(r.centerX(), r.centerY())
        return true
    }

    /**
     * 排下一个阶段。
     *
     * 必须先取消上一次未执行的任务：状态机里同一时刻只应有一个待执行阶段，
     * 否则会出现两个 doScan 并发跑，把 stagnantScrolls 之类的计数搞乱，
     * 表现为「刚滚动就判定到底」。
     */
    private fun go(next: Phase, delayMs: Long = 700) {
        if (!running) return
        handler.removeCallbacksAndMessages(MAIN_TOK)
        handler.postAtTime({ step(next) }, MAIN_TOK,
            android.os.SystemClock.uptimeMillis() + delayMs)
    }

    /** 阶段任务的 token。拉起闲鱼用独立 token，否则会被下一次 go() 取消。 */
    private val MAIN_TOK = Any()
    private val LAUNCH_TOK = Any()
    /** 拉起闲鱼的任务是否在排队，避免重复排队 */
    @Volatile private var launchPending = false

    private fun step(p: Phase) {
        if (!running) return
        phase = p
        CrawlerState.phase = p.name
        CrawlerState.side = side
        try {
            when (p) {
                Phase.WAIT_XIANYU -> doWaitXianyu()
                Phase.GO_MINE -> doGoMine()
                Phase.PICK_TAB_ALL -> doPickTabAll()
                Phase.WAIT_LIST -> doWaitList()
                Phase.SCAN_LIST -> doScan()
                Phase.OPEN_DETAIL -> doOpenDetail()
                Phase.READ_DETAIL -> doReadDetail()
                Phase.OPEN_ALIPAY -> doOpenAlipay()
                Phase.READ_ALIPAY -> doReadAlipay()
                Phase.BACK_LIST -> doBack()
                Phase.NEXT_SIDE -> doNextSide()
                Phase.DONE -> Unit
            }
        } catch (t: Throwable) {
            Log.e(TAG, "步骤失败: ${p.name}", t)
            fail("异常: ${t.message}")
        }
    }

    // ---- 各阶段实现 ----

    /**
     * 从「我的」页点入口进列表。无论当前在哪，都先回退到「我的」页，
     * 避免侧别串位（在卖出的列表里抓到买入的数据）。
     */
    private fun doGoMine() {
        // 循环保护：反复到不了「我的」页就强重启闲鱼，避免无限点击
        mineAttempts++
        if (mineAttempts > 6) {
            mineAttempts = 0
            log("多次未到达「我的」页，强制重启闲鱼")
            performGlobalAction(GLOBAL_ACTION_BACK)
            launchXianyu()
            go(Phase.WAIT_XIANYU)
            return
        }
        if (!onXianyu()) {
            launchXianyu()
            go(Phase.WAIT_XIANYU)
            return
        }
        when (currentPage()) {
            Page.MINE -> {
                // 已在「我的」页，直接进目标侧
                if (!tapNodeByDesc(pendingSide)) { fail("找不到「$pendingSide」入口"); return }
                mineAttempts = 0
                log("进入「$pendingSide」列表")
                go(Phase.PICK_TAB_ALL)
            }
            Page.ORDER_LIST -> {
                // 已在某个列表页，但不确定是哪一侧：退回「我的」重来
                performGlobalAction(GLOBAL_ACTION_BACK)
                log("从列表页退回「我的」")
                go(Phase.GO_MINE)
            }
            else -> {
                // 首页或其它页：切到「我的」
                if (!tapNodeByDesc("我的")) {
                    repeat(3) { performGlobalAction(GLOBAL_ACTION_BACK) }
                    go(Phase.GO_MINE)
                    return
                }
                log("切换到「我的」页")
                go(Phase.GO_MINE)
            }
        }
    }

    /** 当前是否停在闲鱼（含首页、列表、详情等任何闲鱼页面） */
    private fun onXianyu(): Boolean {
        val pkg = root()?.packageName?.toString()
        if (pkg == XIANYU_PKG) return true
        return currentPage() != Page.NOT_XY
    }

    /**
     * 闲鱼刚拉起时节点树可能还是空的，等它渲染出来。
     * 判据用页面类型而不是「在不在闲鱼」——拉起过程中 packageName
     * 常常先变成闲鱼但内容还是首页。
     */
    private fun doWaitXianyu() {
        launchWait++
        val page = currentPage()
        if (page != Page.NOT_XY && page != Page.OTHER && launchWait >= 3) {
            launchWait = 0
            go(Phase.GO_MINE)
        } else if (launchWait > 20) {
            launchWait = 0
            if (page == Page.NOT_XY) fail("闲鱼未成功进入前台") else go(Phase.GO_MINE)
        } else {
            go(Phase.WAIT_XIANYU)
        }
    }

    /**
     * 切换到「全部」标签。
     * tab 节点常常 isClickable=false，performAction 会失败，所以用坐标点按。
     */
    private fun doPickTabAll() {
        val r = nodes.boundsOf { it.startsWith("全部") && it.contains("标签") }
        if (r == null) {
            log("未找到「全部」标签")
            go(Phase.WAIT_LIST)
            return
        }
        tapAt(r.centerX(), r.centerY())
        log("点击「全部」标签 @ (${r.centerX()},${r.centerY()})")
        go(Phase.WAIT_LIST)
    }

    /** 等待列表渲染；一直空就重新点一次「全部」 */
    private fun doWaitList() {
        listWait++
        if (ListParser.collectCards(root()).isNotEmpty()) {
            listWait = 0
            go(Phase.SCAN_LIST)
        } else if (listWait > 8) {
            log("列表仍为空，重试切「全部」($listWait)")
            listWait = 0
            go(Phase.PICK_TAB_ALL)
        } else {
            go(Phase.WAIT_LIST)
        }
    }

/**
 * 去重键。用标题+金额+对方昵称，**不能**加卡片序号：
 * 滚动后序号会变，同一笔订单会被当成新订单重复入队。
 * 真正区分「同一个人卖同款两笔」靠订单编号，那是抓到详情后才有的。
 */
    private fun cardKey(c: ListParser.Card) =
        "$side|${c.title}#${c.amount}#${c.counterparty}"

    /**
     * 逐屏抓取：把当前屏的订单卡片全部抓完，再滚动下一屏。
     * 不能「先收集全部卡片再回头抓」——滚动后旧卡片的坐标已失效，
     * 点下去会落到别的订单上，抓到错数据。
     */
    private fun doScan() {
        val found = ListParser.collectCards(root())
        if (found.isEmpty()) {
            emptyRounds++
            // 从详情页返回后，闲鱼列表要重新渲染，往往需要 3~5 秒。
            // 空列表绝大多数是「还没渲染完」而不是「滚到底」，
            // 所以要给足等待，超了才考虑滚动。
            if (emptyRounds < EMPTY_LIMIT) {
                go(Phase.SCAN_LIST)
                return
            }
            emptyRounds = 0
            val page = currentPage()
            // 卡在既不是列表也不是详情的中间页（如从支付宝只退了一半），
            // 只会原地打转——直接重新导航回去。
            if (PageRules.needsReturnToList(page) && page != Page.ORDER_DETAIL) {
                log("卡在 ${PageRules.label(page)}，重新导航")
                go(Phase.GO_MINE, 800)
                return
            }
            if (page != Page.ORDER_LIST) {
                log("当前在 ${PageRules.label(page)}，尝试回列表")
                doReturnToList()
                return
            }
            log("订单列表连续无卡片，已抓 ${CrawlerState.collected}")
            // 列表空了：可能是滚过头，也可能真到底了。
            // 重新进列表再扫一遍（会回到顶部），比盲目继续滚动更可靠。
            if (scrollRounds > 0 && scrollRounds % RELIST_EVERY == 0) {
                log("滚动 $scrollRounds 次仍无卡片，重新进列表")
                seenOnScreen.clear()
                stagnantScrolls = 0
                go(Phase.GO_MINE, 800)
                return
            }
            if (CrawlerState.collected > 0 && scrollRounds < MAX_SCROLL) {
                scrollRounds++
                scrollForward()
                go(Phase.SCAN_LIST, 1200)
                return
            }
            if (queue.isEmpty() && CrawlerState.collected == 0) {
                fail("列表页未识别到任何订单卡片")
            } else {
                log("已滚动到底，「$side」收集完毕")
                go(Phase.NEXT_SIDE)
            }
            return
        }
        emptyRounds = 0

        // 先确认列表已经**静止**再动手。
        // 从详情页返回后，列表有一段回位动画；滚动后也有惯性。
        // 这段时间里无障碍树可能是过渡前的快照，照着它的坐标去点会落空，
        // 表现为「点了没反应，重试也常常没反应」，一单白扔 20 秒还丢数据。
        // 判据：卡片集合（key + 位置）连续两轮完全一致。
        // 正常情况下只多花一轮；正在动画时会一直等到稳定。
        val sig = found.joinToString("|") { "${cardKey(it)}@${it.bounds.flattenToString()}" }
        if (sig != lastScanSig) {
            lastScanSig = sig
            go(Phase.SCAN_LIST, 800)
            return
        }

        // ---- 确认上一次滚动**是不是真的生效了** ----
        // dispatchGesture 会偶发丢手势（和点击落空是同一个毛病）。
        // 滚动没动时，列表当然「没有新卡片」——若把这当成「列表到底」，
        // 就会只抓十几单就收尾。实测就是踩了这个坑：
        // 止步处手工滑一下立刻出现一堆没抓到的订单。
        // 所以「滚动无效」必须与「列表到底」分开：前者重试滚动，
        // 只有连续多次都推不动，才认可到底。
        if (pendingScrollCheck) {
            pendingScrollCheck = false
            if (sig == preScrollSig) {
                scrollMisses++
                if (scrollMisses <= MAX_SCROLL_MISSES) {
                    log("滚动未生效，重试($scrollMisses/$MAX_SCROLL_MISSES)")
                    preScrollSig = sig
                    pendingScrollCheck = true
                    scrollForward()
                    go(Phase.SCAN_LIST, 1300)
                    return
                }
                log("连续 $MAX_SCROLL_MISSES 次滚动无效，按到底处理")
            } else {
                scrollMisses = 0
            }
        }

        // 只把「本屏尚未抓过、且位置可安全点击」的卡片入队
        var added = 0
        var skipped = 0
        found.forEach { c ->
            val k = cardKey(c)
            if (seenOnScreen.contains(k)) return@forEach
            if (done.contains(k)) { seenOnScreen.add(k); return@forEach }
            seenOnScreen.add(k)
            if (!clickableAt(c)) { done.add(k); skipped++; return@forEach }
            if (done.add(k)) { queue.add(c); added++ }
        }

        log("本屏 ${found.size} 张，入队 ${added}，跳过不可点 $skipped，待抓 ${queue.size}，累计 ${CrawlerState.collected}")

        // 捞到新卡 = 列表还有内容，停滞计数必须清零。
        // **这一步必须在下面那个「有卡就转去处理」的 return 之前做**：
        // 旧写法把重置放在 return 之后，于是只要每轮都能捞到新卡，
        // 计数器照样一路涨到 STAGNANT_LIMIT，把还在正常产出的列表误判成「到底」。
        // 这是「只抓到约 1/4 订单」的直接原因——日志里能看到
        // 「本屏 4 张，入队 1」和「连续无新卡=13」交错出现，自相矛盾。
        if (added > 0) stagnantScrolls = 0

        if (queue.isNotEmpty()) {
            go(Phase.OPEN_DETAIL)
            return
        }

        // 达到配额就收工，避免长时间占用手机
        if (MAX_ORDERS > 0 && CrawlerState.collected >= MAX_ORDERS) {
            log("已达配额 $MAX_ORDERS 条，停止")
            go(Phase.NEXT_SIDE)
            return
        }

        // 本屏已抓空，滚动看下一屏。
        // 能走到这里说明 added == 0（有卡的话上面已经 return 去处理了），
        // 所以「本屏没有新卡」+1 是安全的。
        // 注意不能用「跳过数」当进展信号——点不进的卡已被记进 done，
        // 再遇到它们仍算 skipped>0，会让停滞计数永远清零、滚不到底。
        stagnantScrolls++
        log("本屏已抓空: 跳过=$skipped 滚动轮=$scrollRounds " +
            "连续无新卡=$stagnantScrolls 已抓=${CrawlerState.collected}")

        if (stagnantScrolls < STAGNANT_LIMIT && scrollRounds < MAX_SCROLL) {
            seenOnScreen.clear()
            // 记下滚动前的位置，下一轮用它确认滚动是否真的生效
            preScrollSig = sig
            pendingScrollCheck = true
            scrollForward()
            scrollRounds++
            go(Phase.SCAN_LIST, 1100)
        } else {
            log("已滚动到底，「$side」共 ${CrawlerState.collected} 条"
                + "（滚动 $scrollRounds 轮，连续 $stagnantScrolls 轮无新卡）")
            go(Phase.NEXT_SIDE)
        }
    }

    /**
     * 这张卡片现在能不能安全点击。
     *
     * 两点要求：
     *  1. 卡片**完整可见**（高度接近标准卡高）。滚动时顶部/底部总会露出半张卡，
     *     那半张卡的可点带算出来会落到按钮上或屏幕外，点了必然出错；
     *     放它过这一轮，滚上去自然会被完整露出，再抓不迟。
     *  2. 点击点落在屏幕内、且避开底部系统导航栏。
     *     悬浮条虽然压在底部，但它带 FLAG_NOT_TOUCHABLE，触摸会穿透，不用为它让位。
     */
    private fun clickableAt(card: ListParser.Card): Boolean {
        if (card.bounds.height() < MIN_CARD_HEIGHT) return false
        val (_, cy) = clickPoint(card)
        val h = resources.displayMetrics.heightPixels
        return cy in 300 until (h - 160)
    }

    /**
     * 向下滚动列表。
     *
     * 只用手势，不用 ACTION_SCROLL_FORWARD：
     * 闲鱼的订单列表是 Flutter 自绘，节点树里的 isScrollable 标志不可靠，
     * ACTION_SCROLL_FORWARD 可能作用在详情页的子 ScrollView 上，
     * 把订单列表顶空（实测列表会变成「连续无卡片」）。
     */
    private fun scrollForward(): Boolean {
        val w = resources.displayMetrics.widthPixels
        val h = resources.displayMetrics.heightPixels
        val path = android.graphics.Path().apply {
            moveTo(w / 2f, h * 0.62f)
            lineTo(w / 2f, h * 0.32f)
        }
        return runCatching {
            dispatchGesture(
                android.accessibilityservice.GestureDescription.Builder()
                    .addStroke(android.accessibilityservice.GestureDescription
                        .StrokeDescription(path, 0, 400))
                    .build(), null, null
            )
        }.getOrDefault(false)
    }

    /**
     * 点按，走无障碍服务自身的 gesture capability。
     * 必须在 accessibility_config.xml 声明 android:canPerformGestures="true"，
     * 否则 dispatchGesture 会静默失效（API 返回 true 但应用收不到事件）。
     */
    private fun tapAt(cx: Int, cy: Int): Boolean {
        val path = android.graphics.Path().apply {
            moveTo(cx.toFloat(), cy.toFloat())
            lineTo(cx + 1f, cy + 1f)
        }
        return runCatching {
            dispatchGesture(
                android.accessibilityservice.GestureDescription.Builder()
                    .addStroke(android.accessibilityservice.GestureDescription
                        .StrokeDescription(path, 0, 80))
                    .build(), null, null
            )
        }.getOrDefault(false)
    }

    /**
     * 放弃当前卡片，回到列表继续。
     *
     * 必须**先回列表**再处理下一张：跳过通常发生在详情页上
     * （订单重复、页面读不出来），此时若不退回去，
     * 下一次「点卡片」的坐标会落在详情页上，等于乱点，
     * 而且后面的卡片全都会读到同一个订单编号被连续误跳过。
     */
    private fun skipCurrentCard(reason: String) {
        log(reason)
        if (queue.isNotEmpty()) queue.removeAt(0)
        pendingClick = null
        pendingParsed = null
        pendingDetailNodes = emptyList()
        go(Phase.BACK_LIST, 900)
    }

    /**
     * 打开订单详情。
     *
     * 坐标必须点在「标题下方、操作按钮上方」的订单信息区：
     *  - 点标题文字        -> 打开商品详情页（不是订单详情）
     *  - 点底部按钮        -> 联系买家 / 去评价
     *  - 点无障碍 ACTION_CLICK 不稳定，有时只聚焦不跳转
     * 所以统一用坐标点按，位置取标题底边再往下一点。
     */
    private fun doOpenDetail() {
        val card = queue.firstOrNull()
        // 队列空 ≠ 该侧结束。队列可能被「订单已抓过」掏空，
        // 列表下面还有大量没露出来的卡片，必须回列表继续滚。
        // 到底与否由 doScan 按连续无新卡轮数判定。
        if (card == null) { go(Phase.SCAN_LIST); return }
        pendingClick = card
        // 每张卡从干净状态开始。重试次数按 key 存在 retryByKey 里，
        // 不能在这里重置——卡片对象每轮扫描会重建。
        detailLastCount = -1
        detailStableRounds = 0
        detailWaitRounds = 0
        clickWaitRounds = 0
        alipayRead = false
        alipayExpanded = false
        alipaySettle = 0
        alipayWait = 0
        alipayTradeNo = ""
        alipayPayTime = ""
        needFullReturn = false

        val (cx, cy) = clickPoint(card)
        tapAt(cx, cy)
        log("点击卡片订单区 @ ($cx,$cy)  «${card.title.take(14)}»")
        go(Phase.READ_DETAIL)
    }

    /**
     * 卡片的可点坐标。
     *
     * 卡片内部布局（实测三张卡完全一致）：
     *   卡片顶 +11~77    昵称 / 状态行
     *   卡片顶 +154~264  标题行        ← 点这里会跳去**商品页**
     *   卡片顶 +330~450  更多 / 联系买家 / 查看评价按钮  ← 点这里会误触
     * 可点带是「标题下沿 ~ 按钮上沿」，中心正好在**卡片高度的 56%**
     * （验证：532+0.561×529≈829、893+0.56×528≈1189、1421+0.56×529≈1717，
     * 与成功点击的坐标完全吻合）。
     *
     * 不要用「标题节点底边 +30」来算 y：标题节点经常匹配到状态行，
     * 算出来的点在按钮行上，表现为「点了没反应，重试还是没反应」。
     * 标题节点只用来取 x（它比卡片窄，落在按钮之间的空隙里更安全）。
     */
    private fun clickPoint(card: ListParser.Card): Pair<Int, Int> {
        val cy = card.bounds.top + (card.bounds.height() * CLICK_BAND_RATIO).toInt()
        val t = card.titleBounds
        val cx = if (t != null && t.width() > 0 && t.centerX() in 1 until 1080) {
            t.centerX()
        } else card.bounds.centerX()
        return cx to cy
    }

    private fun doReadDetail() {
        val card = pendingClick ?: run { go(Phase.BACK_LIST); return }
        val text = detailNodes()

        // ---- 第一步：判断「有没有点进去」 ----
        // 点下去之后只可能停在三种状态：
        //   a) 还在列表页（有 6 个「第 N 个标签」）      → 点击没生效，要重试
        //   b) 已跳转但 WebView 还没渲染（节点树几乎空） → 已经在正确页面上，要等
        //   c) 已跳转且有内容                            → 进入第二步
        // a 和 b 早期被混为一谈，于是把「已跳转但还没渲染」当成「没点进去」，
        // 回列表重试 → 重试又回到列表 → 永远进不去，订单被白白跳过。
        val stillOnList = text.any { it.contains("个标签") }
        val stillBlank = text.size <= 2
        if (stillOnList || stillBlank) {
            clickWaitRounds++
            // 两种情况要给的耐心完全不同：
            //  - 还在列表：点击没生效，几秒就能确定，早点重试
            //  - 已跳转但空白：WebView 正在加载，实测要 10 秒上下才有内容，
            //    等太短会把正常加载的订单误判成「空白」而跳过
            val limit = if (stillBlank) BLANK_WAIT_ROUNDS else CLICK_WAIT_ROUNDS
            if (clickWaitRounds <= limit) { go(Phase.READ_DETAIL); return }
            clickWaitRounds = 0
            val rkey = cardKey(card)
            val tries = retryByKey[rkey] ?: 0
            if (tries < MAX_CARD_RETRY) {
                retryByKey[rkey] = tries + 1
                val why = if (stillBlank) "详情页迟迟不渲染" else "点了没跳转"
                log("$why，回列表重试(${tries + 1}/$MAX_CARD_RETRY): ${card.title.take(14)}")
                retryAfterReturn = rkey
                doReturnToList()
            } else {
                skipCurrentCard("跳过: ${card.title.take(16)}")
            }
            return
        }
        clickWaitRounds = 0

        // ---- 第二步：已离开列表，等详情页渲染稳定 ----
        // 详情页是 WebView，内容分批渲染。等节点数连续两轮不变才算渲染完，
        // 否则会读到「只有订单编号、其余字段还没出来」的中间态。
        if (text.size != detailLastCount) {
            detailLastCount = text.size
            detailStableRounds = 0
            go(Phase.READ_DETAIL)
            return
        }
        detailStableRounds++
        if (detailStableRounds < 2) { go(Phase.READ_DETAIL); return }
        detailLastCount = -1
        detailStableRounds = 0

        // ---- 第三步：已跳转但内容迟迟不对，才是真的异常页面 ----
        if (!isOrderDetailPage(text)) {
            detailWaitRounds++
            if (detailWaitRounds <= 3) { go(Phase.READ_DETAIL); return }
            // 诊断：实际停在哪一页。没有这行日志时，
            // 「未进详情页」只能在黑箱里猜，浪费大量时间。
            log("详情页内容异常，实际页面=${pageLabel()} " +
                "文本=${text.take(3).joinToString(" / ").take(120)}")
            detailWaitRounds = 0
            skipCurrentCard("跳过无法读取的订单: ${card.title.take(16)}")
            return
        }
        // 在详情页：先展开订单信息块，否则只有商品名+价格+编号。
        // 用「信息块是否已可见」判断，而不是「是否点过」——
        // 点击可能被忽略或在动画中丢失，记「点过」会让这类订单永久缺字段。
        val ckey = cardKey(card)
        val infoReady = text.any {
            it.contains("支付宝交易号") || it.contains("收货地址") || it.contains("下单时间")
        }
        if (!infoReady) {
            val tries = expandTries.getOrDefault(ckey, 0)
            if (tries < MAX_EXPAND_TRIES) {
                expandTries[ckey] = tries + 1
                expandOrderInfo(text)
                detailWaitRounds = 0
                detailLastCount = -1
                detailStableRounds = 0
                go(Phase.READ_DETAIL, 1600)
                return
            }
        }
        detailWaitRounds = 0
        val p = DetailParser.parse(text)
        // 同一订单可能被多次抓到（滚动位置变化导致），按订单编号去重
        if (p.orderNo.isNotEmpty()) {
            if (!seenOrderNos.add(p.orderNo)) {
                skipCurrentCard("订单已抓过，跳过: ${p.orderNo}")
                return
            }
        }
        // 详情页读完先不落盘：还要去「查看钱款」拿支付宝交易号与付款时间
        pendingDetailNodes = text
        pendingParsed = p
        alipayRead = false
        openAlipayTries = 0

        // 快速路径：信息块展开后，详情页本身就有支付宝交易号与付款时间，
        // 不必再跳一次支付宝。跳转要 6~10 秒，还要跨应用退回，
        // 是「需多退一层」「退到中间页」这类问题的唯一来源。
        if (p.alipayTradeNo.isNotEmpty() && p.payTime.isNotEmpty()) {
            log("详情页已含交易号与付款时间，直接落盘，不跳支付宝")
            saveRecord(card, p)
            return
        }

        log("详情页 OK 编号=${p.orderNo}，转去查看钱款")
        go(Phase.OPEN_ALIPAY)
    }

    /** 点「查看钱款」，跳到支付宝账单页 */
    private fun doOpenAlipay() {
        val card = pendingClick ?: run { go(Phase.BACK_LIST); return }
        if (tapNodeByDesc("查看钱款")) {
            alipayWait = 0
            go(Phase.READ_ALIPAY)
            return
        }
        // 详情页底部按钮是异步渲染的，刚进去往往还没出来。
        // 早先这里一次找不到就放弃，导致「页面其实正常但交易号全空」。
        openAlipayTries++
        if (openAlipayTries <= MAX_OPEN_ALIPAY_TRIES) {
            go(Phase.OPEN_ALIPAY, 1000)
            return
        }
        openAlipayTries = 0
        log("无「查看钱款」入口，跳过支付宝信息: ${card.title.take(14)}")
        alipayRead = true
        go(Phase.READ_ALIPAY)
    }

    /**
     * 展开订单详情页的订单信息块。
     *
     * 关键发现：详情页里「订单编号 ∨」左侧有个下拉箭头，点它会把信息块
     * 从 ~573px 展开到 ~1387px，里面才有完整的支付宝交易号、收货地址、
     * 下单/付款/发货/成交时间。不展开只能拿到商品名+价格+编号。
     *
     * 箭头位置基于**详情页**的信息块 bounds（实测 x=left+118, y=bottom-90），
     * 不能用列表卡片的位置。
     */
    private fun expandOrderInfo(text: List<String>): Boolean {
        // 要挑的是**信息块容器**，它收缩态约 573px 高（展开后约 1387px）。
        // 块里面那行「订单编号 3242116… 复制」本身只有几十像素高，
        // 页面还没渲染完整时只能挑到这种小节点，按它算出的箭头坐标
        // （left+118, bottom-90）会落到块外面，展开静默失败 ——
        // 表现为这一单只有编号，交易号/地址/四个时间全空。
        val r = nodes.boundsListOf { it.contains("订单编号") }
            .filter { it.height() >= INFO_BLOCK_MIN_HEIGHT }
            .maxByOrNull { it.width() * it.height() }
        if (r != null) {
            val x = r.left + ARROW_DX
            val y = r.bottom - ARROW_DY
            tapAt(x, y)
            log("展开订单信息块 @ ($x,$y)  块 y=${r.top}-${r.bottom}")
            return true
        }
        // 挑不到合格的信息块就用实测坐标兜底（收缩态 top=606 高=573）
        val x = FALLBACK_ARROW_X
        val y = FALLBACK_ARROW_Y
        tapAt(x, y)
        log("展开订单信息块 @ ($x,$y) [兜底]")
        return true
    }

    /** 读支付宝账单页，取支付宝交易号与付款时间，然后落盘 */
    private fun doReadAlipay() {
        val card = pendingClick ?: run { go(Phase.BACK_LIST); return }
        val p = pendingParsed ?: run { go(Phase.BACK_LIST); return }

        if (!alipayRead) {
            val text = detailNodes()
            val info = DetailParser.parseAlipay(text)
            // 支付宝交易号要展开「更多」才出现。
            // 不限制只试一次——页面加载慢时前几轮可能还没这个按钮。
            if (info.tradeNo.isEmpty() && !alipayExpanded) {
                if (tapNodeByDesc("更多")) {
                    alipayExpanded = true
                    alipaySettle = 0
                    log("点开支付宝「更多」展开详情")
                    go(Phase.READ_ALIPAY, 2200)
                    return
                }
                if (alipayWait == 0) {
                    log("支付宝页未找到「更多」，实际节点: " +
                        text.take(12).joinToString(" / ").take(300))
                }
            }
            // 已展开但还没读到，说明展开动画未完成，继续等
            if (info.tradeNo.isEmpty() && alipayExpanded && alipaySettle < 8) {
                alipaySettle++
                go(Phase.READ_ALIPAY, 1200)
                return
            }
            // 没展开成功时也等几轮，等页面本身加载完
            if (info.tradeNo.isEmpty() && !alipayExpanded && alipayWait < 5) {
                alipayWait++
                go(Phase.READ_ALIPAY, 1200)
                return
            }
            alipayWait = 0
            alipayExpanded = false
            alipaySettle = 0
            alipayTradeNo = info.tradeNo
            alipayPayTime = info.payTime
            if (info.tradeNo.isNotEmpty()) {
                log("支付宝 OK 交易号=${info.tradeNo} 创建时间=${info.payTime}")
            } else {
                log("支付宝页未读到交易号（可能无入口或页面结构不同）")
            }
            // 支付宝页要退两层（支付宝->闲鱼详情->列表），
            // 这里只退一层并标记，落盘后由 doReturnToList 兜底回到列表。
            performGlobalAction(GLOBAL_ACTION_BACK)
            needFullReturn = true
        }

        saveRecord(card, p)
    }

    /**
     * 落盘一条订单。
     *
     * 详情页与支付宝页两条路径都汇到这里：详情页展开后其实已经包含
     * 支付宝交易号与付款时间，多数订单不需要跳支付宝（见 doReadDetail）。
     */
    private fun saveRecord(card: ListParser.Card, p: DetailParser.Parsed) {
        // 标题优先用列表卡片的：详情页里会混入「你觉得该宝贝价格值不值」这类推广文案。
        // 列表标题为空或本身就是推广语时，才回退到详情页解析出的标题。
        val listTitle = card.title.takeIf {
            it.isNotEmpty() && !it.contains("去表态") && !it.contains("你觉得")
        }
        // 详情页的「付款时间」是权威值；支付宝的「支付时间」是同一含义的兜底。
        // 注意不能用支付宝「创建时间」——那是下单时间，不是付款时间。
        val finalPayTime = p.payTime.ifEmpty { alipayPayTime }
        val finalTradeNo = p.alipayTradeNo.ifEmpty { alipayTradeNo }

        val record = OrderRecord(
            side = side,
            status = p.status.ifEmpty { card.status },
            title = listTitle ?: p.title,
            amount = p.amount.ifEmpty { card.amount },
            counterparty = card.counterparty,
            orderNo = p.orderNo,
            snapshot = p.snapshot,
            alipayTradeNo = finalTradeNo,
            shippingAddress = p.shippingAddress,
            orderTime = p.orderTime,
            payTime = finalPayTime,
            shipTime = p.shipTime,
            dealTime = p.dealTime,
            rawDetail = (pendingDetailNodes.joinToString(" | ") +
                " || 支付宝交易号=" + finalTradeNo + " 支付时间=" + alipayPayTime)
                .take(2000),
            missingReason = DetailParser.missingReason(
                p.copy(alipayTradeNo = finalTradeNo, payTime = finalPayTime)
            )
        )
        Store.append(outFile!!, record.toJson())
        CrawlerState.collected++
        CrawlerState.queued = queue.size
        log("已抓取[$side] ${record.title.take(18)} 编号=${record.orderNo} " +
            "支付宝号=${record.alipayTradeNo.ifEmpty { "无" }} 付款=${record.payTime.ifEmpty { "无" }}")

        done.add(cardKey(card))
        retryByKey.remove(cardKey(card))
        if (queue.isNotEmpty()) queue.removeAt(0)
        pendingClick = null
        pendingParsed = null
        pendingDetailNodes = emptyList()
        alipayTradeNo = ""
        alipayPayTime = ""
        alipayRead = false
        go(Phase.BACK_LIST, 1500)
    }

/**
     * 详情页文本是否可用。
     *
     * 不能只看「包含订单编号」：订单列表的卡片描述里也带
     * 「订单编号 3242116…」，会误判。真正的区分标志是列表页有 6 个
     * 「第 N 个标签」tab，详情页没有。
     */
    private fun isOrderDetailPage(text: List<String>): Boolean =
        PageRules.classify(text, root()?.packageName?.toString()) == Page.ORDER_DETAIL ||
            (text.none { it.contains("个标签") } &&
                text.any { it.contains("订单编号") || it.contains("成交价") })

    /**
     * 按树的顺序收集所有可读文本。
     *
     * 订单详情是 WebView，无障碍服务能读到完整内容（含屏幕外的节点），
     * 所以不需要滚动。「标签」和「值」是相邻的两个节点，保持顺序交给
     * DetailParser 配对。
     */
private fun detailNodes(): List<String> = nodes.texts()

    /**
 * 从详情页返回列表。
 * 闲鱼返回后停留在原来的滚动位置，tab 也没变，
 * 所以绝不能重新点「全部」——那会重置列表并打断滚动收集。
 */
    private fun doBack() {
        val before = pageLabel()
        detailWaitRounds = 0
        log("返回：$before${if (needFullReturn) "（需多退一层）" else ""}")
        needFullReturn = false
        doReturnToList()
    }

    /**
     * 回到订单列表。
     *
     * 从支付宝返回时常常只退了一半，停在某个中间页（既不是列表也不是详情），
     * 那样既读不到卡片也不会前进，只会原地打转。
     * 所以循环按返回，直到确认回到订单列表；退过头（「我的」页）就重新进。
     * 用状态机逐次返回，避免在主线程 sleep。
     */
    private fun doReturnToList() {
        backTries = 0
        backOnce()
    }

    private fun backOnce() {
        if (backTries++ > MAX_BACK_TRIES) {
            log("多次返回仍未回到列表，重新导航")
            go(Phase.GO_MINE, 800)
            return
        }
        when (currentPage()) {
            Page.ORDER_LIST -> {
                log("已回到订单列表")
                // 回来后如果有待重试的卡片，立刻继续试它
                if (retryAfterReturn != null) {
                    retryAfterReturn = null
                    go(Phase.OPEN_DETAIL, 900)
                } else {
                    go(Phase.SCAN_LIST, 900)
                }
            }
            Page.MINE -> {
                log("返回过头到了「我的」页，重新进入 $pendingSide")
                if (tapNodeByDesc(pendingSide)) {
                    go(Phase.PICK_TAB_ALL, 1200)
                } else {
                    fail("无法从「我的」页进入 $pendingSide")
                }
            }
            else -> {
                performGlobalAction(GLOBAL_ACTION_BACK)
                go2 { backOnce() }
            }
        }
    }

    /** 排一个不改变阶段的自定义动作（与 go 共用 token，保证同一时刻只有一个待执行） */
    private fun go2(action: () -> Unit) {
        handler.removeCallbacksAndMessages(MAIN_TOK)
        handler.postAtTime({ action() }, MAIN_TOK,
            android.os.SystemClock.uptimeMillis() + 600)
    }

    private fun doNextSide() {
        if (side == SIDE_SELL) {
            log("===== 卖出侧完成（共 ${CrawlerState.collected} 条），切到买入 =====")
            side = SIDE_BUY
            pendingSide = BUY_ENTRY
            resetForNewSide()
            go(Phase.GO_MINE)
        } else {
            log("===== 全部完成 =====")
            log("结果文件: ${outFile?.absolutePath}")
            CrawlerState.running = false
            CrawlerState.phase = "已完成"
            running = false
            phase = Phase.DONE
        }
    }

    /** 放弃当前侧（连续失败超限），切到另一侧或收尾 */
    private fun abandonSide() {
        log("[$side] 连续失败达上限，放弃该侧")
        failCount = 0
        if (side == SIDE_SELL) {
            side = SIDE_BUY
            pendingSide = BUY_ENTRY
            resetForNewSide()
            go(Phase.GO_MINE)
        } else {
            log("结果文件: ${outFile?.absolutePath}")
            CrawlerState.running = false
            CrawlerState.phase = "已结束（部分失败）"
            running = false
        }
    }

    private fun fail(reason: String) {
        failCount++
        CrawlerState.lastError = "[$side] $reason"
        log("[$side] 失败($failCount): $reason")
        if (failCount >= MAX_FAIL) {
            abandonSide()
        } else {
            // 失败一律回到「我的」页重试，保证侧别不会串
            pendingSide = if (side == SIDE_SELL) SELL_ENTRY else BUY_ENTRY
            go(Phase.GO_MINE)
        }
    }

    companion object {
        private const val TAG = "XianyuCrawler"
        private const val XIANYU_PKG = "com.taobao.idlefish"

        private const val SELL_ENTRY = "我卖出的"
        private const val BUY_ENTRY = "我买到的"
        private const val SIDE_SELL = "卖出"
        private const val SIDE_BUY = "买入"

        /** 控制端口看护周期 */
        private const val PORT_WATCHDOG_MS = 15_000L
        /** 同一阶段连续失败多少次就放弃该侧 */
        private const val MAX_FAIL = 3
        /** 列表最多滚动多少屏（防跑飞） */
        private const val MAX_SCROLL = 400
        /**
         * 连续多少轮滚动都没有新卡片才认为列表到底。
         * 实测列表底部**没有**「没有更多了」这类结束标记，只能靠耐心计数，
         * 所以给得宽松一点：宁可多花十几秒，也不要漏掉几十单。
         */
        private const val STAGNANT_LIMIT = 15
        /** 连续多少轮读不到卡片才认为列表空了 */
        private const val EMPTY_LIMIT = 15
        /** 滚动多少次仍读不到卡片就重新进列表 */
        private const val RELIST_EVERY = 6
        /** 回列表最多按几次返回 */
        private const val MAX_BACK_TRIES = 6
        /** 等「查看钱款」按钮渲染出来，最多重试几次 */
        private const val MAX_OPEN_ALIPAY_TRIES = 5
        /** 同一张卡最多重试几次（点不进详情页时） */
        private const val MAX_CARD_RETRY = 2
        /** 同一张卡最多尝试展开几次信息块 */
        private const val MAX_EXPAND_TRIES = 2
        /**
         * 连续多少次「滚动没生效」才认可列表真的到底。
         * dispatchGesture 会偶发丢手势，滚动没动时列表自然没有新卡片；
         * 若直接当成到底，就会只抓十几单就收尾（实测踩过）。
         */
        private const val MAX_SCROLL_MISSES = 6
        /**
         * 点卡片后等「离开列表页」最多几轮。点击生效很快，
         * 这几轮只是给手势分发留余量，不需要长。
         */
        private const val CLICK_WAIT_ROUNDS = 5
        /**
         * 已跳转、但详情页还是空白时最多等几轮。
         * WebView 实测要 10 秒上下才渲染出内容，给足 20 轮 ≈ 14 秒。
         * 这里等太短会把正常加载的订单误判成「空白」直接跳过。
         */
        private const val BLANK_WAIT_ROUNDS = 20
        /** 可点带中心在卡片高度的比例（实测 0.56，见 clickPoint） */
        private const val CLICK_BAND_RATIO = 0.56f
        /** 卡片完整可见时的最小高度；达不到说明是滚动露出的半张卡 */
        private const val MIN_CARD_HEIGHT = 450
        /** 详情页信息块容器的最小高度；达不到说明挑到的是块内文本行，不是信息块 */
        private const val INFO_BLOCK_MIN_HEIGHT = 300
        /** 展开箭头相对信息块的位置（实测：左移 118，上移 90） */
        private const val ARROW_DX = 118
        private const val ARROW_DY = 90
        /** 拿不到信息块时的兜底箭头坐标（收缩态 top=606 高=573） */
        private const val FALLBACK_ARROW_X = 118
        private const val FALLBACK_ARROW_Y = 606 + 573 - 90

        /** 单次最多抓多少条，0 = 不限 */
        private const val MAX_ORDERS = 0

        @Volatile var instance: CrawlerService? = null
    }
}
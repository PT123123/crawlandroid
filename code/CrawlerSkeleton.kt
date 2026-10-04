package com.example.crawler

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.graphics.Path
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.accessibility.AccessibilityNodeInfo

/**
 * 状态机骨架 —— 把本方案里**通用**的那部分逻辑集中在这里。
 *
 * 直接能用的模式（每一条都是踩坑换来的）：
 *   · 统一 token，保证同一时刻只有一个待执行任务
 *   · 手势点击 + 「动作生不生效」验证
 *   · 列表静止检测（指纹连续两轮一致）再动手
 *   · 滚动有效性验证（区分「滚不动」和「到底了」）
 *   · 停滞后计数在**任何 return 之前**清零
 *
 * 具体业务（解析哪些字段、走哪些页面）由子类/调用方补。
 */
abstract class CrawlerSkeleton(protected val svc: AccessibilityService) {

    protected val handler = Handler(Looper.getMainLooper())
    protected val nodes = Nodes(svc)

    // ───────────────────────── 状态机：统一 token ─────────────────────────

    /** 主任务 token。所有阶段跳转共用，保证同时只有一个待执行任务 */
    private val MAIN_TOK = Any()

    /** 旁路动作（如拉起目标 App）用**独立** token，否则会被紧随其后的阶段跳转取消掉 */
    private val SIDE_TOK = Any()

    @Volatile protected var running = false

    /**
     * 排下一个阶段。
     *
     * 必须先取消上一次排的任务：否则会出现两个同名任务并发跑，
     * 把计数搞乱，表现是「刚滚动一下就判定到底」这种完全没法推理的现象。
     */
    protected fun go(action: () -> Unit, delayMs: Long = 700) {
        if (!running) return
        handler.removeCallbacksAndMessages(MAIN_TOK)
        handler.postAtTime(action, MAIN_TOK, SystemClock.uptimeMillis() + delayMs)
    }

    /**
     * 拉启动目标 App。用独立 token。
     *
     * 教训：曾经和 go() 共用 token，结果 `launchApp(); go(WAIT_APP)` 里
     * go() 把「拉启动」这件事直接取消了 —— App 根本没被拉起来，
     * 状态机却一直在等到超时，日志上完全看不出问题。
     */
    protected fun launchAppSafely(pkg: String, onLaunched: () -> Unit) {
        if (launchPending) return
        launchPending = true
        handler.postAtTime({
            launchPending = false
            svc.packageManager.getLaunchIntentForPackage(pkg)?.let {
                it.addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK)
                runCatching { svc.startActivity(it) }
            }
            onLaunched()
        }, SIDE_TOK, SystemClock.uptimeMillis() + 800)
    }

    @Volatile private var launchPending = false

    protected fun stop() {
        running = false
        handler.removeCallbacksAndMessages(MAIN_TOK)
        handler.removeCallbacksAndMessages(SIDE_TOK)
        launchPending = false
    }

    // ───────────────────────── 手势：点击与滚动 ─────────────────────────

    /**
     * 坐标点击。
     *
     * 用 dispatchGesture 而不是 performAction(ACTION_CLICK)：
     * Flutter 自绘界面对无障碍的点击动作经常不响应 —— 返回 true 但页面纹丝不动。
     *
     * 前提：accessibility_config.xml 里必须声明 `android:canPerformGestures="true"`。
     * 漏了会**静默失效**：dispatchGesture 返回 true，但应用收不到任何事件。
     *
     * ⚠️ 返回值 true 不代表手势生效了 —— 必须用页面变化去验证
     *    （见 awaitLeftPage / awaitListSettled）。
     */
    protected fun tapAt(cx: Int, cy: Int, durationMs: Long = 80): Boolean {
        val path = Path().apply {
            moveTo(cx.toFloat(), cy.toFloat())
            lineTo(cx + 1f, cy + 1f)          // 极小位移，避免被判成拖拽
        }
        return runCatching {
            svc.dispatchGesture(
                GestureDescription.Builder()
                    .addStroke(GestureDescription.StrokeDescription(path, 0, durationMs))
                    .build(), null, null)
        }.getOrDefault(false)
    }

    /**
     * 向上滑动列表（看后面的内容）。
     *
     * 距离刻意只走约一屏的 30% —— 实测约等于一张卡片的高度。
     * 滑太多会出现"甩过头"，被略过的卡片**永远不会再被看到**，等于静默丢数据。
     */
    protected fun scrollForward(): Boolean {
        val w = svc.resources.displayMetrics.widthPixels
        val h = svc.resources.displayMetrics.heightPixels
        val path = Path().apply {
            moveTo(w / 2f, h * 0.62f)
            lineTo(w / 2f, h * 0.32f)
        }
        return runCatching {
            svc.dispatchGesture(
                GestureDescription.Builder()
                    .addStroke(GestureDescription.StrokeDescription(path, 0, 400))
                    .build(), null, null)
        }.getOrDefault(false)
    }

    // ───────────────────────── 列表：静止检测 ─────────────────────────

    protected var lastScanSig = ""
    private var preScrollSig = ""
    private var pendingScrollCheck = false
    private var scrollMisses = 0
    protected var stagnantRounds = 0

    /**
     * 点击前先确认列表**停了**。
     *
     * 从详情页返回后，列表有一段回位动画；滚动之后也有惯性。
     * 这段时间里无障碍树可能是过渡前的快照，照着它的坐标去点会落空 ——
     * 表现是「点了没反应，重试也常常没反应」，一单白扔 20 秒还丢数据。
     *
     * 判据：卡片集合（key + 屏幕位置）连续两轮完全一致。
     * 正常情况只多花一轮（约 1.5 秒）；正在动画时会一直等到稳定。
     *
     * @return true 表示已静止，可以动手
     */
    protected fun awaitListSettled(cards: List<Card>): Boolean {
        val sig = cards.joinToString("|") { "${it.key}@${it.bounds.flattenToString()}" }
        if (sig != lastScanSig) {
            lastScanSig = sig
            return false
        }
        return true
    }

    /**
     * 确认上一次滚动**是不是真的生效了**。
     *
     * dispatchGesture 会偶发丢手势。滚动没动时，列表当然「没有新卡片」——
     * 若把这当成「列表到底」，就会在正确的位置宣布结束，实际后面还有大量数据没抓到。
     *
     * @return true 表示滚动没生效且已排了重试（调用方应直接 return）
     */
    protected fun checkScrollEffective(sig: String): Boolean {
        if (!pendingScrollCheck) return false
        pendingScrollCheck = false
        if (sig != preScrollSig) { scrollMisses = 0; return false }

        scrollMisses++
        if (scrollMisses <= MAX_SCROLL_MISSES) {
            log("滚动未生效，重试($scrollMisses/$MAX_SCROLL_MISSES)")
            preScrollSig = sig
            pendingScrollCheck = true
            scrollForward()
            return true
        }
        log("连续 $MAX_SCROLL_MISSES 次滚动无效，按到底处理")
        return false
    }

    /** 滚动并登记「待验证」 */
    protected fun scrollAndExpect(sig: String) {
        preScrollSig = sig
        pendingScrollCheck = true
        scrollForward()
    }

    // ───────────────────────── 计数：别让 return 吃掉清零 ─────────────────────────

    /**
     * 本屏有新内容时调用。
     *
     * ⚠️ **必须在任何提前 return 之前调用。**
     *
     * 这是本方案最贵的一个 bug：清零写在 `if (queue 非空) { 处理; return }` 之后，
     * 于是只要每轮能捞到新卡就 return 去处理，清零**永远执行不到**，
     * 计数一路涨到上限，把还在正常产出的列表判成「结束了」。
     *
     * 日志上全是「已抓取成功」「已滚动到底」，一片祥和，实际只抓到了 1/5。
     */
    protected fun noteProgress(hasNew: Boolean) {
        if (hasNew) stagnantRounds = 0
    }

    protected fun noteNoProgress() { stagnantRounds++ }

    /**
     * 到底判定。
     *
     * 注意：目标列表底部**未必有**「没有更多了」这类结束标记（实测没有），
     * 所以只能靠耐心计数，且要给得宽松 —— 宁可多花十几秒，也不要漏掉几十条。
     */
    protected fun looksFinished(): Boolean = stagnantRounds >= STAGNANT_LIMIT

    // ───────────────────────── 页面：动作生效 vs 结果出现 ─────────────────────────

    /**
     * 动作之后：判断「有没有离开原来的页面」。
     *
     * 这一步必须和「内容渲染好了没」**分开判断**：
     * 点击生效了但页面还在 loading 时，节点树几乎是空的；
     * 若把这当成「没点进去」，就会回列表重试 ——
     * 而重试时人确实回到了列表，再点一次又进空白页，循环往复直到判定失败。
     *
     * @param wentAway 是否已经离开原页面（由调用方用排他特征判断）
     * @param blank    页面是否还是空的
     * @return "wait" 继续等 / "retry" 动作没生效要重发 / "ok" 已到位
     */
    protected fun judge(actionDone: Boolean, wentAway: Boolean, blank: Boolean,
                        rounds: Int): String = when {
        wentAway && !blank -> "ok"
        rounds < (if (blank) BLANK_WAIT_ROUNDS else CLICK_WAIT_ROUNDS) -> "wait"
        blank -> "retry"     // 等够了还是空白：页面打不开，重试或跳过
        else -> "retry"      // 等够了还在原页面：动作真没生效，重发
    }

    // ───────────────────────── 日志 ─────────────────────────

    /** 日志要能对账：数字打全，方便一眼看出和预期不符 */
    protected abstract fun log(line: String)

    protected companion object {
        /**
         * 点完之后等「离开原页面」最多几轮。
         * 动作生效很快，几轮只是给手势分发留余量，不需要长。
         */
        const val CLICK_WAIT_ROUNDS = 5

        /**
         * 已跳转、但页面还是空白时最多等几轮。
         * WebView 实测要 10 秒上下才渲染出内容，给足 20 轮 ≈ 14 秒。
         * 这里等太短会把正常加载的页面误判成「空白」直接跳过（踩过）。
         */
        const val BLANK_WAIT_ROUNDS = 20

        /** 连续几次「滚动没生效」才认可真的到底 */
        const val MAX_SCROLL_MISSES = 6

        /**
         * 连续多少轮没有新内容才认为列表到底。
         * 给得宽松：宁可多花十几秒，也不要漏掉几十条。
         */
        const val STAGNANT_LIMIT = 15
    }
}


/** 列表卡片。key 用「标题 + 金额」，不能用卡片序号 —— 滚动后序号会变 */
data class Card(
    val key: String,
    val title: String,
    val bounds: android.graphics.Rect
)

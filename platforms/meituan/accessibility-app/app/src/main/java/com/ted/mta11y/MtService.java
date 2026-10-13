package com.ted.mta11y;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.GestureDescription;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Path;
import android.graphics.Rect;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.view.Display;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.WindowManager;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import static com.ted.mta11y.Lines.Ln;

/**
 * 美团订单采集的无障碍服务：替代 adb + uiautomator dump 的那条流水线。
 *
 * 同样的口径（ParseList/ParseDetail 移植自 scrape.py/parse_detail.py），不同的驱动方式：
 * 无障碍节点树实时可读（毫秒级），不再有 10~33s 一次的 dump，所以：
 *  - 导航用屏幕手势（tap/swipe），点击目标是解析出的坐标，和 adb 侧同源；
 *  - 详情页 1200/1600px 滚动（进了订单信息区收窄到 500px）+ 跨屏 Bag 累积；
 *    「展开商品信息 / 展开全部信息」按需自动点开，订单信息折叠时也不至于干滚记洞；
 *  - 合并返回（blind tap）整套省掉：BACK 回列表不要钱。
 * 断点续跑跟日期走（cursor = 已存最老一单的日期），已存卡片按 sig/(店名,金额,日期) 盲跳。
 */
public class MtService extends AccessibilityService {

    public static final String MT_PKG = "com.sankuai.meituan";
    public static final long TICK_MS = 350;

    public static volatile boolean RUNNING = false;   // MainActivity 状态显示用
    private static MtService sInstance;

    private final Handler mHandler = new Handler(Looper.getMainLooper());
    private Store store;
    private Overlay overlay;

    private int W = 1080, H = 2400;

    // ---- 旋钮（主界面设置，启动时读一次） ----
    private String untilDate = "";   // 滚到这一天收工
    private int maxOrders = 0;       // 本次最多存几单，0 = 不限

    // ---- 运行状态 ----
    private String state = "idle";   // idle / running / paused / done / error
    private final Set<String> doneOrderNos = new HashSet<>();
    private final Set<String> doneSigs = new HashSet<>();       // seen_sig.txt + 本次已处理
    private final Map<String, Integer> savedKeys = new HashMap<>(); // 店名|金额|日期 -> 份数
    private String cursor = "";      // 已存最老一单的日期
    private int got, dups, fails, holes, skippedTg, ads;

    // ---- 屏幕缓存 ----
    private List<Ln> cur = new ArrayList<>();
    private String page = "other";   // list / detail / tg / captcha / other
    private String pkg = "";

    // ---- 详情读取现场 ----
    private Det det;

    // ---- 列表状态 ----
    private boolean fastWalk;        // 屏上全是已存卡片时"走路不爬行"：只滚不开
    private int listStall;           // 连续几屏：日期窗口和卡片集合都没动
    private String windowDate = "";  // 屏上可见的最老日期
    private String lastWindowDate = "";
    private Set<String> lastSigs = new HashSet<>();
    private int backTicks;           // BACK 之后等列表回来的 tick 数

    // ---- 手势 ----
    private boolean gestureBusy;
    private long gestureUntil;       // 手势做完再等页面稳定
    private int waitTicks;
    private long tickDelay;          // 本轮 tick 结束后的下一次延后（由各 handler 覆写）

    // ==================================================================== 生命周期

    @Override
    protected void onServiceConnected() {
        super.onServiceConnected();
        sInstance = this;
        RUNNING = false;
        store = new Store(this);
        readScreenSize();
        overlay = new Overlay(this, new Overlay.Callbacks() {
            @Override public void onStart() { startRun(); }
            @Override public void onPause() { pause(); }
            @Override public void onResume() { resume(); }
            @Override public void onStop() { stopRun("手动停止"); }
            @Override public void onCapture() { manualCapture(); }
        });
        overlay.show();
        overlay.setStatus("待命", "打开美团→我的→全部订单，再点开始");
        mHandler.postDelayed(this::readScreenSize, 1500);
    }

    @Override public void onInterrupt() { /* 服务仍连着，只是短暂打断 */ }

    @Override
    public boolean onUnbind(Intent intent) {
        RUNNING = false;
        state = "idle";
        if (overlay != null) overlay.hide();
        if (sInstance == this) sInstance = null;
        return super.onUnbind(intent);
    }

    @Override public void onAccessibilityEvent(AccessibilityEvent e) { /* 全靠轮询 */ }

    public static MtService get() { return sInstance; }

    // ==================================================================== 开始/停止

    void startRun() {
        if (RUNNING && "running".equals(state)) return;
        SharedPreferences p = getSharedPreferences("cfg", MODE_PRIVATE);
        untilDate = p.getString("until", "").trim();
        maxOrders = p.getInt("max", 0);

        doneOrderNos.clear();
        doneSigs.clear();
        savedKeys.clear();
        for (String line : store.readOut("meituan-a11y-waimai-orders.jsonl")) {
            try {
                org.json.JSONObject o = new org.json.JSONObject(line);
                String no = o.optString("order_no", "");
                if (!no.isEmpty()) doneOrderNos.add(no);
                String sig = o.optString("sig", "");
                if (ParseList.sigDated(sig)) doneSigs.add(sig);
                String shop = o.optString("shop", "");
                double total = o.optDouble("total", Double.NaN);
                String d = o.optString("order_time", o.optString("list_time", ""));
                Matcher m = ParseList.DATE.matcher(d);
                if (!shop.isEmpty() && !Double.isNaN(total) && m.find()) {
                    savedKeys.merge(shop + "|" + Lines.round2(total) + "|" + m.group(), 1, Integer::sum);
                }
            } catch (Exception ignored) {
            }
        }
        for (String line : store.readWork("seen_sig.txt")) {
            line = line.trim();
            if (ParseList.sigDated(line)) doneSigs.add(line);
        }
        List<String> c = store.readWork("cursor.txt");
        cursor = c.isEmpty() ? "" : c.get(0).trim();
        if (cursor.length() != 10) cursor = "";

        got = dups = fails = holes = skippedTg = ads = 0;
        det = null;
        fastWalk = false;
        listStall = waitTicks = backTicks = 0;
        windowDate = lastWindowDate = "";
        lastSigs = new HashSet<>();
        RUNNING = true;
        state = "running";
        overlay.setRunning(true);
        store.log("开始采集 until=" + (untilDate.isEmpty() ? "不限" : untilDate)
                + " max=" + (maxOrders == 0 ? "不限" : maxOrders)
                + " cursor=" + (cursor.isEmpty() ? "无" : cursor)
                + " 已存(sig)=" + doneSigs.size() + " 已存(单号)=" + doneOrderNos.size());
        overlay.setStatus("启动中", "等列表页…");
        postTick(200);
    }

    private void pause() {
        if ("running".equals(state)) {
            state = "paused";
            overlay.setStatus("已暂停", "点继续接着采");
            store.log("暂停");
        }
    }

    private void resume() {
        if ("paused".equals(state)) {
            state = "running";
            overlay.setStatus("继续", "");
            store.log("继续");
            postTick(150);
        }
    }

    private void stopRun(String why) {
        if (RUNNING) {
            store.log("停止：" + why + " ｜ 新存 " + got + " 重复 " + dups + " 失败 " + fails
                    + " 跳过(团购) " + skippedTg + " 广告 " + ads);
        }
        RUNNING = false;
        state = "idle";
        det = null;
        fastWalk = false;
        overlay.setRunning(false);
        overlay.setStatus("已停止", why);
    }

    private void finish(String why) {
        store.log("收工：" + why + " ｜ 新存 " + got + " 重复 " + dups + " 失败 " + fails
                + " 跳过(团购) " + skippedTg + " 广告 " + ads
                + " ｜ 游标 " + (cursor.isEmpty() ? "无" : cursor));
        RUNNING = false;
        state = "done";
        det = null;
        fastWalk = false;
        overlay.setRunning(false);
        overlay.setStatus("完成", why);
    }

    private void readScreenSize() {
        try {
            WindowManager wm = (WindowManager) getSystemService(WINDOW_SERVICE);
            if (Build.VERSION.SDK_INT >= 30) {
                Rect b = wm.getCurrentWindowMetrics().getBounds();
                W = b.width();
                H = b.height();
            } else {
                Display d = wm.getDefaultDisplay();
                android.graphics.Point pt = new android.graphics.Point();
                d.getRealSize(pt);
                W = pt.x;
                H = pt.y;
            }
        } catch (Exception e) {
            W = 1080;
            H = 2400;
        }
    }

    // ==================================================================== 主循环
    // 唯一规则：running 状态下每轮 tick 末尾必然 postTick，链不会断；
    // 各 handler 只覆写 tickDelay（想慢几拍）或提前终止（pause/finish 后 RUNNING=false）。

    private void postTick(long delay) {
        mHandler.removeCallbacks(tick);
        mHandler.postDelayed(tick, delay);
    }

    private final Runnable tick = new Runnable() {
        @Override public void run() {
            if (!RUNNING || !"running".equals(state)) return;
            long now = System.currentTimeMillis();
            if (now < gestureUntil || gestureBusy) {   // 手势还没落定
                postTick(120);
                return;
            }
            tickDelay = TICK_MS;
            if (!snap()) {                             // 取不到节点树：熄屏/切页中
                if (++waitTicks > 60) {
                    waitTicks = 0;
                    pause();
                    overlay.setStatus("已暂停", "取不到屏幕（熄屏了？解锁后点继续）");
                    return;
                }
                postTick(TICK_MS);
                return;
            }
            waitTicks = 0;
            if (!MT_PKG.equals(pkg)) {
                overlay.setStatus("非美团前台", "打开美团订单列表后自动继续");
            } else if ("captcha".equals(page)) {
                overlay.setStatus("滑块验证", "请在手机上完成验证，过完自动继续");
                tickDelay = TICK_MS * 3;
            } else if (det != null) {
                detailTick();
            } else if ("list".equals(page)) {
                listTick();
            } else if ("detail".equals(page) || "tg".equals(page)) {
                // 没有现场却停在详情/团购页：上次没退干净，等几拍再补一次 BACK
                backTicks++;
                if (backTicks > 5) {
                    snapshot("stray");
                    store.log("停在孤立详情页，按 BACK 回列表");
                    pressBack();
                    backTicks = 0;
                }
                tickDelay = TICK_MS * 2;
            } else {
                otherTick();
            }
            if (RUNNING && "running".equals(state)) postTick(tickDelay);
        }
    };

    /** 抓当前屏的文本行并分类页面。false = 拿不到树。 */
    private boolean snap() {
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) {
            page = "other";
            return false;
        }
        CharSequence p = root.getPackageName();
        pkg = p == null ? "" : p.toString();
        cur = flatten(root);
        page = classify(cur);
        return true;
    }

    private String classify(List<Ln> ns) {
        // 列表卡的时间行是「下单时间：2026-08-16」连体文本，详情页的标签是独立的
        // 「下单时间」节点——用整串相等区分，不会误判。
        // 详情页的判定放宽到「有实付款/实付就算」：订单信息折叠在「展开全部信息」后面时，
        // 订单号码/下单时间节点可能根本不在树上，只按那两样认会让详情页一直当转场干等。
        boolean hasOrderNo = false, hasOrderTime = false, hasTotal = false, isList = false, isTg = false;
        for (Ln n : ns) {
            String t = n.t;
            if (t.equals("滑块验证")) return "captcha";
            if (t.equals("搜索我的订单")) isList = true;
            else if (t.equals("订单号码")) hasOrderNo = true;
            else if (t.equals("下单时间")) hasOrderTime = true;
            else if (t.equals("实付款") || t.equals("实付")) hasTotal = true;
            else if (t.equals("券码") || t.equals("就餐方式")) isTg = true;
        }
        if (isList) return "list";
        if (isTg) return "tg";
        if (hasOrderNo || hasOrderTime || hasTotal) return "detail";
        return "other";
    }

    // ==================================================================== 列表页

    private void listTick() {
        List<ParseList.Card> cards = ParseList.parse(cur, W, H);
        List<ParseList.Card> real = new ArrayList<>();
        String oldest = "";
        for (ParseList.Card c : cards) {
            if (!c.order) continue;
            real.add(c);
            String d = c.date();
            if (!d.isEmpty() && (oldest.isEmpty() || d.compareTo(oldest) < 0)) oldest = d;
        }
        if (!oldest.isEmpty()) windowDate = oldest;

        if (!untilDate.isEmpty() && !oldest.isEmpty() && oldest.compareTo(untilDate) <= 0) {
            finish("到达 until " + untilDate + "（屏上最老 " + oldest + "）");
            return;
        }

        if (real.isEmpty()) {
            emptyListTick();
            return;
        }

        overlay.setStatus(fastWalk ? "快走中" : "扫描列表",
                "屏上最老 " + (oldest.isEmpty() ? "?" : oldest)
                        + " ｜ 游标 " + (cursor.isEmpty() ? "无" : cursor)
                        + " ｜ 存" + got + " 跳团" + skippedTg);

        if (fastWalk) {
            boolean unseen = false;
            for (ParseList.Card c : real) {
                if (!isSeen(c)) { unseen = true; break; }
            }
            if (unseen) {
                fastWalk = false;
                store.log("快走结束：屏上出现未采卡片");
            } else if (!cursor.isEmpty() && !oldest.isEmpty() && oldest.compareTo(cursor) <= 0) {
                fastWalk = false;
                store.log("快走结束：到达游标 " + cursor);
            } else {
                scrollList(true);   // 赶路：大步滚，不检查 stall
                return;
            }
        }

        ParseList.Card target = null;
        for (ParseList.Card c : real) {
            if (!isSeen(c)) { target = c; break; }
        }
        if (target == null) {
            if (!cursor.isEmpty() && !oldest.isEmpty() && oldest.compareTo(cursor) > 0) {
                if (!fastWalk) {
                    fastWalk = true;
                    store.log("屏上全是已存卡片，快走到游标 " + cursor + "（当前 " + oldest + "）");
                }
                scrollList(true);
            } else {
                scrollList(false);
            }
            return;
        }

        if (target.tg) {
            skippedTg++;
            if (ParseList.sigDated(target.sig)) rememberSig(target.sig);
            store.log("跳过团购/到店卡：" + target.shop + " " + target.total);
            overlay.setStatus("扫描中", "跳过团购卡 " + target.shop);
            return;   // 下一 tick 还在这屏，挑下一张未采的
        }

        if (maxOrders > 0 && got >= maxOrders) {
            finish("到达单数上限 " + maxOrders);
            return;
        }

        openCard(target);
    }

    private void emptyListTick() {
        if (cur.size() < 8) {          // 页面可能还在画
            if (++listStall > 8) {
                listStall = 0;
                scrollList(false);
            } else {
                tickDelay = TICK_MS * 2;
            }
            return;
        }
        Set<String> sigs = new HashSet<>();
        for (ParseList.Card c : ParseList.parse(cur, W, H)) sigs.add(c.sig);
        boolean moved = !sigs.equals(lastSigs) || !windowDate.equals(lastWindowDate);
        lastSigs = sigs;
        lastWindowDate = windowDate;
        if (moved) {
            listStall = 0;
        } else {
            listStall++;
            if (listStall >= 4) {
                finish("列表到底（屏上最老 " + (windowDate.isEmpty() ? "?" : windowDate) + "）");
                return;
            }
        }
        scrollList(false);   // 空屏/整屏广告：继续往下滚，stall 攒够 4 次才算到底
    }

    private void scrollList(boolean far) {
        int dy = far ? (int) (H * 0.62) : (int) (H * 0.45);
        swipeUp(dy, far ? 420 : 520);
        tickDelay = TICK_MS;
    }

    private boolean isSeen(ParseList.Card c) {
        if (doneSigs.contains(c.sig)) return true;
        if (c.date().isEmpty() || c.total == null) return false;
        String key = c.shop + "|" + Lines.round2(c.total) + "|" + c.date();
        Integer n = savedKeys.get(key);
        return n != null && n > 0;
    }

    private void rememberSig(String sig) {
        doneSigs.add(sig);
        store.appendWorkLine("seen_sig.txt", sig);
    }

    private void openCard(ParseList.Card c) {
        store.log("点开：" + c.shop + " " + c.status + " ¥" + c.total + " " + c.countTxt + " " + c.listTime);
        overlay.setStatus("采集中", c.shop + " ¥" + c.total
                + " ｜ " + (c.listTime.isEmpty() ? "卡面无时间" : c.listTime));
        det = new Det(c);
        backTicks = 0;
        tap(c.tapX, c.tapY);
    }

    // ==================================================================== 详情页

    private static final class Det {
        final ParseList.Card card;
        final ParseDetail.Bag bag = new ParseDetail.Bag();
        final Map<String, Double> fees = new LinkedHashMap<>();
        final Map<String, ParseDetail.LineVal> feeVals = new LinkedHashMap<>();
        final Map<String, String> info = new LinkedHashMap<>();
        String expandTxt = "", shopDetail = "";
        boolean sawMore = false;
        final Set<String> tappedExpands = new HashSet<>();   // 点过的「展开…」按钮原文
        int step, stall, grace, prevKeys, waitTicks;
        Integer expected;            // 卡片 共N件

        Det(ParseList.Card card) {
            this.card = card;
            Matcher m = Pattern.compile("\\d+").matcher(card.countTxt);
            if (m.find()) expected = Integer.parseInt(m.group());
        }
    }

    private void detailTick() {
        Det d = det;
        if ("list".equals(page)) {
            // 点开没落到详情：重试一次，再不行记洞
            d.waitTicks++;
            if (d.waitTicks == 5) {
                store.log("点开没反应，重试：" + d.card.shop);
                tap(d.card.tapX, d.card.tapY);
            } else if (d.waitTicks > 14) {
                failDetail("no-详情（点不开）");
            }
            tickDelay = TICK_MS * 2;
            return;
        }
        if (!"detail".equals(page)) {
            d.waitTicks++;
            if (d.waitTicks > 16) failDetail("no-详情（页面不对）");
            tickDelay = TICK_MS * 2;
            return;   // 还在转场
        }
        d.waitTicks = 0;

        // 评价反馈弹层挡在详情上：点掉（scrape.py emo_feedback_close）
        for (Ln n : cur) {
            if (n.rid.contains("emo_feedback_close")) {
                tap(n.cx(), n.cy());
                store.log("点掉评价反馈弹层");
                tickDelay = TICK_MS * 2;
                return;
            }
        }

        List<Ln> ns = cur;
        ParseDetail.Screen s = ParseDetail.parseScreen(ns, W, H);
        int added = d.bag.add(s.rows);
        for (String k : new String[]{"打包费", "配送费", "实付款"}) {
            if (s.fees.containsKey(k) && !d.fees.containsKey(k)) d.fees.put(k, s.fees.get(k));
        }
        for (Map.Entry<String, ParseDetail.LineVal> e : s.feeLines.entrySet()) {
            ParseDetail.LineVal seen = d.feeVals.get(e.getKey());
            if (seen == null) {
                seen = new ParseDetail.LineVal();
                d.feeVals.put(e.getKey(), seen);
            }
            if (seen.text.isEmpty()) seen.text = e.getValue().text;
            for (Double v : e.getValue().values) if (!seen.values.contains(v)) seen.values.add(v);
        }
        for (Map.Entry<String, String> e : ParseDetail.kvPairs(ns).entrySet()) {
            d.info.putIfAbsent(e.getKey(), e.getValue());
        }
        for (Ln n : ns) {
            String t = Lines.norm(n.t);
            if (t.startsWith("订单") && n.y1 < 0.19 * H) {
                d.info.putIfAbsent("订单状态", t);
                break;
            }
        }
        if (!s.expand.isEmpty()) d.expandTxt = s.expand;
        if (!s.shopDetail.isEmpty()) d.shopDetail = s.shopDetail;
        if (d.fees.containsKey("实付款")) d.bag.locked = true;

        // 卡面时间与详情时间对不上一般是点错了卡：只记日志提醒，不拦流程
        if (d.info.containsKey("下单时间") && d.card.listTime.contains(" ")) {
            String cardMin = minuteText(d.card.listTime), detMin = minuteText(d.info.get("下单时间"));
            if (!cardMin.isEmpty() && !detMin.isEmpty() && !cardMin.equals(detMin)) {
                store.log("注意：详情下单时间 " + detMin + " 与卡面 " + cardMin
                        + " 不一致（" + d.card.shop + "）");
            }
        }

        boolean hasTotal = d.fees.containsKey("实付款");
        boolean hasOrderNo = d.info.containsKey("订单号码");
        boolean hasTime = d.info.containsKey("下单时间") || d.info.containsKey("订单时间");
        d.step++;
        boolean rowsOk = hasTotal && (d.expected == null
                || d.bag.d.size() >= d.expected
                || (d.bag.pieces() >= d.expected && d.grace >= 1)
                || d.grace >= 2);
        boolean infoOk = hasTime && hasOrderNo;
        int keys = d.info.size();
        d.stall = (added == 0 && keys == d.prevKeys) ? d.stall + 1 : 0;
        d.prevKeys = keys;
        d.grace = hasTotal && added == 0 ? d.grace + 1 : 0;

        String shownTime = d.info.containsKey("下单时间") ? d.info.get("下单时间")
                : (d.card.listTime.isEmpty() ? "无时间" : d.card.listTime);
        overlay.setStatus("详情第 " + d.step + " 屏", d.card.shop + " ｜ " + shownTime
                + " ｜ 商品 " + d.bag.d.size() + (d.expected == null ? "" : "/" + d.expected)
                + " 信息 " + keys + " 项");

        boolean drawing = d.bag.d.isEmpty() && !hasTotal;   // 页面还在画，不是空页
        if ((rowsOk && infoOk)
                || (d.stall >= 2 && !drawing)
                || (drawing && (d.stall >= 3 || d.step >= 8))
                || d.step >= 24) {
            if (rowsOk && infoOk) assemble();
            else failDetail("no-" + (hasTotal ? "订单信息" : "商品行") + "（读了 " + d.step + " 屏）");
            return;
        }

        // 「展开商品信息 / 展开全部信息」：能补数据就点掉，比干滚便宜。
        // 只在首屏点、还要求卡面带 共N件 的老逻辑，会漏掉折叠在「展开全部信息」后面的
        // 订单信息（订单号码/下单时间出不来 → 又慢又记洞），所以任何「展开…」都按需点。
        boolean infoIncomplete = !hasTime || !hasOrderNo;
        for (Ln n : ns) {
            String t = Lines.norm(n.t);
            if (!t.startsWith("展开") || d.tappedExpands.contains(t)) continue;
            if (n.cy() < 60 || n.cy() > H - 60) continue;   // 贴边半可见的按钮点了会落到导航条上
            boolean want;
            if (t.contains("商品")) {
                want = d.expected == null || d.bag.d.size() < d.expected;
            } else if (t.contains("全部") || t.contains("信息")) {
                want = infoIncomplete;
            } else {
                want = infoIncomplete;   // 未知展开按钮：只在信息没齐时试探一次
            }
            if (!want) continue;
            d.tappedExpands.add(t);
            store.log("点「" + t + "」（商品 " + d.bag.d.size()
                    + (d.expected == null ? "" : "/" + d.expected)
                    + "，订单信息" + (infoIncomplete ? "没齐" : "已齐") + "）");
            tap(n.cx(), n.cy());
            tickDelay = TICK_MS * 2;
            return;
        }

        // 查看更多（长订单分页）：只点一次
        if (!d.sawMore) {
            Ln more = null;
            for (Ln n : ns) {
                if (Lines.norm(n.t).startsWith("查看更多") && n.x1 < 0.75 * W) { more = n; break; }
            }
            if (more != null) {
                d.sawMore = true;
                tap(more.cx(), more.cy());
                tickDelay = TICK_MS * 3;
                return;
            }
        }

        // 小步慢滚：进了订单信息区更小（那块每行只有一行高，滚大了正好跨过 下单时间/订单号码）
        boolean inInfo = d.info.containsKey("配送地址") || hasOrderNo || hasTime;
        int drag = (rowsOk && inInfo) ? 500 : (rowsOk ? 1600 : 1200);
        swipeUp(drag, 420);
        tickDelay = TICK_MS;
    }

    /** 详情读完，组记录、对账、落盘（对齐 scrape.py main() 的 rec 组装 + via 标记）。 */
    private void assemble() {
        Det d = det;
        List<ParseDetail.Row> items = new ArrayList<>(d.bag.d.values());
        ParseDetail.Fees pf = ParseDetail.pickFees(items, d.feeVals, d.fees.get("实付款"));
        List<String> problems = ParseDetail.check(d.card.countTxt, d.expandTxt, items,
                d.card.refund, d.fees.get("实付款"), pf);

        Json feesJ = Json.o();
        for (String k : new String[]{"打包费", "配送费", "实付款"}) {
            if (d.fees.containsKey(k)) feesJ.put(k, d.fees.get(k));
        }
        Json feeLinesJ = Json.o();
        for (Map.Entry<String, ParseDetail.LineVal> e : d.feeVals.entrySet()) {
            feeLinesJ.put(e.getKey(), Json.o().put("text", e.getValue().text).put("values", e.getValue().values));
        }
        Json infoJ = Json.o();
        for (Map.Entry<String, String> e : d.info.entrySet()) infoJ.put(e.getKey(), e.getValue());
        List<Json> itemList = new ArrayList<>();
        int idx = 1;
        for (ParseDetail.Row r : items) {
            itemList.add(Json.o().put("idx", idx++).put("name", r.name).put("spec", r.spec)
                    .put("qty", r.qty).put("paid", r.paid).put("paid_text", r.paidText)
                    .put("orig", r.orig).put("orig_text", r.origText));
        }

        String orderNo = (d.info.get("订单号码") == null ? "" : d.info.get("订单号码")).replace(" ", "");
        String orderTime = d.info.containsKey("下单时间") ? d.info.get("下单时间")
                : d.info.get("订单时间");

        Json rec = Json.o()
                .put("sig", d.card.sig)
                .put("shop", d.card.shop)
                .put("status", d.card.status)
                .put("total", d.card.total)
                .put("refund", d.card.refund)
                .put("count_txt", d.card.countTxt)
                .put("list_time", d.card.listTime)
                .put("scraped_at", store.now())
                .put("order_no", orderNo)
                .put("order_time", orderTime)
                .put("detail_status", d.info.get("订单状态"))
                .put("fees", feesJ)
                .put("fee_lines", feeLinesJ)
                .put("shop_detail", d.shopDetail.isEmpty() ? null : d.shopDetail)
                .put("expand_txt", d.expandTxt.isEmpty() ? null : d.expandTxt)
                .put("info", infoJ)
                .put("items", itemList)
                .put("problems", problems)
                .put("fees_chosen", pf.chosen.isEmpty() ? null : pf.chosen)
                .put("fees_ok", d.card.refund || d.fees.get("实付款") == null
                        || Math.abs(pf.computed - d.fees.get("实付款")) <= 0.02)
                .put("via", "a11y")
                .put("device", Build.MODEL);

        String date = "";
        if (orderTime != null) {
            Matcher m = ParseList.DATE.matcher(orderTime);
            if (m.find()) date = m.group();
        }

        if (orderNo.isEmpty()) {
            holes++;
            store.append("meituan-a11y-incomplete.jsonl", rec.render());
            store.log("记洞(无订单号) " + d.card.shop + " ¥" + d.card.total + " 商品 " + items.size() + " 行");
        } else if (doneOrderNos.contains(orderNo)) {
            dups++;
            store.log("重复单 " + orderNo + "（" + d.card.shop + "），不重复存盘");
        } else {
            got++;
            store.append("meituan-a11y-waimai-orders.jsonl", rec.render());
            for (Json it : itemList) {
                Json row = Json.o()
                        .put("idx", it.get("idx")).put("name", it.get("name")).put("spec", it.get("spec"))
                        .put("qty", it.get("qty")).put("paid", it.get("paid")).put("paid_text", it.get("paid_text"))
                        .put("orig", it.get("orig")).put("orig_text", it.get("orig_text"))
                        .put("shop", d.card.shop).put("order_no", orderNo)
                        .put("order_time", orderTime).put("list_time", d.card.listTime)
                        .put("order_total", d.card.total)
                        .put("order_status", d.info.get("订单状态") != null ? d.info.get("订单状态") : d.card.status)
                        .put("scraped_at", store.now())
                        .put("via", "a11y").put("device", Build.MODEL);
                store.append("meituan-a11y-waimai-items.jsonl", row.render());
            }
            doneOrderNos.add(orderNo);
            if (ParseList.sigDated(d.card.sig)) rememberSig(d.card.sig);
            if (!date.isEmpty()) {
                savedKeys.merge(d.card.shop + "|" + Lines.round2(d.card.total) + "|" + date, 1, Integer::sum);
                if (cursor.isEmpty() || date.compareTo(cursor) < 0) {
                    cursor = date;
                    store.writeWork("cursor.txt", cursor + "\n");
                }
            }
            store.log("存盘 " + orderNo + " ¥" + d.card.total + " 商品 " + items.size() + " 行 "
                    + problems + " ｜ 新存 " + got + " 游标 " + cursor);
        }
        backToList();
    }

    /** 详情读不全：进 incomplete（卡片不进 seen_sig.txt，下次 run 会重试） */
    private void failDetail(String why) {
        Det d = det;
        holes++;
        fails++;
        Json infoJ = Json.o();
        for (Map.Entry<String, String> e : d.info.entrySet()) infoJ.put(e.getKey(), e.getValue());
        Json rec = Json.o()
                .put("sig", d.card.sig)
                .put("shop", d.card.shop)
                .put("status", d.card.status)
                .put("total", d.card.total)
                .put("refund", d.card.refund)
                .put("count_txt", d.card.countTxt)
                .put("list_time", d.card.listTime)
                .put("scraped_at", store.now())
                .put("order_no", "")
                .put("order_time", d.info.get("下单时间"))
                .put("info", infoJ)
                .put("items", new ArrayList<>())
                .put("problems", java.util.Collections.singletonList(why))
                .put("via", "a11y")
                .put("device", Build.MODEL);
        store.append("meituan-a11y-incomplete.jsonl", rec.render());
        store.log("记洞 " + why + "：" + d.card.shop + " " + d.card.sig);
        snapshot("fail");
        doneSigs.add(d.card.sig);   // 本次 run 内不重试；没进 seen_sig.txt，下次 run 重来
        backToList();
    }

    /** BACK 回列表并等它出现（列表保持滚动位置，这是整个往返便宜的原因） */
    private void backToList() {
        det = null;
        backTicks = 0;
        overlay.setStatus("返回列表", "已存 " + got + " ｜ 待补 " + holes);
        pressBack();
    }

    private void pressBack() {
        performGlobalAction(GLOBAL_ACTION_BACK);
        gestureUntil = System.currentTimeMillis() + 600;
    }

    // ==================================================================== 其他页面

    private void otherTick() {
        waitTicks++;
        if (waitTicks == 8) {
            snapshot("other");
            store.log("停在不认识的页面，按 BACK 尝试回列表");
            pressBack();
        } else if (waitTicks >= 28) {
            waitTicks = 0;
            pause();
            overlay.setStatus("已暂停", "页面回不到订单列表，手动回列表后点继续");
        }
        tickDelay = TICK_MS * 2;
    }

    private void manualCapture() {
        if (snap()) {
            store.snapshot("manual", cur);
            overlay.setStatus("已抓屏", "raw/ 快照 " + cur.size() + " 行（" + page + "）");
            store.log("手动抓屏：" + page + " " + cur.size() + " 行");
        } else {
            overlay.setStatus("抓屏失败", "取不到当前屏幕");
        }
    }

    // ==================================================================== 手势

    private boolean gesture(float x0, float y0, float x1, float y1, long ms, long settle) {
        if (gestureBusy) return false;
        try {
            Path p = new Path();
            p.moveTo(x0, y0);
            p.lineTo(x1, y1);
            GestureDescription.Builder b = new GestureDescription.Builder();
            b.addStroke(new GestureDescription.StrokeDescription(p, 0, ms));
            gestureBusy = true;
            dispatchGesture(b.build(), new GestureResultCallback() {
                @Override public void onCompleted(GestureDescription g) { gestureBusy = false; }
                @Override public void onCancelled(GestureDescription g) { gestureBusy = false; }
            }, null);
            gestureUntil = System.currentTimeMillis() + ms + settle;
            return true;
        } catch (Exception e) {
            gestureBusy = false;
            return false;
        }
    }

    private boolean swipeUp(int dy, long ms) {
        int y0 = (int) (H * 0.72);
        int y1 = y0 - dy;
        if (y1 < (int) (H * 0.08)) y1 = (int) (H * 0.08);
        return gesture(W / 2f, y0, W / 2f, y1, ms, 250);
    }

    private boolean tap(int x, int y) {
        return gesture(x, y, x + 1, y, 60, 280);
    }

    // ==================================================================== 节点树 → 文本行

    /** 只收可见、有文本/contentDescription 的节点，同 rect 同文本去重。 */
    private List<Ln> flatten(AccessibilityNodeInfo root) {
        ArrayList<Ln> out = new ArrayList<>(256);
        HashSet<String> seen = new HashSet<>();
        Rect rect = new Rect();
        Rect screen = new Rect(0, 0, W, H);
        List<AccessibilityNodeInfo> layer = new ArrayList<>();
        List<AccessibilityNodeInfo> next = new ArrayList<>();
        layer.add(root);
        int depth = 0;
        while (!layer.isEmpty() && depth < 90 && out.size() < 4000) {
            next.clear();
            for (AccessibilityNodeInfo n : layer) {
                if (n == null) continue;
                try {
                    rect.setEmpty();
                    n.getBoundsInScreen(rect);
                    boolean visible = n.isVisibleToUser() && Rect.intersects(screen, rect);
                    if (visible) {
                        CharSequence txt = n.getText();
                        CharSequence desc = n.getContentDescription();
                        String t = txt != null ? txt.toString() : "";
                        if (t.isEmpty() && desc != null) t = desc.toString();
                        t = t.trim();
                        if (!t.isEmpty()) {
                            Ln ln = new Ln();
                            ln.t = t;
                            ln.x1 = rect.left;
                            ln.y1 = rect.top;
                            ln.x2 = rect.right;
                            ln.y2 = rect.bottom;
                            CharSequence rid = n.getViewIdResourceName();
                            ln.rid = rid == null ? "" : rid.toString();
                            String key = t + "|" + ln.x1 + "|" + ln.y1 + "|" + ln.x2 + "|" + ln.y2;
                            if (seen.add(key)) out.add(ln);
                        }
                    }
                    if (depth < 89) {
                        int cc = n.getChildCount();
                        for (int i = 0; i < cc; i++) {
                            AccessibilityNodeInfo ch = n.getChild(i);
                            if (ch != null) next.add(ch);
                        }
                    }
                } catch (Exception ignored) {
                }
            }
            for (AccessibilityNodeInfo n : layer) {
                if (n != root) n.recycle();
            }
            List<AccessibilityNodeInfo> tmp = layer;
            layer = next;
            next = tmp;
            depth++;
        }
        for (AccessibilityNodeInfo n : layer) {
            if (n != root) n.recycle();
        }
        return out;
    }

    private static final Pattern MIN_TIME = Pattern.compile("\\d{2}-\\d{2} \\d{2}:\\d{2}");

    private static String minuteText(String s) {
        if (s == null) return "";
        Matcher m = MIN_TIME.matcher(s);
        return m.find() ? m.group() : "";
    }

    private void snapshot(String tag) {
        store.snapshot(tag, cur);
    }
}

package com.ted.mta11y;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import static com.ted.mta11y.Lines.*;

/**
 * 「我的 → 全部订单」列表页的卡片解析。逐字移植 scrape.py 的 parse_cards / card_dish / orders。
 *
 * 口径要点（都是 adb 流水线踩过的坑）：
 *  - 卡片锚点 = 店名在左（x1 <= 0.20W）+ 右侧状态词（x1 > 0.80W-24，y1 相差 < 40）；
 *  - 「第N页，共M页」是列表容器的无障碍描述，N 是选中的 chip 不是页码，这里只当列表头用；
 *  - 推广卡和真单同布局，判据：真单带 下单时间/共N件/券码 之一，或者价签完整可见
 *    （py < 0.8H）且店名不像频道入口；
 *  - 金额带负号或状态含退款 → refund，total 保留负号；
 *  - sig = 店名|金额|共N件|时间，是断点续跑和去重的键，不能变。
 */
public final class ParseList {

    private ParseList() {}

    public static final class Card {
        public String shop = "", status = "";
        public boolean refund, order, tg;
        public Double total;
        public String countTxt = "", listTime = "", dish = "";
        public int tapX, tapY, priceY;
        public String amt = "", sig = "";
        public String date() {                      // 卡面上能看出的日期（可能只有日期没有时间）
            Matcher m = DATE.matcher(listTime);
            return m.find() ? m.group() : "";
        }
    }

    public static final Pattern DATE = Pattern.compile("\\d{4}-\\d{2}-\\d{2}");

    /** 解析一屏。返回全部卡片（含 order=false 的推广卡），调用方自行过滤。 */
    public static List<Card> parse(List<Ln> ns, int W, int H) {
        int xShop = (int) (0.20 * W);
        int xRight = (int) (0.80 * W) - 24;
        Ln pager = null;
        for (Ln n : ns) {
            if (PAGER.matcher(norm(n.t)).matches()) { pager = n; break; }
        }
        if (pager == null) return new ArrayList<>();   // 不是列表页（或列表头没画出来）
        int top = pager.y1 + 15;

        List<Ln> anchors = new ArrayList<>();
        List<String> anchorStatus = new ArrayList<>();
        for (Ln n : ns) {
            if (n.x1 > xShop || n.y1 < top) continue;
            if (CARD_TIME.matcher(norm(n.t)).lookingAt()) continue;
            String st = null;
            for (Ln m : ns) {
                if (m.x1 <= xRight) continue;
                if (Math.abs(m.y1 - n.y1) >= 40) continue;
                if (hasStatusWord(m.t)) { st = norm(m.t); break; }
            }
            if (st != null) { anchors.add(n); anchorStatus.add(st); }
        }
        Collections.sort(anchors, byY1());
        List<Card> cards = new ArrayList<>();
        for (int i = 0; i < anchors.size(); i++) {
            Ln a = anchors.get(i);
            String st = anchorStatus.get(i);
            int yLo = a.y1;
            int yHi = i + 1 < anchors.size() ? anchors.get(i + 1).y1 : Integer.MAX_VALUE;
            List<Ln> body = new ArrayList<>();
            for (Ln n : ns) if (n.y1 >= yLo && n.y1 < yHi) body.add(n);

            Ln price = null;
            for (Ln n : body) {
                if (n.t.equals("¥") && n.x1 > xRight) { price = n; break; }
            }
            if (price == null) continue;

            Ln cnt = null;
            for (Ln n : body) {
                if (COUNT_TXT.matcher(norm(n.t)).matches()) { cnt = n; break; }
            }
            List<Ln> row = new ArrayList<>();
            for (Ln n : body) {
                if (n.x1 > xRight && Math.abs(n.cy() - price.cy()) < 30) row.add(n);
            }
            Collections.sort(row, byX1());
            StringBuilder amtSb = new StringBuilder();
            for (Ln n : row) amtSb.append(n.t);
            String amt = amtSb.toString().replace("¥", "");
            Matcher dig = Pattern.compile("[\\d.]+").matcher(amt);
            Double total = dig.find() ? Double.parseDouble(dig.group()) : null;

            Ln t = null;
            for (Ln n : body) {
                if (CARD_TIME.matcher(norm(n.t)).lookingAt()) { t = n; break; }
            }
            boolean coupon = false;
            for (Ln n : body) {
                if (COUPON.matcher(norm(n.t)).find()) { coupon = true; break; }
            }
            String dish = cardDish(body, t);
            boolean tg = coupon || st.equals("待消费") || st.equals("待使用")
                    || (!dish.isEmpty() && cnt == null);
            boolean minus = Pattern.compile("[-\u2212\uff0d]").matcher(amt).find();
            int py = price.cy();

            Card c = new Card();
            c.shop = norm(a.t);
            c.status = st;
            c.refund = minus || hasRefundWord(st);
            c.order = (t != null || cnt != null || coupon)
                    || (py < 0.8 * H && !PROMO_CARD.matcher(c.shop).find());
            c.total = (minus && total != null) ? -total : total;
            c.countTxt = cnt == null ? "" : norm(cnt.t);
            c.listTime = t == null ? "" : norm(t.t).replace("下单：", "下单:");
            c.dish = dish;
            c.tg = tg;
            int maxX2 = price.x2;
            for (Ln n : row) maxX2 = Math.max(maxX2, n.x2);
            c.tapX = (price.x1 + maxX2) / 2;
            c.tapY = py;
            c.priceY = py;
            c.amt = amt;
            c.sig = c.shop + "|" + amt + "|" + (cnt == null ? "" : cnt.t)
                    + "|" + (t == null ? "" : t.t);
            cards.add(c);
        }
        return cards;
    }

    /** 卡片上带分钟级下单时间的才算"证明过身份"的卡；无时间的 sig 不能进 seen_sig.txt */
    public static boolean sigDated(String sig) {
        return DATE.matcher(sig).find();
    }

    /** scrape.py card_dish：与时间行同左缩进的商品行 */
    static String cardDish(List<Ln> body, Ln t) {
        if (t == null) return "";
        Ln best = null;
        for (Ln n : body) {
            if (n == t) continue;
            if (Math.abs(n.x1 - t.x1) >= 40) continue;
            int len = norm(n.t).length();
            if (len <= 3 || len > 60) continue;
            if (CARD_NOISE.matcher(norm(n.t)).lookingAt()) continue;
            if (ONLY_NUMS.matcher(norm(n.t)).matches()) continue;
            if (best == null || n.y1 < best.y1) best = n;
        }
        return best == null ? "" : norm(best.t).trim();
    }

    static boolean hasStatusWord(String text) {
        for (String w : STATUS_WORDS) if (text.contains(w)) return true;
        return false;
    }

    static boolean hasRefundWord(String text) {
        for (String w : REFUND_WORDS) if (text.contains(w)) return true;
        return false;
    }

    static Comparator<Ln> byY1() {
        return (a, b) -> Integer.compare(a.y1, b.y1);
    }

    static Comparator<Ln> byX1() {
        return (a, b) -> Integer.compare(a.x1, b.x1);
    }
}

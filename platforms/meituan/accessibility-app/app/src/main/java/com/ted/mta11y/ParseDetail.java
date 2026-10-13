package com.ted.mta11y;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import static com.ted.mta11y.Lines.*;

/**
 * 订单详情页解析 + 金额对账。逐字移植 parse_detail.py 的 parse_screen / kv_pairs，
 * 以及 scrape.py 的 Bag / fee_options / pick_fees / check。
 *
 * 覆盖两种页面形态：
 *   A 外卖/超市：实付 + 规格 + 数量 + 打包费/配送费/实付款
 *   B 拼好饭：  拼单价 + "x 1" + 实付(total)
 *
 * 金额口径（README 里全量对账后的结论）：每行「实付」是该行小计不是单价；
 * 「¥10免配送费」屏上的数字不是真实收费额，带「免」优先取 0；
 * 对账式 = sum(行实付) + 一组费用读数 == 实付款。
 */
public final class ParseDetail {

    private ParseDetail() {}

    public static final int Y_TOL = 26;
    public static final int GAP = 18;

    public static final class Row {
        public String name = "", spec = "";
        public Integer qty;
        public Double paid, orig;
        public String paidText = "", origText = "";
        public int y;
        public boolean qtext;         // 数量来自独立的 xN 行（拼好饭布局）
    }

    /** 费用行读数：原文 + 屏上出现过的全部数字 */
    public static final class LineVal {
        public String text = "";
        public List<Double> values = new ArrayList<>();
    }

    public static final class Screen {
        public List<Row> rows = new ArrayList<>();
        public Map<String, Double> fees = new LinkedHashMap<>();     // 打包费/配送费/实付款
        public Map<String, LineVal> feeLines = new LinkedHashMap<>();
        public String expand = "";                                   // 展开商品信息按钮原文
        public int expandX, expandY;
        public String shopDetail = "";
    }

    // ---------- 单屏解析（parse_detail.py parse_screen） ----------

    public static Screen parseScreen(List<Ln> ns, int w, int h) {
        int nameLo = (int) (0.18 * w), nameHi = (int) (0.45 * w), rightX = (int) (0.76 * w);

        List<Ln> names = new ArrayList<>();
        for (Ln n : ns) {
            String t = norm(n.t);
            if (n.x1 < nameLo || n.x1 > nameHi) continue;
            if (n.x2 <= 0.66 * w) continue;
            if (isStopWord(t)) continue;
            if (NAME_EXCLUDE.matcher(t).lookingAt()) continue;
            names.add(n);
        }
        Collections.sort(names, byY1());

        List<Row> raw = new ArrayList<>();
        for (Ln nm : names) {
            int yc = nm.cy();
            Row r = new Row();
            Ln spec = null;
            for (Ln n : ns) {
                if (nm.y1 - 4 <= n.cy() && n.cy() <= nm.y2 + 0.06 * h
                        && norm(n.t).startsWith("规格")) { spec = n; break; }
            }
            Qty q = qty(ns, nm, w, h);
            r.qty = q.digits == null ? null : Integer.parseInt(q.digits);
            r.qtext = q.standalone;
            Price p = rowPrice(ns, yc, Y_TOL, 's', rightX);
            r.paidText = p.text;
            r.paid = p.value;
            if (spec != null) {
                Price o = rowPrice(ns, spec.cy(), Y_TOL, 'l', rightX);
                r.origText = o.text;
                r.orig = o.value;
            }
            r.name = norm(nm.t).trim();
            r.spec = spec == null ? "" : norm(spec.t).replaceFirst("^规格[:：]\\s*", "").trim();
            r.y = nm.y1;
            raw.add(r);
        }

        // 没有自己的价格、也没有规格的标题行 = 上一行的口味/规格子行（拼好饭布局）；
        // 更靠下的纯文字行（地址、电话）直接丢弃。
        Screen out = new Screen();
        List<Row> rows = out.rows;
        for (Row r : raw) {
            if (r.paid == null && r.spec.isEmpty() && !r.qtext) {
                Row prev = rows.isEmpty() ? null : rows.get(rows.size() - 1);
                if (prev != null && r.y - prev.y > 0 && r.y - prev.y <= 190) {
                    prev.spec = prev.spec.isEmpty() ? r.name : prev.spec + " / " + r.name;
                }
                continue;
            }
            rows.add(r);
        }

        int leftBand = (int) (0.20 * w);
        feeRow(ns, out, "打包费", 's', null, leftBand, rightX);
        feeRow(ns, out, "配送费", 'l', null, leftBand, rightX);
        feeRow(ns, out, "实付款", 's', "实付", leftBand, rightX);

        for (Ln n : ns) {
            if (EXPAND.matcher(norm(n.t)).lookingAt()) {
                out.expand = norm(n.t);
                out.expandX = n.cx();
                out.expandY = n.cy();
                break;
            }
        }
        for (Ln n : ns) {
            if (n.x1 < 0.12 * w && 0.28 * h < n.y1 && n.y1 < 0.98 * h
                    && SHOP_DETAIL.matcher(norm(n.t)).find()) {
                out.shopDetail = norm(n.t);
                break;
            }
        }
        return out;
    }

    static void feeRow(List<Ln> ns, Screen out, String label, char pick, String alt,
                       int leftBand, int rightX) {
        Ln n = null;
        for (Ln x : ns) {
            if (x.t.equals(label) && x.x1 < leftBand) { n = x; break; }
        }
        if (n == null && alt != null) {
            List<Ln> cands = new ArrayList<>();
            for (Ln x : ns) if (x.t.equals(alt) && x.x1 < leftBand) cands.add(x);
            n = cands.isEmpty() ? null : cands.get(cands.size() - 1);   // 拼好饭：独立的实付行是总额
        }
        if (n == null) return;
        Price p = rowPrice(ns, n.cy(), 30, pick, rightX);
        out.fees.put(label, p.value);
        LineVal lv = new LineVal();
        lv.text = p.text;
        for (Price c : rowClusters(ns, n.cy(), 30, rightX)) {
            if (c.value != null) lv.values.add(c.value);
        }
        out.feeLines.put(label, lv);
    }

    static final class Qty {
        String digits;
        boolean standalone;
    }

    /** 数量: "数量 N"（外卖布局）或独立的 "x N" 行（拼好饭布局） */
    static Qty qty(List<Ln> ns, Ln nm, int w, int h) {
        Qty q = new Qty();
        for (Ln n : ns) {
            if (norm(n.t).startsWith("数量") && nm.y1 - 4 <= n.y1 && n.y1 <= nm.y2 + 0.075 * h) {
                Matcher m = Pattern.compile("\\d+").matcher(norm(n.t));
                if (m.find()) { q.digits = m.group(); q.standalone = true; return q; }
            }
        }
        StringBuilder sb = new StringBuilder();
        List<Ln> row = new ArrayList<>();
        for (Ln n : ns) {
            if (0.06 * w <= n.x1 && n.x1 < 0.65 * w
                    && nm.y2 - 25 <= n.cy() && n.cy() <= nm.y2 + 0.065 * h) row.add(n);
        }
        Collections.sort(row, byX1());
        for (Ln n : row) sb.append(n.t);
        Matcher m = Pattern.compile("^[x×X](\\d+)$").matcher(sb.toString().replace(" ", ""));
        if (m.matches()) q.digits = m.group(1);
        return q;
    }

    // ---------- 右侧价格簇（parse_detail.py _clusters / _row_clusters / _row_price） ----------

    public static final class Price {
        public String text = "";
        public Double value;
    }

    /** 一行内右侧节点按视觉间隔分成若干价格组（划线原价可能打头） */
    static List<List<Ln>> clusters(List<Ln> nodes) {
        List<List<Ln>> out = new ArrayList<>();
        List<Ln> sorted = new ArrayList<>(nodes);
        Collections.sort(sorted, byX1());
        for (Ln n : sorted) {
            if (out.isEmpty()
                    || n.x1 - out.get(out.size() - 1).get(out.get(out.size() - 1).size() - 1).x2 > GAP
                    || n.t.startsWith("¥") || n.t.startsWith("￥")) {
                List<Ln> g = new ArrayList<>();
                g.add(n);
                out.add(g);
            } else {
                out.get(out.size() - 1).add(n);
            }
        }
        return out;
    }

    static List<Price> rowClusters(List<Ln> ns, int yc, int tol, int rightX) {
        List<Ln> band = new ArrayList<>();
        for (Ln n : ns) {
            if (n.x1 >= rightX && Math.abs(n.cy() - yc) < tol && !n.t.equals("实付")) band.add(n);
        }
        List<Price> out = new ArrayList<>();
        for (List<Ln> g : clusters(band)) {
            Collections.sort(g, byX1());
            StringBuilder sb = new StringBuilder();
            for (Ln n : g) sb.append(n.t);
            Price p = new Price();
            p.text = sb.toString();
            p.value = amount(sb.toString());
            out.add(p);
        }
        return out;
    }

    /** pick: 's'=single（一组才认，多组合并文本值为 null），'l'=last（划线原价在前的行取最右） */
    static Price rowPrice(List<Ln> ns, int yc, int tol, char pick, int rightX) {
        List<Price> cl = rowClusters(ns, yc, tol, rightX);
        if (cl.isEmpty()) return new Price();
        if (pick == 'l') return cl.get(cl.size() - 1);
        if (cl.size() == 1) return cl.get(0);
        StringBuilder sb = new StringBuilder();
        for (Price p : cl) sb.append(p.text);
        Price p = new Price();
        p.text = sb.toString();
        return p;
    }

    // ---------- 订单信息 kv（scrape.py kv_pairs） ----------

    public static Map<String, String> kvPairs(List<Ln> ns) {
        Map<String, String> out = new LinkedHashMap<>();
        for (Ln lab : ns) {
            String t = norm(lab.t);
            if (lab.x1 > 200 || t.length() > 12 || !KV_LABEL.matcher(t).find()) continue;
            int yc = lab.cy();
            Ln best = null;
            for (Ln n : ns) {
                if (n.x1 < 200) continue;
                if (Math.abs(n.cy() - yc) >= 20) continue;
                if (n.t.equals("¥") || KV_NUMS.matcher(norm(n.t)).matches()) continue;
                if (best == null || n.x1 < best.x1) best = n;
            }
            if (best != null) {
                String v = norm(best.t).trim();
                if (!v.isEmpty() && !out.containsKey(t)) out.put(t, v);
            }
        }
        return out;
    }

    // ---------- 跨屏累积（scrape.py Bag：按商品名合键，后屏补缺字段） ----------

    public static final class Bag {
        public final Map<String, Row> d = new LinkedHashMap<>();
        public boolean locked;    // 见到实付款之后，下面的就是订单信息和推荐流了

        public int add(List<Row> rows) {
            if (locked) return 0;
            int added = 0;
            for (Row r : rows) {
                Row ex = d.get(r.name);
                if (ex == null) {
                    d.put(r.name, r);
                    added++;
                } else {
                    if (ex.spec.isEmpty() && !r.spec.isEmpty()) { ex.spec = r.spec; added++; }
                    if (ex.qty == null && r.qty != null) { ex.qty = r.qty; added++; }
                    if (ex.paid == null && r.paid != null) {
                        ex.paid = r.paid; ex.paidText = r.paidText; added++;
                    }
                    if (ex.orig == null && r.orig != null) {
                        ex.orig = r.orig; ex.origText = r.origText; added++;
                    }
                }
            }
            return added;
        }

        public int pieces() {
            int s = 0;
            for (Row r : d.values()) s += r.qty == null ? 1 : r.qty;
            return s;
        }
    }

    // ---------- 费用对账（scrape.py fee_options / pick_fees） ----------

    /** 每条费用行的候选金额，最便宜读数在前；带「免」的行 0 永远是候选 */
    public static Map<String, List<Double>> feeOptions(Map<String, LineVal> feeLines) {
        Map<String, List<Double>> out = new LinkedHashMap<>();
        for (String label : new String[]{"打包费", "配送费"}) {
            LineVal line = feeLines.get(label);
            List<Double> vals = new ArrayList<>();
            if (line != null) {
                for (Double v : line.values) if (v != null && v > 0 && !vals.contains(v)) vals.add(v);
                Collections.sort(vals);
            }
            boolean free = line != null && line.text.contains("免");
            List<Double> opts = new ArrayList<>();
            if (free) opts.add(0.0);
            opts.addAll(vals);
            if (opts.isEmpty()) opts.add(0.0);
            out.put(label, opts);
        }
        return out;
    }

    public static final class Fees {
        public Map<String, Double> chosen = new LinkedHashMap<>();
        public double base, total, computed;
        public List<String> waived = new ArrayList<>();
    }

    /** 用行实付合计 + 一组费用读数去凑实付款，差 < 0.02 视为对上，取组合和最小的那组 */
    public static Fees pickFees(List<Row> items, Map<String, LineVal> feeLines, Double target) {
        Map<String, List<Double>> opts = feeOptions(feeLines);
        List<String> labels = new ArrayList<>();
        for (String l : new String[]{"打包费", "配送费"}) if (opts.containsKey(l)) labels.add(l);
        Fees f = new Fees();
        double base = 0;
        for (Row it : items) base += it.paid == null ? 0 : it.paid;
        f.base = round2(base);

        List<Double> o1 = labels.size() > 0 ? opts.get(labels.get(0)) : new ArrayList<Double>();
        List<Double> o2 = labels.size() > 1 ? opts.get(labels.get(1)) : null;
        double bestSum = 0;
        List<Double> bestCombo = null;
        if (target != null) {
            // product(*opts)：0/1/2 条费用行时分别试 0/|o1|/|o1|×|o2| 种组合
            List<double[]> combos = new ArrayList<>();
            if (labels.isEmpty()) {
                combos.add(new double[0]);
            } else if (o2 == null) {
                for (Double v1 : o1) combos.add(new double[]{v1});
            } else {
                for (Double v1 : o1) for (Double v2 : o2) combos.add(new double[]{v1, v2});
            }
            for (double[] combo : combos) {
                double sum = 0;
                for (double v : combo) sum += v;
                double diff = Math.abs(base + sum - target);
                if (diff < 0.02 && (bestCombo == null || sum < bestSum)) {
                    bestSum = sum;
                    bestCombo = new ArrayList<>();
                    for (double v : combo) bestCombo.add(v);
                }
            }
        }
        for (int i = 0; i < labels.size(); i++) {
            String l = labels.get(i);
            double v = (bestCombo != null && i < bestCombo.size())
                    ? bestCombo.get(i) : opts.get(l).get(0);
            f.chosen.put(l, v);
        }
        double chosenSum = 0;
        for (Double v : f.chosen.values()) chosenSum += v;
        f.computed = round2(base + chosenSum);
        for (String l : f.chosen.keySet()) {
            if (f.chosen.get(l) == 0.0) {
                LineVal lv = feeLines.get(l);
                boolean hasVals = false;
                if (lv != null) for (Double v : lv.values) if (v != null) hasVals = true;
                if (hasVals) f.waived.add(l);
            }
        }
        return f;
    }

    // ---------- 存盘前体检（scrape.py check 口径） ----------

    public static List<String> check(String countTxt, String expandTxt, List<Row> items,
                                     boolean refund, Double target, Fees fees) {
        List<String> probs = new ArrayList<>();
        String src = (expandTxt == null ? "" : expandTxt) + (countTxt == null ? "" : countTxt);
        Matcher m = Pattern.compile("\\d+").matcher(src.replace(" ", ""));
        int pieces = 0;
        for (Row it : items) pieces += it.qty == null ? 1 : it.qty;
        if (m.find() && !items.isEmpty()) {
            int n = Integer.parseInt(m.group());
            if (n > pieces) probs.add("count " + n + " > pieces " + pieces + " (detail rows missing)");
        }
        if (items.isEmpty()) probs.add("no-商品行");
        if (!refund && target != null && fees != null
                && Math.abs(fees.computed - target) > 0.02) {
            probs.add("对账差 " + Lines.round2(target - fees.computed));
        }
        return probs;
    }

    static Comparator<Ln> byY1() {
        return (a, b) -> Integer.compare(a.y1, b.y1);
    }

    static Comparator<Ln> byX1() {
        return (a, b) -> Integer.compare(a.x1, b.x1);
    }
}

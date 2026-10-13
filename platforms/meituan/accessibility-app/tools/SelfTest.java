import com.ted.mta11y.Lines;
import com.ted.mta11y.ParseDetail;
import com.ted.mta11y.ParseList;

import java.io.PrintStream;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 离线自测：拿 data/work/ 留存的真机 uiautomator dump 验证移植后的解析器。
 *
 *   javac -d /tmp/mtst tools/SelfTest.java app/src/main/java/com/ted/mta11y/{Lines,ParseList,ParseDetail}.java
 *   java -cp /tmp/mtst SelfTest list 1080 2460 samples/list-ff.txt ...
 *   java -cp /tmp/mtst SelfTest detail 1080 2460 samples/det-det.txt samples/det-more.txt
 *
 * detail 模式按顺序喂同一详情页的多屏，跑真正的 Bag/fees/kv 累积 + pickFees + check，
 * 相当于 scrape_detail 的 consume 循环在离线的重放。
 */
public class SelfTest {

    public static void main(String[] args) throws Exception {
        PrintStream out = new PrintStream(System.out, true, "UTF-8");
        String mode = args[0];
        int W = Integer.parseInt(args[1]), H = Integer.parseInt(args[2]);
        List<String> files = new ArrayList<>();
        for (int i = 3; i < args.length; i++) files.add(args[i]);

        if (mode.equals("list")) {
            for (String f : files) {
                List<Lines.Ln> ns = Lines.loadFile(f);
                out.println("== " + f + "  nodes=" + ns.size());
                List<ParseList.Card> cards = ParseList.parse(ns, W, H);
                int real = 0, ads = 0;
                for (ParseList.Card c : cards) {
                    if (c.order) real++; else ads++;
                    out.printf("  [%s] %-28s st=%-5s total=%-8s cnt=%-8s time=%-22s refund=%-5s tg=%-5s tap=(%d,%d)%n",
                            c.order ? "单" : "广", c.shop, c.status, c.total, c.countTxt,
                            c.listTime, c.refund, c.tg, c.tapX, c.tapY);
                    out.println("      sig=" + c.sig);
                }
                out.println("  -> cards=" + cards.size() + " real=" + real + " ads=" + ads);
            }
        } else if (mode.equals("detail")) {
            ParseDetail.Bag bag = new ParseDetail.Bag();
            Map<String, Double> fees = new LinkedHashMap<>();
            Map<String, ParseDetail.LineVal> feeVals = new LinkedHashMap<>();
            Map<String, String> info = new LinkedHashMap<>();
            String expandTxt = "", shopDetail = "";
            int expected = 0;
            for (String f : files) {
                List<Lines.Ln> ns = Lines.loadFile(f);
                ParseDetail.Screen s = ParseDetail.parseScreen(ns, W, H);
                int added = bag.add(s.rows);
                for (String k : new String[]{"打包费", "配送费", "实付款"}) {
                    if (s.fees.containsKey(k) && !fees.containsKey(k)) fees.put(k, s.fees.get(k));
                }
                for (Map.Entry<String, ParseDetail.LineVal> e : s.feeLines.entrySet()) {
                    ParseDetail.LineVal seen = feeVals.get(e.getKey());
                    if (seen == null) { seen = new ParseDetail.LineVal(); feeVals.put(e.getKey(), seen); }
                    if (seen.text.isEmpty()) seen.text = e.getValue().text;
                    for (Double v : e.getValue().values) if (!seen.values.contains(v)) seen.values.add(v);
                }
                for (Map.Entry<String, String> e : ParseDetail.kvPairs(ns).entrySet())
                    info.putIfAbsent(e.getKey(), e.getValue());
                for (Lines.Ln n : ns) {
                    String t = Lines.norm(n.t);
                    if (t.startsWith("订单") && n.y1 < 0.19 * H) { info.putIfAbsent("订单状态", t); break; }
                }
                if (!s.expand.isEmpty()) expandTxt = s.expand;
                if (!s.shopDetail.isEmpty()) shopDetail = s.shopDetail;
                if (bag.locked || fees.containsKey("实付款")) bag.locked = true;
                out.println("== " + f + "  +" + added + " rows  items=" + bag.d.size()
                        + "  fees=" + fees + "  info=" + info.keySet());
                for (ParseDetail.Row r : s.rows)
                    out.println("      row: " + r.name + " | spec=" + r.spec + " | qty=" + r.qty
                            + " | paid=" + r.paid + " (" + r.paidText + ") | orig=" + r.orig);
            }
            out.println("-- 汇总");
            List<ParseDetail.Row> items = new ArrayList<>(bag.d.values());
            int idx = 1;
            for (ParseDetail.Row r : items) {
                out.printf("  item %d: %-40s spec=%-20s qty=%-3s paid=%-7s orig=%s%n",
                        idx++, r.name, r.spec, r.qty, r.paid, r.orig);
            }
            out.println("  fees(首见读数)=" + fees);
            out.println("  feeLines=" + summarize(feeVals));
            out.println("  info=" + info);
            out.println("  expand=" + expandTxt + "  shopDetail=" + shopDetail);
            ParseDetail.Fees pf = ParseDetail.pickFees(items, feeVals, fees.get("实付款"));
            out.println("  对账: items=" + pf.base + " + fees=" + pf.chosen
                    + " = " + pf.computed + " vs 实付款 " + fees.get("实付款")
                    + "  waived=" + pf.waived);
            List<String> probs = ParseDetail.check("", expandTxt, items, false,
                    fees.get("实付款"), pf);
            out.println("  problems=" + probs);
        } else {
            out.println("mode? list | detail");
        }
    }

    static Map<String, String> summarize(Map<String, ParseDetail.LineVal> feeVals) {
        Map<String, String> m = new LinkedHashMap<>();
        for (Map.Entry<String, ParseDetail.LineVal> e : feeVals.entrySet())
            m.put(e.getKey(), e.getValue().text + " " + e.getValue().values);
        return m;
    }
}

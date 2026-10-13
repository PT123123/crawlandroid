package com.ted.mta11y;

import android.app.Activity;
import android.app.AlertDialog;
import android.graphics.Typeface;
import android.os.Bundle;
import android.view.View;
import android.view.ViewGroup;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Iterator;
import java.util.List;

/**
 * 采集数据预览（只读）：概览统计 + 订单列表（全部/退款/有problems/待补 四档过滤）
 * + 单条详情弹窗（商品行/费用/订单信息/对账/来源标记）+ 采集日志尾。
 * 读的都是 out/ 下的 jsonl，一题不改数据——预览只管看，写入仍走采集和 PC 端 import。
 */
public class DataActivity extends Activity {

    private static final int F_ALL = 0, F_REFUND = 1, F_PROBLEMS = 2, F_HOLES = 3;

    private Store store;
    private final List<JSONObject> orders = new ArrayList<>();
    private final List<JSONObject> incomplete = new ArrayList<>();
    private int filter = F_ALL;
    private TextView tvSummary;
    private Button btnAll, btnRefund, btnProblems, btnHoles;
    private ListView list;
    private Adapter adapter;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        store = new Store(this);
        setContentView(buildUi());
    }

    @Override
    protected void onResume() {
        super.onResume();
        reload();
    }

    private View buildUi() {
        int pad = dp(12);
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(pad, pad, pad, pad);

        TextView title = new TextView(this);
        title.setText("采集数据预览");
        title.setTextSize(19);
        title.setTypeface(null, Typeface.BOLD);
        box.addView(title);

        tvSummary = new TextView(this);
        tvSummary.setTextSize(13);
        tvSummary.setPadding(0, dp(6), 0, dp(6));
        box.addView(tvSummary);

        LinearLayout row1 = new LinearLayout(this);
        row1.setOrientation(LinearLayout.HORIZONTAL);
        btnAll = chip("全部", () -> setFilter(F_ALL));
        btnRefund = chip("退款", () -> setFilter(F_REFUND));
        btnProblems = chip("问题", () -> setFilter(F_PROBLEMS));
        btnHoles = chip("待补", () -> setFilter(F_HOLES));
        row1.addView(btnAll);
        row1.addView(btnRefund);
        row1.addView(btnProblems);
        row1.addView(btnHoles);
        box.addView(row1);

        LinearLayout row2 = new LinearLayout(this);
        row2.setOrientation(LinearLayout.HORIZONTAL);
        row2.addView(chip("刷新", this::reload));
        row2.addView(chip("采集日志", this::showLog));
        box.addView(row2);

        list = new ListView(this);
        adapter = new Adapter();
        list.setAdapter(adapter);
        list.setOnItemClickListener((p, v, pos, id) -> showDetail(pos));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f);
        lp.topMargin = dp(6);
        box.addView(list, lp);
        return box;
    }

    private interface Action {
        void run();
    }

    /** JSONArray.join 会抛受检异常，这里包成不抛的 */
    private static String join(JSONArray a, String sep) {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < a.length(); i++) {
            if (i > 0) sb.append(sep);
            sb.append(a.opt(i));
        }
        return sb.toString();
    }

    private Button chip(String label, Action onClick) {
        Button b = new Button(this);
        b.setText(label);
        b.setAllCaps(false);
        b.setTextSize(12);
        b.setMinHeight(0);
        b.setPadding(dp(10), dp(4), dp(10), dp(4));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        lp.rightMargin = dp(6);
        lp.bottomMargin = dp(4);
        b.setLayoutParams(lp);
        b.setOnClickListener(v -> onClick.run());
        return b;
    }

    // ---------------------------------------------------------------- 数据载入

    private void reload() {
        orders.clear();
        incomplete.clear();
        for (String line : store.readOut("meituan-a11y-waimai-orders.jsonl")) {
            try {
                orders.add(new JSONObject(line));
            } catch (Exception ignored) {   // 采集中被截断的半行：跳过
            }
        }
        for (String line : store.readOut("meituan-a11y-incomplete.jsonl")) {
            try {
                incomplete.add(new JSONObject(line));
            } catch (Exception ignored) {
            }
        }
        // 新的在前；没有 order_time 的沉底
        Collections.sort(orders, (a, b) -> b.optString("order_time", "")
                .compareTo(a.optString("order_time", "")));
        Collections.sort(incomplete, (a, b) -> b.optString("list_time", "")
                .compareTo(a.optString("list_time", "")));
        renderSummary();
        adapter.notifyDataSetChanged();
    }

    private void setFilter(int f) {
        filter = f;
        renderSummary();
        adapter.notifyDataSetChanged();
        list.setSelection(0);
    }

    private List<JSONObject> current() {
        if (filter == F_REFUND) {
            List<JSONObject> out = new ArrayList<>();
            for (JSONObject o : orders) if (o.optBoolean("refund")) out.add(o);
            return out;
        }
        if (filter == F_PROBLEMS) {
            List<JSONObject> out = new ArrayList<>();
            for (JSONObject o : orders) if (o.optJSONArray("problems") != null
                    && o.optJSONArray("problems").length() > 0) out.add(o);
            return out;
        }
        if (filter == F_HOLES) return incomplete;
        return orders;
    }

    private void renderSummary() {
        int n = orders.size(), refunds = 0, flagged = 0, holes = incomplete.size();
        double spend = 0, refundSum = 0;
        String minM = null, maxM = null;
        for (JSONObject o : orders) {
            boolean refund = o.optBoolean("refund");
            double t = o.optDouble("total", Double.NaN);
            if (refund) {
                refunds++;
                if (!Double.isNaN(t)) refundSum += t;
            } else if (!Double.isNaN(t)) {
                spend += t;
            }
            JSONArray ps = o.optJSONArray("problems");
            if (ps != null && ps.length() > 0) flagged++;
            String d = o.optString("order_time", "");
            if (d.length() >= 7) {
                String m = d.substring(0, 7);
                if (minM == null || m.compareTo(minM) < 0) minM = m;
                if (maxM == null || m.compareTo(maxM) > 0) maxM = m;
            }
        }
        StringBuilder sb = new StringBuilder();
        sb.append(String.format("订单 %d 单 ｜ 支出 ¥%.2f", n, spend));
        if (refunds > 0) sb.append(String.format(" ｜ 退款 %d 笔 ¥%.2f", refunds, refundSum));
        if (flagged > 0) sb.append(" ｜ 有 problems ").append(flagged);
        if (holes > 0) sb.append(" ｜ 待补 ").append(holes);
        if (minM != null) sb.append("\n月份覆盖 ").append(minM).append(" ~ ").append(maxM);
        List<String> c = store.readWork("cursor.txt");
        if (!c.isEmpty()) sb.append(" ｜ 游标 ").append(c.get(0));
        sb.append("\n来源：out/*.jsonl（逐条 via=a11y，只读预览）");
        tvSummary.setText(sb.toString());
        btnAll.setText("全部 " + n);
        btnRefund.setText("退款 " + refunds);
        btnProblems.setText("问题 " + flagged);
        btnHoles.setText("待补 " + holes);
    }

    // ---------------------------------------------------------------- 列表与详情

    private class Adapter extends BaseAdapter {
        @Override public int getCount() { return current().size(); }
        @Override public Object getItem(int position) { return current().get(position); }
        @Override public long getItemId(int position) { return position; }

        @Override
        public View getView(int position, View convertView, ViewGroup parent) {
            LinearLayout row = convertView instanceof LinearLayout ? (LinearLayout) convertView : newRow();
            JSONObject o = current().get(position);
            boolean hole = filter == F_HOLES;

            TextView l1 = (TextView) row.getChildAt(0);
            TextView l2 = (TextView) row.getChildAt(1);
            StringBuilder s1 = new StringBuilder();
            String shop = o.optString("shop", o.optString("sig", "?"));
            s1.append(shop.length() > 22 ? shop.substring(0, 22) + "…" : shop);
            if (!o.isNull("total")) s1.append("  ¥").append(o.optDouble("total", 0));
            if (o.optBoolean("refund")) s1.append(" 【退款】");
            l1.setText(s1.toString());

            StringBuilder s2 = new StringBuilder();
            String t = hole ? o.optString("list_time", "") : o.optString("order_time", o.optString("list_time", ""));
            s2.append(t.isEmpty() ? "无时间" : t);
            String st = o.optString("detail_status", o.optString("status", ""));
            if (!st.isEmpty()) s2.append(" ｜ ").append(st);
            JSONArray items = o.optJSONArray("items");
            if (items != null) s2.append(" ｜ ").append(items.length()).append(" 行");
            JSONArray ps = o.optJSONArray("problems");
            if (ps != null && ps.length() > 0) s2.append(" ｜ ⚠ ").append(join(ps, "；"));
            l2.setText(s2.toString());
            l2.setTextColor(ps != null && ps.length() > 0 ? 0xFFB0560B : 0xFF606870);
            return row;
        }

        private LinearLayout newRow() {
            LinearLayout row = new LinearLayout(DataActivity.this);
            row.setOrientation(LinearLayout.VERTICAL);
            int p = dp(8);
            row.setPadding(p, p, p, p);
            TextView l1 = new TextView(DataActivity.this);
            l1.setTextSize(14);
            l1.setTypeface(null, Typeface.BOLD);
            row.addView(l1);
            TextView l2 = new TextView(DataActivity.this);
            l2.setTextSize(11);
            row.addView(l2);
            return row;
        }
    }

    private void showDetail(int position) {
        JSONObject o = current().get(position);
        boolean hole = filter == F_HOLES;
        TextView tv = new TextView(this);
        tv.setTextSize(12);
        tv.setTypeface(Typeface.MONOSPACE);
        tv.setTextIsSelectable(true);
        int p = dp(12);
        tv.setPadding(p, p, p, p);
        tv.setText(hole ? holeText(o) : orderText(o));

        ScrollView scroll = new ScrollView(this);
        scroll.addView(tv);
        new AlertDialog.Builder(this)
                .setTitle(o.optString("shop", "详情"))
                .setView(scroll)
                .setPositiveButton("关闭", null)
                .show();
    }

    private String orderText(JSONObject o) {
        StringBuilder sb = new StringBuilder();
        sb.append("单号   ").append(o.optString("order_no", "（无）")).append('\n');
        sb.append("时间   ").append(o.optString("order_time", "（无）")).append('\n');
        if (!o.optString("list_time").isEmpty()) sb.append("列表   ").append(o.optString("list_time")).append('\n');
        sb.append("状态   ").append(o.optString("detail_status", o.optString("status", ""))).append('\n');
        if (!o.isNull("total")) sb.append("实付款 ¥").append(o.optDouble("total", 0))
                .append(o.optBoolean("refund") ? "（退款单）" : "").append('\n');

        JSONObject fees = o.optJSONObject("fees");
        if (fees != null) {
            StringBuilder f = new StringBuilder();
            for (Iterator<String> it = fees.keys(); it.hasNext(); ) {
                String k = it.next();
                f.append(f.length() > 0 ? " ｜ " : "").append(k).append(" ").append(fees.opt(k));
            }
            if (f.length() > 0) sb.append("费用   ").append(f).append('\n');
            JSONObject chosen = o.optJSONObject("fees_chosen");
            if (chosen != null) {
                StringBuilder c = new StringBuilder();
                for (Iterator<String> it = chosen.keys(); it.hasNext(); ) {
                    String k = it.next();
                    c.append(c.length() > 0 ? "+" : "").append(k).append(chosen.opt(k));
                }
                sb.append("对账   ").append(o.optBoolean("fees_ok") ? "OK" : "✗ 不平")
                        .append("（行实付+").append(c).append("）").append('\n');
            }
        }
        JSONArray items = o.optJSONArray("items");
        if (items != null && items.length() > 0) {
            sb.append('\n').append("商品 ").append(items.length()).append(" 行：\n");
            for (int i = 0; i < items.length(); i++) {
                JSONObject it = items.optJSONObject(i);
                if (it == null) continue;
                sb.append("  ").append(it.optInt("idx", i + 1)).append(". ")
                        .append(it.optString("name", ""));
                if (!it.optString("spec").isEmpty()) sb.append("（").append(it.optString("spec")).append("）");
                if (it.optInt("qty", 1) != 1) sb.append(" x").append(it.optInt("qty"));
                if (!it.isNull("paid")) sb.append("  ¥").append(it.optDouble("paid"));
                sb.append('\n');
            }
        }
        JSONObject info = o.optJSONObject("info");
        if (info != null && info.length() > 0) {
            sb.append('\n').append("订单信息：\n");
            for (Iterator<String> it = info.keys(); it.hasNext(); ) {
                String k = it.next();
                sb.append("  ").append(k).append("：").append(info.opt(k)).append('\n');
            }
        }
        JSONArray ps = o.optJSONArray("problems");
        if (ps != null && ps.length() > 0) {
            sb.append('\n').append("problems：").append(join(ps, "；")).append('\n');
        }
        sb.append('\n').append("via=a11y ｜ ").append(o.optString("device", ""))
                .append(" ｜ 采于 ").append(o.optString("scraped_at", ""));
        return sb.toString();
    }

    private String holeText(JSONObject o) {
        StringBuilder sb = new StringBuilder();
        sb.append("sig    ").append(o.optString("sig", "")).append('\n');
        if (!o.isNull("total")) sb.append("金额   ¥").append(o.optDouble("total", 0)).append('\n');
        sb.append("列表   ").append(o.optString("list_time", "（无）")).append('\n');
        JSONArray ps = o.optJSONArray("problems");
        if (ps != null && ps.length() > 0) sb.append("原因   ").append(join(ps, "；")).append('\n');
        JSONObject info = o.optJSONObject("info");
        if (info != null && info.length() > 0) {
            sb.append('\n').append("已读到的信息：\n");
            for (Iterator<String> it = info.keys(); it.hasNext(); ) {
                String k = it.next();
                sb.append("  ").append(k).append("：").append(info.opt(k)).append('\n');
            }
        }
        sb.append('\n').append("待补：下次 run 会重读（未进 seen_sig）；或用 PC 端 adb 流水线 --fill 补。");
        return sb.toString();
    }

    private void showLog() {
        List<String> lines = store.readWork("progress.log");
        TextView tv = new TextView(this);
        tv.setTextSize(10);
        tv.setTypeface(Typeface.MONOSPACE);
        int p = dp(12);
        tv.setPadding(p, p, p, p);
        if (lines.isEmpty()) {
            tv.setText("还没有 progress.log（跑过一次采集就有了）");
        } else {
            int from = Math.max(0, lines.size() - 120);
            StringBuilder sb = new StringBuilder();
            for (int i = from; i < lines.size(); i++) sb.append(lines.get(i)).append('\n');
            tv.setText(sb.toString());
        }
        ScrollView scroll = new ScrollView(this);
        scroll.addView(tv);
        new AlertDialog.Builder(this)
                .setTitle("progress.log 尾部（最多 120 行）")
                .setView(scroll)
                .setPositiveButton("关闭", null)
                .show();
    }

    private int dp(int v) {
        return (int) (v * getResources().getDisplayMetrics().density + 0.5f);
    }
}

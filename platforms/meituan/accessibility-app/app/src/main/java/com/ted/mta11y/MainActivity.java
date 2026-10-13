package com.ted.mta11y;

import android.app.Activity;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.os.Environment;
import android.provider.MediaStore;
import android.provider.Settings;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import java.io.File;
import java.io.FileInputStream;
import java.io.InputStream;
import java.io.OutputStream;

/**
 * 设置与状态页：权限引导（无障碍 / 悬浮窗）、旋钮（until / max）、导出到 Download。
 * 纯 android.framework 控件，不引第三方依赖。
 */
public class MainActivity extends Activity {

    private TextView tvStatus;
    private EditText edUntil, edMax;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(buildUi());
    }

    @Override
    protected void onResume() {
        super.onResume();
        refresh();
    }

    private View buildUi() {
        Context ctx = this;
        int pad = dp(14);
        ScrollView scroll = new ScrollView(ctx);
        LinearLayout box = new LinearLayout(ctx);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(pad, pad, pad, pad);
        scroll.addView(box);

        TextView title = new TextView(ctx);
        title.setText("美团订单采集（无障碍版）");
        title.setTextSize(20);
        title.setTypeface(null, android.graphics.Typeface.BOLD);
        box.addView(title);

        TextView intro = new TextView(ctx);
        intro.setText("采集数据放在手机存储：\nAndroid/data/com.ted.mta11y/files/\n  out/    采集结果 jsonl（via=a11y）\n  work/   游标与进度日志\n  raw/    屏幕快照（调解析用）");
        intro.setTextSize(13);
        intro.setPadding(0, dp(8), 0, dp(8));
        box.addView(intro);

        tvStatus = new TextView(ctx);
        tvStatus.setTextSize(13);
        tvStatus.setPadding(0, dp(4), 0, dp(4));
        box.addView(tvStatus);

        box.addView(btn("1. 开启无障碍服务", v -> startActivity(new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))));
        box.addView(btn("2. 允许悬浮窗（在其他应用上层显示）", v -> {
            Intent i = new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                    Uri.parse("package:" + getPackageName()));
            startActivity(i);
        }));
        box.addView(btn("打开美团（先登录）", v -> {
            Intent i = getPackageManager().getLaunchIntentForPackage(MtService.MT_PKG);
            if (i == null) Toast.makeText(this, "没找到美团 App", Toast.LENGTH_SHORT).show();
            else startActivity(i);
        }));

        TextView knobTitle = new TextView(ctx);
        knobTitle.setText("旋钮（点开始前改，留空 = 不限）");
        knobTitle.setTextSize(15);
        knobTitle.setTypeface(null, android.graphics.Typeface.BOLD);
        knobTitle.setPadding(0, dp(12), 0, dp(4));
        box.addView(knobTitle);

        edUntil = new EditText(ctx);
        edUntil.setHint("until：滚到这个日期收工，如 2025-09-03");
        edUntil.setTextSize(13);
        box.addView(edUntil);
        edMax = new EditText(ctx);
        edMax.setHint("max：本次最多存几单（试跑用，留空不限）");
        edMax.setInputType(android.text.InputType.TYPE_CLASS_NUMBER);
        edMax.setTextSize(13);
        box.addView(edMax);

        box.addView(btn("保存旋钮", v -> {
            getSharedPreferences("cfg", MODE_PRIVATE).edit()
                    .putString("until", edUntil.getText().toString().trim())
                    .putInt("max", parseIntSafe(edMax.getText().toString()))
                    .apply();
            Toast.makeText(this, "已保存", Toast.LENGTH_SHORT).show();
            refresh();
        }));

        box.addView(btn("预览采集数据（统计 / 列表 / 详情 / 日志）", v ->
                startActivity(new Intent(this, DataActivity.class))));
        box.addView(btn("导出数据到 Download/meituan-a11y/", v -> export()));
        box.addView(btn("刷新状态", v -> refresh()));

        TextView note = new TextView(ctx);
        note.setText("说明：\n"
                + "· 记录每条都带 via=\"a11y\"，与 adb / H5 采的数据区分；PC 端用\n"
                + "  accessibility-app/import_a11y.py 导入与去重，不要手工拼进旧文件。\n"
                + "· 小米/红米：把本 App 加入 自启动 + 省电策略无限制，避免被杀。\n"
                + "· 采集时别离开美团前台；遇到滑块验证手动过一下会自动继续。");
        note.setTextSize(12);
        note.setPadding(0, dp(12), 0, dp(8));
        box.addView(note);
        return scroll;
    }

    private void refresh() {
        boolean a11y = isServiceEnabled();
        boolean overlay = Settings.canDrawOverlays(this);
        boolean mtInstalled = getPackageManager().getLaunchIntentForPackage(MtService.MT_PKG) != null;
        StringBuilder sb = new StringBuilder();
        sb.append("无障碍服务：").append(a11y ? "已开启 ✓" : "未开启 ✗").append('\n');
        sb.append("悬浮窗权限：").append(overlay ? "已有 ✓" : "没有 ✗").append('\n');
        sb.append("美团 App：").append(mtInstalled ? "已安装 ✓" : "未安装 ✗").append('\n');
        sb.append("采集状态：").append(MtService.RUNNING ? "运行中" : "未运行").append('\n');
        Store store = new Store(this);
        sb.append("已存订单：").append(lineCount(new File(store.outDir, "meituan-a11y-waimai-orders.jsonl")));
        sb.append(" ｜ 商品行：").append(lineCount(new File(store.outDir, "meituan-a11y-waimai-items.jsonl")));
        sb.append(" ｜ 待补：").append(lineCount(new File(store.outDir, "meituan-a11y-incomplete.jsonl")));
        java.util.List<String> c = store.readWork("cursor.txt");
        if (!c.isEmpty()) sb.append("\n游标（已采到最老日期）：").append(c.get(0));
        tvStatus.setText(sb.toString());
        if (edUntil != null) {
            String u = getSharedPreferences("cfg", MODE_PRIVATE).getString("until", "");
            int m = getSharedPreferences("cfg", MODE_PRIVATE).getInt("max", 0);
            if (!u.isEmpty() && edUntil.getText().toString().isEmpty()) edUntil.setText(u);
            if (m > 0 && edMax.getText().toString().isEmpty()) edMax.setText(String.valueOf(m));
        }
    }

    private void export() {
        Store store = new Store(this);
        int n = 0;
        String[] names = {"meituan-a11y-waimai-orders.jsonl", "meituan-a11y-waimai-items.jsonl",
                "meituan-a11y-incomplete.jsonl"};
        try {
            for (String name : names) {
                File f = new File(store.outDir, name);
                if (!f.isFile()) continue;
                ContentValues cv = new ContentValues();
                cv.put(MediaStore.MediaColumns.DISPLAY_NAME, name);
                cv.put(MediaStore.MediaColumns.MIME_TYPE, "text/plain");
                cv.put(MediaStore.MediaColumns.RELATIVE_PATH,
                        Environment.DIRECTORY_DOWNLOADS + "/meituan-a11y");
                Uri uri = getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, cv);
                if (uri == null) continue;
                try (InputStream in = new FileInputStream(f);
                     OutputStream out = getContentResolver().openOutputStream(uri)) {
                    byte[] buf = new byte[8192];
                    int r;
                    while ((r = in.read(buf)) > 0) out.write(buf, 0, r);
                }
                n++;
            }
            Toast.makeText(this, "已导出 " + n + " 个文件到 Download/meituan-a11y/", Toast.LENGTH_LONG).show();
        } catch (Exception e) {
            Toast.makeText(this, "导出失败：" + e.getMessage(), Toast.LENGTH_LONG).show();
        }
    }

    private static int lineCount(File f) {
        if (!f.isFile()) return 0;
        try (java.io.BufferedReader r = new java.io.BufferedReader(
                new java.io.InputStreamReader(new FileInputStream(f), java.nio.charset.StandardCharsets.UTF_8))) {
            int n = 0;
            while (r.readLine() != null) n++;
            return n;
        } catch (Exception e) {
            return 0;
        }
    }

    private boolean isServiceEnabled() {
        String self = getPackageName() + "/" + MtService.class.getCanonicalName();
        String enabled = Settings.Secure.getString(getContentResolver(),
                Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES);
        return enabled != null && enabled.toLowerCase().contains(getPackageName().toLowerCase());
    }

    private static int parseIntSafe(String s) {
        try {
            return Integer.parseInt(s.trim());
        } catch (Exception e) {
            return 0;
        }
    }

    private Button btn(String label, View.OnClickListener onClick) {
        Button b = new Button(this);
        b.setText(label);
        b.setAllCaps(false);
        b.setOnClickListener(onClick);
        return b;
    }

    private int dp(int v) {
        return (int) (v * getResources().getDisplayMetrics().density + 0.5f);
    }
}

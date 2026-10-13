package com.ted.mta11y;

import android.content.Context;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;

/**
 * 手机侧落盘。所有文件都在应用专属外部目录
 * （/sdcard/Android/data/com.ted.mta11y/files/）——不需要存储权限，adb pull 直接可取。
 *
 * out/  采集产物 jsonl（每条记录带 via="a11y"，与 adb/H5 侧区分）
 * work/ 断点续跑状态：cursor.txt / seen_sig.txt / progress.log
 * raw/  当前屏文本快照（调试解析用，只留最近 40 张）
 */
public final class Store {

    public final File outDir, workDir, rawDir;
    private static final int RAW_KEEP = 40;
    private final SimpleDateFormat ts = new SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.CHINA);
    private final SimpleDateFormat day = new SimpleDateFormat("yyyy-MM-dd", Locale.CHINA);

    public Store(Context ctx) {
        File base = ctx.getExternalFilesDir(null);
        outDir = new File(base, "out");
        workDir = new File(base, "work");
        rawDir = new File(base, "raw");
        outDir.mkdirs();
        workDir.mkdirs();
        rawDir.mkdirs();
    }

    public synchronized void append(String file, String line) {
        try (OutputStreamWriter w = new OutputStreamWriter(new FileOutputStream(new File(outDir, file), true), StandardCharsets.UTF_8)) {
            w.write(line);
            w.write('\n');
        } catch (Exception ignored) {
        }
    }

    public synchronized void appendWorkLine(String file, String line) {
        try (OutputStreamWriter w = new OutputStreamWriter(new FileOutputStream(new File(workDir, file), true), StandardCharsets.UTF_8)) {
            w.write(line);
            w.write('\n');
        } catch (Exception ignored) {
        }
    }

    public synchronized List<String> readOut(String file) {
        return read(new File(outDir, file));
    }

    public synchronized List<String> readWork(String file) {
        return read(new File(workDir, file));
    }

    static List<String> read(File f) {
        List<String> out = new ArrayList<>();
        if (!f.isFile()) return out;
        try (BufferedReader r = new BufferedReader(new InputStreamReader(new FileInputStream(f), StandardCharsets.UTF_8))) {
            String line;
            while ((line = r.readLine()) != null) out.add(line);
        } catch (Exception ignored) {
        }
        return out;
    }

    public synchronized void writeWork(String file, String content) {
        try (OutputStreamWriter w = new OutputStreamWriter(new FileOutputStream(new File(workDir, file), false), StandardCharsets.UTF_8)) {
            w.write(content);
        } catch (Exception ignored) {
        }
    }

    public synchronized void log(String msg) {
        String line = ts.format(new Date()) + " " + msg + "\n";
        try (OutputStreamWriter w = new OutputStreamWriter(new FileOutputStream(new File(workDir, "progress.log"), true), StandardCharsets.UTF_8)) {
            w.write(line);
        } catch (Exception ignored) {
        }
    }

    /** 当前屏文本快照，超出 RAW_KEEP 删最旧的 */
    public synchronized void snapshot(String tag, List<Lines.Ln> ns) {
        try {
            String name = ts.format(new Date()).replaceAll("[-: ]", "") + "-" + tag + ".txt";
            StringBuilder sb = new StringBuilder();
            for (Lines.Ln n : ns) {
                sb.append(n.x1).append('\t').append(n.y1).append('\t').append(n.x2).append('\t')
                        .append(n.y2).append('\t')
                        .append(n.t.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n"))
                        .append('\n');
            }
            try (OutputStreamWriter w = new OutputStreamWriter(new FileOutputStream(new File(rawDir, name)), StandardCharsets.UTF_8)) {
                w.write(sb.toString());
            }
            File[] all = rawDir.listFiles();
            if (all != null && all.length > RAW_KEEP) {
                java.util.Arrays.sort(all);
                for (int i = 0; i < all.length - RAW_KEEP; i++) all[i].delete();
            }
        } catch (Exception ignored) {
        }
    }

    public String now() {
        return ts.format(new Date());
    }

    public String today() {
        return day.format(new Date());
    }
}

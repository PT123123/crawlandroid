package com.ted.mta11y;

import android.annotation.SuppressLint;
import android.graphics.Color;
import android.graphics.PixelFormat;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

/**
 * 悬浮控制面板：开始/暂停/继续/停止/抓屏 + 两行状态。可拖动。
 * 悬浮窗权限（出现在其他应用上层）由主界面引导授权一次。
 */
final class Overlay {

    interface Callbacks {
        void onStart();

        void onPause();

        void onResume();

        void onStop();

        void onCapture();
    }

    private final WindowManager wm;
    private View root;
    private TextView tvTitle, tvSub;
    private Button btnStart, btnPause, btnStop, btnCap;
    private WindowManager.LayoutParams lp;
    private boolean shown;

    Overlay(android.content.Context ctx, final Callbacks cb) {
        wm = (WindowManager) ctx.getSystemService(android.content.Context.WINDOW_SERVICE);

        LinearLayout box = new LinearLayout(ctx);
        box.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(ctx, 8);
        box.setPadding(pad, pad, pad, pad);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(0xE6101018);
        bg.setCornerRadius(dp(ctx, 10));
        box.setBackground(bg);

        LinearLayout row1 = new LinearLayout(ctx);
        row1.setOrientation(LinearLayout.HORIZONTAL);
        row1.setGravity(Gravity.CENTER_VERTICAL);
        tvTitle = mkText(ctx, 14, Color.WHITE, true);
        tvTitle.setPadding(0, 0, dp(ctx, 8), 0);
        tvTitle.setMaxWidth(dp(ctx, 220));
        row1.addView(tvTitle, new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1));

        btnCap = mkBtn(ctx, "抓屏");
        btnCap.setOnClickListener(v -> cb.onCapture());
        row1.addView(btnCap);
        box.addView(row1);

        tvSub = mkText(ctx, 11, 0xFFB0B8C8, false);
        tvSub.setMaxWidth(dp(ctx, 240));
        box.addView(tvSub);

        LinearLayout row2 = new LinearLayout(ctx);
        row2.setOrientation(LinearLayout.HORIZONTAL);
        btnStart = mkBtn(ctx, "开始");
        btnStart.setOnClickListener(v -> cb.onStart());
        row2.addView(btnStart);
        btnPause = mkBtn(ctx, "暂停");
        btnPause.setOnClickListener(v -> cb.onPause());
        row2.addView(btnPause);
        btnStop = mkBtn(ctx, "停止");
        btnStop.setOnClickListener(v -> cb.onStop());
        row2.addView(btnStop);
        box.addView(row2);

        root = box;

        WindowManager.LayoutParams lp = new WindowManager.LayoutParams(
                WindowManager.LayoutParams.WRAP_CONTENT,
                WindowManager.LayoutParams.WRAP_CONTENT,
                WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE
                        | WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL,
                PixelFormat.TRANSLUCENT);
        lp.gravity = Gravity.TOP | Gravity.START;
        lp.x = dp(ctx, 12);
        lp.y = dp(ctx, 120);
        this.lp = lp;

        // 拖动：按下记录位置，移动跟着走；位移极小视为点击（不拦截按钮）
        final int[] down = new int[2];
        box.setOnTouchListener((v, ev) -> {
            switch (ev.getAction()) {
                case MotionEvent.ACTION_DOWN:
                    down[0] = (int) ev.getRawX();
                    down[1] = (int) ev.getRawY();
                    return false;
                case MotionEvent.ACTION_MOVE: {
                    int dx = (int) ev.getRawX() - down[0];
                    int dy = (int) ev.getRawY() - down[1];
                    if (Math.abs(dx) > dp(v.getContext(), 6) || Math.abs(dy) > dp(v.getContext(), 6)) {
                        lp.x += dx;
                        lp.y += dy;
                        down[0] = (int) ev.getRawX();
                        down[1] = (int) ev.getRawY();
                        try {
                            wm.updateViewLayout(root, lp);
                        } catch (Exception ignored) {
                        }
                        return true;
                    }
                    return false;
                }
                default:
                    return false;
            }
        });

        try {
            wm.addView(box, lp);
            shown = true;
        } catch (Exception e) {
            shown = false;   // 没有悬浮窗权限：功能仍可用（见主界面说明），只是看不到面板
        }
    }

    void show() {
        if (!shown && root != null) {
            try {
                wm.addView(root, lp);
                shown = true;
            } catch (Exception ignored) {
            }
        }
    }

    void hide() {
        if (shown && root != null) {
            try {
                wm.removeView(root);
            } catch (Exception ignored) {
            }
            shown = false;
        }
    }

    void setStatus(String title, String sub) {
        if (tvTitle != null) tvTitle.setText(title);
        if (tvSub != null) {
            tvSub.setText(sub == null || sub.isEmpty() ? " " : sub);
        }
    }

    void setRunning(boolean running) {
        btnStart.setEnabled(!running);
        btnPause.setEnabled(running);
        btnStop.setEnabled(running);
        btnCap.setEnabled(true);
    }

    private static TextView mkText(android.content.Context ctx, int sp, int color, boolean bold) {
        TextView tv = new TextView(ctx);
        tv.setTextSize(sp);
        tv.setTextColor(color);
        tv.setTypeface(bold ? Typeface.DEFAULT_BOLD : Typeface.DEFAULT);
        return tv;
    }

    private static Button mkBtn(android.content.Context ctx, String label) {
        Button b = new Button(ctx);
        b.setText(label);
        b.setAllCaps(false);
        b.setTextSize(12);
        b.setMinWidth(0);
        b.setMinHeight(0);
        b.setPadding(dp(ctx, 10), dp(ctx, 4), dp(ctx, 10), dp(ctx, 4));
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(0xFF2C3444);
        bg.setCornerRadius(dp(ctx, 6));
        b.setBackground(bg);
        b.setTextColor(Color.WHITE);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        lp.leftMargin = dp(ctx, 4);
        b.setLayoutParams(lp);
        return b;
    }

    private static int dp(android.content.Context ctx, int v) {
        return (int) (v * ctx.getResources().getDisplayMetrics().density + 0.5f);
    }
}

#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""小红书采集电脑端监控/控制台。

设备侧是一个无障碍状态机（包名 com.ted.xhscrawler，控制口 8779），本脚本通过
`adb forward tcp:18779 tcp:8779` 读写它，不依赖设备上装任何 Python 环境。

为什么需要它
------------
采集流程有固定形状：搜索词 → 结果列表 → 打开笔记 → 展开评论 → 返回。页面渲染慢、
风控弹窗、评论节点塌陷都会让它偏航。脚本盯住三件事：

1. 心跳：每轮 /status 记一行 JSONL，阶段/进度/卡拍数都在里面；
2. 偏离判据：阶段停滞超时、卡拍过多、前台不是小红书、风控文案、控制口失联；
3. 偏离时取证：/pause 停住设备 → `adb exec-out screencap` 截屏 → /screen 抓节点树
   → /status + /tail 存档，交给 agent 或人判断；文字识别不出来时直接看截图。

scrcpy 只做实时监看，默认 `--no-control`（不抢触摸），也不要开 --turn-screen-off，
否则屏幕黑屏会打断采集。截屏取证走 adb screencap，二者可以同时跑。

常用
----
    py monitor.py doctor                       # 设备/端口/无障碍/scrcpy 一次体检
    py monitor.py console                      # 浏览器控制台：状态/截图/暂停/停止按钮
    py monitor.py seeds ESP32 单片机 安卓自动化  # 写常驻关键词（下次 start 不带 --keyword 也用它）
    py monitor.py start --keyword ESP32        # 每词 20 篇、每篇 100 条评论（默认）
    py monitor.py start --keyword ESP32 --notes 3 --comments 30 --fresh
    py monitor.py watch                        # 持续监控，偏离时自动暂停并取证
    py monitor.py watch --auto-recover 2       # 偏离时先 resume，再不行 skip-note
    py monitor.py status / screen / shot / tail
    py monitor.py pause / resume / retry / skip-note / next-keyword / stop
    py monitor.py scrcpy                       # 实时窗口监看（不控屏）
    py monitor.py pull                         # 把设备上的 jsonl 拉回 output/
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EVIDENCE_DIR = ROOT / "evidence"
OUTPUT_DIR = ROOT / "output"

DEVICE_DEFAULT = os.environ.get("XHS_DEVICE", "CUXKGQYXLNBI4DCU")
REMOTE_PORT = 8779
LOCAL_PORT = 18779
PEER_PORTS = {8777: "订单采集器", 8778: "拼多多搜索采集"}
REMOTE_DATA = "/sdcard/Android/data/com.ted.xhscrawler/files/Documents/xhs_note"

# 各阶段允许多久没有任何进展（秒）。超过就先 pause 取证，别让它盲点下去。
PHASE_BUDGET = {
    "IDLE": 240,
    "OPEN_SEARCH": 40,
    "SEARCH_INPUT": 30,
    "SEARCH_SUBMIT": 30,
    "SETTLE_LIST": 45,
    "SCAN_LIST": 90,
    "SETTLE_SCROLL": 30,
    "OPEN_NOTE": 35,
    "SETTLE_NOTE": 35,
    "SETTLE_COMMENTS": 40,
    "COMMENT_SCAN": 70,
    "COMMENT_SETTLE": 35,
    "BACK_TO_LIST": 40,
}
DEFAULT_BUDGET = 90
STUCK_BEATS_LIMIT = 90


def now_stamp():
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def clock():
    return datetime.now().strftime("%H:%M:%S")


# ---------------------------------------------------------------- adb


def adb(args, device, timeout=20, binary=False):
    cmd = ["adb", "-s", device] + args
    proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"adb {' '.join(args)} 失败：{err or proc.returncode}")
    return proc.stdout if binary else proc.stdout.decode("utf-8", "replace")


def devices():
    out = subprocess.run(["adb", "devices"], capture_output=True, timeout=15)
    text = out.stdout.decode("utf-8", "replace")
    rows = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            rows.append((parts[0], parts[1]))
    return rows


def ensure_device(device):
    rows = devices()
    if not rows:
        raise RuntimeError("没有在线的 adb 设备：先插线/开无线调试，adb devices 里能看到再试")
    if device not in [r[0] for r in rows]:
        hint = "，".join(f"{d}({s})" for d, s in rows)
        raise RuntimeError(f"设备 {device} 不在线；当前可用：{hint}；用 --device 指定")


def forward(device):
    subprocess.run(["adb", "-s", device, "forward", "--remove", f"tcp:{LOCAL_PORT}"],
                   capture_output=True)
    out = subprocess.run(["adb", "-s", device, "forward", f"tcp:{LOCAL_PORT}", f"tcp:{REMOTE_PORT}"],
                         capture_output=True)
    if out.returncode != 0:
        raise RuntimeError("adb forward 失败：" + out.stderr.decode("utf-8", "replace").strip())


# ---------------------------------------------------------------- http


def api(path, params=None, body=None, timeout=3.0):
    url = f"http://127.0.0.1:{LOCAL_PORT}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = body.encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def api_json(path, params=None, body=None, timeout=3.0):
    raw = api(path, params, body, timeout)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"ok": False, "error": raw[:400]}


# ---------------------------------------------------------------- 取证


def screenshot(device, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = adb(["exec-out", "screencap", "-p"], device, timeout=25, binary=True)
    path.write_bytes(raw)
    return path


def pretty_screen(dump):
    def bounds_key(node):
        try:
            left, top, _, _ = [int(v) for v in node.get("b", "0,0,0,0").split(",")]
        except (ValueError, AttributeError):
            return (0, 0)
        return (top, left)

    lines = []
    for node in sorted(dump.get("nodes") or [], key=bounds_key):
        text = node.get("t") or node.get("d") or ""
        if not text:
            continue
        lines.append(f"{node.get('b', ''):<26} {node.get('c', '')[:16]:<16} {text[:70]}")
    return "\n".join(lines)


def capture_evidence(device, reason, status=None):
    stamp = now_stamp()
    folder = EVIDENCE_DIR / stamp
    folder.mkdir(parents=True, exist_ok=True)
    saved = {"reason": reason, "at": datetime.now().isoformat(timespec="seconds"), "dir": str(folder)}
    try:
        saved["shot"] = str(screenshot(device, folder / "shot.png"))
    except Exception as exc:  # 截图失败不能挡住其它证据
        saved["shot_error"] = str(exc)
    try:
        dump = api_json("/screen", timeout=8)
        (folder / "screen.json").write_text(json.dumps(dump, ensure_ascii=False, indent=1), encoding="utf-8")
        (folder / "screen.txt").write_text(pretty_screen(dump), encoding="utf-8")
    except Exception as exc:
        saved["screen_error"] = str(exc)
    try:
        current = status if status is not None else api_json("/status", timeout=4)
        (folder / "status.json").write_text(json.dumps(current, ensure_ascii=False, indent=1), encoding="utf-8")
        saved["status"] = current
    except Exception as exc:
        saved["status_error"] = str(exc)
    try:
        saved["tail"] = api("/tail?n=80", timeout=4)
        (folder / "tail.txt").write_text(saved["tail"], encoding="utf-8")
    except Exception as exc:
        saved["tail_error"] = str(exc)
    (folder / "meta.json").write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")
    return folder, saved


# ---------------------------------------------------------------- 展示


def show_status(status):
    if status.get("ok") is False and status.get("error"):
        print("设备端返回错误：" + status["error"])
        return
    phase = status.get("phase", "?")
    print(f"[{clock()}] {phase}")
    print(
        "  关键词 {k} | 笔记 {d}/{t} | 评论 {c}/{e} | 展开 {x} | 评论屏 {cs}".format(
            k=status.get("keyword") or "-",
            d=status.get("notes_done", 0),
            t=status.get("notes_target", 0),
            c=status.get("comments_collected", 0),
            e=status.get("comments_expected", 0),
            x=status.get("replies_expanded", 0),
            cs=status.get("comment_screens", 0),
        )
    )
    print(
        "  笔记 {n} | 词完成 {kd} 待 {kp} | 卡拍 {s} | 前台小红书={fg} | 无障碍={alive}".format(
            n=(status.get("note_title") or "-")[:28],
            kd=status.get("keywords_done", 0),
            kp=status.get("keywords_pending", 0),
            s=status.get("stuck_beats", 0),
            fg=status.get("foreground"),
            alive=status.get("accessibility_alive"),
        )
    )
    if status.get("last_error"):
        print("  !! " + status["last_error"])
    logs = status.get("logs") or []
    for line in logs[-5:]:
        print("  " + line)


def peer_running():
    busy = []
    for port, name in PEER_PORTS.items():
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/status", timeout=0.6) as resp:
                body = resp.read().decode("utf-8", "replace")
            if '"running":true' in body.replace(" ", ""):
                busy.append(f"{name}({port})")
        except Exception:
            continue
    return busy


# ---------------------------------------------------------------- 监视


def watch(device, interval, auto_recover, duration):
    ensure_device(device)
    forward(device)
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    heartbeat_file = EVIDENCE_DIR / f"heartbeat_{datetime.now().strftime('%Y%m%d')}.jsonl"
    last_key = None
    last_progress = None
    idle_since = time.time()
    conn_fail = 0
    recoveries = 0
    started = time.time()
    print(f"[{clock()}] 开始监控（{device} → 127.0.0.1:{LOCAL_PORT}），Ctrl-C 退出")
    while True:
        if duration and time.time() - started > duration:
            print(f"[{clock()}] 到达监控时长 {duration}s，退出")
            return 0
        try:
            status = api_json("/status", timeout=3)
            conn_fail = 0
        except Exception as exc:
            conn_fail += 1
            with heartbeat_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"),
                                     "ok": False, "error": str(exc)}, ensure_ascii=False) + "\n")
            print(f"[{clock()}] 控制口无响应 {conn_fail}/3：{exc}")
            if conn_fail >= 3:
                return handle_drift(device, "控制端口连续 3 次无响应", None, auto_recover, recoveries)
            time.sleep(interval)
            continue

        with heartbeat_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "ts": datetime.now().isoformat(timespec="seconds"),
                "ok": True,
                "phase_key": status.get("phase_key"),
                "phase": status.get("phase"),
                "keyword": status.get("keyword"),
                "note": status.get("note_title"),
                "notes_done": status.get("notes_done"),
                "comments": status.get("comments_collected"),
                "expected": status.get("comments_expected"),
                "stuck_beats": status.get("stuck_beats"),
                "progress_at": status.get("progress_at"),
            }, ensure_ascii=False) + "\n")

        key = (status.get("phase_key"), status.get("progress_at"))
        if key != last_key:
            last_key = key
            idle_since = time.time()
        elif last_progress != status.get("progress_at"):
            idle_since = time.time()

        drift = None
        if status.get("running"):
            if not status.get("accessibility_alive"):
                drift = "无障碍服务掉线，采集不会继续"
            elif status.get("phase_key") == "IDLE" and (status.get("keywords_pending") or 0) > 0:
                pass
            elif status.get("foreground") is False and time.time() - idle_since > 45:
                drift = "前台不是小红书超过 45 秒，有人在抢屏幕"
            elif (status.get("stuck_beats") or 0) >= STUCK_BEATS_LIMIT:
                drift = f"连续 {status.get('stuck_beats')} 拍没有进展"
            else:
                budget = PHASE_BUDGET.get(status.get("phase_key"), DEFAULT_BUDGET)
                stalled = time.time() - idle_since
                if stalled > budget and not status.get("paused"):
                    drift = f"阶段 {status.get('phase_key')} 停滞 {int(stalled)}s（阈值 {budget}s）"
            if drift is None and status.get("last_error"):
                drift = "设备端报错：" + status["last_error"]

        if drift:
            if recoveries < auto_recover:
                recoveries += 1
                print(f"[{clock()}] 偏离：{drift}；自动恢复 {recoveries}/{auto_recover}")
                recover_sequence(device, drift)
                idle_since = time.time()
                last_key = None
                time.sleep(interval * 2)
                continue
            return handle_drift(device, drift, status, 0, recoveries)

        if status.get("running") and not status.get("paused"):
            line = (
                f"[{clock()}] {status.get('phase')} | {status.get('keyword') or '-'} | "
                f"笔记 {status.get('notes_done')}/{status.get('notes_target')} | "
                f"评论 {status.get('comments_collected')} | 卡拍 {status.get('stuck_beats')}"
            )
            print(line)
        elif status.get("paused"):
            print(f"[{clock()}] 已暂停：{status.get('last_error') or ''}")
        else:
            print(f"[{clock()}] 未运行（{status.get('phase')}）")

        time.sleep(interval)


def recover_sequence(device, reason):
    """自动恢复：先 resume，再 retry，最后 skip-note；每步都留痕。"""
    try:
        api_json("/resume", timeout=3)
    except Exception:
        pass
    time.sleep(2)
    try:
        api_json("/retry", timeout=3)
    except Exception:
        pass
    time.sleep(3)
    try:
        api_json("/skip-note", timeout=3)
    except Exception:
        pass


def handle_drift(device, reason, status, auto_recover, recoveries):
    print(f"\n[{clock()}] ⚠ 采集偏离：{reason}")
    try:
        api_json("/pause", timeout=3)
        print("  已发送 /pause，设备停住不再点页面")
    except Exception as exc:
        print(f"  /pause 失败：{exc}")
    folder, saved = capture_evidence(device, reason, status)
    print(f"  证据包：{folder}")
    if saved.get("shot"):
        print(f"    截图   {saved['shot']}")
    print(f"    节点树 {folder / 'screen.txt'}")
    print(f"    状态   {folder / 'status.json'}")
    if status:
        logs = (status.get("logs") or [])[-6:]
        for line in logs:
            print("  日志 " + line)
    print("\n下一步可选：")
    print("  py monitor.py screen             # 看当前节点树，确认卡在哪个页面")
    print("  py monitor.py shot               # 再截一张图（看不清文字时直接看 PNG）")
    print("  py monitor.py resume             # 页面其实没问题，继续")
    print("  py monitor.py retry              # 用深链重开当前关键词的结果页")
    print("  py monitor.py skip-note          # 丢掉这篇笔记，回结果列表")
    print("  py monitor.py next-keyword       # 这个词不采了，换下一个")
    return 2


# ---------------------------------------------------------------- 命令


def cmd_doctor(args):
    ok = True
    rows = devices()
    print(f"adb 设备：{rows or '无'}")
    if not any(d == args.device for d, _ in rows):
        print(f"  !! {args.device} 不在线")
        ok = False
    try:
        forward(args.device)
        health = api_json("/health", timeout=3)
        print(f"控制口 127.0.0.1:{LOCAL_PORT} → 设备 {REMOTE_PORT}：{health}")
        if not health.get("accessibility_alive"):
            print("  !! 无障碍服务未连接：手机设置里给「小红书采集」打开无障碍")
            ok = False
    except Exception as exc:
        print(f"  !! 控制口不通：{exc}")
        ok = False
    busy = peer_running()
    print(f"同屏其它采集器：{busy or '无'}")
    if busy:
        print("  !! 先停掉它们再开小红书采集，否则会互相点错页面")
    scrcpy_path = shutil.which("scrcpy")
    print(f"scrcpy：{scrcpy_path or '未安装（winget install Genymobile.scrcpy）'}")
    return 0 if ok else 1


def cmd_start(args):
    ensure_device(args.device)
    forward(args.device)
    busy = peer_running()
    if busy and not args.force:
        print(f"同屏其它采集器在跑：{busy}；确认要抢屏就加 --force")
        return 1
    params = {
        "notes_per_keyword": str(args.notes),
        "comments_per_note": str(args.comments),
        "open_comments": "1" if args.open else "0",
        "expand_replies": "1" if args.expand else "0",
        "list_max_screens": str(args.list_screens),
        "comment_max_screens": str(args.comment_screens),
        "start_paused": "1" if args.paused else "0",
    }
    if args.keyword:
        params["keyword"] = args.keyword
    if args.sort:
        params["sort_by"] = args.sort
    if args.force:
        params["force"] = "1"
    if args.fresh:
        params["fresh"] = "1"
    result = api_json("/start", params, timeout=8)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result.get("ok") else 1


def cmd_simple(args, path, params=None):
    ensure_device(args.device)
    forward(args.device)
    result = api_json(path, params, timeout=8)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result.get("ok", True) else 1


def cmd_status(args):
    ensure_device(args.device)
    forward(args.device)
    status = api_json("/status", timeout=5)
    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=1))
        return 0
    show_status(status)
    return 0


def cmd_screen(args):
    ensure_device(args.device)
    forward(args.device)
    dump = api_json("/screen", timeout=10)
    if args.json:
        print(json.dumps(dump, ensure_ascii=False, indent=1))
        return 0
    print(
        "页面：comments={comments} search_result={search} note_detail={note} size={size}".format(
            comments=dump.get("comments"), search=dump.get("search_result"),
            note=dump.get("note_detail"), size=dump.get("size")
        )
    )
    text = pretty_screen(dump)
    print(text[:6000])
    return 0


def cmd_shot(args):
    ensure_device(args.device)
    target = Path(args.out) if args.out else EVIDENCE_DIR / now_stamp() / "shot.png"
    path = screenshot(args.device, target)
    print(str(path))
    return 0


def cmd_tail(args):
    ensure_device(args.device)
    forward(args.device)
    print(api(f"/tail?n={args.n}", timeout=5))
    return 0


def cmd_knobs(args):
    ensure_device(args.device)
    forward(args.device)
    if args.set:
        print(api("/knobs", body="\n".join(args.set), timeout=5))
    else:
        print(json.dumps(api_json("/knobs", timeout=5), ensure_ascii=False, indent=1))
    return 0


def cmd_seeds(args):
    ensure_device(args.device)
    forward(args.device)
    print(api("/seeds", body="\n".join(args.keyword), timeout=5))
    return 0


def cmd_scrcpy(args):
    ensure_device(args.device)
    exe = shutil.which("scrcpy")
    if not exe:
        print("没有找到 scrcpy。Windows 安装：winget install Genymobile.scrcpy")
        print("装好后重跑：py monitor.py scrcpy")
        return 1
    cmd = [
        exe, "-s", args.device,
        "--no-control",          # 只看不点，避免误触打乱采集
        "--no-audio",
        "--max-size", str(args.max_size),
        "--window-title", f"小红书采集 {args.device}",
    ]
    if args.record:
        Path(args.record).parent.mkdir(parents=True, exist_ok=True)
        cmd += ["--record", args.record]
    print("启动：" + " ".join(cmd))
    print("提示：不要加 --turn-screen-off，黑屏会让页面渲染和截图都变慢。")
    return subprocess.call(cmd)


def cmd_pull(args):
    ensure_device(args.device)
    dest = Path(args.dest) if args.dest else OUTPUT_DIR / now_stamp()
    dest.mkdir(parents=True, exist_ok=True)
    out = subprocess.run(["adb", "-s", args.device, "pull", REMOTE_DATA, str(dest)],
                         capture_output=True)
    print(out.stdout.decode("utf-8", "replace").strip())
    if out.returncode != 0:
        print(out.stderr.decode("utf-8", "replace").strip())
        return 1
    return 0


def cmd_evidence(args):
    ensure_device(args.device)
    forward(args.device)
    folder, _ = capture_evidence(args.device, args.reason, None)
    print(str(folder))
    return 0


# ---------------------------------------------------------------- 浏览器控制台

CONSOLE_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>小红书采集控制台</title>
<style>
:root{--bg:#101216;--panel:#181b21;--line:#262a33;--fg:#e8eaed;--muted:#8b93a1;--acc:#ff2e4d;--ok:#31c48d}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 "Segoe UI","Microsoft YaHei",sans-serif}
header{display:flex;align-items:center;gap:12px;padding:12px 18px;border-bottom:1px solid var(--line);position:sticky;top:0;background:rgba(16,18,22,.96);z-index:9}
h1{font-size:16px;margin:0;font-weight:600;white-space:nowrap}
.dot{width:9px;height:9px;border-radius:50%;background:#666;flex:none}
.dot.on{background:var(--ok);box-shadow:0 0 8px var(--ok)}
.dot.off{background:var(--acc)}
.muted{color:var(--muted);font-size:12px}
.actions{margin-left:auto;display:flex;gap:8px;flex-wrap:wrap}
button{background:#242833;color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:6px 12px;font-size:13px;cursor:pointer}
button:hover{border-color:#3a4150;background:#2b303c}
button.danger{border-color:#5a1f28;color:#ff8a9b}
button.danger:hover{background:#3a1a20}
main{padding:16px 18px 28px;display:grid;grid-template-columns:minmax(0,1fr) 360px;gap:16px;align-items:start}
.stats{display:grid;grid-template-columns:repeat(4,minmax(120px,1fr));gap:10px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:10px 12px;min-width:0}
.card .k{font-size:11px;color:var(--muted);letter-spacing:.04em}
.card .v{font-size:17px;margin-top:3px;font-weight:600;word-break:break-all}
.card.wide{grid-column:span 2}
.card.err .v{color:#ff8a9b;font-size:13px;font-weight:400}
.side{display:flex;flex-direction:column;gap:10px;position:sticky;top:76px}
.shotwrap{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:8px}
#shot{width:100%;display:block;border-radius:4px;background:#000;min-height:160px}
.logbox{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:10px 12px;margin-top:10px}
.logbox h2{font-size:12px;color:var(--muted);margin:0 0 6px;font-weight:500}
pre{margin:0;white-space:pre-wrap;word-break:break-all;font:12px/1.5 Consolas,monospace;color:#c8ceda;max-height:240px;overflow:auto}
#flash{position:fixed;left:50%;transform:translateX(-50%);bottom:18px;background:#242833;border:1px solid var(--line);border-radius:6px;padding:8px 14px;font-size:12px;opacity:0;transition:opacity .2s;pointer-events:none;z-index:20;max-width:80vw}
#flash.show{opacity:1}
section.data{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.15fr);gap:16px;padding:0 18px 28px;align-items:start}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:10px 12px;min-width:0}
.panelhead{display:flex;align-items:center;gap:10px;margin-bottom:8px}
.panelhead h2{font-size:13px;margin:0;font-weight:600;white-space:nowrap}
.panelhead input{margin-left:auto;background:#14171d;border:1px solid var(--line);color:var(--fg);border-radius:5px;padding:4px 8px;font-size:12px;width:150px}
.tablewrap{max-height:380px;overflow:auto;border:1px solid var(--line);border-radius:6px}
table{width:100%;border-collapse:collapse;font-size:12px}
th{position:sticky;top:0;background:#1d212a;color:var(--muted);text-align:left;font-weight:500;padding:6px 8px;white-space:nowrap;z-index:1}
td{padding:6px 8px;border-top:1px solid var(--line);vertical-align:top;word-break:break-all}
tbody tr{cursor:pointer}
tbody tr:hover{background:#1e222a}
tbody tr.sel{background:#2a2030;box-shadow:inset 2px 0 0 var(--acc)}
.tag{font-size:11px;padding:1px 6px;border-radius:999px;border:1px solid var(--line);white-space:nowrap}
.tag.ok{color:var(--ok);border-color:#1f5c46}
.tag.bad{color:#f5a623;border-color:#5c451c}
.notedetail{font-size:12px;line-height:1.5;max-height:110px;overflow:auto;white-space:pre-wrap;margin:0 0 8px;color:#c8ceda}
.lv2{padding-left:16px;color:#a8b0bd}
@media (max-width:1000px){main{grid-template-columns:1fr}.stats{grid-template-columns:repeat(2,1fr)}.side{position:static}section.data{grid-template-columns:1fr}}
</style>
</head>
<body>
<header>
  <h1>小红书采集控制台</h1>
  <span id="conn" class="dot"></span>
  <span class="muted" id="connText">连接中</span>
  <span class="muted" id="clock"></span>
  <div class="actions">
    <button onclick="act('pause')">暂停</button>
    <button onclick="act('resume')">继续</button>
    <button onclick="act('retry')">重开当前词</button>
    <button onclick="act('skip-note')">跳过本笔记</button>
    <button onclick="act('next-keyword')">下一个词</button>
    <button class="danger" onclick="act('stop')">停止采集</button>
  </div>
</header>
<main>
  <div>
    <div class="stats">
      <div class="card"><div class="k">当前阶段</div><div class="v" id="phase">-</div></div>
      <div class="card"><div class="k">关键词</div><div class="v" id="keyword">-</div></div>
      <div class="card"><div class="k">笔记</div><div class="v" id="notes">-</div></div>
      <div class="card"><div class="k">评论</div><div class="v" id="comments">-</div></div>
      <div class="card"><div class="k">展开回复</div><div class="v" id="expanded">-</div></div>
      <div class="card"><div class="k">卡拍</div><div class="v" id="stuck">-</div></div>
      <div class="card"><div class="k">关键词进度</div><div class="v" id="keywords">-</div></div>
      <div class="card"><div class="k">运行状态</div><div class="v" id="runstate">-</div></div>
      <div class="card wide"><div class="k">当前笔记</div><div class="v" id="title">-</div></div>
      <div class="card wide"><div class="k">会话</div><div class="v" id="session" style="font-size:13px;font-weight:400">-</div></div>
      <div class="card wide err"><div class="k">最近错误</div><div class="v" id="error">无</div></div>
    </div>
    <div class="logbox"><h2>设备端最近日志</h2><pre id="log">-</pre></div>
  </div>
  <div class="side">
    <div class="shotwrap">
      <img id="shot" alt="设备截图">
      <div class="muted" id="shotAt" style="margin-top:6px">截图加载中</div>
    </div>
  </div>
</main>
<section class="data">
  <div class="panel">
    <div class="panelhead"><h2>已采笔记</h2><span class="muted" id="noteCount"></span><input id="noteFilter" placeholder="筛选标题/作者"></div>
    <div class="tablewrap" id="notesWrap">
      <table>
        <thead><tr><th>关键词</th><th>标题</th><th>作者</th><th>赞</th><th>评论</th><th>状态</th></tr></thead>
        <tbody id="notesBody"></tbody>
      </table>
    </div>
  </div>
  <div class="panel">
    <div class="panelhead"><h2>评论</h2><span class="muted" id="commentCount"></span><input id="commentFilter" placeholder="筛选作者/内容"></div>
    <div class="notedetail" id="noteDetail">点左边一篇笔记，看它采到的正文和评论</div>
    <div class="tablewrap" id="commentsWrap">
      <table>
        <thead><tr><th>层</th><th>作者</th><th>内容</th><th>时间/地区</th><th>赞</th></tr></thead>
        <tbody id="commentsBody"></tbody>
      </table>
    </div>
  </div>
</section>
<div id="flash"></div>
<script>
const $=id=>document.getElementById(id);
function flash(msg){const el=$("flash");el.textContent=msg;el.classList.add("show");clearTimeout(window._ft);window._ft=setTimeout(()=>el.classList.remove("show"),3000);}
async function getJson(url){const r=await fetch(url,{cache:"no-store"});if(!r.ok)throw new Error("HTTP "+r.status);return r.json();}
function pair(a,b){return (a==null?"-":a)+" / "+(b==null?"-":b);}
var currentSession="", notesCache=[], commentsCache=[], selectedNote="", notesSig="";
async function tickStatus(){
  try{
    const s=await getJson("/api/status");
    if(s.ok===false&&s.error)throw new Error(s.error);
    $("conn").className="dot on";$("connText").textContent="已连接";
    if(s.session)currentSession=s.session;
    $("phase").textContent=(s.phase||"-")+(s.phase_key?" · "+s.phase_key:"");
    $("keyword").textContent=s.keyword||"-";
    $("notes").textContent=pair(s.notes_done,s.notes_target);
    $("comments").textContent=pair(s.comments_collected,s.comments_expected||null);
    $("expanded").textContent=s.replies_expanded==null?"-":s.replies_expanded;
    $("stuck").textContent=s.stuck_beats==null?"-":s.stuck_beats;
    $("keywords").textContent=pair(s.keywords_done,s.keywords_pending);
    $("runstate").textContent=s.running?(s.paused?"已暂停":"运行中"):"未运行";
    $("title").textContent=s.note_title||"-";
    $("session").textContent=s.session||"-";
    $("error").textContent=s.last_error||"无";
  }catch(e){
    $("conn").className="dot off";$("connText").textContent="未连接";
    $("error").textContent=String(e.message||e);
  }
}
async function tickLog(){
  try{
    const r=await getJson("/api/log");
    const el=$("log");
    const nearBottom=el.scrollTop+el.clientHeight>=el.scrollHeight-40;
    el.textContent=r.text||"";
    if(nearBottom)el.scrollTop=el.scrollHeight;
  }catch(e){}
}
function tickShot(){
  $("shot").src="/api/shot?ts="+Date.now();
  $("shotAt").textContent="截图 "+new Date().toLocaleTimeString();
}
async function act(cmd){
  if(cmd==="stop"&&!confirm("确定停止采集？"))return;
  try{
    const r=await fetch("/api/action?cmd="+cmd,{method:"POST",cache:"no-store"});
    const t=await r.text();
    flash(cmd+"："+t.slice(0,120));
  }catch(e){flash(cmd+" 失败："+e.message);}
  tickStatus();
}
function renderNotes(){
  const kw=($("noteFilter").value||"").trim().toLowerCase();
  const rows=notesCache.filter(n=>!kw||((n.title||"")+(n.author||"")+(n.note_key||"")).toLowerCase().includes(kw));
  $("noteCount").textContent=rows.length+"/"+notesCache.length;
  const body=$("notesBody"),wrap=$("notesWrap"),st=wrap.scrollTop;
  body.textContent="";
  rows.forEach(n=>{
    const tr=document.createElement("tr");
    if(n.note_key===selectedNote)tr.className="sel";
    tr.onclick=()=>{selectedNote=n.note_key;renderNotes();loadComments();};
    [n.keyword||"",n.title||n.note_key||"",n.author||"",n.likes||"",(n.comments_collected||0)+"/"+(n.comments_expected||n.comment_total_shown||"-")]
      .forEach(v=>{const td=document.createElement("td");td.textContent=v;tr.appendChild(td);});
    const td=document.createElement("td"),tag=document.createElement("span");
    tag.className="tag "+(n.complete?"ok":"bad");
    tag.textContent=n.complete?"完整":(n.reason||"未完整");
    td.appendChild(tag);tr.appendChild(td);
    body.appendChild(tr);
  });
  wrap.scrollTop=st;
}
function renderComments(){
  const kw=($("commentFilter").value||"").trim().toLowerCase();
  const rows=commentsCache.filter(c=>!kw||((c.author||"")+(c.content||"")).toLowerCase().includes(kw));
  $("commentCount").textContent=rows.length+"/"+commentsCache.length;
  const body=$("commentsBody"),wrap=$("commentsWrap"),st=wrap.scrollTop;
  body.textContent="";
  rows.forEach(c=>{
    const tr=document.createElement("tr"),lv=String(c.level||"1");
    const cells=[lv==="2"?"L2":"L1",c.author||"",c.content||"",c.meta||"",c.like||""];
    cells.forEach((v,i)=>{const td=document.createElement("td");td.textContent=v;if(i===2&&lv==="2")td.className="lv2";tr.appendChild(td);});
    body.appendChild(tr);
  });
  wrap.scrollTop=st;
}
async function loadComments(){
  if(!selectedNote||!currentSession)return;
  try{
    const r=await getJson("/api/comments?session="+encodeURIComponent(currentSession)+"&note="+encodeURIComponent(selectedNote));
    commentsCache=r.comments||[];
    const n=notesCache.find(x=>x.note_key===selectedNote);
    $("noteDetail").textContent=n?(n.title||"")+"\n"+(n.body||"(正文为空)")+"\n赞 "+(n.likes||"-")+" · 收藏 "+(n.collects||"-")+" · 评论屏 "+(n.comment_screens||"-")+" · 展开回复 "+(n.replies_expanded||"-"):"";
    renderComments();
  }catch(e){}
}
async function tickData(){
  if(!currentSession)return;
  try{
    const r=await getJson("/api/notes?session="+encodeURIComponent(currentSession));
    const sig=JSON.stringify(r.notes||[]);
    if(sig!==notesSig){notesSig=sig;notesCache=r.notes||[];renderNotes();}
    if(selectedNote)await loadComments();
  }catch(e){}
}
$("noteFilter").oninput=()=>renderNotes();
$("commentFilter").oninput=()=>renderComments();
tickStatus();tickLog();tickShot();tickData();
setInterval(tickStatus,2000);
setInterval(tickLog,5000);
setInterval(tickShot,3000);
setInterval(tickData,6000);
setInterval(()=>{$("clock").textContent=new Date().toLocaleTimeString();},1000);
</script>
</body>
</html>"""

SHOT_CACHE = {"ts": 0.0, "data": b""}
SHOT_LOCK = threading.Lock()


def read_remote_jsonl(device, rel_path):
    """读设备上的 jsonl。文件还不存在（刚开会话）时返回空列表。"""
    try:
        raw = adb(["exec-out", "cat", f"{REMOTE_DATA}/{rel_path}"], device, timeout=25)
    except Exception:
        return []
    rows = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def cmd_console(args):
    ensure_device(args.device)
    forward(args.device)
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *ignored):
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            try:
                if path in ("/", "/index.html"):
                    self._send(200, CONSOLE_HTML, "text/html; charset=utf-8")
                elif path == "/api/status":
                    status = api_json("/status", timeout=5)
                    self._send(200, json.dumps(status, ensure_ascii=False))
                elif path == "/api/log":
                    self._send(200, json.dumps(
                        {"ok": True, "text": api("/tail?n=120", timeout=5)}, ensure_ascii=False))
                elif path in ("/api/notes", "/api/comments"):
                    q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                    session = q.get("session", [""])[0]
                    if not session:
                        session = api_json("/status", timeout=4).get("session") or ""
                    session = "".join(ch for ch in session if ch.isalnum() or ch in "_-")
                    if path == "/api/notes":
                        rows = read_remote_jsonl(args.device, f"notes_{session}.jsonl")
                        self._send(200, json.dumps(
                            {"ok": True, "session": session, "notes": rows}, ensure_ascii=False))
                    else:
                        note = q.get("note", [""])[0]
                        rows = read_remote_jsonl(args.device, f"comments_{session}.jsonl")
                        if note:
                            rows = [r for r in rows if r.get("note_key") == note]
                        self._send(200, json.dumps(
                            {"ok": True, "session": session, "comments": rows}, ensure_ascii=False))
                elif path == "/api/shot":
                    with SHOT_LOCK:
                        if time.time() - SHOT_CACHE["ts"] > 2:
                            SHOT_CACHE["data"] = adb(
                                ["exec-out", "screencap", "-p"], args.device, timeout=25, binary=True)
                            SHOT_CACHE["ts"] = time.time()
                        data = SHOT_CACHE["data"]
                    self._send(200, data, "image/png")
                else:
                    self._send(404, b"not found", "text/plain; charset=utf-8")
            except Exception as exc:
                self._send(502, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))

        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/api/action":
                self._send(404, "{}")
                return
            cmd = urllib.parse.parse_qs(parsed.query).get("cmd", [""])[0]
            if cmd not in ("pause", "resume", "retry", "skip-note", "next-keyword", "stop"):
                self._send(400, json.dumps({"ok": False, "error": "未知动作 " + cmd}, ensure_ascii=False))
                return
            try:
                self._send(200, api("/" + cmd, timeout=10))
            except Exception as exc:
                self._send(502, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))

    url = f"http://127.0.0.1:{args.port}/"
    print(f"控制台已启动：{url}")
    print("  页面每 2 秒刷状态、3 秒刷截图；按钮直接下发到设备控制口。Ctrl-C 停止。")
    if args.open:
        threading.Timer(0.8, lambda: __import__("webbrowser").open(url)).start()
    try:
        ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()
    except KeyboardInterrupt:
        print("\n控制台已关闭")
    return 0


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--device", default=DEVICE_DEFAULT, help=f"adb 序列号，默认 {DEVICE_DEFAULT}")

    parser = argparse.ArgumentParser(description="小红书采集监控/控制台", parents=[common])
    sub = parser.add_subparsers(dest="cmd", required=True)

    def sp(name, **kwargs):
        return sub.add_parser(name, parents=[common], **kwargs)

    p = sp("doctor", help="设备/端口/无障碍/scrcpy 体检")
    p.set_defaults(func=cmd_doctor)

    p = sp("start", help="开始采集")
    p.add_argument("--keyword", help="关键词，多个用 | 分隔；不填就用 seeds.txt")
    p.add_argument("--notes", type=int, default=20, help="每词最多几篇（默认 20）")
    p.add_argument("--comments", type=int, default=100, help="每篇最多几条评论（默认 100）")
    p.add_argument("--list-screens", type=int, default=12, dest="list_screens")
    p.add_argument("--comment-screens", type=int, default=20, dest="comment_screens")
    p.add_argument("--sort", help="结果页排序：综合/最新/真实测评")
    p.add_argument("--open", action="store_true", default=True, help="进评论区（默认开）")
    p.add_argument("--no-open", action="store_false", dest="open", help="只采正文")
    p.add_argument("--expand", action="store_true", default=True, help="展开二级回复（默认开）")
    p.add_argument("--no-expand", action="store_false", dest="expand")
    p.add_argument("--paused", action="store_true", help="先暂停启动")
    p.add_argument("--fresh", action="store_true", help="忽略历史 seeds，只跑本次关键词")
    p.add_argument("--force", action="store_true", help="即使同屏有别的采集器也开")
    p.set_defaults(func=cmd_start)

    p = sp("console", help="浏览器控制台：状态、截图、暂停/停止按钮")
    p.add_argument("--port", type=int, default=18880)
    p.add_argument("--open", action="store_true", default=True, dest="open", help="启动后自动开浏览器")
    p.add_argument("--no-open", action="store_false", dest="open")
    p.set_defaults(func=cmd_console)

    p = sp("status", help="状态快照")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status)

    p = sp("screen", help="当前页节点树（文字识别不出来时看这个）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_screen)

    p = sp("shot", help="截一张当前屏幕")
    p.add_argument("--out")
    p.set_defaults(func=cmd_shot)

    p = sp("tail", help="设备端最近日志")
    p.add_argument("-n", type=int, default=60)
    p.set_defaults(func=cmd_tail)

    p = sp("knobs", help="读/写采集旋钮")
    p.add_argument("--set", nargs="*", help="key=value，可多个")
    p.set_defaults(func=cmd_knobs)

    p = sp("seeds", help="写种子关键词")
    p.add_argument("keyword", nargs="+")
    p.set_defaults(func=cmd_seeds)

    for name, path, helper in (
        ("stop", "/stop", "停止采集"),
        ("pause", "/pause", "暂停"),
        ("resume", "/resume", "继续"),
        ("retry", "/retry", "深链重开当前关键词"),
        ("skip-note", "/skip-note", "跳过当前笔记"),
        ("next-keyword", "/next-keyword", "换下一个关键词"),
    ):
        p = sp(name, help=helper)
        p.set_defaults(func=lambda a, _p=path: cmd_simple(a, _p))

    p = sp("watch", help="持续监控，偏离时暂停并取证")
    p.add_argument("--interval", type=float, default=5.0)
    p.add_argument("--auto-recover", type=int, default=0, dest="auto_recover",
                   help="偏离时自动 resume/retry/skip-note 的次数，默认 0 即立刻停下等人")
    p.add_argument("--duration", type=int, default=0, help="最多监控多少秒，0 表示不限")
    p.set_defaults(func=lambda a: watch(a.device, a.interval, a.auto_recover, a.duration))

    p = sp("scrcpy", help="实时监看窗口（只读，不控屏）")
    p.add_argument("--max-size", type=int, default=720, dest="max_size")
    p.add_argument("--record", help="同时录屏到 mp4")
    p.set_defaults(func=cmd_scrcpy)

    p = sp("pull", help="把设备上的 jsonl 拉回本地")
    p.add_argument("--dest")
    p.set_defaults(func=cmd_pull)

    p = sp("evidence", help="立刻打一个证据包")
    p.add_argument("--reason", default="手动取证")
    p.set_defaults(func=cmd_evidence)
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    try:
        return args.func(args)
    except KeyboardInterrupt:
        print("\n已退出监控")
        return 130
    except Exception as exc:
        print(f"失败：{exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())

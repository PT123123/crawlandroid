"""PC 侧守护：保持 adb 转发可用，并把爬虫进度定期打到日志。

为什么需要它：
    PC 上的 adb server 会**自己退出**（不是被杀的）。daemon 一死，
    `adb forward` 全部失效，报 `WinError 10061 目标计算机积极拒绝` ——
    这和「手机掉线 / 应用崩溃」在表面上**完全一样**，极容易误判。

用法：
    python keepalive.py            # 一直守护
    python keepalive.py 1800       # 守护 1800 秒
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# ── 改成你自己的 ────────────────────────────────────────────────
SERIAL = "<你的设备序列号>"        # adb devices 里那一列
PORT = 8777
# ───────────────────────────────────────────────────────────────

LOGFILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "keepalive.log")


def emit(line):
    """同时写 stdout 和文件 —— 后台跑时 stdout 常被缓冲/丢弃，文件才可靠"""
    print(line, flush=True)
    try:
        with open(LOGFILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def sh(*args):
    return subprocess.run(["adb", *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace").stdout


def ts():
    return time.strftime("%H:%M:%S")


def status():
    try:
        return json.loads(urllib.request.urlopen(
            f"http://127.0.0.1:{PORT}/status", timeout=6).read().decode())
    except Exception:
        return None


def heal():
    """分层确认 + 重建：设备在不在 → 转发在不在 → 端口通不通"""
    if status():
        return True
    if SERIAL not in sh("devices"):
        emit(f"{ts()} 设备不在线，wait-for-device…")
        sh("wait-for-device")
    out = sh("-s", SERIAL, "forward", f"tcp:{PORT}", f"tcp:{PORT}").strip()
    time.sleep(0.6)
    ok = status() is not None
    emit(f"{ts()} 重建转发 -> {out or '(无输出)'}  可用={ok}")
    return ok


def main():
    deadline = time.time() + (int(sys.argv[1]) if len(sys.argv) > 1 else 3600)
    last = None
    while time.time() < deadline:
        d = status()
        if d is None:
            heal()
        else:
            cur = (d.get("phase"), d.get("side"), d.get("collected"), d.get("running"))
            if cur != last:
                last = cur
                emit(f"{ts()} {cur[1]:4} {cur[0]:12} 已处理={cur[2]:4} running={cur[3]}")
            if not d.get("running") and d.get("phase") in ("已完成", "已停止"):
                emit(f"{ts()} 已结束：{d.get('phase')}")
                break
        time.sleep(4)
    emit("守护结束")


if __name__ == "__main__":
    main()

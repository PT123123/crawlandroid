"""美团 H5「全部订单」采集 —— 第 1 档（真 OS 输入）+ 截屏 OCR 路线。

和 mt_h5.py（第 2 档：CDP + 页面内 fetch）互补。这一条**不建任何自动化协议
连接**：没有调试端口、没有 CDP WebSocket、没有页面注入，全程只做三件事：

    1. 枚举找到订单页所在的后台窗口（window_list，**不激活、不抢前台**）；
    2. 光标移过去发真实滚轮（Win10+ 悬停滚动会把滚轮投递给背景窗口），
       滚完光标归位；
    3. 进程内截屏（ImageGrab）+ 本地 OCR 识别订单卡片（rapidocr，纯离线）。

服务端视角这就是你本人在刷订单列表。每屏一个 tier1 `sequence` 调用
（滚动→缓止→截屏），OCR 在线程里和两屏之间的停顿重叠跑。

控制台联动（console.py / console.html 的「H5 截图 OCR」面板）：
- 每屏心跳写 data/work/h5-ocr/run.json（pid/屏数/已识别单数/翻到日期），
  面板读它显示实时进度和 启动/停止 按钮；
- 停止就是杀进程 —— 现场是 append-only 的 ocr-screens.jsonl，杀了不丢东西，
  `mt_h5_ocr.py reparse` 能把已滚过的屏免费重解析成订单。

代价与边界（诚实的部分）：
- 跑动中这台电脑被脚本占用（真鼠标会被挪过去发滚轮），F12 可打断 tier1
  正在执行的单步动作，Ctrl+C 结束整个采集。
- 只能拿到**列表页肉眼可见**的字段（店名/状态/总价/下单时间/商品摘要），
  拿不到 order_no、poiId 这类 DOM 数据 —— 那是第 2 档 mt_h5.py 的活。
- 下单时间精确到分钟（列表页不显示秒），落盘秒位补 00 并带
  time_precision:"minute" 标记。
- 页面里点哪个分类标签（全部/外卖/团购…）就采哪个 —— 分类切换由你手动点，
  脚本只负责滚动和识别，不做任何导航自动化。

用法（先把 Edge 开到 i.meituan.com/mttouch/page/order 并登录，停在该标签页）：

    python code/mt_h5_ocr.py check              # 找窗口→截一屏→OCR→看解析效果（联调入口）
    python code/mt_h5_ocr.py run                # 滚回顶部，逐屏采集直到「没有更多」
    python code/mt_h5_ocr.py run --no-top       # 从当前滚动位置继续（配合重跑/续采）
    python code/mt_h5_ocr.py run --until 2026-01-01 --max-screens 40
    python code/mt_h5_ocr.py reparse            # 对已存 OCR 原始行离线重跑解析（不碰屏幕）
    python code/mt_h5_ocr.py health             # tier1 自检（急停键 / DPI / 屏幕）

rapidocr 装在 crawlbase 的 venv 里；用别的 python 启动本脚本时会自动切到
venv python 重跑自己。OCR 原始行逐屏落 data/work/h5-ocr/ocr-screens.jsonl，
解析有 bug 时改 parse_rows() 再跑 reparse，不用重新滚动一遍。
"""

from __future__ import annotations

import datetime
import json
import os
import random
import re
import subprocess
import sys
import threading
import time

CRAWBASE_HOME = os.environ.get("CRAWBASE_HOME") or os.path.join(
    os.path.expanduser("~"), "Desktop", "crawlbase")
TIER1_CLI = os.path.join(CRAWBASE_HOME, "tier1_os_sim", "cli.py")
PY = next((p for p in (os.path.join(CRAWBASE_HOME, ".venv", "Scripts", "python.exe"),
                       os.path.join(CRAWBASE_HOME, ".venv", "bin", "python"))
           if os.path.isfile(p)), sys.executable)

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, '..', 'data')
WORK = os.path.join(DATA, "work", "h5-ocr")
SHOTS = os.path.join(WORK, "shots")
RUNSTATE = os.path.join(WORK, "run.json")       # 心跳：console 面板读这里

#: 滚轮一格在 Chromium 里大约滚动的像素（不同 DPI/缩放有出入，只影响步长估计）
WHEEL_PX = 110

#: 订单卡片「店名行」右端的可能状态词 —— 同时也是分卡片的锚点
STATUS_KWS = (
    "待付款", "待分享", "待发货", "待收货", "待评价", "待使用", "待核销", "待提货",
    "待自提", "配送中", "骑手配送中", "商家已接单", "已送达", "制作中", "拼团中",
    "已完成", "已取消", "已关闭", "已过期", "已退款", "退款中", "退款成功", "售后中",
    "交易关闭", "订单已取消", "订单完成", "交易成功", "已发货",
)

#: 卡片底部可能出现的按钮词 —— 只会污染摘要，见到就丢
BUTTON_WORDS = {
    "再来一单", "再去拼一单", "去评价", "去支付", "去使用", "去查看", "查看",
    "删除订单", "申请退款", "催单", "确认收货", "查评价", "开发票", "查看发票",
    "邀请返奖", "去晒单", "评论", "晒单", "查看更多", "更多", "展开", "收起",
    "评价",
}

BOTTOM_RE = re.compile(r"没有更多|已经到底|到底了|全部加载|已经全部")

#: token 泄漏绊线：截图裁切不足时地址栏会漏进顶部几行。只看 y<80 的行，
#: 避免把页面正文里的普通 URL 误当地址栏。
LEAK_RE = re.compile(r"https?://|token=|userId=|userld=", re.I)

#: 金额行家族：外卖/团购「总价」、单车「骑行金额」、部分券卡「实付」（￥全角也见过）
MONEY_RE = re.compile(r"(?:总\s*价|骑行金额|实\s*付)[^0-9￥¥]{0,3}[￥¥]?\s*([\d,]+(?:\.\d+)?)")
#: 时间行家族：下单时间 / 单车开锁时间 / 到店预订时间
TIME_LABEL_RE = re.compile(r"(?:下\s*单|开\s*锁|预\s*订)\s*时\s*间")

TIME_RE = re.compile(
    r"(?:下\s*单|开\s*锁|预\s*订)\s*时\s*间[^0-9]{0,3}"
    r"(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})日?\s*(\d{1,2})[:：时](\d{2})分?")


def _enable_dpi_awareness() -> None:
    """截图坐标要和 tier1（per-monitor-v2）同一坐标系：物理像素、虚拟屏原点。
    必须在任何窗口/截屏调用之前设置。"""
    import ctypes
    try:
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _ensure_ocr_runtime() -> None:
    """rapidocr 在 crawlbase venv 里；用别的 python 启动时切过去重跑自己。"""
    try:
        import rapidocr  # noqa: F401
        return
    except ImportError:
        pass
    vpy = os.path.abspath(PY)
    if os.path.isfile(vpy) and os.path.normcase(vpy) != os.path.normcase(os.path.abspath(sys.executable)):
        os.execv(vpy, [vpy, os.path.abspath(__file__), *sys.argv[1:]])
    raise SystemExit("当前 python 没有 rapidocr：pip install rapidocr onnxruntime"
                     "（crawlbase venv 里已装好，直接 python code/mt_h5_ocr.py 即可）")


# --------------------------------------------------------------------------- #
# tier1 调用（信封契约与 mt_h5.py 调 tier2 完全一致，只是 tier=1）
# --------------------------------------------------------------------------- #

def call(action: str, params: dict | None = None, timeout: int = 120,
         artifacts_dir: str | None = None) -> dict:
    req = {"tier": 1, "action": action, "params": params or {}}
    if artifacts_dir:
        req["artifacts_dir"] = artifacts_dir
    p = subprocess.run([PY, TIER1_CLI, "--request", "-"], input=json.dumps(req),
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout)
    try:
        env = json.loads(p.stdout)
    except json.JSONDecodeError:
        raise RuntimeError("tier1 未返回 JSON (rc=%d): %s" % (p.returncode,
                             (p.stdout or p.stderr)[:400]))
    if not env.get("ok"):
        err = env.get("error", {})
        raise RuntimeError("%s 失败 [%s] %s | %s" % (action, err.get("code"),
                           err.get("message"), err.get("hint")))
    return env


def check_leak(rows: list[dict], shot: str) -> None:
    """截图顶部若出现地址栏内容（URL/token），说明 --ui-top 裁切不足 ——
    token 绝不允许落盘：当场删图并停止。换屏幕比例/缩放后这里就是最后防线。"""
    hit = [r for r in rows if r["y"] < 80 and LEAK_RE.search(r["joined"])]
    if hit:
        try:
            os.remove(shot)
        except OSError:
            pass
        raise SystemExit("截图顶部发现地址栏内容（%r…），已删除该图 —— "
                         "请加大 --ui-top（当前顶部裁切不足，多半是屏幕缩放变了）"
                         % hit[0]["joined"][:50])


def heartbeat(state: dict) -> None:
    """把进度写给控制台面板。原子写，坏一个文件不值得弄崩采集。"""
    try:
        tmp = RUNSTATE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(tmp, RUNSTATE)
    except (OSError, TypeError, ValueError):
        pass


def find_order_window(title: str, pid: int) -> dict:
    """挑出订单页所在的浏览器窗口；多个候选时报错让用户收窄 --title。"""
    if pid:
        return {"hwnd": pid, "pid": pid, "title": "pid=%d" % pid}
    wins = call("window_list", {"title_contains": title}, timeout=30)["data"]["windows"]
    if not wins:
        raise SystemExit("找不到标题含 %r 的窗口 —— 先在 Edge 里打开 i.meituan.com "
                         "订单页并停在该标签页；或用 --title 换个匹配词。" % title)
    if len(wins) > 1:
        lines = "\n".join("  pid=%s %r" % (w.get("pid"), w.get("title")) for w in wins)
        raise SystemExit("有 %d 个窗口都匹配 %r，关掉别的或指定 --pid：\n%s"
                         % (len(wins), title, lines))
    return wins[0]


class NotOrderPage(RuntimeError):
    """前台窗口不是订单页 —— 绝不向陌生窗口发滚轮，直接停。"""


def focus_rect(pid: int, needle: str = "") -> dict:
    """激活窗口并返回客户区矩形（支持多显示器，坐标可为负）。

    activated=False 或激活后标题不再含 needle（用户切了标签页/换了窗口）都
    视为失守 —— 滚轮是无差别的，打错窗口就是替别人刷页面。"""
    # Edge 多窗口共用一个进程 pid，只按 pid 找会命中 z 序里第一个 Edge 窗口
    # （可能是用户正在用的别的窗口）—— 必须标题+pid 双重匹配。
    d = call("window_focus", {"pid": int(pid), "title": needle, "settle_s": 0.08},
             timeout=60)["data"]
    if not d.get("activated"):
        raise NotOrderPage("窗口没能激活（可能被别的窗口占着前台）")
    if needle and needle not in (d.get("window") or {}).get("title", ""):
        raise NotOrderPage("前台窗口标题已不含 %r（标签页被切走了？）" % needle)
    return d["client_rect"]


def shot_region(rect: dict, ui_top: float) -> dict:
    """截图区域：客户区裁掉顶部 ui_top 像素 —— Edge 的标签栏/地址栏属于客户区，
    不裁会把地址栏里的 token 拍进盘（这个项目 token 从不落盘）。"""
    return dict(rect, top=rect["top"] + int(ui_top),
                height=rect["height"] - int(ui_top))


def bg_window(args) -> dict:
    """后台模式找窗口：只枚举，绝不激活（不打扰用户正在用的前台）。

    返回窗口 dict（pid/rect/title）。标题不含 needle / 被最小化 / 已关闭
    都视为失守 —— 滚轮虽是悬停投递，采错了窗口一样是骚扰。"""
    if args.pid:
        wins = [w for w in call("window_list", {}, timeout=30)["data"]["windows"]
                if w.get("pid") == args.pid]
    else:
        wins = call("window_list", {"title_contains": args.title},
                    timeout=30)["data"]["windows"]
    if not wins:
        raise NotOrderPage("窗口不见了或标题变了（不匹配 %r）" % args.title)
    w = wins[0]
    r = w.get("rect") or {}
    if r.get("left", 0) < -30000:
        raise NotOrderPage("窗口被最小化了")
    if args.title and args.title not in (w.get("title") or ""):
        raise NotOrderPage("窗口标题已不含 %r" % args.title)
    return w


def bg_region(rect: dict, ui_top: float) -> dict:
    """窗口矩形（含 DWM 阴影边）→ 内容截图区域：四周收 8px 阴影，
    顶部再裁掉浏览器标签栏+地址栏（ui_top）。"""
    return {"left": rect["left"] + 8, "top": rect["top"] + 8 + int(ui_top),
            "width": max(100, rect["width"] - 16),
            "height": max(100, rect["height"] - 16 - int(ui_top))}


def bg_region(rect: dict, ui_top: float) -> dict:
    """窗口矩形（含 DWM 阴影边）→ 内容截图区域：四周收 8px 阴影，
    顶部再裁掉浏览器标签栏+地址栏（ui_top）。"""
    return {"left": rect["left"] + 8, "top": rect["top"] + 8 + int(ui_top),
            "width": max(100, rect["width"] - 16),
            "height": max(100, rect["height"] - 16 - int(ui_top))}


def grab_region(region: dict) -> str:
    """进程内截屏：ImageGrab 直接按虚拟屏坐标裁。region 是物理像素（和
    tier1 的窗口坐标系一致）。比走 tier1 CLI 少一次子进程。"""
    from PIL import ImageGrab
    box = (region["left"], region["top"],
           region["left"] + region["width"], region["top"] + region["height"])
    img = ImageGrab.grab(bbox=box, all_screens=True)
    path = os.path.join(SHOTS, "screen_%d.png" % (time.time() * 1000))
    os.makedirs(SHOTS, exist_ok=True)
    img.save(path)
    return path


def focus_and_shot(pid: int, ui_top: float, needle: str = "") -> tuple[dict, str]:
    """激活窗口（带验证）→ 截屏。返回 (客户区 rect, png 路径)。"""
    rect = focus_rect(pid, needle)
    return rect, grab_region(shot_region(rect, ui_top))


def bg_wheel(w: dict, notches: int) -> None:
    """向后台 Edge 窗口投递滚轮消息：PostMessage WM_MOUSEWHEEL 直达窗口，
    不动光标、不抢焦点、不依赖「悬停滚动非活动窗口」设置。每格间隔 ~0.1s。"""
    import ctypes
    u = ctypes.windll.user32
    WM_MOUSEWHEEL = 0x020A
    rect = w["rect"]
    cx, cy = rect["left"] + rect["width"] // 2, rect["top"] + rect["height"] // 2
    delta = -120 if notches > 0 else 120          # 正=向下滚，负=向上滚
    for _ in range(max(1, abs(notches))):
        wp = (ctypes.c_short(delta).value & 0xFFFF) << 16
        lp = ((cy & 0xFFFF) << 16) | (cx & 0xFFFF)
        u.PostMessageW(w["hwnd"], WM_MOUSEWHEEL, wp, lp)
        time.sleep(0.1)


def calibrate_wheel(w: dict, ui_top: float, default: float = 476.0) -> float:
    """实测每格滚轮的真实像素：DPI/浏览器设置都会影响，拍脑袋会让步长
    变成几倍 —— 超滚一整屏就是整屏漏卡。滚 1 格量内容位移，取中位数。"""
    try:
        before = band_rows(ocr_lines(grab_region(bg_region(w["rect"], ui_top))))
        bg_wheel(w, 1)
        time.sleep(0.9)
        after = band_rows(ocr_lines(grab_region(bg_region(w["rect"], ui_top))))
        bmap: dict[str, list[float]] = {}
        for r in after:
            bmap.setdefault(r["joined"][:30], []).append(r["y"])
        shifts = []
        for r in before:
            for y2 in bmap.get(r["joined"][:30], []):
                d = y2 - r["y"]
                if 0 < d < 3000:
                    shifts.append(d)
        if not shifts:
            return default
        shifts.sort()
        px = shifts[len(shifts) // 2]
        print("滚轮标定：每格 %.0fpx" % px, file=sys.stderr)
        return px
    except Exception:
        return default


def scroll_shot(w: dict, ui_top: float, notches: int,
                settle: float = 0.7) -> str:
    """后台滚动 + 本地截图。窗口 dict 里带 hwnd/rect。"""
    bg_wheel(w, notches)
    time.sleep(settle)
    return grab_region(bg_region(w["rect"], ui_top))


# --------------------------------------------------------------------------- #
# OCR
# --------------------------------------------------------------------------- #

_ENGINE = None
_ENGINE_LOCK = threading.Lock()


def ocr_lines(png_path: str) -> list[dict]:
    """OCR 一张截图 → [{x, y, w, h, text, score}]，y 为行中心。"""
    global _ENGINE
    with _ENGINE_LOCK:
        if _ENGINE is None:
            import numpy as np
            from rapidocr import RapidOCR
            _ENGINE = (RapidOCR(), np)
    eng, np = _ENGINE
    from PIL import Image
    img = Image.open(png_path)
    res = eng(np.asarray(img.convert("RGB")))
    out = []
    if res is not None and res.boxes is not None:
        for box, txt, score in zip(res.boxes, res.txts, res.scores):
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
            out.append({"x": (min(xs) + max(xs)) / 2, "y": (min(ys) + max(ys)) / 2,
                        "w": max(xs) - min(xs), "h": max(ys) - min(ys),
                        "text": txt, "score": float(score)})
    return out


class OcrJob:
    """后台 OCR 一张截图：主线程去滚动/停顿，识别时间被停顿吃掉。"""

    def __init__(self, png_path: str):
        self.path, self.rows, self.err = png_path, None, None
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _run(self):
        try:
            self.rows = band_rows(ocr_lines(self.path))
        except Exception as exc:  # noqa: BLE001 - OCR 挂了要能被主线程看见
            self.err = exc

    def join(self, timeout: float = 90.0) -> list[dict]:
        self.t.join(timeout)
        if self.err:
            raise RuntimeError("OCR 失败：%s" % self.err)
        return self.rows or []


def band_rows(lines: list[dict]) -> list[dict]:
    """把零散的 OCR 框按 y 聚成「视觉行」，行内按 x 排序。

    返回 [{y, parts:[line...], joined:"已去掉空白的整行文本"}]，按 y 升序。
    """
    if not lines:
        return []
    hs = sorted(l["h"] for l in lines)
    tol = max(8.0, 0.6 * hs[len(hs) // 2])
    rows, cur, cur_y = [], [], None
    for l in sorted(lines, key=lambda l: l["y"]):
        if cur_y is None or abs(l["y"] - cur_y) <= tol:
            cur.append(l)
            cur_y = sum(c["y"] for c in cur) / len(cur)
        else:
            rows.append(cur)
            cur, cur_y = [l], l["y"]
    if cur:
        rows.append(cur)
    out = []
    for row in rows:
        parts = sorted(row, key=lambda l: l["x"])
        out.append({"y": round(sum(p["y"] for p in parts) / len(parts), 1),
                    "parts": parts,
                    "joined": "".join(p["text"] for p in parts).replace(" ", "")})
    return out


# --------------------------------------------------------------------------- #
# 行 → 订单卡片解析（纯函数，reparse 离线复用）
# --------------------------------------------------------------------------- #

def _status_of(row: dict) -> str | None:
    """店名行 = 右端部件以状态词结尾的行。"""
    if not row["parts"]:
        return None
    right = row["parts"][-1]["text"].replace(" ", "")
    for kw in STATUS_KWS:
        if right.endswith(kw):
            return kw
    return None


def _parse_time(text: str) -> str | None:
    m = TIME_RE.search(text)
    if not m:
        return None
    y, mo, d, h, mi = (int(g) for g in m.groups())
    try:
        return "%04d-%02d-%02d %02d:%02d" % (y, mo, d, h, mi)
    except ValueError:
        return None


def _parse_total(text: str) -> float | None:
    m = MONEY_RE.search(text)
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def parse_rows(rows: list[dict], viewport_h: int, header_band: float) -> list[dict]:
    """把一屏的视觉行解析成订单卡片（未完成的卡片直接丢弃 —— 滚动重叠会在
    下一屏补全，去重靠 (shop, order_time)）。

    顶部 header_band 比例内的行是吸顶导航/分类标签，整段忽略，防止把
    「待付款」标签误认成订单状态。
    """
    top_px = viewport_h * header_band
    cards, cur = [], None

    def close_current():
        nonlocal cur
        if cur and cur.get("footer_y") is not None:
            cards.append(cur)
        cur = None

    for row in rows:
        if row["y"] < top_px:
            continue
        joined = row["joined"]
        if not joined:
            continue
        if BOTTOM_RE.search(joined) or "我的订单" == joined:
            continue
        money = _parse_total(joined)
        is_money = money is not None and (
            "总价" in joined or "骑行金额" in joined or "实付" in joined)
        if is_money:
            # 金额行是所有卡族的收口：外卖「总价」、单车「骑行金额」、券「实付」
            if cur is not None:
                cur["total"] = money
                cur["footer_y"] = row["y"]
                cards.append(cur)
                cur = None
            continue
        if TIME_LABEL_RE.search(joined):
            t = _parse_time(joined)
            if t and cur is not None:
                cur["order_time"] = t
            continue
        body = [p for p in row["parts"]
                if p["text"].replace(" ", "") not in BUTTON_WORDS]
        # 单车卡：头部就是「单车」两个字，没有店名行和状态词
        if joined.startswith("单车") and len(joined) <= 5:
            if cur and cur.get("footer_y") is not None:
                cards.append(cur)
            cur = {"shop": "美团单车", "status": None, "shop_y": row["y"],
                   "summary_parts": [], "total": None, "footer_y": None,
                   "order_time": None}
            continue
        st = _status_of(row)
        if st is not None:
            close_current()
            shop_parts = [p for p in row["parts"][:-1]
                          if p["text"].replace(" ", "") not in BUTTON_WORDS]
            shop = "".join(p["text"] for p in shop_parts).replace(" ", "")
            if not shop:
                # 店名和状态被 OCR 合并进同一个框：把状态词从尾部切掉当店名
                right = row["parts"][-1]["text"].replace(" ", "")
                shop = right[:-len(st)] if len(right) > len(st) else ""
            cur = {"shop": shop or None,
                   "status": st, "shop_y": row["y"],
                   "summary_parts": [], "total": None, "footer_y": None,
                   "order_time": None}
            continue
        if cur is not None:
            cur["summary_parts"].extend(body)
    close_current()

    out = []
    for c in cards:
        summary = " / ".join(dict.fromkeys(
            p["text"].replace(" ", "") for p in c["summary_parts"] if p["text"].strip()))
        out.append({"shop": c["shop"], "status": c["status"], "total": c["total"],
                    "order_time": c["order_time"], "summary": summary,
                    "y": c["shop_y"]})
    return out


def card_key(rec: dict) -> str:
    """跨屏去重键：店名+时间优先（总价 OCR 偶有抖动，不进键）。"""
    if rec.get("order_time"):
        return "%s|%s" % (rec["shop"] or "?", rec["order_time"])
    return "%s|?|%s" % (rec["shop"] or "?", rec.get("total"))


def to_record(rec: dict, screen: int, shot_rel: str) -> dict:
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    problems = []
    if not rec["shop"]:
        problems.append("no-shop")
    if rec["total"] is None:
        problems.append("no-total")
    if not rec["order_time"]:
        problems.append("no-time")
    return {
        "sig": "%s|%s|%s" % (rec["shop"] or "", "" if rec["total"] is None else "%.2f" % rec["total"],
                             rec["order_time"] or ""),
        "order_no": "",
        "shop": rec["shop"],
        "status": rec["status"],
        "total": rec["total"],
        "order_time": (rec["order_time"] + ":00") if rec["order_time"] else None,
        "time_precision": "minute" if rec["order_time"] else None,
        "items": [],
        "items_summary": rec["summary"],
        "page": screen,
        "shot": shot_rel,
        "scraped_at": now,
        "source": "h5-ocr",
        "problems": problems,
    }


def merge_key(shop: str | None, order_time: str | None) -> str:
    """跨屏/跨次合并键。总价 OCR 偶有抖动，不进键。"""
    if shop and order_time:
        return "%s|%s" % (shop, order_time)
    return "%s|?%s" % (shop or "?", order_time or "")


def write_orders(seen: dict, args) -> None:
    """合并进 orders 文件。合并键是 店名|下单时间（sig 含总价，两屏之间可能
    因 OCR 抖动给出不同 sig，按 sig 合并会留重复 —— 不能用它）。"""
    merged: dict[str, dict] = {}
    path = args.orders
    if not args.no_merge and os.path.isfile(path):
        for line in open(path, encoding="utf-8"):
            if line.strip():
                r = json.loads(line)
                merged[merge_key(r.get("shop"), r.get("order_time"))] = r
    for c in seen.values():
        r = to_record(c, c.get("page", -1), c.get("shot", ""))
        k = merge_key(r["shop"], r["order_time"])
        old = merged.get(k)
        if old is None or len(r["problems"]) < len(old.get("problems", [])):
            merged[k] = r
    rows = sorted(merged.values(),
                  key=lambda r: r["order_time"] or "", reverse=True)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------- #
# 命令
# --------------------------------------------------------------------------- #

def scroll_to_top(args, ui_top: float, max_tries: int = 6) -> None:
    """向上大滚几轮，直到首卡文本不再变化（到顶了）——全程不激活窗口。"""
    prev = None
    for _ in range(max_tries):
        w = bg_window(args)
        cx, cy = w["rect"]["left"] + w["rect"]["width"] / 2, \
            w["rect"]["top"] + w["rect"]["height"] / 2
        call("scroll", {"delta": 15, "x": cx, "y": cy}, timeout=120)
        time.sleep(1.2)
        shot = grab_region(bg_region(w["rect"], ui_top))
        rows = band_rows(ocr_lines(shot))
        check_leak(rows, shot)
        first = rows[0]["joined"] if rows else ""
        if first and first == prev:
            return
        prev = first
    # 满次数还没稳住也继续 —— 只是可能从中间开跑，靠去重兜底


def cmd_check(args) -> None:
    win = find_order_window(args.title, args.pid)
    rect, shot, lines, rows = capture_screen(win["pid"], args.ui_top, args.title)
    check_leak(rows, shot)
    print("窗口 %r 客户区 %dx%d @(%d,%d)" % (win["title"], rect["width"], rect["height"],
                                            rect["left"], rect["top"]))
    print("截图 %s（已裁顶部 %dpx），OCR %d 个文本框 → %d 行"
          % (shot, args.ui_top, len(lines), len(rows)))
    print("\n—— 视觉行（联调看这里，解析有漏就对着改 parse_rows）——")
    for row in rows:
        print("  y=%6.1f | %s" % (row["y"], row["joined"][:80]))
    print("\n—— 解析出的订单卡片 ——")
    cards = parse_rows(rows, rect["height"] - args.ui_top, args.header_band)
    for c in cards:
        print(json.dumps(c, ensure_ascii=False))
    if not cards:
        print("（一屏没解析出完整卡片：往下滚一屏让首卡离开吸顶区，或调 --header-band）")


def capture_screen(pid: int, ui_top: float, needle: str = "") -> tuple[dict, str, list[dict], list[dict]]:
    """聚焦（带验证）→ 截屏 → OCR → 聚行。返回 (rect, shot 路径, lines, rows)。"""
    rect, shot = focus_and_shot(pid, ui_top, needle)
    lines = ocr_lines(shot)
    rows = band_rows(lines)
    return rect, shot, lines, rows


def cmd_run(args) -> None:
    w = bg_window(args)
    shot = grab_region(bg_region(w["rect"], args.ui_top))
    h = w["rect"]["height"] - 16 - args.ui_top

    os.makedirs(WORK, exist_ok=True)
    raw_path = os.path.join(WORK, "ocr-screens.jsonl")
    hb = {"pid": os.getpid(), "started": time.strftime("%F %T"),
          "title": w["title"], "running": True, "mode": "background"}
    heartbeat(hb)

    if not args.no_top:
        print("先滚回列表顶部…（全程后台，不抢前台）", file=sys.stderr)
        scroll_to_top(args, args.ui_top)
        w = bg_window(args)
        shot = grab_region(bg_region(w["rect"], args.ui_top))

    seen: dict[str, dict] = {}
    file_keys: set[str] = set()
    if not args.no_merge and os.path.isfile(args.orders):
        for line in open(args.orders, encoding="utf-8"):
            if line.strip():
                r = json.loads(line)
                file_keys.add(merge_key(r.get("shop"), r.get("order_time")))
    raw_f = open(raw_path, "a", encoding="utf-8")
    wheel_px = WHEEL_PX if args.no_cal else calibrate_wheel(w, args.ui_top)
    step_px = args.step_px if args.step_px else args.step * h
    step_notches = max(1, round(step_px / wheel_px))
    idle, empty_streak, anchor_miss, screen = 0, 0, 0, 0
    armed = False            # 见过第一张「文件级新单」后 idle 保险才生效 ——
                             # 续跑要先重走已采区，那几屏全是旧单不是「卡住」
                             # （armed 只认对 orders 文件的增量，不认本次运行内去重）
    prev_sig, same = None, 0
    bottom_extra_done = False
    stop_reason = None

    def absorb(rows_: list[dict], screen_no: int, shot_: str):
        cards = parse_rows(rows_, h, args.header_band)
        fresh = 0
        for c in cards:
            if not c["shop"]:
                continue
            k = card_key(c)
            old = seen.get(k)
            if old is None:
                seen[k] = c
                fresh += 1
            elif old["total"] is None and c["total"] is not None:
                seen[k] = c
            c["page"] = screen_no
            c["shot"] = os.path.relpath(shot_, DATA)
        raw_f.write(json.dumps({"ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                                "screen": screen_no, "shot": os.path.relpath(shot_, DATA),
                                "viewport_h": h, "header_band": args.header_band,
                                "rows": rows_}, ensure_ascii=False) + "\n")
        raw_f.flush()
        return fresh

    def oldest_seen() -> str | None:
        return min((c["order_time"] for c in seen.values() if c["order_time"]),
                   default=None)

    job = OcrJob(shot)                       # 首屏 OCR 已经在后台跑
    try:
        while True:
            rows = job.join()
            check_leak(rows, shot)
            fresh = absorb(rows, screen, shot)
            oldest = oldest_seen()
            print("第 %d 屏：+%d 新（累计 %d），最早 %s"
                  % (screen, fresh, len(seen), oldest), file=sys.stderr)
            hb.update({"screen": screen, "orders": len(seen), "latest_page": oldest,
                       "ts": time.strftime("%F %T")})
            heartbeat(hb)

            joined_all = "".join(r["joined"] for r in rows)
            at_bottom = bool(BOTTOM_RE.search(joined_all))

            if args.until and oldest and oldest[:10] <= args.until:
                stop_reason = "--until %s" % args.until
                break
            if at_bottom:
                if bottom_extra_done:
                    stop_reason = "到底了"
                    break
                bottom_extra_done = True
                bg_wheel(w, 2)                 # 向下补滚两格
                time.sleep(1.5)
                w = bg_window(args)
                shot = grab_region(bg_region(w["rect"], args.ui_top))
                screen += 1
                job = OcrJob(shot)
                continue
            bottom_extra_done = False

            if not rows:
                empty_streak += 1
                if empty_streak >= 2:
                    raise SystemExit("连续两屏什么都识别不到 —— 页面可能被关掉或没停在订单页")
            else:
                empty_streak = 0
            has_anchor = any((TIME_LABEL_RE.search(r["joined"]) or
                              "总价" in r["joined"] or "骑行金额" in r["joined"] or
                              "实付" in r["joined"])
                             for r in rows)
            anchor_miss = 0 if has_anchor else anchor_miss + 1
            if anchor_miss >= 2:
                stop_reason = ("连续两屏没有订单字段 —— 窗口可能被别的窗口"
                               "完全挡住/最小化/切了标签页")
                break
            if any(merge_key(c["shop"], c["order_time"]) not in file_keys
                   for c in seen.values()):
                armed = True
                idle = 0
            sig = "".join(r["joined"] for r in rows)
            same = same + 1 if sig == prev_sig else 0
            prev_sig = sig
            if same >= 4:
                stop_reason = ("连续四屏内容没变（已到底，或被下载弹窗/休眠标签页挡住）")
                break
            idle = idle + 1 if armed and fresh == 0 and rows else 0
            if idle >= 3:
                stop_reason = "见新单后连续三屏没有新卡片（多半已过最早一单）"
                break
            if args.max_screens and screen >= args.max_screens:
                stop_reason = "--max-screens %d" % args.max_screens
                break

            # 后台滚动：核对窗口仍在 → PostMessage 滚轮 → 本地截图
            # （全程不动光标、不抢前台，用户照常用电脑）
            try:
                w = bg_window(args)
            except NotOrderPage as exc:
                stop_reason = str(exc)
                break
            shot = scroll_shot(w, args.ui_top, step_notches)
            screen += 1
            pause = args.delay + random.uniform(0, args.jitter)
            if screen % random.randint(6, 9) == 0:
                pause += random.uniform(3, 8)
            time.sleep(pause)
            job = OcrJob(shot)
    finally:
        raw_f.close()
        try:
            write_orders(seen, args)
        except Exception as exc:  # noqa: BLE001 - 停止时也要把已见的落盘
            print("落盘失败：%s" % exc, file=sys.stderr)
        hb.update({"running": False, "stopped": time.strftime("%F %T"),
                   "screen": screen, "orders": len(seen), "reason": stop_reason})
        heartbeat(hb)

    print(json.dumps({"orders": len(seen),
                      "time_range": [min((c["order_time"] for c in seen.values() if c["order_time"]),
                                         default=None),
                                     max((c["order_time"] for c in seen.values() if c["order_time"]),
                                         default=None)],
                      "screens": screen + 1, "stopped": stop_reason,
                      "raw": os.path.relpath(raw_path, DATA),
                      "orders_file": os.path.relpath(args.orders, DATA)},
                     ensure_ascii=False, indent=1))


def cmd_reparse(args) -> None:
    """离线重跑解析：改完 parse_rows() 不用重新滚动。"""
    raw_path = os.path.join(WORK, "ocr-screens.jsonl")
    if not os.path.isfile(raw_path):
        raise SystemExit("没有 %s，先跑一次 check/run" % os.path.relpath(raw_path, DATA))
    seen: dict[str, dict] = {}
    n = 0
    for line in open(raw_path, encoding="utf-8"):
        if not line.strip():
            continue
        e = json.loads(line)
        n += 1
        cards = parse_rows(e["rows"], e["viewport_h"], e.get("header_band", 0.12))
        for c in cards:
            if not c["shop"]:
                continue
            k = card_key(c)
            old = seen.get(k)
            if old is None or (old["total"] is None and c["total"] is not None):
                c["page"] = e["screen"]
                c["shot"] = e["shot"]
                seen[k] = c
    write_orders(seen, args)
    print(json.dumps({"screens_reparsed": n, "orders": len(seen),
                      "orders_file": os.path.relpath(args.orders, DATA)},
                     ensure_ascii=False, indent=1))


def cmd_health() -> None:
    env = call("health", {}, timeout=60)
    print(json.dumps(env["data"], ensure_ascii=False, indent=1))


def main() -> None:
    _ensure_ocr_runtime()
    _enable_dpi_awareness()
    import argparse
    ap = argparse.ArgumentParser(
        description="美团 H5 订单采集 · 第 1 档（真 OS 输入）+ 截屏 OCR")
    ap.add_argument("cmd", choices=["check", "run", "reparse", "health"], nargs="?",
                    default="check")
    ap.add_argument("--title", default="全部订单",
                    help="订单列表页的窗口标题匹配词（精确到列表页，避免误中订单详情等其他美团页）")
    ap.add_argument("--pid", type=int, default=0, help="直接指定窗口 pid")
    ap.add_argument("--until", default="", help="滚到这一天的单就停，如 2026-01-01")
    ap.add_argument("--max-screens", type=int, default=0, help="最多滚几屏，0=不限")
    ap.add_argument("--delay", type=float, default=2.0, help="两屏之间基础停顿秒数")
    ap.add_argument("--jitter", type=float, default=1.6, help="停顿随机抖动上限")
    ap.add_argument("--step-px", type=float, default=0, help="每屏滚动像素，优先于 --step")
    ap.add_argument("--no-cal", action="store_true", help="跳过滚轮标定（用内置估算值）")
    ap.add_argument("--step", type=float, default=0.75, help="每屏滚动视口高的比例（0.5~0.9）")
    ap.add_argument("--ui-top", type=int, default=100,
                    help="截图裁掉窗口顶部像素（标签栏+地址栏，地址栏有 token）")
    ap.add_argument("--header-band", type=float, default=0.12,
                    help="顶部吸顶区占比（这部分的行不参与解析）")
    ap.add_argument("--no-top", action="store_true", help="不先滚回顶部，从当前位置开跑")
    ap.add_argument("--no-merge", action="store_true", help="不合并旧数据，整文件重写")
    ap.add_argument("--orders", default=os.path.join(DATA, "meituan-h5-ocr-orders.jsonl"))
    args = ap.parse_args()

    random.seed()
    try:
        {"check": lambda: cmd_check(args),
     "run": lambda: cmd_run(args),
         "reparse": lambda: cmd_reparse(args),
         "health": cmd_health}[args.cmd]()
    except NotOrderPage as exc:
        heartbeat({"pid": None, "running": False, "reason": "安全停止：%s" % exc,
                   "stopped": time.strftime("%F %T")})
        raise SystemExit("安全停止：%s（确认订单页在前台后再跑）" % exc)


if __name__ == "__main__":
    main()

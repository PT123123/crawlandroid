"""美团 H5 订单详情采集 —— 后台版（1.5 档增强）：全程不动鼠标键盘、不抢焦点。

四件后台原语（全部实测通过）：
    1. 读列表：截屏 OCR（不聚焦、后台可见即可）定位卡片；
    2. 点卡片：PostMessage WM_LBUTTONDOWN/UP → Chrome_RenderWidgetHostHWND
       子窗口（Chromium 的输入黑洞，顶层窗口不吃点击但子窗口吃）；
    3. 读详情：UIA（读屏器 API）遍历详情 Document 的文本节点，拼接后用
       mt_h5_detail.parse_detail_text 解析 —— 精确文本，无 OCR 误差；
    4. 返回/滚动：WM_APPCOMMAND(BROWSER_BACKWARD) 返回；PostMessage 滚轮下滚。

风控面：纯真人导航节奏，无调试端口、无 CDP、无注入。跑动中你在前台干别的
完全不受影响（光标不动、焦点不动、键鼠零输入）。

用法（Edge 开着 i.meituan.com 外卖订单列表页）：
    python code/mt_h5_detail_bg.py run --max-orders 5   # 试跑
    python code/mt_h5_detail_bg.py run                  # 跑到底
产物与 mt_h5_detail.py 共用：data/meituan-h5-detail-orders.jsonl。
"""

from __future__ import annotations

import ctypes
import datetime
import io
import json
import os
import random
import re
import sys
import time

import uiautomation as auto

from mt_h5_detail import (  # noqa: E402
    LIST_TITLE, RAW, WORK, _norm_shop, append_detail, find_card_anchors,
    load_detail_keys, parse_detail_text, to_detail_record)
from mt_h5_ocr import (  # noqa: E402
    BOTTOM_RE, band_rows, call, check_leak, grab_region, ocr_lines, parse_rows)

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, '..', 'data')
STATE = os.path.join(DATA, "work", "h5-detail", "runbg.json")
FIXLOG = os.path.join(DATA, "work", "h5-detail", "fix.log")

WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WM_MOUSEWHEEL = 0x020A
WM_APPCOMMAND = 0x0319
APPCOMMAND_BROWSER_BACKWARD = 1
WHEEL_PX_NOTCH = 476                     # 实测：PostMessage 一格滚动像素


def heartbeat(state: dict) -> None:
    os.makedirs(WORK, exist_ok=True)
    tmp = STATE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(tmp, STATE)
    except (OSError, TypeError, ValueError):
        pass


def progress(msg: str) -> None:
    """进度行同时写进 data/work/h5-detail/fix.log —— 后台跑时 stdout 常被管道吞掉，
    落盘的那份才是能回看的（哪一屏、还剩几单、步长多少）。"""
    line = "[%s] %s" % (time.strftime("%F %T"), msg)
    for p in (sys.stderr, FIXLOG):
        try:
            if p is sys.stderr:
                print(msg, file=sys.stderr, flush=True)
            else:
                with open(p, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
        except OSError:
            pass


_COM_RETRIES = 6


def safe(fn, default=""):
    """UIA 属性/遍历经常碰到 COM 瞬时错误（页面重渲染时），统一重试。
    长跑原则：重试耗尽就返回默认值，绝不让整轮采集崩掉。"""
    for _ in range(_COM_RETRIES):
        try:
            return fn()
        except auto.COMError:
            time.sleep(0.8)
        except Exception:
            return default
    return default


def c_name(c) -> str:
    return safe(lambda: c.Name or "") if c is not None else ""


def c_children(c):
    return safe(lambda: c.GetChildren(), default=[])


def find_edge_once():
    """启动时定位一次：左屏（负坐标）上标题含「全部订单」的那个 Edge 窗口。
    只认这一个 hwnd —— 用户中途新开的窗口永远不会被碰。"""
    for attempt in range(60):   # 耐心 3 分钟：Edge 在被使用时会瞬时态频发
        try:
            for w in call("window_list", {"limit": 40},
                          timeout=20)["data"]["windows"]:
                t = w.get("title") or ""
                r = w.get("rect") or {}
                if LIST_TITLE in t and "Edge" in t and (r.get("left") or 0) < -2000:
                    hwnd = int(w["hwnd"])
                    child = ctypes.windll.user32.FindWindowExW(
                        hwnd, 0, "Chrome_RenderWidgetHostHWND", 0)
                    if child:
                        return hwnd, child
        except Exception:
            pass
        time.sleep(3.0)
    raise SystemExit("找不到左屏的 Edge 订单窗口（标题含「全部订单」且在负坐标屏）")


def window_title(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    ctypes.windll.user32.GetWindowTextW(hwnd, buf, 256)
    return buf.value or ""


def window_still_ok(hwnd: int, need: str = LIST_TITLE) -> bool:
    """钉死的窗口还活着、标题还是列表页吗？不是就停（绝不换目标）。"""
    if not ctypes.windll.user32.IsWindow(hwnd):
        return False
    return need in window_title(hwnd)


def post_click(child: int, cx: int, cy: int) -> None:
    """点击（坐标是**窗口客户区相对**坐标，Chromium 子窗口就是这么收的）。

    注意别把屏幕坐标直接传进来 —— 窗口在左屏（负坐标），屏幕坐标会算出负值，
    PostMessage 截成 16 位后落到窗口外，点击静默失败。
    """
    u = ctypes.windll.user32
    lp = ((cy & 0xFFFF) << 16) | (cx & 0xFFFF)
    u.PostMessageW(child, WM_LBUTTONDOWN, 1, lp)
    time.sleep(0.08)
    u.PostMessageW(child, WM_LBUTTONUP, 0, lp)


# 页面黄条上的分类标题（浏览器标题栏始终是「全部订单」，切分类它不变）
CAT_RE = re.compile(r"(外卖订单|美食订单|团购订单|全部订单|到店订单|酒店订单|旅游订单)")

# 分类菜单里的按钮名（页面黄条下拉展开的那一排）。注意是**两行**：
#   第一行 全部分类 / 美食 / 电影 / 酒店 / KTV
#   第二行 旅游 / 外卖
# 团购在页面上叫「美食」，切过去标题会变成「美食订单」。
CAT_BUTTON = {"外卖订单": ("外卖",), "团购订单": ("美食", "团购"),
              "全部订单": ("全部分类",), "到店订单": ("到店",),
              "酒店订单": ("酒店",), "旅游订单": ("旅游",)}

# 页面上标题叫「美食订单」，代码里统一叫「团购订单」（和产物文件 meituan-tuangou-* 一致）
CAT_ALIAS = {"美食订单": "团购订单"}


def current_category(hwnd: int) -> str:
    """当前在哪个分类 —— 靠**页面黄条上那行标题**判断，不是浏览器标题栏。

    浏览器标题始终是「全部订单 - 个人 - Microsoft Edge」（切分类它不变），
    老代码拿它当分类判据，于是永远读到「全部订单」，切换逻辑整条失效。
    真正会变的是页面顶部那行：外卖页显示「外卖订单」，团购页显示「美食订单」。

    只截页面顶部 1/4 屏：黄条标题固定在最上面，截全屏要多 OCR 几十行
    （~3 秒/次，而每次切分类前都要问一遍）。
    列表往下滚时黄条会收起、这行读不到 —— 返回空表示「认不出」，调用方要能容忍
    （别把认不出当成「切错了」去反复点菜单）。
    """
    wl = next((x for x in call("window_list", {"limit": 40}, timeout=20)
               ["data"]["windows"] if int(x.get("hwnd") or 0) == hwnd), None)
    if not wl:
        return ""
    r = wl["rect"]
    region = {"left": r["left"] + 8, "top": r["top"] + 8 + 100,
              "width": r["width"] - 16,
              "height": max(220, (r["height"] - 16 - 100) // 4)}
    try:
        rows = band_rows(ocr_lines(grab_region(region)))
    except OSError:
        return ""
    for x in rows[:6]:
        m = CAT_RE.search(x["joined"])
        if m:
            return CAT_ALIAS.get(m.group(1), m.group(1))
    return ""


def switch_category(hwnd: int, child: int, want: str, ui_top: int) -> bool:
    """把列表页切到 want 分类。

    页面顶部黄条上那行标题（'外卖订单 ▾'）点一下展开菜单，再点目标分类按钮。
    已经是目标分类就直接返回 True —— 这是最常见的情况，不该多花两次 OCR+点击。
    """
    if current_category(hwnd) == want:
        return True
    wl = next((x for x in call("window_list", {"limit": 40}, timeout=20)
               ["data"]["windows"] if int(x.get("hwnd") or 0) == hwnd), None)
    if not wl:
        return False
    r = wl["rect"]
    region = {"left": r["left"] + 8, "top": r["top"] + 8 + ui_top,
              "width": r["width"] - 16, "height": r["height"] - 16 - ui_top}

    rows = band_rows(ocr_lines(grab_region(region)))
    head = next((x for x in rows[:6] if CAT_RE.search(x["joined"]) and x["parts"]), None)
    if head is None:
        print("  找不到分类标题行，放弃切换", file=sys.stderr)
        return False
    print("  当前=%r，点标题展开菜单" % head["joined"][:12], file=sys.stderr)
    post_click(child, int(head["parts"][0]["x"]), int(head["y"]))
    time.sleep(1.8)

    # 菜单按钮在标题行**下面**，可能换行（第二行是 旅游/外卖），OCR 会把一整行
    # 读成 '旅游外卖' —— 所以逐 part 匹配，别按整行找。
    rows = band_rows(ocr_lines(grab_region(region)))
    names = CAT_BUTTON.get(want, (want.replace("订单", ""),))
    for x in rows:
        if x["y"] <= head["y"] + 4:          # 标题行本身，不是菜单项
            continue
        for p in x["parts"]:
            if not any(n in p["text"] for n in names):
                continue
            post_click(child, int(p["x"]), int(x["y"]))
            time.sleep(2.2)
            ok = current_category(hwnd) == want
            print("  点了菜单项 %r → %s" % (p["text"][:14], "成功" if ok else "没生效"),
                  file=sys.stderr)
            return ok
    print("  菜单里没找到 %s；当前=%r" % (want, current_category(hwnd)), file=sys.stderr)
    return current_category(hwnd) == want


def region_center(args):
    """钉定窗口的内容中心（屏幕坐标）—— 滚轮事件要落在页面内容上。"""
    for _ in range(3):
        try:
            wl = call("window_list", {"title_contains": LIST_TITLE},
                      timeout=20)["data"]["windows"]
            if wl:
                r = wl[0]["rect"]
                return r["left"] + r["width"] // 2, r["top"] + 300
        except Exception:
            pass
        time.sleep(1.0)
    return 0, 300


def post_wheel(top: int, notches: int, cx: int, cy: int) -> None:
    """滚轮消息：wParam 高 16 位才是滚动量（delta×120 左移 16 位），
    lParam 必须带页面中心的屏幕坐标（=0 会落在工具栏上滚不动）。"""
    u = ctypes.windll.user32
    delta = -120 * max(1, abs(int(notches)))
    wp = (ctypes.c_short(delta).value & 0xFFFF) << 16
    lp = ((cy & 0xFFFF) << 16) | (cx & 0xFFFF)
    u.PostMessageW(top, WM_MOUSEWHEEL, wp, lp)


def post_back(top: int) -> None:
    ctypes.windll.user32.PostMessageW(
        top, WM_APPCOMMAND, 0, (APPCOMMAND_BROWSER_BACKWARD << 16))


def uia_win(hwnd: int):
    """按句柄拿 UIA WindowControl（失败返回 None —— 详情读取会降级 OCR）。"""
    try:
        return auto.ControlFromHandle(hwnd)
    except Exception:
        return None


def doc_names(hwnd: int) -> list[str]:
    w = uia_win(hwnd)
    if w is None:
        return []
    docs = []

    def w2(c, d=0):
        if d > 10:
            return
        for ch in c_children(c):
            if c_name(ch) and ch.ControlTypeName == "DocumentControl":
                docs.append(c_name(ch)[:24])
            w2(ch, d + 1)
    w2(w)
    return [x for x in docs if x]


def wait_doc(hwnd: int, want: str, timeout: float = 12.0) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.5)
        if any(want in d for d in doc_names(hwnd)):
            return True
    return False


def uia_detail_text(hwnd: int) -> str:
    """遍历「订单详情页」Document，按文档序拼接全部文本节点。"""
    w = uia_win(hwnd)
    if w is None:
        return ""
    doc = None

    def walk(c, d=0):
        nonlocal doc
        if d > 10 or doc:
            return
        for ch in c_children(c):
            if ch.ControlTypeName == "DocumentControl" and "详情" in c_name(ch):
                doc = ch
                return
            walk(ch, d + 1)

    walk(w)
    if doc is None:
        return ""
    texts: list[str] = []

    def w2(c, d=0):
        if d > 40 or len(texts) > 500:
            return
        for ch in c.GetChildren():
            n = (ch.Name or "").strip()
            if n and n not in ("限制解除", "set") and \
                    not n.startswith("要获取缺失的图片说明"):
                texts.append(n)
            w2(ch, d + 1)

    w2(doc)
    return "\n".join(texts)


TG_HINT = ("2人餐", "双人餐", "单人餐", "多人餐", "自助", "门票", "代金券",
           "次卡", "月卡", "健身", "电影", "演出", "ktv", "KTV", "密室")


def is_tuangou(rec: dict) -> bool:
    """这单是团购单吗？团购详情页结构完全不同（没有打包费/配送费/合计），
    卡片字段也不同（'总价：¥128' 而非 '¥128' + 状态词），得在「团购订单」分类里补。

    只认**原文证据**（'总价' 且没有打包费/配送费）或明确的套餐字样 ——
    别用店名里的「餐」字，「4选1库迪咖啡」「鑫荔悅酒家」都是外卖单。
    """
    blob = "%s %s" % (rec.get("shop") or "", " ".join(
        (i.get("name") or "") for i in (rec.get("items") or [])))
    if any(h in blob for h in TG_HINT):
        return True
    txt = ""
    raw = rec.get("raw")
    for cand in (os.path.join(DATA, raw.replace("\\", os.sep)) if raw else None,
                 os.path.join(RAW, os.path.basename(raw)) if raw else None):
        if cand and os.path.exists(cand):
            try:
                txt = io.open(cand, encoding="utf-8", errors="replace").read()
            except OSError:
                txt = ""
            break
    if not txt:
        return False
    return ("打包费" not in txt and "配送费" not in txt
            and ("总价" in txt or "券码" in txt or "有效期至" in txt))


def load_incomplete_keys() -> tuple:
    """缺商品行的单的匹配键 —— 只补这些（商品被「查看更多」折叠 / no-items）。

    判据：落盘记录里 items 为空，或原始页面文本里还带着「查看更多」（说明当时
    只读到折叠线以上的前几行）。前者是整单没读到商品，后者是读到一部分 ——
    两种都属于「商品行不全」，补采时都要点开「查看更多」重读一遍。

    键用「下单分钟 + 金额」而不是店名：列表页店名靠 OCR，同一个字会认错
    （'熊递很忙熊猫很忙超市' vs '熊糕很忙熊猫很忙超市'），按店名精确匹配永远命中不了，
    试跑 475 秒 skip 71 单、new 0 就是这么来的。分钟+金额两项都来自列表页卡片，
    OCR 稳定，且同一分钟内出现两笔同额订单的概率极低。

    返回 (全部键, 团购键)。团购单的详情页结构完全不同，得切到「团购订单」
    分类去补 —— 页面顶部那个下拉就是干这个的。
    """
    keys: set = set()
    tg: set = set()
    p = os.path.join(DATA, "meituan-h5-detail-orders.jsonl")
    if not os.path.isfile(p):
        return keys, tg
    for line in open(p, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not r.get("order_no"):
            continue                    # 无单号的假单不补（点开也读不到）
        bad = not r.get("items")
        if not bad:
            raw = r.get("raw")
            for cand in (os.path.join(DATA, raw.replace("\\", os.sep)) if raw else None,
                         os.path.join(RAW, os.path.basename(raw)) if raw else None):
                if cand and os.path.exists(cand):
                    try:
                        bad = "查看更多" in io.open(
                            cand, encoding="utf-8", errors="replace").read()
                    except OSError:
                        bad = False
                    break
        if bad and r.get("order_time") and r.get("total") is not None:
            mk = "%s|%.2f" % (r["order_time"][:16], float(r["total"]))
            keys.add(mk)
            if is_tuangou(r):
                tg.add(mk)
    return keys, tg


def cmd_run(args) -> None:
    done = load_detail_keys()
    missing, tg_keys = load_incomplete_keys() if args.only_missing else (set(), set())
    if args.only_missing:
        print("待补商品行的单: %d（其中团购 %d）" % (len(missing), len(tg_keys)),
              file=sys.stderr)
    processed: set = set()
    n_new = n_skip = n_fail = 0
    hb = {"pid": os.getpid(), "started": time.strftime("%F %T"),
          "running": True, "mode": "detail-bg", "new": 0, "skip": 0, "fail": 0}
    heartbeat(hb)
    t0 = time.time()
    px_from_top = 0.0        # 自起始位置的累计滚动像素（估算）
    last_sig, same = "", 0
    os.makedirs(RAW, exist_ok=True)

    hwnd, child = find_edge_once()
    print("锁定窗口 hwnd=%d（只对它操作）" % hwnd, file=sys.stderr)
    # 补采要先切到对的分类：团购单在「团购订单」页，外卖单在「外卖订单」页。
    # 顺序按待补数量多的那边开始，两边都补完才收工。
    plan = []
    if tg_keys and (missing - tg_keys):
        plan.append(("外卖订单", missing - tg_keys))
    if tg_keys:
        plan.append(("团购订单", tg_keys))
    if missing and not plan:
        plan.append(("外卖订单", missing))
    plan_i = 0
    if plan:
        want, _keys = plan[0]
        if switch_category(hwnd, child, want, args.ui_top):
            progress("已切到 %s" % current_category(hwnd))
        else:
            # 别因为切不动就退出 —— 列表往下滚之后黄条会收起、标题那行读不到，
            # current_category 认不出是常态，不代表页面在错的分类。照跑，
            # 真在错的分类上会一单也配不上（卡片格式对不上），日志里看得出来。
            progress("切分类没成功（当前识别为 %r），照跑；卡片配不上就是分类不对"
                     % current_category(hwnd))
    if True:   # 每轮都先滚回列表顶部
        top_wheel_hwnd, top_wheel_child = hwnd, child
        cx0, cy0 = region_center(args)
        for i in range(150):                     # 150 组 × 5 格 × 476px ≈ 覆盖整个文档
            post_wheel(top_wheel_hwnd, 5, cx0, cy0)
            if i % 20 == 0:
                time.sleep(0.5)
        time.sleep(1.5)
        print("已滚回列表顶部", file=sys.stderr)
    try:
        while True:
            if not window_still_ok(hwnd):
                raise SystemExit("钉定的 Edge 窗口已关闭/切走标签页 —— 停止（不换目标）")
            wl = next((x for x in call("window_list", {"limit": 40}, timeout=20)
                       ["data"]["windows"] if x.get("hwnd") == hwnd), None)
            if wl is None:
                raise SystemExit("钉定的窗口不在枚举里 —— 停止")
            r = wl["rect"]
            region = {"left": r["left"] + 8, "top": r["top"] + 8 + args.ui_top,
                      "width": r["width"] - 16,
                      "height": r["height"] - 16 - args.ui_top}
            shot = grab_region(region)
            rows = band_rows(ocr_lines(shot))
            if not rows:
                raise SystemExit("整屏 OCR 为空 —— 屏幕黑了或页面没了")
            check_leak(rows, shot)
            cards = parse_rows(rows, region["height"], args.header_band)
            anchors = find_card_anchors(rows, region["height"], args.header_band)
            if args.max_orders and n_new >= args.max_orders:
                print("到 --max-orders %d，收工" % args.max_orders, file=sys.stderr)
                break

            target = None
            for c in anchors:
                # 按 行坐标 配对（店名 OCR 变体会导致按名字配对失败）
                t_card = next((x for x in cards
                               if abs((x.get("y") or -999) - c["y"]) < 30), None)
                minute = (t_card or {}).get("order_time") or ""
                nshop = _norm_shop(c["shop"])
                mkey = "%s|%.2f" % (minute[:16], float((t_card or {}).get("total") or 0))
                if not minute:
                    # 没配对到时间的锚点不点（点不到详情，还会引发误判）
                    processed.add((nshop, minute[:16]))
                    continue
                if (nshop, minute[:16]) in processed:
                    continue
                if missing and mkey not in missing:
                    # --only-missing：只补缺商品行的单，其余盲跳不点开
                    n_skip += 1
                    processed.add((nshop, minute[:16]))
                    continue
                if missing and mkey in missing:
                    # 补采目标：即使 done 里有（这单已有详情）也要重读一遍
                    target = (c, t_card, nshop, minute[:16])
                    break
                if "sm:%s|%s" % (nshop, minute[:16]) in done:
                    n_skip += 1
                    processed.add((nshop, minute[:16]))
                    continue
                target = (c, t_card, nshop, minute[:16])
                break

            if target is None:
                if args.only_missing and not missing:
                    progress("待补的单已全部补完（%d 单），收工" % n_new)
                    break
                if args.only_missing and BOTTOM_RE.search("".join(r["joined"] for r in rows)):
                    # 这个分类滚到底了：如果还有别的分类要补，切过去接着补
                    plan_i += 1
                    if plan_i < len(plan):
                        want, _ = plan[plan_i]
                        print("本分类到底，切到 %s 继续（还剩 %d 单）"
                              % (want, len(missing)), file=sys.stderr)
                        if switch_category(hwnd, child, want, args.ui_top):
                            processed.clear()
                            last_sig, same = "", 0
                            px_from_top = 0.0
                            for _i in range(150):
                                post_wheel(hwnd, 5, region["left"] + region["width"] // 2,
                                           region["top"] + region["height"] // 2)
                                if _i % 20 == 0:
                                    time.sleep(0.5)
                            time.sleep(1.5)
                            continue
                    print("全部分类都补完了（%d 单），收工" % n_new, file=sys.stderr)
                    break
                joined_all = "".join(r["joined"] for r in rows)
                if BOTTOM_RE.search(joined_all):
                    print("到底了，收工", file=sys.stderr)
                    break
                sig = "".join(r["joined"] for r in rows)[:150]
                if sig == last_sig:
                    same += 1
                else:
                    same = 0
                last_sig = sig
                if same >= 3:
                    print("连续四屏内容没变（到底了）→ 收工", file=sys.stderr)
                    break
                # 补采要**跟着目标日期走**，不能一路大步滚到底：待补单散在 2021~2026，
                # 一屏 3 格（≈1400px）跨掉小半个月，滚过头就把目标甩在身后了
                # （实测一屏 5 张卡全不是目标，直接从 2026-03 冲进 2021）。
                # 判据：屏上最老的日期 vs 最近的待补日期 —— 还没走到就小步（1 格），
                # 走过了才放大步长。
                notch = 3
                if args.only_missing:
                    # missing 的键是 'YYYY-MM-DD HH:MM|金额'，取日期要 split('|')
                    oldest = min([c2.get("order_time") or "" for c2 in cards] or [""])
                    next_target = next((k.split("|")[0] for k in sorted(missing)
                                        if k.split("|")[0] > oldest[:16]), None)
                    if oldest and next_target:
                        od = (oldest[:4], oldest[5:7], oldest[8:10])
                        nd = (next_target[:4], next_target[5:7], next_target[8:10])
                        try:
                            gap = (int(nd[0]) - int(od[0])) * 365 + \
                                  (int(nd[1]) - int(od[1])) * 30 + (int(nd[2]) - int(od[2]))
                        except ValueError:
                            gap = 999
                        if gap < 0:
                            notch = 5              # 冲过目标了，快进追回来
                        elif gap <= 20:
                            notch = 1              # 快到了，小步免得踩过头
                        else:
                            notch = 3
                        if n_skip % 8 == 0:
                            progress("本屏最老 %s，下一个目标 %s（差 %d 天），步长 %d 格，还剩 %d 单"
                                     % (oldest[:16], next_target[:16], gap,
                                        notch, len(missing)))
                post_wheel(hwnd, notch, region["left"] + region["width"] // 2,
                           region["top"] + region["height"] // 2)
                px_from_top += WHEEL_PX_NOTCH * notch
                hb.update({"skipping": True, "skip": n_skip,
                           "px": int(px_from_top),
                           "left_to_fix": len(missing),
                           "ts": time.strftime("%F %T")})
                heartbeat(hb)
                time.sleep(1.5 + random.uniform(0, 1.0))
                continue

            c, t_card, nshop, minute = target
            saved_px = px_from_top
            card_info = {"shop": c["shop"], "status": c["status"],
                         "order_time": (t_card or {}).get("order_time"),
                         "total": (t_card or {}).get("total"),
                         "list_key": "%s|%s" % (nshop, minute)}
            print("点开：%s %s" % (c["shop"][:20], minute), file=sys.stderr)
            cx = int(region["width"] / 2)
            cy = int(c["y"] + 75)
            post_click(child, cx, cy)
            if not wait_doc(hwnd, "详情", timeout=12):
                print("  点击没跳转，跳过这张", file=sys.stderr)
                processed.add((nshop, minute))
                n_fail += 1
                continue
            time.sleep(1.2)
            txt = uia_detail_text(hwnd)
            if "查看更多" in txt:
                # 「查看更多」= 商品列表被折叠，只露前 3 行，后面要点开才拿得到。
                # 旧判断反了（要求「打包费/配送费/合计」全缺才展开），而这三样在折叠区
                # 下面照常存在，所以条件永远为假 —— 103 单的商品行就这么少读的。
                rect2 = call("window_list", {"title_contains": "订单详情页"},
                             timeout=20)["data"]["windows"]
                if rect2:
                    r2 = rect2[0]["rect"]
                    region2 = {"left": r2["left"] + 8, "top": r2["top"] + 8 + args.ui_top,
                               "width": r2["width"] - 16,
                               "height": r2["height"] - 16 - args.ui_top}
                    shot2 = grab_region(region2)
                    rows2 = band_rows(ocr_lines(shot2))
                    hit = 0
                    for row in rows2:
                        if "查看更多" in row["joined"] and "订单" not in row["joined"] \
                                and row["parts"]:
                            box = row["parts"][-1]
                            post_click(child, int(box["x"]), int(row["y"]))
                            time.sleep(1.2)
                            hit = 1
                            break
                    if hit:
                        txt = uia_detail_text(hwnd)
                        # 展开后可能又冒出新的「查看更多」（多段折叠），再点一轮
                        if "查看更多" in txt:
                            shot3 = grab_region(region2)
                            rows3 = band_rows(ocr_lines(shot3))
                            for row in rows3:
                                if "查看更多" in row["joined"] \
                                        and "订单" not in row["joined"] and row["parts"]:
                                    box = row["parts"][-1]
                                    post_click(child, int(box["x"]), int(row["y"]))
                                    time.sleep(1.2)
                                    break
                            txt = uia_detail_text(hwnd)
            if len(txt) < 200:
                # UIA 读空/读残（Edge 忙）—— 落垃圾记录不如跳过，下一轮再点
                print("  UIA 文本过短(%d 字)，跳过这张" % len(txt), file=sys.stderr)
                processed.add((nshop, minute))
                n_fail += 1
                post_back(hwnd)
                time.sleep(1.5)
                continue
            parsed = parse_detail_text(txt, known_shop=c["shop"])
            raw_name = "bg_%s_%d.txt" % (re.sub(r"[^0-9]", "", minute),
                                         int(time.time() * 1000) % 100000)
            raw_rel = os.path.join("work", "h5-detail", "raw", raw_name)
            with open(os.path.join(RAW, raw_name), "w", encoding="utf-8") as f:
                f.write(txt)
            rec = to_detail_record(parsed, card_info, os.path.relpath(raw_rel, DATA))
            ono = rec["order_no"]
            smkey = "sm:%s|%s" % (nshop, minute)
            mkey2 = "%s|%.2f" % (minute[:16], float(rec.get("total") or 0))
            if ono and ("no:%s" % ono) in done and not args.only_missing:
                print("  （详情已存在，跳过）", file=sys.stderr)
            elif ono and ("no:%s" % ono) in done and args.only_missing:
                # 补采：这单的旧记录就是缺商品行的那条 —— 覆盖它，不追加。
                # 追加会变成同订单号两行，统计时重复计一份总额。
                append_detail(rec, replace_key="no:%s" % ono)
                n_new += 1
                progress("↑ 补上 %s | %s | 商品 %d 行（覆盖旧记录）"
                         % (ono or "(无单号)", rec["order_time"], len(rec["items"])))
                done.add("no:%s" % ono)
                done.add(smkey)
                done.add(card_info["list_key"])
                missing.discard(smkey)
                missing.discard(mkey2)
            else:
                append_detail(rec)
                if ono:
                    done.add("no:%s" % ono)
                done.add(smkey)
                done.add(card_info["list_key"])
                missing.discard(smkey)
                missing.discard(mkey2)
                n_new += 1
                print("  ✓ %s | %s | 商品 %d 行 | 合计 %s"
                      % (ono or "(无单号)", rec["order_time"], len(rec["items"]),
                         rec["total"]), file=sys.stderr)
            processed.add((nshop, minute))
            hb.update({"new": n_new, "skip": n_skip, "fail": n_fail,
                       "latest": rec["order_time"], "ts": time.strftime("%F %T")})
            heartbeat(hb)

            post_back(hwnd)
            time.sleep(1.5)
            if not wait_doc(hwnd, LIST_TITLE, timeout=10):
                print("  返回列表失败 —— 重试一次", file=sys.stderr)
                post_back(hwnd)
                time.sleep(2.0)
            time.sleep(random.uniform(1.0, 2.2))
    finally:
        hb.update({"running": False, "stopped": time.strftime("%F %T"),
                   "new": n_new, "skip": n_skip, "fail": n_fail,
                   "seconds": int(time.time() - t0)})
        heartbeat(hb)
        print(json.dumps({"new": n_new, "skip": n_skip, "fail": n_fail,
                          "seconds": int(time.time() - t0)}, ensure_ascii=False))


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(description="美团 H5 详情采集 · 后台版（UIA + 消息投递，零鼠标键盘）")
    ap.add_argument("cmd", choices=["run"], nargs="?", default="run")
    ap.add_argument("--title", default=LIST_TITLE)
    ap.add_argument("--ui-top", type=int, default=100)
    ap.add_argument("--header-band", type=float, default=0.12)
    ap.add_argument("--max-orders", type=int, default=0, help="本次最多点开几单，0=不限")
    ap.add_argument("--only-missing", action="store_true",
                    help="只补商品行不全的单（items 为空，或原文里还带「查看更多」）；"
                         "其余已存的单一律盲跳不点开")

    args = ap.parse_args()
    cmd_run(args)


if __name__ == "__main__":
    main()

"""美团 H5 订单「详情页」采集 —— 1.5 档：真点击 + 剪贴板全文（无 OCR 解析、无协议）。

和 mt_h5_ocr.py（清单级）互补：那条只滚不点，拿到的是列表页字段；这条逐单
**点进详情页**，展开「查看更多」，Ctrl+A/Ctrl+C 拿整页精确文本，Alt+← 返回。
复制能力沉淀在 crawlbase tier1（select_all_copy / clipboard_read action）。

风控面：全程只有真人级导航（点击/返回），无调试端口、无 CDP、无协议请求，
和 adb 路线在手机上干的事完全同构。代价：跑动中鼠标归它（F12 可断单步）。

用法（Edge 开着 i.meituan.com 外卖订单列表页并登录）：

    python code/mt_h5_detail.py sample              # 联调：点一单看原文格式
    python code/mt_h5_detail.py run --max-orders 5  # 试跑 5 单
    python code/mt_h5_detail.py run                 # 逐单采集，到底为止
    python code/mt_h5_detail.py reparse             # 对已存原文离线重跑解析

产物：data/meituan-h5-detail-orders.jsonl（解析后）+ data/work/h5-detail/raw/（原文）。
已有详情的单（订单号或 店|分钟 命中 adb/H5/已采详情）自动跳过。
"""

from __future__ import annotations

import datetime
import json
import os
import random
import re
import sys
import time

from mt_h5_ocr import (  # noqa: E402  复用第 1 档基建：窗口/截图/OCR/安全
    BOTTOM_RE, band_rows, bg_window, call, check_leak, grab_region,
    ocr_lines, parse_rows)

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, '..', 'data')
WORK = os.path.join(DATA, "work", "h5-detail")
RAW = os.path.join(WORK, "raw")
RUNSTATE = os.path.join(WORK, "run.json")
LIST_TITLE = "全部订单"

STATUS_KWS = ("待付款", "待收货", "待评价", "待使用", "待核销", "配送中", "已送达",
              "已完成", "已取消", "已关闭", "已过期", "已退款", "退款中", "售后中",
              "订单完成", "交易关闭", "交易成功", "订单已取消", "已发货", "拼团中")

BUTTON_WORDS = {"申请售后", "再来一单", "致电商家", "致电骑手", "评价", "去评价",
                "查看更多", "立即配送", "号码保护", "客服电话：10109777"}
AMOUNT_RE = re.compile(r"^[\-－]?[¥￥]?\s*(\d[\d,]*(?:\.\d+)?)$")
QTY_RE = re.compile(r"^[xX×](\d+)$")


def heartbeat(state: dict) -> None:
    os.makedirs(WORK, exist_ok=True)
    tmp = RUNSTATE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(tmp, RUNSTATE)
    except (OSError, TypeError, ValueError):
        pass


def _norm_shop(s: str) -> str:
    return re.sub(r"\s+", "", s or "").replace("（", "(").replace("）", ")")


# --------------------------------------------------------------------------- #
# 列表屏：找可点卡片
# --------------------------------------------------------------------------- #

def find_card_anchors(rows: list[dict], viewport_h: int, header_band: float) -> list[dict]:
    """从一屏 OCR 行里挑出可点的卡片店名行（带状态词）。单车卡跳过（无详情价值）。

    店名两种形态：与状态词合并进同一框（切掉尾部状态词）；或独立成框
    （此时店名在其余 parts 里 —— 常态）。"""
    top_px = viewport_h * header_band
    out = []
    for row in rows:
        if row["y"] < top_px or not row["joined"] or not row["parts"]:
            continue
        if row["joined"].startswith("单车"):
            continue
        right = row["parts"][-1]["text"].replace(" ", "")
        st = None
        for kw in STATUS_KWS:
            if right.endswith(kw):
                st = kw
                break
        if st is None:
            continue
        head = right[:-len(st)] if len(right) > len(st) else ""
        if not head:
            head = "".join(p["text"] for p in row["parts"][:-1]).replace(" ", "")
        if not head:
            continue
        if len(row["parts"]) > 1:
            cx = row["parts"][0]["x"]          # 店名独立成框：店名框中心
        else:
            box = row["parts"][-1]
            ratio = len(head) / max(len(right), 1)
            cx = box["x"] - (box["w"] or 0) / 2 + ratio * (box["w"] or 0) / 2
        out.append({"y": row["y"], "cx": cx, "shop": head, "status": st})
    out.sort(key=lambda c: c["y"])
    return out


def click_card(region: dict, card: dict, offset: int = 75) -> None:
    """真人级点击卡片**主体**（列中央、店名行下方 ~75px）—— 店名是店铺链接
    （点它会跳出订单），右侧按钮区（评价/再来一单）也要避开。"""
    ax = region["left"] + region["width"] / 2
    ay = region["top"] + card["y"] + offset
    call("click", {"x": ax, "y": ay, "button": "left", "element_size": 100},
         timeout=60)
    time.sleep(1.0)


def expand_more(region: dict) -> int:
    """详情页里若有「查看更多」，点一下展开完整商品；返回点击数。"""
    shot = grab_region(region)
    rows = band_rows(ocr_lines(shot))
    for row in rows:
        j = row["joined"]
        if "查看更多" in j and "订单" not in j and row["parts"]:
            box = row["parts"][-1]
            call("click", {"x": region["left"] + box["x"], "y": region["top"] + row["y"],
                           "button": "left", "element_size": 80}, timeout=60)
            time.sleep(0.9)
            return 1
    return 0


def copy_all() -> str:
    """详情页整页文本：tier1 的 select_all_copy（Ctrl+A → Ctrl+C → 读剪贴板）。"""
    env = call("select_all_copy", {"gap_s": 0.25, "gap2_s": 0.4}, timeout=60)
    return env["data"]["text"] or ""


def edge_titles() -> list[str]:
    wins = call("window_list", {"limit": 40}, timeout=20)["data"]["windows"]
    return [w.get("title") or "" for w in wins if "Edge" in (w.get("title") or "")]


def wait_title(prev_title: str, timeout: float = 10.0) -> str:
    """等某个 Edge 窗口标题变成「不是 prev_title」—— 点击跳转成功的信号。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.5)
        for t in edge_titles():
            if t and t != prev_title:
                return t
    return ""


def back_to_list() -> bool:
    """Alt+← 返回列表页，等标题回到「全部订单」。"""
    for _ in range(4):
        call("key", {"keys": "alt+left"}, timeout=60)
        time.sleep(1.4)
        try:
            if call("window_list", {"title_contains": LIST_TITLE},
                    timeout=20)["data"]["windows"]:
                return True
        except Exception:
            pass
    return False


def restore_to_list(args) -> None:
    """残留详情/店铺页时，Alt+← 退回列表页（最多 4 次）。"""
    for _ in range(4):
        if call("window_list", {"title_contains": args.title},
                timeout=20)["data"]["windows"]:
            return
        call("key", {"keys": "alt+left"}, timeout=60)
        time.sleep(1.2)


# --------------------------------------------------------------------------- #
# 详情文本 → 结构化（纯函数，可离线 reparse）
# --------------------------------------------------------------------------- #

BUTTON_WORDS = {"申请售后", "再来一单", "致电商家", "致电骑手", "评价", "去评价",
                "查看更多", "立即配送", "号码保护", "客服电话：10109777"}
AMOUNT_RE = re.compile(r"^[\-－]?[¥￥]?\s*(\d[\d,]*(?:\.\d+)?)$")
QTY_RE = re.compile(r"^[xX×](\d+)$")


def _amount(tok: str) -> float | None:
    m = AMOUNT_RE.match(tok.strip())
    if not m:
        return None
    try:
        v = float(m.group(1).replace(",", ""))
        return -v if tok.strip().startswith(("-", "－")) else v
    except ValueError:
        return None


def parse_detail_text(txt: str, known_shop: str = "") -> dict:
    """详情页 Ctrl+A 全文 → 结构化。纯文本行解析，解析不了的片段原样保留。"""
    lines = [l.strip() for l in txt.splitlines() if l.strip()]
    rec: dict = {"status": None, "shop": known_shop or None, "items": [],
                 "fees": {}, "discounts": {}, "total": None, "order_no": None,
                 "order_time": None, "address": None, "remark": None}

    def shop_eq(a: str, b: str) -> bool:
        n = lambda x: re.sub(r"\s+", "", x).replace("（", "(").replace("）", ")")
        return n(a) == n(b) or n(a) in n(b) or n(b) in n(a)

    idx_shop = idx_fee = None
    for i, l in enumerate(lines):
        if idx_fee is None and l == "打包费":
            idx_fee = i
        if known_shop and idx_shop is None and shop_eq(l, known_shop) and l not in BUTTON_WORDS:
            idx_shop = i
    # 店名行的位置是固定的：正文头部那几个按钮（申请售后/再来一单/致电商家/致电骑手/
    # 感谢您…/温馨提示…）之后的第一行，就是店名。老代码在没有列表页店名可对时
    # 从打包费「往上回溯」，抓到的是最后一条商品规格 —— '13g(0.65g*20片)/瓶'
    # '雀巢（Nestle）1+2奶香拿铁咖啡15g/条' 当店名，27 单中招。改成正向定位。
    SHOP_SUFFIX = re.compile(r"(（[^（）]{1,20}）|\([^()]{1,20}\)|店|超市|便利|外卖|药房|"
                            r"咖啡|茶|餐厅|食堂|美食|广场|中心|商城|旗舰店|专营|大药房)")
    PRODUCT_HINT = re.compile(r"\*\s*1|\d+\s*[gGkK毫Gg]\s*[*/]|\d+\s*(?:个|袋|包|瓶|杯|份|条|片|粒|盒|听|支|只|颗)\s*$")
    HEADER_NOISE = ("感谢您", "温馨提示", "欢迎", "海量", "本订单", "如遇缺货",
                    "查看更多", "展开", "收起", "号码保护", "保障已结束",
                    "您已取消", "逛逛别家", "期待再次光临", "退款：", "退款成功")
    if idx_shop is None:
        # 店名 = 详情页头部那串提示之后的**第一行内容**。从头扫，跳过按钮和提示句，
        # 碰到第一行像样子的就停 —— 不能一路扫到打包费再回溯，那会抓到商品规格；
        # 也不能被商品区里的「查看更多」带着走（单商品折叠单里它紧跟在店名后面几行）。
        for i, cand in enumerate(lines[:idx_fee if idx_fee is not None else len(lines)]):
            if cand in BUTTON_WORDS or any(cand.startswith(n) for n in HEADER_NOISE):
                continue
            if cand in ("¥", "￥", "打包费", "配送费", "合计") or \
                    _amount(cand) is not None or QTY_RE.match(cand):
                continue
            if re.match(r"^订单已(完成|取消|退款|关闭)", cand) or cand in ("退款成功",):
                rec["status"] = rec["status"] or cand
                continue
            if PRODUCT_HINT.search(cand) and not SHOP_SUFFIX.search(cand):
                break                            # 已经是商品行了，店名没找到
            idx_shop = i
            rec["shop"] = cand
            break
    if idx_shop is None and idx_fee is not None:
        for i in range(idx_fee - 1, 0, -1):
            cand = lines[i]
            if cand in BUTTON_WORDS or _amount(cand) is not None or QTY_RE.match(cand):
                continue
            if PRODUCT_HINT.search(cand) and not SHOP_SUFFIX.search(cand):
                continue
            if not SHOP_SUFFIX.search(cand):
                continue
            idx_shop = i
            rec["shop"] = cand
            break

    # 商品区：店名行之后、打包费之前 —— name / ¥原价? / ¥实付 / 规格 / xN
    if idx_shop is not None and idx_fee is not None and idx_fee > idx_shop:
        zone = lines[idx_shop + 1: idx_fee]
        i = 0
        while i < len(zone):
            if zone[i] in BUTTON_WORDS or zone[i] in ("¥", "￥") \
                    or AMOUNT_RE.match(zone[i]) or QTY_RE.match(zone[i]):
                i += 1
                continue
            name = [zone[i]]
            i += 1
            prices: list[float] = []
            spec = None
            qty = 1
            while i < len(zone):
                tok = zone[i]
                if tok in BUTTON_WORDS:
                    i += 1
                    continue
                if tok in ("¥", "￥"):
                    if i + 1 < len(zone) and _amount(zone[i + 1]) is not None:
                        prices.append(_amount(zone[i + 1]))
                        i += 2
                        continue
                    i += 1
                    continue
                v = _amount(tok)
                if v is not None and not QTY_RE.match(tok):
                    prices.append(v)
                    i += 1
                    continue
                if QTY_RE.match(tok):
                    qty = int(QTY_RE.match(tok).group(1))
                    i += 1
                    break
                if spec is None:
                    spec = tok
                    i += 1
                    continue
                name.append(tok)
                i += 1
            paid = prices[-1] if prices else None
            orig = prices[0] if len(prices) > 1 else None
            rec["items"].append({"name": " ".join(name), "spec": spec,
                                 "qty": qty, "paid": paid, "orig": orig})

    # 费用/优惠/合计/元信息：锚点词的下一行就是值（可能隔一个单独的 ¥/￥）
    def value_at(j: int):
        if j >= len(lines):
            return None, j + 1
        if lines[j] in ("¥", "￥") and j + 1 < len(lines):
            return _amount(lines[j + 1]), j + 2
        return _amount(lines[j]), j + 2

    def fee_values(j: int) -> tuple[list, int]:
        """费用行下面连续读几个金额：打包费恒为 1 个；配送费可能是 2 个
        （原价 + 实付，98 单是那样，老代码只取第一个 → 每单多算 0~9.6 元）。
        第二个才是真正收的钱。返回 (金额列表, 下一行下标)。"""
        vals = []
        k = j
        while k < len(lines) and len(vals) < 2:
            t = lines[k].strip()
            if t in ("¥", "￥"):
                k += 1
                continue
            v = _amount(t)
            if v is None or v < 0:
                break
            vals.append(v)
            k += 1
        return vals, k

    def negative_at(j: int):
        """减免值行：'-¥8' / '-￥10' / '-¥9（含本店补贴1）' 这种带括号说明的。
        返回 (负数金额, 下一行下标)。不是负数行就返回 (None, j+1)。"""
        if j >= len(lines):
            return None, j + 1
        tok = lines[j].strip()
        if tok in ("¥", "￥"):
            return None, j + 1
        m = re.match(r"^[-−－]\s*[¥￥]?\s*(-?\d[\d,]*(?:\.\d+)?)", tok)
        if not m:
            return None, j + 1
        try:
            return -float(m.group(1).replace(",", "")), j + 1
        except ValueError:
            return None, j + 1

    # 减免的名字不固定（美团红包/商家代金券优惠/门店新客立减/店铺满减/商品优惠券…），
    # 老代码只硬编码了「减配送费/满减优惠/新客立减」三个，90 单的减免就这么漏的。
    # 改成通用规则：任何「名字行 + 紧跟一个负金额行」都算减免 —— 名字就是那个非金额行。
    INFO_ONLY = {"已优惠", "放心吃（商家赠送）", "准时宝（商家赠送）", "准时宝（白金会员免费）",
                 "满赠优惠", "返3元商家券", "返5元商家券", "返8元商家券",
                 "满返商家代金券优惠", "到店免费测血压"}

    def is_name_line(j: int) -> str | None:
        """第 j 行能否当减免的名字行（第 j+1 行必须是个负金额）。"""
        if j < 0 or j + 1 >= len(lines):
            return None
        name = lines[j].strip()
        if not name or name in BUTTON_WORDS or name in ("¥", "￥", "合计"):
            return None
        if QTY_RE.match(name) or AMOUNT_RE.match(name):
            return None                      # 它自己就是个数字，不是名字
        if re.match(r"^[-−－]\s*[¥￥]?\s*\d", name):
            return None                      # '-¥9（含本店补贴1）' 也是值行，不是名字
        if any(k in name for k in ("已完成", "已取消", "已退款", "订单完成", "退款成功")):
            return None
        if re.search(r"\d{4}-\d{2}-\d{2}", name):
            return None
        v, _ = negative_at(j + 1)
        return name if v is not None else None

    i = 0
    while i < len(lines):
        l = lines[i]
        if l in ("打包费", "配送费"):
            vals, i2 = fee_values(i + 1)
            if vals:
                # 第二个金额才是实付（配送费原价+实付两行）；打包费恒 1 个。
                rec["fees"][l] = vals[-1]
                if len(vals) > 1:
                    rec["fees"][l + "_原价"] = vals[0]
                i = i2
                continue
        if l == "合计":
            v, i2 = value_at(i + 1)
            if v is not None:
                rec["total"] = v
                i = i2
                continue
        # 信息行（已优惠 ¥26.66 / 放心吃（商家赠送）¥0）：正向金额，原样留着，
        # 但不算进对账 —— 它是「一共优惠了多少」的重述，不是从总额里再减一次。
        if l in INFO_ONLY:
            v, i2 = value_at(i + 1)
            if v is not None:
                rec["discounts"][l] = v
                i = i2
                continue
        # 减免：名字行 + 负金额行
        nm = is_name_line(i)
        if nm is not None:
            v, i2 = negative_at(i + 1)
            if nm in INFO_ONLY:
                rec["discounts"][nm] = v          # 保留原文，但统计时要排除
            else:
                rec["discounts"][nm] = rec["discounts"].get(nm, 0) + v
            i = i2
            continue
        if l in ("减配送费", "满减优惠", "新客立减"):   # 旧写法兜底（无负号形态）
            v, i2 = value_at(i + 1)
            if v is not None:
                rec["discounts"][l] = v
                i = i2
                continue
        if l == "订单编号" and i + 1 < len(lines):
            rec["order_no"] = lines[i + 1]
            i += 2
            continue
        if l == "下单时间" and i + 1 < len(lines):
            rec["order_time"] = lines[i + 1]
            i += 2
            continue
        if l == "配送地址":
            addr = []
            j = i + 1
            while j < len(lines) and lines[j] not in ("配送服务", "订单编号", "下单时间"):
                addr.append(lines[j])
                j += 1
            rec["address"] = " ".join(addr)
            i = j
            continue
        if l == "备注" and i + 1 < len(lines):
            rec["remark"] = lines[i + 1]
            i += 2
            continue
        if rec["status"] is None and any(k in l for k in
                                         ("已完成", "已取消", "已退款", "订单完成", "退款成功")):
            rec["status"] = l
        i += 1
    return rec


def to_detail_record(parsed: dict, card: dict, raw_rel: str) -> dict:
    return {
        "order_no": parsed.get("order_no") or "",
        "shop": card.get("shop") or parsed.get("shop"),
        "status": parsed.get("status") or card.get("status"),
        "total": parsed.get("total") if parsed.get("total") is not None else card.get("total"),
        "order_time": parsed.get("order_time") or card.get("order_time"),
        "time_precision": "second" if parsed.get("order_time") else "minute",
        "items": parsed.get("items") or [],
        "fees": parsed.get("fees") or {},
        "discounts": parsed.get("discounts") or {},
        "address": parsed.get("address"),
        "remark": parsed.get("remark"),
        "list_sig": card.get("list_key") or "",
        "raw": raw_rel,
        "scraped_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "h5-detail",
        "problems": [] if parsed.get("items") else ["no-items"],
    }


def append_detail(rec: dict, replace_key: str = "") -> None:
    """追加一条详情。给了 replace_key 就地替换同订单号的旧行（补采用）。

    补采必须替换而不是追加 —— 同一个订单号落两行，统计时会把总额算两遍。
    整文件重写（有几百行，代价可忽略），写临时文件再 os.replace 保证原子。
    """
    path = os.path.join(DATA, "meituan-h5-detail-orders.jsonl")
    if not replace_key:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return
    want = replace_key[3:] if replace_key.startswith("no:") else replace_key
    rows = []
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    hit = False
    for i, r in enumerate(rows):
        if str(r.get("order_no") or "") == want:
            rows[i] = rec
            hit = True
    if not hit:
        rows.append(rec)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def load_detail_keys() -> set:
    """已有详情的键（订单号 + 店|分钟）—— 这些单不再点开。含 adb/H5 已覆盖的。"""
    keys: set = set()
    for f in ("meituan-h5-detail-orders.jsonl", "meituan-waimai-orders.jsonl",
              "meituan-h5-orders.jsonl"):
        p = os.path.join(DATA, f)
        if not os.path.isfile(p):
            continue
        for line in open(p, encoding="utf-8"):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("order_no"):
                keys.add("no:%s" % r["order_no"])
            if r.get("shop") and r.get("order_time"):
                keys.add("sm:%s|%s" % (_norm_shop(r["shop"]), r["order_time"][:16]))
    return keys


# --------------------------------------------------------------------------- #
# 命令
# --------------------------------------------------------------------------- #

def cmd_sample(args) -> None:
    """点进当前屏幕第一张卡，存详情原文 —— 解析器联调入口。"""
    restore_to_list(args)
    w = bg_window(args)
    prev_title = w["title"]
    rect = call("window_focus", {"pid": w["pid"], "title": args.title,
                                 "settle_s": 0.1}, timeout=60)["data"]["client_rect"]
    region = {"left": rect["left"], "top": rect["top"] + args.ui_top,
              "width": rect["width"], "height": rect["height"] - args.ui_top}
    shot = grab_region(region)
    rows = band_rows(ocr_lines(shot))
    cards = find_card_anchors(rows, region["height"], args.header_band)
    if not cards:
        raise SystemExit("当前屏幕没有可点的卡片（往下滚一屏再试）")
    card = cards[0]
    print("点击：", card["shop"], "status=", card["status"], file=sys.stderr)
    click_card(region, card)
    title = wait_title(prev_title, timeout=10)
    print("点击后标题:", repr(title[:50]), file=sys.stderr)
    if not title or args.title in title:
        back_to_list()
        raise SystemExit("点击后没有离开列表页 —— 已退回（未做进一步操作）")
    if "详情" not in title:
        back_to_list()
        raise SystemExit("点进的不是订单详情（标题=%r）—— 已退回" % title[:30])
    time.sleep(1.0)
    rect2 = call("window_focus", {"pid": w["pid"], "settle_s": 0.1},
                 timeout=60)["data"]["client_rect"]
    region2 = {"left": rect2["left"], "top": rect2["top"] + args.ui_top,
               "width": rect2["width"], "height": rect2["height"] - args.ui_top}
    expand_more(region2)
    txt = copy_all()
    os.makedirs(RAW, exist_ok=True)
    p = os.path.join(RAW, "sample_%d.txt" % (time.time() * 1000))
    with open(p, "w", encoding="utf-8") as f:
        f.write(txt)
    print("原文 %d 字 → %s" % (len(txt), p))
    print("---- 前 40 行 ----")
    for line in txt.splitlines()[:40]:
        print("  |", line)
    back_to_list()


def cmd_run(args) -> None:
    """逐单采集：点卡片 → 详情 → 展开全文 → 解析落盘 → 返回。

    跑动中鼠标归它（真点击），F12 可断单步，Ctrl+C 结束；每单落盘一次，
    中断不丢。已有详情的单（订单号或 店|分钟 命中）自动跳过。"""
    done = load_detail_keys()
    processed: set = set()
    n_new = n_skip = n_fail = 0
    hb = {"pid": os.getpid(), "started": time.strftime("%F %T"),
          "running": True, "mode": "detail", "new": 0, "skip": 0, "fail": 0}
    heartbeat(hb)
    t0 = time.time()
    os.makedirs(RAW, exist_ok=True)
    restore_to_list(args)

    try:
        while True:
            w = bg_window(args)
            prev_title = w["title"]
            rect = call("window_focus", {"pid": w["pid"], "title": args.title,
                                         "settle_s": 0.1}, timeout=60)["data"]["client_rect"]
            region = {"left": rect["left"], "top": rect["top"] + args.ui_top,
                      "width": rect["width"], "height": rect["height"] - args.ui_top}
            shot = grab_region(region)
            rows = band_rows(ocr_lines(shot))
            if not rows:
                raise SystemExit("整屏 OCR 为空 —— 页面被关了或屏幕黑了")
            check_leak(rows, shot)
            cards = parse_rows(rows, region["height"], args.header_band)
            anchors = find_card_anchors(rows, region["height"], args.header_band)
            if args.max_orders and n_new >= args.max_orders:
                print("到 --max-orders %d，收工" % args.max_orders, file=sys.stderr)
                break

            target = None
            for c in anchors:
                t_card = next((x for x in cards if x.get("shop") == c["shop"]
                               and x.get("status") == c["status"]), None)
                minute = (t_card or {}).get("order_time") or ""
                nshop = _norm_shop(c["shop"])
                if (nshop, minute[:16]) in processed:
                    continue
                if "sm:%s|%s" % (nshop, minute[:16]) in done:
                    n_skip += 1
                    processed.add((nshop, minute[:16]))
                    continue
                target = (c, t_card, nshop, minute[:16])
                break

            if target is None:
                joined_all = "".join(r["joined"] for r in rows)
                if BOTTOM_RE.search(joined_all):
                    print("到底了，收工", file=sys.stderr)
                    break
                call("scroll", {"delta": -3}, timeout=60)
                time.sleep(1.2 + random.uniform(0, 1.0))
                continue

            c, t_card, nshop, minute = target
            card_info = {"shop": c["shop"], "status": c["status"],
                         "order_time": (t_card or {}).get("order_time"),
                         "total": (t_card or {}).get("total"),
                         "list_key": "%s|%s" % (nshop, minute)}
            print("点开：%s %s" % (c["shop"][:20], minute), file=sys.stderr)
            first_sig = "".join(r["joined"] for r in rows)[:120]
            click_card(region, c)
            title = wait_title(prev_title, timeout=10)
            if title and "详情" not in title:
                # 有的卡 +75 会命中店铺链接 —— 退回换 +105 再试一次
                back_to_list()
                time.sleep(0.8)
                click_card(region, c, offset=105)
                title = wait_title(prev_title, timeout=10)
            if not title or args.title in title:
                print("  点击没跳转，跳过这张", file=sys.stderr)
                processed.add((nshop, minute))
                n_fail += 1
                back_to_list()
                continue
            if "详情" not in title:
                print("  两次都跳到了 %r 而不是详情，放弃这张" % title[:24], file=sys.stderr)
                processed.add((nshop, minute))
                n_fail += 1
                back_to_list()
                continue
            time.sleep(1.0)
            rect2 = call("window_focus", {"pid": w["pid"], "settle_s": 0.1},
                         timeout=60)["data"]["client_rect"]
            region2 = {"left": rect2["left"], "top": rect2["top"] + args.ui_top,
                       "width": rect2["width"], "height": rect2["height"] - args.ui_top}
            expand_more(region2)
            txt = copy_all()
            parsed = parse_detail_text(txt, known_shop=c["shop"])
            raw_name = "detail_%s_%d.txt" % (re.sub(r"[^0-9]", "", minute),
                                             int(time.time() * 1000) % 100000)
            raw_rel = os.path.join("work", "h5-detail", "raw", raw_name)
            with open(os.path.join(RAW, raw_name), "w", encoding="utf-8") as f:
                f.write(txt)
            rec = to_detail_record(parsed, card_info, os.path.relpath(raw_rel, DATA))
            ono = rec["order_no"]
            if ono and ("no:%s" % ono) in done:
                print("  （详情已存在，跳过）", file=sys.stderr)
            else:
                append_detail(rec)
                if ono:
                    done.add("no:%s" % ono)
                done.add("sm:%s|%s" % (nshop, minute))
                done.add(card_info["list_key"])
                n_new += 1
                print("  ✓ %s | %s | 商品 %d 行 | 合计 %s"
                      % (ono or "(无单号)", rec["order_time"], len(rec["items"]),
                         rec["total"]), file=sys.stderr)
            processed.add((nshop, minute))
            hb.update({"new": n_new, "skip": n_skip, "fail": n_fail,
                       "latest": rec["order_time"], "ts": time.strftime("%F %T")})
            heartbeat(hb)

            if not back_to_list():
                raise SystemExit("返回列表失败 —— 请人工看一眼后重跑（已采 %d 单不丢）" % n_new)
            time.sleep(0.8)
            for _ in range(3):                   # 校验滚动位置没被重置
                w = bg_window(args)
                rect3 = call("window_focus", {"pid": w["pid"], "title": args.title,
                                              "settle_s": 0.1}, timeout=60)["data"]["client_rect"]
                region3 = {"left": rect3["left"], "top": rect3["top"] + args.ui_top,
                           "width": rect3["width"], "height": rect3["height"] - args.ui_top}
                rows3 = band_rows(ocr_lines(grab_region(region3)))
                if "".join(r["joined"] for r in rows3)[:120] == first_sig:
                    break
                call("scroll", {"delta": -2}, timeout=60)
                time.sleep(1.0)
            time.sleep(random.uniform(0.8, 1.8))
    finally:
        hb.update({"running": False, "stopped": time.strftime("%F %T"),
                   "new": n_new, "skip": n_skip, "fail": n_fail,
                   "seconds": int(time.time() - t0)})
        heartbeat(hb)
        print(json.dumps({"new": n_new, "skip": n_skip, "fail": n_fail,
                          "seconds": int(time.time() - t0)}, ensure_ascii=False))


def cmd_reparse(args) -> None:
    """对已存原文离线重跑解析（改了 parse_detail_text 后不用重爬）。

    原地重写：按 raw 逐条重解析，用新结果替换落盘记录（同订单号覆盖）。
    老版本只对「盘上没有的 raw」追加一行 —— 改了解析器再跑它等于什么都没做，
    因为每条 raw 都已经在盘上了。列表页卡片提供 shop/status/total/order_time，
    重解析时优先沿用旧记录里的这些（原文里有时读不全店名）。
    """
    path = os.path.join(DATA, "meituan-h5-detail-orders.jsonl")
    rows = []
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    by_no = {str(r.get("order_no") or ""): r for r in rows if r.get("order_no")}
    by_raw = {os.path.basename(r.get("raw") or ""): r for r in rows if r.get("raw")}

    n_upd = n_new = n_skip = 0
    for f in sorted(os.listdir(RAW)):
        if not f.endswith(".txt") or f.startswith("sample"):
            continue
        txt = open(os.path.join(RAW, f), encoding="utf-8").read()
        parsed = parse_detail_text(txt)
        if not parsed.get("order_no"):
            n_skip += 1
            continue
        ono = str(parsed["order_no"])
        old = by_no.get(ono) or by_raw.get(f) or {}
        card = {"shop": old.get("shop") or parsed.get("shop"),
                "status": old.get("status"),
                "total": old.get("total"),
                "order_time": old.get("order_time") or parsed.get("order_time"),
                "list_key": old.get("list_sig") or ""}
        # total 以原文「合计」为准；旧记录里没有才回退到列表页读数
        rec = to_detail_record(parsed, card, os.path.join("work", "h5-detail", "raw", f))
        if parsed.get("total") is not None:
            rec["total"] = parsed["total"]
        if not rec.get("order_time"):
            rec["order_time"] = parsed.get("order_time")
            rec["time_precision"] = "second" if parsed.get("order_time") else "minute"
        if old:
            idx = rows.index(old)
            rows[idx] = rec
            by_no[ono] = rec
            by_raw[f] = rec
            n_upd += 1
        else:
            rows.append(rec)
            by_no[ono] = rec
            by_raw[f] = rec
            n_new += 1

    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, path)
    print(json.dumps({"updated": n_upd, "added": n_new, "no_order_no": n_skip,
                      "total_rows": len(rows)}, ensure_ascii=False))


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(description="美团 H5 订单详情采集 · 1.5 档（点击+剪贴板）")
    ap.add_argument("cmd", choices=["sample", "run", "reparse"], nargs="?", default="sample")
    ap.add_argument("--title", default=LIST_TITLE)
    ap.add_argument("--pid", type=int, default=0)
    ap.add_argument("--ui-top", type=int, default=100)
    ap.add_argument("--header-band", type=float, default=0.12)
    ap.add_argument("--max-orders", type=int, default=0, help="本次最多点开几单，0=不限")
    args = ap.parse_args()
    {"sample": cmd_sample, "run": cmd_run, "reparse": cmd_reparse}[args.cmd](args)


if __name__ == "__main__":
    main()

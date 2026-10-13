"""从保存的订单页 HTML 里解出 window.__INITIAL_STATE__，并入 detail 数据。

比 OCR 路线准得多：订单号、精确下单时间、总价、逐行实付全是接口原值。
用法：
    python code/mt_html_state.py                 # 看能解出什么，不写盘
    python code/mt_html_state.py --merge         # 只增不覆盖地并进 detail
    python code/mt_html_state.py --merge --files data/全部订单.html data/外卖订单.html
"""
from __future__ import annotations

import argparse
import collections
import datetime
import io
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, '..', 'data')
DETAIL = os.path.join(DATA, "meituan-h5-detail-orders.jsonl")
MARKER = "window.__INITIAL_STATE__="


def extract_state(path: str) -> dict | None:
    """从 HTML 里取出 __INITIAL_STATE__ 的 JSON。

    按花括号配对找结尾 —— 里面字符串含 '{' '}' 的情况很常见（商品名、地址），
    正则或 split('{', 1) 都会切错。字符串内的引号和转义要单独处理。
    """
    try:
        html = io.open(path, encoding="utf-8", errors="replace").read()
    except OSError as exc:
        print("读不了 %s：%s" % (path, exc), file=sys.stderr)
        return None
    i = html.find(MARKER)
    if i < 0:
        print("%s 里没有 %s" % (os.path.basename(path), MARKER), file=sys.stderr)
        return None
    start = html.find("{", i)
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for k in range(start, len(html)):
        c = html[k]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(html[start:k + 1])
                except ValueError as exc:
                    print("JSON 解析失败：%s" % exc, file=sys.stderr)
                    return None
    return None


def row_from(o: dict) -> dict | None:
    """列表接口的一条 order → 落盘格式。"""
    no = o.get("stringOrderId") or o.get("orderid")
    if not no:
        return None
    tm = amt = None
    for s in (o.get("orderinfo") or []):
        m = re.search(r"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2})", s)
        if m:
            tm = m.group(1).replace("T", " ")
        m2 = re.search(r"¥\s*([\d.]+)", s)
        if m2:
            amt = float(m2.group(1))
    items = [{"name": p.get("productName"), "spec": p.get("productSpec"),
              "qty": p.get("productCount") or 1,
              "paid": round((p.get("productAmount") or 0) / 100.0, 2),   # 接口给的是分
              "orig": None}
             for p in ((o.get("shopProductInfo") or {}).get("productList") or [])]
    return {
        "order_no": no,
        "shop": o.get("title"),
        "status": o.get("showstatus"),
        "total": amt,
        "order_time": tm,
        "time_precision": "minute",
        "items": items,
        "fees": {},            # 打包费/配送费只在详情页
        "discounts": {},       # 减免同理
        "address": None,
        "remark": None,
        "list_sig": "",
        "raw": "",
        "scraped_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "h5-html",
        "problems": ["no-fees"] if items else ["no-items"],
        "_note": "来自保存页的 __INITIAL_STATE__（列表接口原始 JSON），"
                 "商品行与总价精确；打包费/配送费/减免需详情页",
    }


def collect(files: list) -> list:
    out, seen = [], set()
    for path in files:
        st = extract_state(path)
        if not st:
            continue
        n = 0
        for o in (st.get("orderList") or []):
            r = row_from(o)
            if r and r["order_no"] not in seen:
                seen.add(r["order_no"])
                out.append(r)
                n += 1
        print("%s: %d 单" % (os.path.basename(path), n), file=sys.stderr)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="解保存页里的 __INITIAL_STATE__（免 OCR）")
    ap.add_argument("--files", nargs="*", default=None, help="HTML 路径，默认用 data/ 下那两个")
    ap.add_argument("--merge", action="store_true", help="并进 detail（只增不覆盖）")
    ap.add_argument("--backup", action="store_true", help="并之前先备份")
    args = ap.parse_args()

    files = args.files or [os.path.join(DATA, "全部订单.html"),
                           os.path.join(DATA, "外卖订单.html")]
    files = [f if os.path.isabs(f) else os.path.join(HERE, '..', f) for f in files]
    rows = collect(files)
    if not rows:
        raise SystemExit("没解出订单")
    tot = round(sum(r["total"] or 0 for r in rows), 2)
    print("共 %d 单，合计 %.2f，其中有商品明细 %d 单"
          % (len(rows), tot, sum(1 for r in rows if r["items"])), file=sys.stderr)

    if not args.merge:
        for r in rows[:20]:
            print("  %s %-26s %8s 商品%d行 %s"
                  % ((r["order_time"] or "?")[:16], (r["shop"] or "")[:26],
                     r["total"], len(r["items"]), r["order_no"]), file=sys.stderr)
        print("（加 --merge 才会写盘）", file=sys.stderr)
        return

    import shutil
    if args.backup:
        bak = DETAIL + ".bak-html-merge"
        if not os.path.exists(bak):
            shutil.copy2(DETAIL, bak)
            print("已备份 → %s" % os.path.basename(bak), file=sys.stderr)

    existing = []
    if os.path.isfile(DETAIL):
        for line in io.open(DETAIL, encoding="utf-8"):
            line = line.strip()
            if line:
                try:
                    existing.append(json.loads(line))
                except ValueError:
                    pass
    have = {r["order_no"] for r in existing if r.get("order_no")}
    added = [r for r in rows if r["order_no"] not in have]
    existing.extend(added)
    tmp = DETAIL + ".tmp"
    with io.open(tmp, "w", encoding="utf-8") as f:
        for r in existing:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, DETAIL)

    dup = [k for k, c in collections.Counter(
        r["order_no"] for r in existing if r.get("order_no")).items() if c > 1]
    print("新增 %d 单 / %.2f；现共 %d 行，总额 %.2f，重复订单号 %d"
          % (len(added), round(sum(r["total"] or 0 for r in added), 2),
             len(existing), round(sum(float(r.get("total") or 0) for r in existing), 2),
             len(dup)), file=sys.stderr)


if __name__ == "__main__":
    main()
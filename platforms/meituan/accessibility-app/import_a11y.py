"""把手机端无障碍服务采到的美团订单数据导入当前平台目录下的 data/。

来源约定（用户定的规矩）：
  - 读既有数据随便读；往既有文件里写入必须带来源标记，与 adb / H5 采的数据区分。
  - 所以：a11y 记录逐条强制校验 via=="a11y"，没有标记的直接进 rejected，绝不入库；
  - 默认只写独立文件（*-a11y.jsonl），旧文件一个字节不碰；
  - 只有显式给 --merge-into 才追加进 meituan-waimai-orders.jsonl / -items.jsonl，
    追加的每一行都保留 via 标记，且按 单号 + (店名,金额,日期) 去重，重跑不会重复追加。

用法（在 meituan/ 目录下）：
  手机上点「导出数据到 Download/meituan-a11y/」，然后：
    adb pull /sdcard/Download/meituan-a11y data/a11y-raw/download
  或直接把导出的 jsonl 拷进 data/a11y-raw/，然后：
    python accessibility-app/import_a11y.py              # 试算并写独立文件
    python accessibility-app/import_a11y.py --dry-run    # 只看报告不落盘
    python accessibility-app/import_a11y.py --merge-into # 新单追加进主文件（带 via 标记）
    python accessibility-app/import_a11y.py --src 路径    # 自定来源目录或单个 jsonl
"""
import argparse
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MEITUAN = os.path.dirname(HERE)
DATA = os.path.join(MEITUAN, "data")

ORDERS_NAME = "meituan-a11y-waimai-orders"
ITEMS_NAME = "meituan-a11y-waimai-items"
INCOMPLETE_NAME = "meituan-a11y-incomplete"

MAIN_ORDERS = os.path.join(DATA, "meituan-waimai-orders.jsonl")
MAIN_ITEMS = os.path.join(DATA, "meituan-waimai-items.jsonl")
A11Y_ORDERS = os.path.join(DATA, "meituan-waimai-orders-a11y.jsonl")
A11Y_ITEMS = os.path.join(DATA, "meituan-waimai-items-a11y.jsonl")
A11Y_INCOMPLETE = os.path.join(DATA, "meituan-incomplete-a11y.jsonl")
REJECTED = os.path.join(DATA, "a11y-raw", "rejected.jsonl")

DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def read_jsonl(path):
    out = []
    if not os.path.isfile(path):
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                print(f"  ! 跳过坏行 {os.path.basename(path)}: {line[:60]}...")
    return out


def key3(rec):
    """(店名, 金额, 日期) —— adb 侧 load_saved_keys 的口径。"""
    if not rec.get("shop") or rec.get("total") is None:
        return None
    d = rec.get("order_time") or rec.get("list_time") or ""
    m = DATE.search(d if isinstance(d, str) else "")
    if not m:
        return None
    return (rec["shop"], round(float(rec["total"]), 2), m.group())


def collect_src(src):
    """收集来源目录/文件里的 a11y 产物；多份导出按 order_no 取 scraped_at 最新的一份。"""
    paths = []
    if os.path.isdir(src):
        for pat in (f"{ORDERS_NAME}*.jsonl", f"{ITEMS_NAME}*.jsonl", f"{INCOMPLETE_NAME}*.jsonl"):
            paths.extend(glob.glob(os.path.join(src, pat)))
    elif os.path.isfile(src):
        paths = [src]
    if not paths:
        return [], [], []
    orders, items, incomplete = {}, {}, {}
    for p in sorted(paths):
        base = os.path.basename(p)
        bucket = None
        if base.startswith(ORDERS_NAME):
            bucket = orders
        elif base.startswith(ITEMS_NAME):
            bucket = items
        elif base.startswith(INCOMPLETE_NAME):
            bucket = incomplete
        else:
            continue
        for rec in read_jsonl(p):
            no = rec.get("order_no") or rec.get("sig") or json.dumps(rec, ensure_ascii=False)[:64]
            prev = bucket.get(no)
            if prev is None or (rec.get("scraped_at") or "") >= (prev.get("scraped_at") or ""):
                bucket[no] = rec
    return list(orders.values()), list(items.values()), list(incomplete.values())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", default=os.path.join(DATA, "a11y-raw"),
                    help="手机导出的 jsonl 所在目录（默认 data/a11y-raw/）")
    ap.add_argument("--merge-into", action="store_true",
                    help="把 a11y 独有的新单追加进 meituan-waimai-orders.jsonl / -items.jsonl（逐行带 via=a11y）")
    ap.add_argument("--dry-run", action="store_true", help="只打印报告，不写任何文件")
    args = ap.parse_args()

    raw_orders, raw_items, raw_incomplete = collect_src(args.src)
    if not raw_orders and not raw_incomplete:
        print(f"来源 {args.src} 里没有 a11y 产物（找 {ORDERS_NAME}*.jsonl 等）。")
        print("先在手机 App 上点「导出数据」，再 adb pull 或拷贝到该目录。")
        return 1

    # ---- 来源标记强制校验：没带 via=a11y 的一律拒收 ----
    rejected = []
    orders = [r for r in raw_orders if r.get("via") == "a11y" or _reject(rejected, r, "orders")]
    items = [r for r in raw_items if r.get("via") == "a11y" or _reject(rejected, r, "items")]
    incomplete = [r for r in raw_incomplete if r.get("via") == "a11y" or _reject(rejected, r, "incomplete")]

    # ---- 只读既有数据，算重合 ----
    old_nos, old_keys = set(), set()
    for path in (MAIN_ORDERS, os.path.join(DATA, "meituan-h5-orders.jsonl"),
                 os.path.join(DATA, "meituan-tuangou-orders.jsonl")):
        for rec in read_jsonl(path):
            if rec.get("order_no"):
                old_nos.add(str(rec["order_no"]))
            k = key3(rec)
            if k:
                old_keys.add(k)

    new_orders, overlap_no, overlap_key = [], 0, 0
    for rec in orders:
        no = str(rec.get("order_no") or "")
        if no and no in old_nos:
            overlap_no += 1
            continue
        k = key3(rec)
        if k and k in old_keys:
            overlap_key += 1
            continue
        new_orders.append(rec)
    new_items = [r for r in items
                 if str(r.get("order_no") or "") and str(r["order_no"]) not in old_nos]

    # ---- 报告 ----
    print(f"来源：{args.src}")
    print(f"  a11y 记录  订单 {len(orders)} ｜ 商品行 {len(items)} ｜ 待补 {len(incomplete)}"
          + (f" ｜ 拒收(缺 via=a11y) {len(rejected)}" if rejected else ""))
    print(f"对照既有数据（只读）：单号库 {len(old_nos)} ｜ (店名,金额,日期) 库 {len(old_keys)}")
    print(f"  单号重合 {overlap_no} ｜ (店名,金额,日期)重合 {overlap_key} ｜ a11y 独有新单 {len(new_orders)}")
    print(f"输出（{'dry-run，不落盘' if args.dry_run else '实际写入'}）：")
    print(f"  独立文件 {os.path.relpath(A11Y_ORDERS, MEITUAN)}  ← 全部 {len(orders)} 条（逐条带 via=a11y）")
    print(f"  独立文件 {os.path.relpath(A11Y_ITEMS, MEITUAN)}  ← 全部 {len(items)} 条")
    if incomplete:
        print(f"  独立文件 {os.path.relpath(A11Y_INCOMPLETE, MEITUAN)}  ← 待补 {len(incomplete)} 条")
    if rejected:
        print(f"  拒收记录 {os.path.relpath(REJECTED, MEITUAN)}  ← {len(rejected)} 条")
    if args.merge_into:
        print(f"  --merge-into：追加 {len(new_orders)} 条新单 → {os.path.relpath(MAIN_ORDERS, MEITUAN)}"
              f"（每行保留 via=a11y 标记，与 adb/H5 区分）")
        print(f"               追加 {len(new_items)} 条商品行 → {os.path.relpath(MAIN_ITEMS, MEITUAN)}")
    elif new_orders:
        print("  （要并入主文件再加 --merge-into；不并入则旧文件保持原样）")

    if args.dry_run:
        return 0

    # ---- 落盘 ----
    os.makedirs(os.path.dirname(REJECTED), exist_ok=True)
    _dump(A11Y_ORDERS, orders)
    _dump(A11Y_ITEMS, items)
    _dump(A11Y_INCOMPLETE, incomplete)
    _dump(REJECTED, rejected)
    if args.merge_into and new_orders:
        already = {str(r.get("order_no")) for r in read_jsonl(MAIN_ORDERS)
                   if r.get("via") == "a11y" and r.get("order_no")}
        with open(MAIN_ORDERS, "a", encoding="utf-8") as f:
            for rec in new_orders:
                if str(rec.get("order_no") or "") in already:
                    continue
                assert rec.get("via") == "a11y", "追加进主文件的记录必须带 via=a11y"
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        with open(MAIN_ITEMS, "a", encoding="utf-8") as f:
            for rec in new_items:
                if str(rec.get("order_no") or "") in already:
                    continue
                assert rec.get("via") == "a11y", "追加进主文件的记录必须带 via=a11y"
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print("完成。")
    return 0


def _reject(bucket, rec, kind):
    bucket.append(dict(rec, _reject_kind=kind, _reject_reason="missing via=a11y"))
    return False


def _dump(path, records):
    if not records:
        return
    with open(path, "w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    sys.exit(main())

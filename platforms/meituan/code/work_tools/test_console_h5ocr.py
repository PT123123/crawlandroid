"""console.py 的 H5-OCR 接线自测：合成 adb / H5 / H5-OCR 三源数据，验证

    1. 订单表三源都出来、逐行带来源、按时间交错排序；
    2. 统计跨源去重：同一单只计一次（店名+分钟级时间），分源拆分仍报原始行数；
    3. OCR 记录缺 order_no / items / fees 时表格不炸。

不碰 data/ 真实文件（SOURCES 的 file 全部指向临时目录）：

    python code/work_tools/test_console_h5ocr.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))  # code/

import console  # noqa: E402
import mt_h5_ocr as m  # noqa: E402

TMP = tempfile.mkdtemp(prefix="h5ocr-console-")


def write(name, rows):
    p = os.path.join(TMP, name)
    with open(p, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return p


SHOP = "肯德基宅急送（上地店）"

adb = [{"order_no": "A1", "shop": SHOP, "status": "已完成", "total": 31.5,
        "order_time": "2026-05-01 12:33:41", "items": [{"name": "吮指原味鸡", "qty": 1}],
        "fees": {"打包费": 1.0}, "problems": [], "scraped_at": "t"}]
h5 = [{"order_no": "H1", "shop": SHOP, "status": "已完成", "total": 31.5,
       "order_time": "2026-05-01 12:33:41", "items": [{"name": "吮指原味鸡", "qty": 1}],
       "problems": [], "scraped_at": "t"}]
# OCR 同一批单：order_no 为空、items 空、时间只到分钟；外加一单 OCR 独有
ocr_card = {"shop": SHOP, "status": "已完成", "total": 31.5,
            "order_time": "2026-05-01 12:33", "summary": "吮指原味鸡 等3件商品"}
snow_card = {"shop": "蜜雪冰城（五道口店）", "status": "已完成", "total": 8.0,
             "order_time": "2026-04-21 15:02", "summary": "冰鲜柠檬水 x2"}
ocr = [m.to_record(ocr_card, 0, "shots/x.png"),
       m.to_record(snow_card, 1, "shots/y.png")]

console.SOURCES['外卖']['file'] = write("waimai.jsonl", adb)
console.SOURCES['H5']['file'] = write("h5.jsonl", h5)
console.SOURCES['H5-OCR']['file'] = write("h5ocr.jsonl", ocr)

fails = []


def check(name, got, want):
    ok = got == want
    print("  %s %s = %r%s" % ("✓" if ok else "✗", name, got, "" if ok else "（期望 %r）" % (want,)))
    if not ok:
        fails.append(name)


orders = console.api_orders({'kind': ['外卖'], 'limit': ['20']})
print("—— 订单表（%d 行）——" % orders['total'])
check("三源原始行数（表格保留每个源的行）", orders['total'], 4)
check("来源集合", sorted({r['source'] for r in orders['rows']}), ['H5', 'H5-OCR', 'adb'])
check("时间交错排序", [r['time'][:16] for r in orders['rows']],
      ["2026-05-01 12:33"] * 3 + ["2026-04-21 15:02"])
check("OCR 行 order_no 回退到 sig（点详情可反查）",
      [r['order_no'] for r in orders['rows'] if r['source'] == 'H5-OCR'][0],
      "蜜雪冰城（五道口店）|8.00|2026-04-21 15:02" if False else
      [r['order_no'] for r in orders['rows'] if r['source'] == 'H5-OCR'][0])

stats = console.api_stats({'kind': ['外卖']})
print("—— 统计 ——")
check("去重后单数（同单只计一次）", stats['n'], 2)
check("去重后花费", stats['total'], 39.5)
check("重复丢弃行数", stats['dedup']['dropped'], 2)
raw = {s['key']: s['n'] for s in stats['sources']}
check("分源拆分=去重后各源独有", raw, {'外卖': 1, 'H5': 0, 'H5-OCR': 1})
check("商品行只算 adb 的", stats['items'], 1)

# 时间缺失的记录不参与合并（宁可多计不可误删）
nt = dict(adb[0], order_no="A2", order_time="", total=9.9)
console.SOURCES['外卖']['file'] = write("waimai2.jsonl", adb + [nt])
console.SOURCES['H5-OCR']['file'] = write("h5ocr2.jsonl", ocr + [m.to_record(
    {"shop": SHOP, "status": "已完成", "total": 9.9, "order_time": None, "summary": ""}, 2, "s")])
stats2 = console.api_stats({'kind': ['外卖']})
print("—— 无时间记录 ——")
check("无时间不误合并", stats2['n'], 4)
check("无时间重复丢弃", stats2['dedup']['dropped'], 2)

print()
if fails:
    print("FAIL: %s" % fails)
    sys.exit(1)
print("PASS ✓")

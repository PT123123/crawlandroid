"""mt_h5_ocr.py 的离线自测：合成订单列表截图 → OCR → 解析 → 去重落盘。

不碰真实浏览器、不碰账号、不写 data/（产物进系统临时目录）。
用 crawlbase venv 的 python 跑（有 rapidocr）：

    python code/work_tools/test_h5ocr_parse.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))  # code/

import mt_h5_ocr as m  # noqa: E402

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

W, H = 900, 1400
HEADER = int(H * 0.12)

#: (店名, 状态, 总价, 下单时间, 摘要, 按钮)
CARDS = [
    ("肯德基宅急送(上地店)", "已完成", 31.5, "2026-05-01 12:33", "吮指原味鸡 等3件商品", "再来一单"),
    ("胖橘闪送超市(萝岗店)", "待评价", 20.74, "2026-04-28 09:05", "纯牛奶 等9件商品", "去评价"),
    ("乡村基(中关村店)", "已完成", 26.0, "2026-04-25 18:40", "招牌回锅肉套餐 等2件商品", "再来一单"),
    ("蜜雪冰城(五道口店)", "已完成", 8.0, "2026-04-21 15:02", "冰鲜柠檬水 x2", ""),
    ("虚拟订单", "已完成", 99.0, "2026-04-18 11:20", "年卡商品", "去使用"),
    ("美团买菜(清河站)", "已退款", 45.6, "2026-04-15 08:55", "有机生菜 等5件商品", ""),
    ("肯德基宅急送(上地店)", "已完成", 41.0, "2026-04-10 21:18", "黄金鸡块 等4件商品", "再来一单"),
    ("太二酸菜鱼(海淀店)", "已取消", 128.0, "2026-04-06 12:00", "酸菜鱼二人套餐", ""),
]


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    path = r"C:\Windows\Fonts\msyhbd.ttc" if bold else r"C:\Windows\Fonts\msyh.ttc"
    if not os.path.isfile(path):
        path = r"C:\Windows\Fonts\msyh.ttc"
    return ImageFont.truetype(path, size)


def render(cards_shown, at_bottom=False, cut_last=0) -> Image.Image:
    """画一屏订单列表。cut_last=N 表示最后一单的下单时间/总价行被截掉（模拟滚动半截）。"""
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    f_shop, f_txt, f_btn = font(17, True), font(15), font(14)
    d.rectangle([0, 0, W, HEADER], fill="#FFF8F0")
    tabs = ["全部", "外卖", "团购", "待付款", "待收货", "待评价"]
    for i, t in enumerate(tabs):
        d.text((30 + i * 120, 20), t, font=f_txt, fill="#333")
    y = HEADER + 24
    for idx, (shop, st, total, t, summary, btn) in enumerate(cards_shown):
        last = idx == len(cards_shown) - 1
        d.text((30, y), shop, font=f_shop, fill="#222")
        d.text((W - 110, y), st, font=f_txt, fill="#999")
        y += 34
        d.text((30, y), summary, font=f_txt, fill="#666")
        y += 30
        if not (last and cut_last >= 1):
            d.text((30, y), "下单时间:%s" % t, font=f_txt, fill="#666")
        y += 30
        if not (last and cut_last >= 2):
            d.text((30, y), "总价:¥%.2f" % total, font=f_txt, fill="#222")
        if btn and not (last and cut_last >= 2):
            d.text((W - 130, y - 4), btn, font=f_btn, fill="#FF6F0F")
        y += 56
        if at_bottom and last:
            d.text((W // 2 - 40, H - 60), "没有更多了", font=f_txt, fill="#BBB")
    return img


def ocr_rows(img: Image.Image):
    tmp = tempfile.mkdtemp(prefix="h5ocr-test-")
    p = os.path.join(tmp, "shot.png")
    img.save(p)
    lines = m.ocr_lines(p)
    return m.band_rows(lines)


def main() -> None:
    rows0 = ocr_rows(render(CARDS[:6], cut_last=2))
    rows1 = ocr_rows(render(CARDS[3:9], cut_last=2))
    rows2 = ocr_rows(render(CARDS[5:], at_bottom=True))

    got = {}
    for rows in (rows0, rows1, rows2):
        for c in m.parse_rows(rows, H, 0.12):
            if not c["shop"]:
                continue
            k = m.card_key(c)
            old = got.get(k)
            if old is None or (old["total"] is None and c["total"] is not None):
                got[k] = c

    print("—— 解析结果（%d 张屏 → %d 个去重订单）——" % (3, len(got)))
    for c in sorted(got.values(), key=lambda c: c["order_time"] or "", reverse=True):
        print("  %s | %-14s | %6s | %s" % (c["order_time"], c["status"],
                                           c["total"], c["shop"][:18]))

    fails = []
    if len(got) != len(CARDS):
        fails.append("订单数 %d != 期望 %d" % (len(got), len(CARDS)))
    for shop, st, total, t, _, _ in CARDS:
        c = got.get("%s|%s" % (shop, t))
        if c is None:
            fails.append("缺单：%s @ %s" % (shop, t))
            continue
        if c["total"] != total:
            fails.append("总价 %s: 得 %r 期望 %r" % (shop, c["total"], total))
        if c["status"] != st:
            fails.append("状态 %s: 得 %r 期望 %r" % (shop, c["status"], st))

    # 落盘 + 合并：同屏跑两遍不应出现重复
    tmp = tempfile.mkdtemp(prefix="h5ocr-merge-")
    class A:  # noqa: E801 - 简易 args 桩
        orders = os.path.join(tmp, "orders.jsonl")
        no_merge = False
    m.write_orders(got, A())
    m.write_orders(got, A())
    n_lines = sum(1 for l in open(A.orders, encoding="utf-8") if l.strip())
    if n_lines != len(CARDS):
        fails.append("合并后行数 %d != %d（重复或丢行）" % (n_lines, len(CARDS)))
    rec0 = json.loads(open(A.orders, encoding="utf-8").readline())
    for k in ("sig", "shop", "status", "total", "order_time", "items_summary",
              "source", "problems", "time_precision"):
        assert k in rec0, "落盘记录缺字段 %s" % k

    # _parse_time 的脏输入
    for dirty, want in [("下单时间:2026-05-0112:33", "2026-05-01 12:33"),
                        ("下单时间 2026年5月1日 9:05", "2026-05-01 09:05"),
                        ("下单时间:2026-04-21 15:02", "2026-04-21 15:02")]:
        got_t = m._parse_time(dirty.replace(" ", ""))
        if got_t != want:
            fails.append("_parse_time(%r) = %r, 期望 %r" % (dirty, got_t, want))

    print("\n—— 合并落盘 OK（%d 行，首行字段齐）——" % n_lines)
    if fails:
        print("\nFAIL:")
        for f in fails:
            print("  ✗", f)
        sys.exit(1)
    print("\nPASS ✓")


if __name__ == "__main__":
    main()

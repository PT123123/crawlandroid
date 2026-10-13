"""uiautomator XML dump → 文本行格式（供 Java 解析器离线自测用）。

输出每行一个节点：x1<TAB>y1<TAB>x2<TAB>y2<TAB>text
text 里的制表/换行转成 \\t / \\n，与 Java 侧 Lines.unescape 对应。

用法:
    python tools/xml_to_lines.py FILE.xml...       # 逐文件打印统计
    python tools/xml_to_lines.py --out FILE.txt FILE.xml
"""
import html
import json
import re
import sys
import xml.etree.ElementTree as ET


def nodes_of(path):
    root = ET.parse(path).getroot()
    out = []
    for n in root.iter("node"):
        text = (n.get("text") or "").strip() or (n.get("content-desc") or "").strip()
        bounds = n.get("bounds") or ""
        m = re.match(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]", bounds)
        if not m:
            continue
        x1, y1, x2, y2 = map(int, m.groups())
        if x2 <= x1 or y2 <= y1:
            continue
        if not text:
            continue
        out.append({"t": text, "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                    "rid": (n.get("resource-id") or "")})
    return out


def write_lines(nodes, fh):
    for n in nodes:
        t = n["t"].replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")
        fh.write(f"{n['x1']}\t{n['y1']}\t{n['x2']}\t{n['y2']}\t{t}\n")


if __name__ == "__main__":
    args = sys.argv[1:]
    out = None
    if args and args[0] == "--out":
        out, args = args[1], args[2:]
    for path in args:
        nodes = nodes_of(path)
        joined = " ".join(n["t"] for n in nodes)
        kind = "list" if "搜索我的订单" in joined else ""
        if "订单号码" in joined or ("实付款" in joined and "下单时间" in joined):
            kind = (kind + "+detail").strip() or "detail"
        if "滑块验证" in joined:
            kind = (kind + "+captcha").strip() or "captcha"
        if not kind:
            kind = "other"
        print(f"{path}: {len(nodes)} nodes  kind={kind}")
        if out:
            with open(out, "w", encoding="utf-8") as fh:
                write_lines(nodes, fh)
            print(f"  -> {out}")

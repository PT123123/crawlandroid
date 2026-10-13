"""美团 H5「全部订单」采集 —— 走 crawlbase 第 2 档（你自己的真 Edge + 调试端口）。

数据源是 i.meituan.com/mttouch/page/order 背后的接口：

    GET /mttouch/api/order/getOrderList?token=&lastOrderTime=&status=&categoryid=&openType=
    -> {code, message, data: {total, lastOrderTime, orderList[]}}

每页 20 条，用响应里的 lastOrderTime 当下页游标，orderList 为空即到底。

为什么用「页面内 fetch」而不是第 5 档裸协议：这个页面加载时注入了
H5guard.init({xhrHook:true, fetchHook:true, domains:['i.meituan.com']})，
同源请求会被自动补上签名头；在页面里发请求就白拿这套签名。

token 只从环境变量 MT_H5_URL 读取，且只存在于浏览器地址栏 —— 本脚本与所有
产物文件都不写入 token。

    export MT_H5_URL='https://i.meituan.com/mttouch/page/order?userId=...&token=...'
    python mt_h5.py check     # 看登录态与首页规模
    python mt_h5.py run       # 翻页采集并落盘
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import random
import re
import subprocess
import sys
import time

CRAWBASE_HOME = os.environ.get("CRAWBASE_HOME") or os.path.join(
    os.path.expanduser("~"), "Desktop", "crawlbase")
TIER2_CLI = os.path.join(CRAWBASE_HOME, "tier2_real_browser_cdp", "cli.py")
PY = next((p for p in (os.path.join(CRAWBASE_HOME, ".venv", "Scripts", "python.exe"),
                       os.path.join(CRAWBASE_HOME, ".venv", "bin", "python"))
           if os.path.isfile(p)), sys.executable)
PORT = int(os.environ.get("MT_H5_PORT", "9222"))
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, '..', 'data')
WORK = os.path.join(DATA, "work", "h5")

#: crawlbase 用 url_contains 在同起浏览器的多个标签里选中订单页
TAB = "mttouch/page/order"

# 列表页给出的字段有限；orderinfo 里只有下单时间和总价两行文本
TOTAL_RE = re.compile(r"总价[:：]\s*¥?\s*([\d.,]+)")
LIST_TIME_RE = re.compile(r"下单时间[:：]\s*([\d\-/ :.]+)")


def call(action: str, params: dict | None = None, timeout: int = 120, tab: bool = True) -> dict:
    """调 crawlbase 第 2 档；stdout 恒为一个信封 JSON，非 0 退出码在这里抛错。"""
    req = {"tier": 2, "action": action,
           "params": dict({"url_contains": TAB} if tab else {}, **(params or {}), port=PORT)}
    p = subprocess.run([PY, TIER2_CLI, "--request", "-"], input=json.dumps(req),
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout)
    try:
        env = json.loads(p.stdout)
    except json.JSONDecodeError:
        raise RuntimeError("crawlbase 未返回 JSON (rc=%d): %s" % (p.returncode,
                             (p.stdout or p.stderr)[:400]))
    if not env.get("ok"):
        err = env.get("error", {})
        raise RuntimeError("%s 失败 [%s] %s | %s" % (action, err.get("code"),
                           err.get("message"), err.get("hint")))
    return env


def eval_js(expression: str, await_promise: bool = True, timeout: int = 120):
    return call("eval", {"expression": expression, "await_promise": await_promise},
                timeout=timeout)["data"]["result"]


def browser_ready() -> bool:
    try:
        call("status", timeout=20, tab=False)
        return True
    except Exception:
        return False


def has_order_tab() -> bool:
    try:
        targets = call("targets", tab=False, timeout=20)["data"].get("targets") or []
    except Exception:
        return False
    return any(TAB in (t.get("url") or "") for t in targets)


def ensure_page(url: str) -> None:
    """把第 2 档浏览器开到有 i.meituan.com 订单页的那一格，后续 fetch 全在同源里发。"""
    if not browser_ready():
        call("launch", {"browser": "edge", "profile_mode": "persistent", "url": url},
             timeout=180, tab=False)
    elif not has_order_tab():
        call("open", {"url": url, "wait_until": "networkidle"}, timeout=120, tab=False)
    if not json.loads(eval_js("String(!!(window.__INITIAL_STATE__&&"
                              "window.__INITIAL_STATE__.isLogin))", await_promise=False)):
        raise SystemExit("页面报未登录：在 crawlbase 起的 Edge 窗口里登录一次再跑")


SSR_SNAPSHOT = """(() => JSON.stringify({
  href: location.href.split('?')[0],
  isLogin: !!(window.__INITIAL_STATE__ && window.__INITIAL_STATE__.isLogin),
  lastOrderTime: (window.__INITIAL_STATE__ || {}).lastOrderTime,
  orderList: (window.__INITIAL_STATE__ || {}).orderList || [],
  categoryList: (window.__INITIAL_STATE__ || {}).categoryList || []
}))()"""


def api_page(last_order_time: int, status: int, categoryid: str, open_type: str) -> dict:
    cid = re.sub(r"[^0-9]", "", categoryid or "")
    js = """(async () => {
  const t = new URLSearchParams(location.search).get('token') || '';
  const q = new URLSearchParams({token: t, lastOrderTime: '%d', status: '%d',
                                 categoryid: '%s', openType: '%s'});
  const r = await fetch('/mttouch/api/order/getOrderList?' + q.toString(),
                        {credentials: 'include'});
  let j = null; try { j = JSON.parse(await r.text()); } catch (e) {}
  return JSON.stringify({http: r.status, code: j && j.code, message: j && j.message,
                         data: (j && j.data) || null});
})()""" % (int(last_order_time), int(status), cid, re.sub(r"[^0-9A-Za-z_]", "", open_type or ""))
    return json.loads(eval_js(js))


def cents(v):
    return round(v / 100.0, 2) if isinstance(v, (int, float)) else None


def parse_price(o):
    for line in o.get("orderinfo") or []:
        m = TOTAL_RE.search(line)
        if m:
            return float(m.group(1).replace(",", ""))
    return None


def fmt_time(ts):
    if not isinstance(ts, (int, float)):
        return None
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def normalize(o: dict, page: int) -> dict:
    items = []
    for i, p in enumerate((o.get("shopProductInfo") or {}).get("productList") or [], 1):
        items.append({"idx": i, "name": p.get("productName"),
                      "spec": p.get("productSpec"), "qty": p.get("productCount"),
                      "paid": cents(p.get("productAmount")),
                      "product_id": p.get("productId"),
                      "product_sub_id": p.get("productSubId")})
    problems = []
    total = parse_price(o)
    if total is None:
        problems.append("no-total")
    if not items:
        problems.append("empty-items")
    order_no = o.get("stringOrderId") or ""
    if not order_no:
        problems.append("no-order-no")
    return {
        "sig": "|".join([o.get("title") or "", "%.2f" % total if total is not None else "",
                         "", fmt_time(o.get("ordertime")) or ""]),
        "order_no": order_no,
        "shop": o.get("title"),
        "status": o.get("showstatus"),
        "total": total,
        "order_time": fmt_time(o.get("ordertime")),
        "orderinfo": o.get("orderinfo") or [],
        "category": o.get("catename"),
        "partner_id": o.get("partnerid"),
        "sub_cate_id": o.get("subCateId"),
        "allstatus": o.get("allstatus"),
        "poi_id_str": o.get("poiIdStr"),
        "shop_id": (o.get("shopProductInfo") or {}).get("shopId"),
        "detail_url": o.get("orderDetail"),
        "buttons": [b.get("text") for b in o.get("buttons") or []],
        "items": items,
        "page": page,
        "scraped_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "h5-mttouch",
        "problems": problems,
    }


def write_jsonl(path: str, rows) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def compare_existing(orders) -> str:
    path = os.path.join(DATA, "meituan-waimai-orders.jsonl")
    if not os.path.isfile(path):
        return "（没有 meituan-waimai-orders.jsonl，跳过比对）"
    app = {json.loads(l).get("order_no") for l in open(path, encoding="utf-8") if l.strip()}
    h5 = {o["order_no"] for o in orders if o["order_no"]}
    both = h5 & {x for x in app if x}
    return ("App 端 %d 单 / H5 端 %d 单 / 两边都有 %d 单 / H5 独有 %d 单 / App 独有 %d 单"
            % (len([x for x in app if x]), len(h5), len(both), len(h5 - app), len(app - h5)))


def cmd_check(url: str, args=None) -> None:
    ensure_page(url)
    ssr = json.loads(eval_js(SSR_SNAPSHOT, await_promise=False))
    print(json.dumps({"page": ssr["href"], "isLogin": ssr["isLogin"],
                      "ssr_orders": len(ssr["orderList"]),
                      "lastOrderTime": ssr["lastOrderTime"],
                      "categories": [c.get("title") for c in ssr["categoryList"]]},
                     ensure_ascii=False, indent=1))


def cmd_run(url: str, args) -> None:
    ensure_page(url)
    ssr = json.loads(eval_js(SSR_SNAPSHOT, await_promise=False))
    if not ssr["isLogin"]:
        raise SystemExit("未登录")
    cursor = ssr["lastOrderTime"]
    raw_pages, orders = [{"from": "ssr", "data": {"orderList": ssr["orderList"],
                                                  "lastOrderTime": cursor}}], []
    seen = set()

    def absorb(order_list, page_no):
        added = 0
        for o in order_list:
            rec = normalize(o, page_no)
            if rec["order_no"] and rec["order_no"] in seen:
                continue
            if rec["order_no"]:
                seen.add(rec["order_no"])
            orders.append(rec)
            added += 1
        return added

    absorb(ssr["orderList"], 1)
    page = 1
    while True:
        if args.max_pages and page >= args.max_pages:
            print("到 --max-pages 上限，停在本页(%d)" % page, file=sys.stderr)
            break
        time.sleep(args.delay + random.uniform(0, args.jitter))
        resp = api_page(cursor, args.status, args.categoryid, args.open_type)
        if resp.get("http") != 200 or resp.get("code") not in (0, None) or not resp.get("data"):
            print("接口异常，停止翻页：http=%s code=%s message=%s"
                  % (resp.get("http"), resp.get("code"), resp.get("message")), file=sys.stderr)
            break
        page += 1
        data = resp["data"]
        raw_pages.append({"from": "api", "page": page, "data": data})
        n = absorb(data.get("orderList") or [], page)
        cursor = data.get("lastOrderTime") or cursor
        print("第 %d 页 +%d 条（累计 %d），游标 %s" % (page, n, len(orders), cursor),
              file=sys.stderr)
        if not n or not data.get("orderList"):
            break

    os.makedirs(WORK, exist_ok=True)
    with open(os.path.join(WORK, "raw-pages.jsonl"), "w", encoding="utf-8") as f:
        for p in raw_pages:
            f.write(json.dumps(p, ensure_ascii=False) + "\n")
    write_jsonl(os.path.join(HERE, args.orders), orders)
    flat = []
    for o in orders:
        for it in o["items"]:
            row = dict(it)
            row.update({"shop": o["shop"], "order_no": o["order_no"],
                        "order_time": o["order_time"], "order_total": o["total"],
                        "order_status": o["status"], "category": o["category"],
                        "scraped_at": o["scraped_at"]})
            flat.append(row)
    write_jsonl(os.path.join(HERE, args.items), flat)

    bad = [o for o in orders if o["problems"]]
    print(json.dumps({
        "orders": len(orders), "items": len(flat), "pages": len(raw_pages),
        "with_problems": len(bad),
        "time_range": [min((o["order_time"] for o in orders if o["order_time"]), default=None),
                       max((o["order_time"] for o in orders if o["order_time"]), default=None)],
        "vs_app": compare_existing(orders),
        "out": [args.orders, args.items, os.path.join(DATA, "work", "h5", "raw-pages.jsonl")],
    }, ensure_ascii=False, indent=1))


def main() -> None:
    ap = argparse.ArgumentParser(description="美团 H5 全部订单采集（crawlbase 第 2 档）")
    ap.add_argument("cmd", choices=["check", "run"], nargs="?", default="check")
    ap.add_argument("--status", type=int, default=0, help="页签：0=全部")
    ap.add_argument("--categoryid", default="", help="分类：1美食 6外卖 …空=全部")
    ap.add_argument("--open-type", default="")
    ap.add_argument("--max-pages", type=int, default=0, help="0=一直翻到底")
    ap.add_argument("--delay", type=float, default=2.0)
    ap.add_argument("--jitter", type=float, default=2.5)
    ap.add_argument("--orders", default=os.path.join(DATA, "meituan-h5-orders.jsonl"))
    ap.add_argument("--items", default=os.path.join(DATA, "meituan-h5-items.jsonl"))
    args = ap.parse_args()

    url = os.environ.get("MT_H5_URL", "").strip()
    if not url:
        raise SystemExit("先 export MT_H5_URL='<带 token 的订单列表页地址>'（token 不落盘）")
    if "i.meituan.com" not in url:
        raise SystemExit("MT_H5_URL 看起来不是 i.meituan.com 的订单页")

    random.seed()
    (cmd_check if args.cmd == "check" else cmd_run)(url, args)


if __name__ == "__main__":
    main()

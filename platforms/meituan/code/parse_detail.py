"""Parse one order-detail screen: product rows + fee/total lines.

Covers both page flavours seen in the app:
  A 外卖/超市 (WMOrderDetailActivity): 实付 + 规格 + 数量 + 打包费/配送费/实付款
  B 拼好饭 (MSCActivity container):   拼单价 + "x 1" + 实付(total)
"""
import re

import mt

Y_TOL = 26
GAP = 18                     # x-gap that separates two price clusters
STOP_WORDS = {'商品费用', '专属权益', '订单信息', '更多推荐', '实付', '实付款',
              '查看更多', '展开更多', '更多超值套餐即将上架，敬请期待！'}


def bands():
    """Read the screen metrics at call time: the same page is laid out by fractions, and a
    phone and a pad disagree on where the price column starts."""
    w, h = mt.W, mt.H
    return 0.18 * w, 0.45 * w, 0.76 * w, w, h


def _cy(n):
    return (n['y1'] + n['y2']) / 2


def _clusters(nodes):
    """Split one row's right-side nodes into visually separate price groups."""
    out = []
    for n in sorted(nodes, key=lambda n: n['x1']):
        if not out or n['x1'] - out[-1][-1]['x2'] > GAP or n['text'].startswith(('¥', '￥')):
            out.append([n])
        else:
            out[-1].append(n)
    return out


def _amount(s):
    m = re.search(r'(\d[\d,]*(?:\.\d+)?)', s.replace('\u2006', ' '))
    return float(m.group(1).replace(',', '')) if m else None


def _row_clusters(ns, yc, tol=Y_TOL):
    """All price clusters on one row, left to right (a struck-through original may lead)."""
    _, _, RIGHT_X, _, _ = bands()
    band = [n for n in ns if n['x1'] >= RIGHT_X and abs(_cy(n) - yc) < tol and n['text'] != '实付']
    if not band:
        return []
    return [(''.join(x['text'] for x in sorted(g, key=lambda x: x['x1'])), _amount(''.join(
        x['text'] for x in sorted(g, key=lambda x: x['x1'])))) for g in _clusters(band)]


def _row_price(ns, yc, tol=Y_TOL, pick='single'):
    cl = _row_clusters(ns, yc, tol)
    if not cl:
        return '', None
    grp = cl[-1] if pick == 'last' else (cl[0] if len(cl) == 1 else (''.join(t for t, _ in cl), None))
    return grp


def _qty(ns, nm):
    """数量: N (外卖 layout) or a standalone 'x' + digits line (拼好饭 layout)."""
    _, _, _, w, h = bands()
    for n in ns:
        if n['text'].startswith('数量') and nm['y1'] - 4 <= n['y1'] <= nm['y2'] + 0.075 * h:
            m = re.search(r'\d+', n['text'])
            if m:
                return m.group(), True
    row = [x for x in ns if 0.06 * w <= x['x1'] < 0.65 * w and nm['y2'] - 25 <= _cy(x) <= nm['y2'] + 0.065 * h]
    txt = ''.join(x['text'] for x in sorted(row, key=lambda x: x['x1'])).replace(' ', '')
    m = re.fullmatch(r'[x×X](\d+)', txt)
    return (m.group(1), False) if m else (None, False)


def parse_screen(ns):
    name_lo, name_hi, RIGHT_X, w, h = bands()
    names = [n for n in ns
             if name_lo <= n['x1'] <= name_hi and n['x2'] > 0.66 * w
             and n['text'] not in STOP_WORDS
             and not re.match(r'^(规格|数量|实付|¥|￥|[0-9]|第|\[|查看更多|展开商品|发现同款)', n['text'])]
    raw = []
    for nm in sorted(names, key=lambda n: n['y1']):
        yc = _cy(nm)
        below = [n for n in ns if nm['y1'] - 4 <= _cy(n) <= nm['y2'] + 0.06 * h]
        spec = next((n for n in below if n['text'].startswith('规格')), None)
        q, qtext = _qty(ns, nm)
        qty = int(q) if q else None
        paid_text, paid = _row_price(ns, yc)
        if spec:
            orig_text, orig = _row_price(ns, _cy(spec), pick='last')
        else:
            orig_text, orig = '', None
        raw.append({'name': nm['text'].replace('\u2006', ' ').strip(),
                     'spec': re.sub(r'^规格[:：]\s*', '', spec['text']).strip() if spec else '',
                     'qty': qty,
                     'paid_text': paid_text, 'paid': paid,
                     'orig_text': orig_text, 'orig': orig,
                     'y': nm['y1'], 'sig': nm['text'], '_qtext': qtext})

    # A title line with no price of its own is the option/spec sub-line of the row above
    # (拼好饭 layout); plain text lines further down (address, phone) are dropped.
    rows = []
    for r in raw:
        if r['paid'] is None and not r['spec'] and not r.pop('_qtext', False):
            prev = rows[-1] if rows else None
            if prev and 0 < r['y'] - prev['y'] <= 190:
                prev['spec'] = (prev['spec'] + ' / ' + r['name']) if prev['spec'] else r['name']
            continue
        r.pop('_qtext', None)
        rows.append(r)

    meta = {}
    fee_lines = {}
    left_band = 0.20 * w
    for label, pick, alt in (('打包费', 'single', None), ('配送费', 'last', None),
                             ('实付款', 'single', '实付')):
        n = next((x for x in ns if x['text'] == label and x['x1'] < left_band), None)
        if n is None and alt:
            cands = [x for x in ns if x['text'] == alt and x['x1'] < left_band]
            n = cands[-1] if cands else None   # 拼好饭: the standalone 实付 line is the order total
        if n:
            txt, val = _row_price(ns, _cy(n), tol=30, pick=pick)
            meta[label] = val
            fee_lines[label] = {'text': txt, 'values': [v for _, v in _row_clusters(ns, _cy(n), 30) if v is not None]}
    meta['fee_lines'] = fee_lines
    exp = next((n for n in ns if n['text'].startswith('展开商品')), None)
    if exp:
        meta['expand'] = exp['text']
        meta['expand_xy'] = ((exp['x1'] + exp['x2']) // 2, (exp['y1'] + exp['y2']) // 2)
    shop = next((n for n in ns if n['x1'] < 0.12 * w and 0.28 * h < n['y1'] < 0.98 * h
                 and re.search(r'(超市|小吃|店)）|(超市|小吃|店)\)', n['text'])), None)
    if shop:
        meta['shop_detail'] = shop['text']
    return rows, meta

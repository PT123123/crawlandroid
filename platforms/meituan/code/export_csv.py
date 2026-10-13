"""Flat CSV of scraped 美团外卖 order items (UTF-8 BOM for Excel)."""
import csv, json, os

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, '..', 'data')
SRC = os.path.join(DATA, 'meituan-waimai-items.jsonl')
OUT = os.path.join(DATA, 'meituan-waimai-items.csv')

COLS = ['下单时间', '下单日期', '订单号', '店铺', '订单状态', '订单实付', '序号', '商品', '规格',
        '数量', '实付单价', '原价单价', '折扣', '列表页时间', '抓取时间']


def main():
    rows = [json.loads(l) for l in open(SRC, encoding='utf-8') if l.strip()]
    rows.sort(key=lambda r: (r.get('order_time') or r.get('list_time') or '',
                             r.get('order_no') or '', r['idx']))
    with open(OUT, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(COLS)
        for r in rows:
            t = r.get('order_time') or ''
            disc = round(r['paid'] / r['orig'], 3) if r.get('paid') and r.get('orig') else ''
            w.writerow([t, t[:10], r.get('order_no'), r.get('shop'), r.get('order_status'),
                        r.get('order_total'), r['idx'], r['name'], r['spec'], r['qty'],
                        r.get('paid'), r.get('orig'), disc, r.get('list_time'), r.get('scraped_at')])
    print(f'{len(rows)} item rows -> {OUT}')


if __name__ == '__main__':
    main()

"""data/raw 的原始 dump → data/analysis 的商品、关键词和报告。

只读 raw，绝不回写；同一份 raw 反复跑结果一致。
详情商品按 card_key 归并多屏，列表卡片单独出一份，两边可以对账。
"""
import argparse
import glob
import json
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pddparse  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.abspath(os.path.join(HERE, '..', 'data', 'raw'))
OUT = os.path.abspath(os.path.join(HERE, '..', 'data', 'analysis'))


def collect(raw_dir):
    screens, events, keywords, bad = [], [], [], []
    for path in sorted(glob.glob(os.path.join(raw_dir, '**', '*.jsonl'), recursive=True)):
        for record in pddparse.iter_jsonl(path):
            if '__bad_line__' in record:
                bad.append(record['__bad_line__'])
                continue
            name = os.path.basename(path)
            if name.startswith('screens_'):
                screens.append(record)
            elif name.startswith('events_'):
                events.append(record)
            elif name == 'keywords.jsonl':
                keywords.append(record)
    return screens, events, keywords, bad


def merge_details(screens):
    """同一 card_key 的多屏合并成一份商品；字段谁先拿到算谁的，空值不覆盖已有值。"""
    grouped = {}
    for record in screens:
        if record.get('page') != 'detail':
            continue
        parsed = pddparse.parse_detail(record)
        key = parsed['card_key'] or parsed['screen_id']
        current = grouped.get(key)
        if current is None:
            grouped[key] = parsed
            parsed['screens'] = [parsed['screen_id']]
            continue
        current['screens'].append(parsed['screen_id'])
        for field, value in parsed.items():
            if field in ('screens', 'screen_id', 'ts', 'detail_screen'):
                continue
            if field == 'params':
                current['params'] = merge_params(current.get('params', []), value)
            elif isinstance(value, list):
                merged = list(dict.fromkeys(current.get(field, []) + value))
                if merged:
                    current[field] = merged
            elif current.get(field) in (None, '', []) and value not in (None, ''):
                current[field] = value
        current['missing_fields'] = [
            field for field in ('title', 'price', 'sales_count') if current.get(field) in (None, '')
        ]
        current['screen_count'] = len(current['screens'])
    return list(grouped.values())


def merge_params(existing, incoming):
    """参数行按名字合并：同名保留已有值，新名追加；dict 不能进 dict.fromkeys。"""
    by_name = {}
    for row in existing + incoming:
        name = row.get('name', '')
        if not name:
            continue
        if name not in by_name or not by_name[name].get('value'):
            by_name[name] = row
    return list(by_name.values())


def list_cards(screens):
    rows = []
    for record in screens:
        if record.get('page') != 'list':
            continue
        rows.extend(pddparse.parse_list_card_nodes(record))
    return rows


def keyword_table(keywords, events):
    """关键词状态以同一词的最后一条记录为准，附带扩展来源树。"""
    latest = {}
    for record in keywords:
        word = record.get('keyword', '')
        if not word:
            continue
        latest[word] = record
    rows = []
    for word, record in latest.items():
        rows.append({
            'keyword': word,
            'source': record.get('source', ''),
            'parent': record.get('parent', ''),
            'depth': record.get('depth', 0),
            'status': record.get('status', ''),
            'note': record.get('note', ''),
            'ts': record.get('ts', ''),
        })
    rows.sort(key=lambda row: (row['depth'], row['source'], row['keyword']))
    expansions = [event for event in events if event.get('type') == 'expansion']
    return rows, expansions


def summarize(products, cards, keywords):
    prices = [p['price'] for p in products if isinstance(p.get('price'), (int, float))]
    sales = [p['sales_count'] for p in cards if isinstance(p.get('sales_count'), (int, float))]
    lines = []
    lines.append('# 拼多多关键词采集小结')
    lines.append('')
    lines.append(f'- 关键词：{len(keywords)} 个（详情采完的商品 {len(products)} 件，列表卡片 {len(cards)} 张）')
    by_source = {}
    for row in keywords:
        by_source[row['source']] = by_source.get(row['source'], 0) + 1
    if by_source:
        lines.append('- 关键词来源：' + '、'.join(f'{k} {v}' for k, v in sorted(by_source.items())))
    if prices:
        lines.append(
            f'- 商品价格：最低 {min(prices):.2f}，中位 {statistics.median(prices):.2f}，'
            f'最高 {max(prices):.2f}（{len(prices)} 件有价）')
    if sales:
        lines.append(f'- 列表销量（同口径才可比）：中位 {int(statistics.median(sales))}，最高 {max(sales)}')
    missing = [p for p in products if p.get('missing_fields')]
    if missing:
        lines.append(f'- 字段缺失的商品：{len(missing)} 件，详见 products.jsonl 的 missing_fields')
    return '\n'.join(lines) + '\n'


def run(raw_dir=RAW, out_dir=OUT):
    screens, events, keywords, bad = collect(raw_dir)
    if not screens and not events and not keywords:
        print(f'{raw_dir} 里还没有数据；先跑 console.py pull')
        return 1
    products = merge_details(screens)
    cards = list_cards(screens)
    keyword_rows, expansions = keyword_table(keywords, events)
    write_jsonl(os.path.join(out_dir, 'products', 'products.jsonl'), products)
    write_jsonl(os.path.join(out_dir, 'products', 'list_cards.jsonl'), cards)
    write_jsonl(os.path.join(out_dir, 'keywords', 'keywords.jsonl'), keyword_rows)
    write_jsonl(os.path.join(out_dir, 'keywords', 'expansions.jsonl'), expansions)
    with open(os.path.join(out_dir, 'report.md'), 'w', encoding='utf-8') as handle:
        handle.write(summarize(products, cards, keyword_rows))
        if bad:
            handle.write(f'\n坏行 {len(bad)} 条（前 5 条）：\n')
            handle.write('\n'.join(f'- {line}' for line in bad[:5]) + '\n')
    print(f'商品 {len(products)} 件、列表卡片 {len(cards)} 张、关键词 {len(keyword_rows)} 个 → {out_dir}')
    return 0


def write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--raw', default=RAW)
    parser.add_argument('--out', default=OUT)
    args = parser.parse_args()
    raise SystemExit(run(args.raw, args.out))


if __name__ == '__main__':
    main()

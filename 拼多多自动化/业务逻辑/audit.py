"""电脑端体检：用已经拉回电脑的原始 dump 复放设备端的落盘判定。

设备详情页原来按「页面签名变了」决定要不要落一屏，结果图文详情那一段坐标一直动、
文字一条不加，每件白采四五帧。现在设备端改成「相比已落盘的屏有新增文案就落，
连续 4 帧一条新的都没有才收工」，这条规则在这里拿同一批真实 dump 复放一遍，量两件事：

1. 能省掉多少帧；
2. 只留前缀屏解析出来的字段，和全量屏合并的结果差在哪（差一项就算规则丢数据）。

    py -3 业务逻辑/audit.py                 # 全量复放，报告写 data/analysis/audit/detail_rule.md
    py -3 业务逻辑/audit.py --session 20261104_162440
    py -3 业务逻辑/audit.py --sweep         # 扫门槛档位，找零损失里省帧最多的一档
    py -3 业务逻辑/audit.py --reconcile     # 设备端初筛价 与 电脑端列表卡价 对账
    py -3 业务逻辑/audit.py --cadence       # 结果页每滑一步走多少屏（滑过头就 FAIL）
    py -3 业务逻辑/audit.py --cadence --session 20261104_180207   # 拿旧会话当 control

只读 data/raw，不碰设备、不碰无障碍。
"""
import argparse
import glob
import json
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pddparse  # noqa: E402
from analyze import collect, merge_details  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(HERE, '..', 'data', 'raw')
OUT = os.path.join(HERE, '..', 'data', 'analysis', 'audit')
MIN_GAIN = 0          # 设备端 AutoService.readDetail：gained > 0 才落盘（有新增文案就落）
MAX_UNCHANGED = 4     # 设备端 detailUnchanged >= 4 收工（连续 4 帧一条新文案都没有）
COMPARE_FIELDS = ('title', 'price', 'original_price', 'sales_count', 'sales_kind', 'shop')
CADENCE_MAX_STEP = 0.55   # 相邻两结果屏允许走多少容器高；两列瀑布流一行约 0.35，整屏翻是 1.0
COMPARE_LISTS = ('params', 'services', 'promo_tags', 'review_bits')
SWEEP = [(gain, stop) for gain in (0, 1, 2, 3) for stop in (4, 6, 99)]


def readable_set(record):
    """设备端 PageSnapshot.readableTexts() 的电脑版：有文案、长度≥2 的节点集合。"""
    texts = set()
    for node in pddparse.screen_nodes(record):
        value = pddparse.read(node)
        if len(value) >= 2:
            texts.add(value)
    return texts


def group_details(details):
    """按 (会话, 卡片) 分组。

    同一件商品在两轮里都进过详情，抓屏序列是各自独立递增的；只按 card_key 分组的
    话两串 detail_screen 会交错排序，复放出来的门槛和损失都不是设备端当时真实发生的顺序。
    """
    grouped = {}
    for record in details:
        session = str(record.get('screen_id', '')).rsplit('-', 1)[0]
        key = (session, record.get('card_key') or record.get('screen_id'))
        grouped.setdefault(key, []).append(record)
    for records in grouped.values():
        records.sort(key=_seq)
    return grouped


def _seq(record):
    """dump 的真实先后：screen_id 尾号是全局自增，detail_screen 只在单轮内自增。"""
    tail = str(record.get('screen_id', '')).rsplit('-', 1)[-1]
    return (int(tail) if tail.isdigit() else 0, int(record.get('detail_screen') or 0))


def replay(records, min_gain=MIN_GAIN, max_unchanged=MAX_UNCHANGED):
    """按 detail_screen 顺序复放落盘规则，返回（保留的屏，被跳过的屏数）。"""
    ordered = records
    seen = set()
    kept, skipped, unchanged = [], 0, 0
    for record in ordered:
        texts = readable_set(record)
        gained = len([t for t in texts if t not in seen])
        if gained > min_gain:
            seen |= texts
            kept.append(record)
            unchanged = 0
        else:
            unchanged += 1
            skipped += 1
            if unchanged >= max_unchanged:
                skipped += len(ordered) - len(kept) - skipped
                break
    return kept, skipped


def diff_fields(prefix, full):
    """前缀屏解析结果与全量屏解析结果的字段差异，返回可比较的结构。"""
    a = merge_details(prefix)[0] if prefix else {}
    b = merge_details(full)[0] if full else {}
    gaps = []
    for field in COMPARE_FIELDS:
        if a.get(field) != b.get(field):
            gaps.append({'field': field, 'kind': 'value', 'from': b.get(field), 'to': a.get(field), 'lost': 0})
    for field in COMPARE_LISTS:
        before, after = len(b.get(field) or []), len(a.get(field) or [])
        if after < before:
            gaps.append({'field': field, 'kind': 'count', 'from': before, 'to': after, 'lost': before - after})
    return gaps


def gap_text(gap):
    if gap['kind'] == 'value':
        return f"{gap['field']}: {gap['from']!r} → {gap['to']!r}"
    return f"{gap['field']}: {gap['from']} 条 → {gap['to']} 条"


def parseable_text(record, hints):
    return any(hint in pddparse.read(node) for node in pddparse.screen_nodes(record) for hint in hints)


def coverage(products, records_by_key):
    """店铺名这类字段：区分「页面确实没给」和「给了但解析漏了」。"""
    rows = []
    for product in products:
        key = product['card_key']
        shown = any(parseable_text(r, pddparse.SHOP_HINTS) for r in records_by_key.get(key, []))
        rows.append({'card_key': key, 'shop': product.get('shop') or '', 'shop_on_page': shown})
    missed = [r for r in rows if r['shop_on_page'] and not r['shop']]
    return rows, missed


def run(session='', min_gain=MIN_GAIN, max_unchanged=MAX_UNCHANGED):
    screens, _, _, _ = collect(RAW)
    details = [r for r in screens if r.get('page') == 'detail']
    if session:
        details = [r for r in details if str(r.get('screen_id', '')).startswith(session)]
    grouped = group_details(details)

    rows, total_kept, total_skipped, lost_items = [], 0, 0, 0
    for (key_session, key), records in grouped.items():
        kept, skipped = replay(records, min_gain, max_unchanged)
        gaps = diff_fields(kept, records)
        total_kept += len(kept)
        total_skipped += skipped
        lost_items += sum(g['lost'] for g in gaps)
        rows.append({
            'card_key': key,
            'session': key_session,
            'keyword': records[0].get('keyword', ''),
            'captured': len(records),
            'replay_kept': len(kept),
            'would_skip': skipped,
            'field_gaps': gaps,
        })

    products = merge_details(details)
    by_card = {}
    for (_, key), records in grouped.items():
        by_card.setdefault(key, []).extend(records)
    covered, missed = coverage(products, by_card)
    report = {
        'session': session or '全部',
        'rule': {'min_gain': min_gain, 'max_unchanged': max_unchanged},
        'products': len(rows),
        'screens_captured': len(details),
        'screens_kept_by_rule': total_kept,
        'screens_skipped_by_rule': total_skipped,
        'lost_list_items': lost_items,
        'products_with_field_gaps': [r for r in rows if r['field_gaps']],
        'shop_on_page_but_unparsed': missed,
        'shop_filled': sum(1 for c in covered if c['shop']),
        'shop_absent_on_page': sum(1 for c in covered if not c['shop_on_page']),
        'per_product': sorted(rows, key=lambda r: -r['captured']),
    }
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, 'detail_rule.json'), 'w', encoding='utf-8') as handle:
        json.dump(report, handle, ensure_ascii=False, indent=1)
    write_markdown(report)
    return report


def sweep(session=''):
    """把门槛当旋钮扫一遍：找「字段零损失里省帧最多」的那一档。"""
    screens, _, _, _ = collect(RAW)
    details = [r for r in screens if r.get('page') == 'detail']
    if session:
        details = [r for r in details if str(r.get('screen_id', '')).startswith(session)]
    grouped = group_details(details)
    print(f'复放 {len(grouped)} 次「进详情」、{len(details)} 屏（同一商品分两轮进详情算两次）')
    print('新增门槛 连续无新增上限｜留屏 跳屏｜有字段差异的商品 掉的条目数')
    for min_gain, stop in SWEEP:
        kept = skipped = gap_products = lost_items = 0
        for key, records in grouped.items():
            prefix, skipped_count = replay(records, min_gain, stop)
            gaps = diff_fields(prefix, records)
            kept += len(prefix)
            skipped += skipped_count
            if gaps:
                gap_products += 1
                lost_items += sum(g['lost'] for g in gaps)
        flag = '  ← 零损失' if gap_products == 0 else ''
        print(f'{min_gain:>8} {stop:>14}｜{kept:>4} {skipped:>4}｜{gap_products:>3} 件 {lost_items:>4} 条{flag}')


def write_markdown(report):
    lines = [
        '# 详情落盘规则复放（电脑端，只读 data/raw）',
        '',
        f"- 复放范围：{report['session']}",
        f"- 商品 {report['products']} 件，已采 {report['screens_captured']} 屏；"
        f"新规则会留 {report['screens_kept_by_rule']} 屏、跳过 {report['screens_skipped_by_rule']} 屏",
        f"- 只留前缀屏后字段有差异的商品：{len(report['products_with_field_gaps'])} 件",
        f"- 店铺名：解析出 {report['shop_filled']} 件；"
        f"页面本身没给店名 {report['shop_absent_on_page']} 件；"
        f"给了但没抽出来 {len(report['shop_on_page_but_unparsed'])} 件",
        '',
        '| 关键词 | 商品 | 已采屏 | 规则留屏 | 会跳过 | 字段差异 |',
        '| --- | --- | --- | --- | --- | --- |',
    ]
    for row in report['per_product']:
        gaps = '；'.join(gap_text(g) for g in row['field_gaps']) or '无'
        lines.append(
            f"| {row['keyword']} | {row['card_key'][:22]} | {row['captured']} "
            f"| {row['replay_kept']} | {row['would_skip']} | {gaps} |"
        )
    with open(os.path.join(OUT, 'detail_rule.md'), 'w', encoding='utf-8') as handle:
        handle.write('\n'.join(lines) + '\n')


def reconcile():
    """设备端初筛读到的价 vs 电脑端列表卡解析的价，**按会话内**对账。

    两边是故意各写一套的实现；对不上就说明其中一边读错了节点，以 data/raw 的原始 dump 为准判谁错。
    跨会话配对会得到假不一致：同一张卡隔十分钟价格就变了，所以每一轮的 card_seen 只和
    同一会话号下的列表屏解析结果比。
    """
    from analyze import list_cards

    screens, _, _, _ = collect(RAW)
    pc = {}
    for card in list_cards(screens):
        session = str(card.get('screen_id', '')).rsplit('-', 1)[0]
        pc.setdefault((session, card.get('keyword', ''), (card.get('title') or '').lower()), card)

    totals = {'aligned': 0, 'agree': 0, 'mismatch': 0, 'device_blind': 0, 'pc_blind': 0}
    by_session = {}
    for path in sorted(glob.glob(os.path.join(RAW, 'events', 'events_*.jsonl'))):
        session = os.path.basename(path)[len('events_'):-len('.jsonl')]
        rows, seen = [], set()
        for line in pddparse.iter_jsonl(path):
            if line.get('type') == 'card_seen':
                key = line['card'].get('card_key')
                if key in seen:                      # 同一会话里同一张卡会被多屏重复上报，取第一次
                    continue
                seen.add(key)
                rows.append((line.get('keyword', ''), key, line['card']))
        if not rows:
            continue
        stat = {'aligned': 0, 'agree': 0, 'mismatch': 0, 'device_blind': 0, 'pc_blind': 0}
        notes = []
        for keyword, key, card in rows:
            mine = pc.get((session, keyword, key))
            if mine is None:
                continue
            d_price, p_price = card.get('price'), mine.get('price')
            if d_price is None and p_price is not None:
                stat['device_blind'] += 1
                notes.append(f"设备没读到（电脑读到 {p_price}：{mine.get('price_text', '')[:26]}）")
            elif p_price is None and d_price is not None:
                stat['pc_blind'] += 1
                notes.append(f"电脑没读到（设备 {d_price}）")
            elif d_price is None or p_price is None:
                continue
            elif abs(d_price - p_price) <= 0.01:
                stat['agree'] += 1
            else:
                stat['mismatch'] += 1
                notes.append(f"设备 {d_price} vs 电脑 {p_price}｜{mine.get('price_text', '')[:26]}")
            stat['aligned'] += 1
        line = (f"{session}：对齐 {stat['aligned']} 张｜一致 {stat['agree']}｜"
                f"不一致 {stat['mismatch']}｜设备漏读 {stat['device_blind']}｜电脑漏读 {stat['pc_blind']}")
        print(line)
        for note in notes[:4]:
            print('   ', note)
        for name, value in stat.items():
            totals[name] += value
        by_session[session] = stat
    latest = max(by_session) if by_session else ''
    newest = by_session.get(latest, {})
    totals['latest_mismatch'] = newest.get('mismatch', 0)
    totals['latest_blind'] = newest.get('device_blind', 0)
    totals['latest_pc_blind'] = newest.get('pc_blind', 0)
    print(f"合计：对齐 {totals['aligned']}｜一致 {totals['agree']}｜不一致 {totals['mismatch']}"
          f"｜设备漏读 {totals['device_blind']}｜电脑漏读 {totals['pc_blind']}")
    print(f"最新一轮 {latest}：不一致 {totals['latest_mismatch']}｜设备漏读 {totals['latest_blind']}"
          f"｜电脑漏读 {totals['latest_pc_blind']}（历史轮是旧包留下的账，只报不拦）")
    return totals


def container_height(record):
    """列表容器高：竖向可滚节点里面积最大的那个（和手机端 verticalScroller 同一判据）。"""
    best, best_area = 0, -1
    for node in pddparse.screen_nodes(record):
        if not node.get('s') or 'HorizontalScrollView' in (node.get('c') or ''):
            continue
        left, top, right, bottom = pddparse.bounds(node)
        if bottom - top <= 900:
            continue
        area = (bottom - top) * (right - left)
        if area > best_area:
            best_area, best = area, bottom - top
    return best


def list_frames(screens):
    """按（会话，关键词）把结果页屏排成时间序，每屏只留卡片标题锚点和容器高。"""
    grouped = {}
    for record in screens:
        if record.get('page') != 'list':
            continue
        anchors = {}
        for card in pddparse.parse_list_card_nodes(record):
            title = (card.get('title') or '').lower()
            if not title:
                continue
            try:
                anchors[title] = int(card['bounds'].split(',')[1])
            except (IndexError, ValueError):
                continue
        session = str(record.get('screen_id', '')).rsplit('-', 1)[0]
        grouped.setdefault((session, record.get('keyword', '')), []).append(
            {'seq': _seq(record), 'anchors': anchors, 'container': container_height(record)})
    for frames in grouped.values():
        frames.sort(key=lambda frame: frame['seq'])
    return grouped


def cadence(session=''):
    """结果页每滑一步实际走了多少屏：量同一张卡在相邻两屏之间的纵向位移。

    手机端一次 ACTION_SCROLL_FORWARD 实测走 2530px（= 整个容器高），两列瀑布流中间那一行
    商品既不在上一屏也不在这一屏，初筛压根没看过它——用户说的「滑太快」就是这个。
    慢滚要留在半屏以内，所以相邻两屏必须有公共卡片。对不上公共卡片的那对量不出位移
    （到底、重进搜索页也会这样），单列一项报出来；一个会话只剩这种对时按最坏判红。
    """
    screens, _, _, _ = collect(RAW)
    by_session = {}
    for (sid, _keyword), frames in list_frames(screens).items():
        stat = by_session.setdefault(sid, {'pairs': 0, 'steps': [], 'no_overlap': 0, 'no_container': 0})
        for prev, cur in zip(frames, frames[1:]):
            stat['pairs'] += 1
            shared = [key for key in cur['anchors'] if key in prev['anchors']]
            if not shared:
                stat['no_overlap'] += 1
                continue
            deltas = sorted(abs(prev['anchors'][key] - cur['anchors'][key]) for key in shared)
            height = cur['container'] or prev['container']
            if not height:
                stat['no_container'] += 1
                continue
            stat['steps'].append(deltas[len(deltas) // 2] / height)

    judged, rows = [], {}
    for sid in sorted(by_session):
        stat = by_session[sid]
        over = sum(1 for step in stat['steps'] if step > CADENCE_MAX_STEP)
        # 相邻两屏一张同名卡都对不上 = 每一滑都把中间整屏商品跳过去了，比单轮超门槛更糟。
        # 这一项不补进位移里（没有锚点就没有位移），但必须让门变红，不然纯整屏翻页反而没账。
        if stat['pairs'] and not stat['steps']:
            over = stat['pairs']
        median = f"{statistics.median(stat['steps']):>6.0%}" if stat['steps'] else '     —'
        hi = f"{max(stat['steps']):>5.0%}" if stat['steps'] else '    —'
        stat.update(over=over, median=median, highest=hi)
        rows[sid] = stat
        print(f"{sid}：相邻对 {stat['pairs']:>3}｜位移中位 {median} 容器高｜最大 {hi}｜"
              f"超 {CADENCE_MAX_STEP:.0%} 的 {over:>3} 对｜无公共卡 {stat['no_overlap']} 对"
              f"{'  ← 滑过头' if over else ''}")
        if stat['pairs'] and (not session or sid.startswith(session)):
            judged.append(sid)
    target = judged[-1] if judged else ''
    bad = rows[target]['over'] if target else 0
    if not rows:
        print('结果页只有一屏，量不出位移')
    else:
        print(f"判 {target or '（选中会话没有相邻两屏）'}：超门槛 {bad} 对"
              f"（历史会话只报不拦；--session 可指定要拦的会话）")
    return {'sessions': rows, 'judged': target, 'bad': bad}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--session', default='', help='只复放某个会话号开头的 dump')
    parser.add_argument('--min-gain', type=int, default=MIN_GAIN,
                        help='一屏相比已落盘屏至少要新增几条文案才落盘（0=有新增就落）')
    parser.add_argument('--max-unchanged', type=int, default=MAX_UNCHANGED,
                        help='连续多少屏达不到门槛就收工')
    parser.add_argument('--sweep', action='store_true', help='扫门槛档位，找零损失里省帧最多的一档')
    parser.add_argument('--reconcile', action='store_true', help='设备端初筛价与电脑端列表卡价对账')
    parser.add_argument('--cadence', action='store_true', help='结果页单轮位移是否滑过头（超门槛就 FAIL）')
    args = parser.parse_args(argv)
    if args.sweep:
        return sweep(args.session)
    if args.reconcile:
        result = reconcile()
        # 判最新一轮：不一致 = 两边读错节点，设备漏读 = 刚装的这版还在漏价、价格旋钮会跟着失效。
        # 历史轮是旧包留下的账，只在上面那行报出来，不参与拦截。
        bad = result['latest_mismatch'] + result['latest_blind'] + result['latest_pc_blind']
        return 0 if bad == 0 else 1
    if args.cadence:
        return 0 if cadence(session=args.session)['bad'] == 0 else 1
    report = run(args.session, args.min_gain, args.max_unchanged)
    rule = report['rule']
    print(f"门槛：新增 >{rule['min_gain']} 条才落盘，连续 {rule['max_unchanged']} 屏达不到就收工")
    print(f"商品 {report['products']} 件｜已采 {report['screens_captured']} 屏"
          f"｜留 {report['screens_kept_by_rule']} 屏、跳 {report['screens_skipped_by_rule']} 屏"
          f"｜掉 {report['lost_list_items']} 条字段")
    gaps = report['products_with_field_gaps']
    if gaps:
        print(f'字段有差异 {len(gaps)} 件：')
        for row in gaps:
            print(f"  {row['card_key'][:24]}｜{row['captured']}→{row['replay_kept']} 屏｜"
                  + '；'.join(gap_text(g) for g in row['field_gaps']))
    else:
        print('字段差异：0 件——前缀屏和全量屏解析结果一致')
    if report['shop_on_page_but_unparsed']:
        print(f"店名给了但没抽出来 {len(report['shop_on_page_but_unparsed'])} 件：")
        for row in report['shop_on_page_but_unparsed'][:8]:
            print(f"  {row['card_key'][:30]}")
    print(f"报告：{os.path.join(OUT, 'detail_rule.md')}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

"""data/analysis/pdd.sqlite → data/analysis/report.html：一页看清采到了什么、漏在哪。

不是新数据源：所有数字都从 store.py 从 raw 全量重建出来的库查，raw 仍是唯一仲裁。
「漏」按证据链分开列，不混成一个吓人的总数：

  · 丢卡（card_gone）——过了初筛、进过详情队列，回找预算烧完也没在列表里找到；
  · 详情开了没读完——同一会话里 detail_open 有、detail_done 没有（正常会话）；
  · 关键词零详情——卡过了筛、关键词跑完了，却一件详情都没落盘；
  · 词没跑完——keyword_start 没有对应的 keyword_done；
  · 重复开——同一件商品在多个会话里各开过一次（还没做卡片级去重）；
  · 字段缺失——库里的 missing_fields；详情参数一条没读到（多为三列横排规格表）；
  · 队列没轮到——keyword 表里 pending 的扩展词（到时长上限收尾）。

用法：
    py -3 业务逻辑\\report.py            # 用现有库出报告
    py -3 业务逻辑\\report.py --rebuild  # 先从 raw 重建库再出报告
    py -3 业务逻辑\\report.py --open     # 出完直接打开浏览器
"""
import argparse
import datetime
import html
import json
import os
import sqlite3
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

RAW = os.path.abspath(os.path.join(HERE, '..', 'data', 'raw'))
DB = os.path.abspath(os.path.join(HERE, '..', 'data', 'analysis', 'pdd.sqlite'))
OUT = os.path.abspath(os.path.join(HERE, '..', 'data', 'analysis', 'report.html'))

CADENCE_MAX_STEP = 0.55   # 与 audit.py --cadence 同一道门：一步最多走 0.55 个容器高


def esc(value):
    return html.escape('' if value is None else str(value), quote=True)


def money(value):
    return '' if value is None else f'¥{value:,.2f}'


def num(value):
    return 0 if value is None else value


def load_events(conn):
    out = []
    for row in conn.execute(
            'SELECT session_id, ts, type, keyword, card_key, payload '
            'FROM event ORDER BY ts, event_id'):
        try:
            payload = json.loads(row['payload'])
        except (TypeError, ValueError):
            payload = {}
        out.append({
            'session': row['session_id'],
            'ts': row['ts'],
            'type': row['type'],
            'keyword': row['keyword'] or payload.get('keyword') or '',
            'card_key': row['card_key'] or payload.get('card_key') or '',
            'payload': payload,
        })
    return out


def container_height(text):
    parts = (text or '').split(',')
    if len(parts) != 4:
        return None
    try:
        top, bottom = int(parts[1]), int(parts[3])
    except ValueError:
        return None
    return bottom - top if bottom > top else None


def build_keyword_rows(events, keyword_meta, screen_counts, card_counts, list_price_nulls):
    stats = {}

    def slot(keyword):
        if keyword not in stats:
            stats[keyword] = {
                'keyword': keyword, 'sessions': set(), 'seen': set(), 'passed': set(),
                'opened': set(), 'done': set(), 'gone': 0, 'failed': 0,
                'done_screens': 0, 'first_ts': '', 'last_reason': '', 'last_ts': '',
                'done_events': 0,
            }
        return stats[keyword]

    for event in events:
        keyword = event['keyword']
        if not keyword:
            continue
        row = slot(keyword)
        row['sessions'].add(event['session'])
        if not row['first_ts'] or event['ts'] < row['first_ts']:
            row['first_ts'] = event['ts']
        kind = event['type']
        if kind == 'card_seen':
            card = event['payload'].get('card') or {}
            key = card.get('card_key') or event['card_key']
            if key:
                row['seen'].add(key)
                if (card.get('screening') or {}).get('pass'):
                    row['passed'].add(key)
        elif kind == 'detail_open':
            if event['card_key']:
                row['opened'].add(event['card_key'])
        elif kind == 'detail_done':
            if event['card_key']:
                row['done'].add(event['card_key'])
            row['done_screens'] += num(event['payload'].get('screens'))
        elif kind == 'card_gone':
            row['gone'] += 1
        elif kind == 'detail_failed':
            row['failed'] += 1
        elif kind == 'keyword_done':
            row['done_events'] += 1
            if event['ts'] >= row['last_ts']:
                row['last_ts'] = event['ts']
                row['last_reason'] = event['payload'].get('reason') or ''

    rows = []
    for keyword, row in stats.items():
        meta = keyword_meta.get(keyword) or {}
        rows.append({
            'keyword': keyword,
            'source': meta.get('source') or '',
            'depth': meta.get('depth'),
            'status': meta.get('status') or '',
            'note': meta.get('note') or '',
            'sessions': len(row['sessions']),
            'screens': screen_counts.get(keyword, 0),
            'cards': row['seen'],
            'passed': row['passed'],
            'opened': row['opened'],
            'done': row['done'],
            'gone': row['gone'],
            'failed': row['failed'],
            'done_screens': row['done_screens'],
            'done_events': row['done_events'],
            'first_ts': row['first_ts'],
            'last_reason': row['last_reason'],
            'last_ts': row['last_ts'],
            'list_rows': card_counts.get(keyword, 0),
            'price_null': list_price_nulls.get(keyword, 0),
        })
    rows.sort(key=lambda item: (item['first_ts'] or '9999', item['keyword']))
    return rows


def build_session_rows(conn, events):
    stops = {}
    starts = {}
    for event in events:
        if event['type'] == 'session_stop':
            stops[event['session']] = event['payload'].get('reason') or '（没有写原因）'
        elif event['type'] == 'session_start':
            starts[event['session']] = event['payload'].get('config') or {}
    cadence = {}
    for event in events:
        if event['type'] != 'list_scan':
            continue
        payload = event['payload']
        height = container_height(payload.get('container'))
        if not height:
            continue
        slot = cadence.setdefault(event['session'], {'steps': []})
        slot['steps'].append(num(payload.get('scroll_px')) / height)

    rows = []
    for record in conn.execute(
            'SELECT session_id, started_ts, ended_ts, screen_count, event_count, '
            'keyword_count FROM session ORDER BY session_id'):
        steps = cadence.get(record['session_id'], {}).get('steps', [])
        config = starts.get(record['session_id'], {})
        rows.append({
            'session': record['session_id'],
            'started': record['started_ts'],
            'ended': record['ended_ts'],
            'screens': record['screen_count'],
            'events': record['event_count'],
            'keywords': record['keyword_count'],
            'steps': len(steps),
            'median_step': statistics.median(steps) if steps else None,
            'max_step': max(steps) if steps else None,
            'over': sum(1 for step in steps if step > CADENCE_MAX_STEP),
            'stop': stops.get(record['session_id'], '没有收尾事件'),
            'cap': config.get('max_products_per_keyword'),
            'expansion': config.get('expansion_enabled'),
            'scroll_ratio': config.get('list_scroll_ratio'),
            'settle': config.get('list_settle_beats'),
        })
    return rows


def load_products(conn):
    params = {}
    for row in conn.execute(
            'SELECT card_key, name, value, position FROM product_param ORDER BY card_key, position'):
        params.setdefault(row['card_key'], []).append((row['name'], row['value']))
    tags = {}
    for row in conn.execute(
            'SELECT card_key, kind, text FROM product_tag ORDER BY card_key, kind, position'):
        tags.setdefault(row['card_key'], {}).setdefault(row['kind'], []).append(row['text'])
    hit_sessions = {}
    for row in conn.execute(
            'SELECT card_key, COUNT(DISTINCT session_id) AS n FROM product_hit GROUP BY card_key'):
        hit_sessions[row['card_key']] = row['n']

    products = []
    for record in conn.execute('SELECT * FROM product ORDER BY last_ts DESC, card_key'):
        key = record['card_key']
        products.append({
            'key': key,
            'title': record['title'] or key,
            'keyword': record['keyword'] or '',
            'shop': record['shop'] or '',
            'price': record['price'],
            'original': record['original_price'],
            'basis': record['price_basis'] or '',
            'price_text': record['price_text'] or '',
            'sales_text': record['sales_text'] or '',
            'sales_count': record['sales_count'],
            'screens': record['screen_count'],
            'sessions': hit_sessions.get(key) or record['session_count'],
            'missing': record['missing_fields'] or '',
            'last_ts': record['last_ts'] or '',
            'params': params.get(key, []),
            'services': tags.get(key, {}).get('services', []),
            'promo': tags.get(key, {}).get('promo_tags', []),
        })
    return products


def collect(db_path):
    conn = sqlite3.connect('file:' + db_path.replace('\\', '/') + '?mode=ro', uri=True)
    conn.row_factory = sqlite3.Row
    try:
        meta = {row['key']: row['value'] for row in conn.execute('SELECT key, value FROM meta')}
        keyword_meta = {
            row['keyword']: dict(row)
            for row in conn.execute('SELECT keyword, source, parent, depth, status, note FROM keyword')
        }
        screen_counts = {
            row['keyword']: row['n'] for row in conn.execute(
                "SELECT keyword, COUNT(*) AS n FROM screen WHERE page='list' GROUP BY keyword")
        }
        card_counts = {
            row['keyword']: row['n'] for row in conn.execute(
                'SELECT keyword, COUNT(*) AS n FROM list_card GROUP BY keyword')
        }
        list_price_nulls = {
            row['keyword']: row['n'] for row in conn.execute(
                'SELECT keyword, COUNT(*) AS n FROM list_card WHERE price IS NULL GROUP BY keyword')
        }
        events = load_events(conn)
        sessions = build_session_rows(conn, events)
        products = load_products(conn)
        keywords = build_keyword_rows(events, keyword_meta, screen_counts, card_counts, list_price_nulls)
        totals = {table: conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                  for table in ('screen', 'event', 'list_card', 'product', 'product_param', 'product_tag')}
        pending = [dict(row) for row in conn.execute(
            "SELECT keyword, source, parent, depth, status, note FROM keyword "
            "WHERE status='pending' ORDER BY rowid")]
        skipped = [dict(row) for row in conn.execute(
            "SELECT keyword, source, parent, depth, status, note FROM keyword "
            "WHERE status='skipped' ORDER BY rowid")]
        return meta, events, sessions, keywords, products, totals, pending, skipped
    finally:
        conn.close()


def audit(events, sessions, keywords, products):
    """把「漏」按证据拆开，每一项都能回到具体事件或字段。"""
    session_stop = {row['session']: row['stop'] for row in sessions}
    opened = {}
    done = {}
    failed = {}
    for event in events:
        key = (event['session'], event['card_key'])
        if event['type'] == 'detail_open':
            opened[key] = opened.get(key, 0) + 1
        elif event['type'] == 'detail_done':
            done[key] = done.get(key, 0) + 1
        elif event['type'] == 'detail_failed':
            failed[key] = event['payload'].get('reason') or '详情页未渲染'

    card_gone = [event for event in events if event['type'] == 'card_gone']
    product_keys = {product['key'] for product in products}
    product_by_key = {product['key']: product for product in products}

    unfinished = []
    for (session, key), count in opened.items():
        if done.get((session, key), 0) >= count:
            continue
        unfinished.append({
            'session': session,
            'key': key,
            'opens': count,
            'dones': done.get((session, key), 0),
            'reason': failed.get((session, key)) or '没有读到详情结束标记',
            'stopped': session in session_stop,
            'stop': session_stop.get(session, ''),
            'product': product_by_key.get(key),
        })
    unfinished.sort(key=lambda row: (not row['stopped'], row['session'], row['key']))

    # 关键词零详情：按会话分开看，keyword_done 已经报「本词采完」却没产出详情。
    # 每词最多排队「上限」件，队列里的卡要么开出详情、要么报丢卡；两项加起来
    # 少于「过筛数与该词上限取小」，才是真正没解释的缺口。
    caps = {row['session']: row['cap'] for row in sessions}
    zero_detail = []
    per_key_session = {}
    for event in events:
        if not event['keyword']:
            continue
        slot = per_key_session.setdefault(
            (event['session'], event['keyword']),
            {'seen': set(), 'passed': set(), 'opened': set(), 'done': set(), 'gone': set(),
             'failed': 0, 'finished': False, 'reason': ''})
        if event['type'] == 'card_seen':
            card = event['payload'].get('card') or {}
            key = card.get('card_key') or event['card_key']
            if key:
                slot['seen'].add(key)
                if (card.get('screening') or {}).get('pass'):
                    slot['passed'].add(key)
        elif event['type'] == 'detail_open' and event['card_key']:
            slot['opened'].add(event['card_key'])
        elif event['type'] == 'detail_done' and event['card_key']:
            slot['done'].add(event['card_key'])
        elif event['type'] == 'card_gone':
            slot['gone'].add(event['card_key'])
        elif event['type'] == 'detail_failed':
            slot['failed'] += 1
        elif event['type'] == 'keyword_done':
            slot['finished'] = True
            slot['reason'] = event['payload'].get('reason') or ''
    for (session, keyword), slot in sorted(per_key_session.items()):
        if not slot['finished'] or not slot['passed'] or slot['done']:
            continue
        cap = caps.get(session) or 3
        should_open = min(len(slot['passed']), cap)
        accounted = len(slot['opened'] | slot['gone'])
        unexplained = max(0, should_open - accounted)
        if unexplained == 0:
            note = '丢卡/详情失败和每词上限能解释，不是另一类漏'
        else:
            note = f'应开 {should_open} 件，开过或报丢只记到 {accounted} 件，还有 {unexplained} 件没解释'
        zero_detail.append({
            'session': session,
            'keyword': keyword,
            'seen': len(slot['seen']),
            'passed': len(slot['passed']),
            'opened': len(slot['opened']),
            'cap': cap,
            'gone': len(slot['gone']),
            'failed': slot['failed'],
            'unexplained': unexplained,
            'reason': slot['reason'],
            'note': note,
        })

    # 词开了没跑完：同一会话里 keyword_start 没有 keyword_done
    started = {}
    finished = set()
    for event in events:
        if event['type'] == 'keyword_start' and event['keyword']:
            started[(event['session'], event['keyword'])] = event['ts']
        elif event['type'] == 'keyword_done' and event['keyword']:
            finished.add((event['session'], event['keyword']))
    unfinished_keywords = [
        {'session': session, 'keyword': keyword, 'started': ts,
         'stop': session_stop.get(session, '没有收尾事件')}
        for (session, keyword), ts in started.items() if (session, keyword) not in finished
    ]

    duplicates = [product for product in products if product['sessions'] > 1]
    duplicates.sort(key=lambda product: (-product['sessions'], -(product['sales_count'] or 0)))
    extra_opens = sum(product['sessions'] - 1 for product in duplicates)

    no_params = [product for product in products if not product['params']]
    no_params_deep = [product for product in no_params if product['screens'] >= 5]
    no_params.sort(key=lambda product: (-product['screens'], product['title']))

    price_blind = sum(1 for event in events
                      if event['type'] == 'card_seen'
                      and (event['payload'].get('card') or {}).get('price') is None)
    seen_total = sum(1 for event in events if event['type'] == 'card_seen')

    # 过筛但没有开、也没有报丢的卡：多数是每词上限 3 件后主动不排队，会话中途收尾也会留下
    left = {}
    for event in events:
        if event['type'] != 'card_seen':
            continue
        card = event['payload'].get('card') or {}
        key = card.get('card_key') or event['card_key']
        if not key or not (card.get('screening') or {}).get('pass'):
            continue
        left.setdefault(event['session'], set()).add(key)
    for event in events:
        if event['type'] in ('detail_open', 'card_gone') and event['card_key']:
            left.get(event['session'], set()).discard(event['card_key'])
    leftover = {session: sorted(keys) for session, keys in left.items() if keys}

    missing_fields = [product for product in products if product['missing']]

    return {
        'card_gone': card_gone,
        'product_keys': product_keys,
        'product_by_key': product_by_key,
        'unfinished': unfinished,
        'zero_detail': zero_detail,
        'unfinished_keywords': unfinished_keywords,
        'duplicates': duplicates,
        'extra_opens': extra_opens,
        'no_params': no_params,
        'no_params_deep': no_params_deep,
        'price_blind': price_blind,
        'seen_total': seen_total,
        'leftover': leftover,
        'missing_fields': missing_fields,
    }


def stat_card(label, value, note=''):
    return (f'<div class="stat"><div class="stat-v">{esc(value)}</div>'
            f'<div class="stat-l">{esc(label)}</div>'
            f'<div class="stat-n">{esc(note)}</div></div>')


def table(headers, rows, empty='没有'):
    head = ''.join(f'<th>{esc(name)}</th>' for name in headers)
    body = ''.join(
        '<tr>' + ''.join(f'<td>{cell}</td>' for cell in row) + '</tr>'
        for row in rows) or f'<tr><td colspan="{len(headers)}" class="empty">{esc(empty)}</td></tr>'
    return f'<div class="tw"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def pct(part, whole):
    return f'{part / whole * 100:.0f}%' if whole else '—'


def render(meta, events, sessions, keywords, products, totals, pending, skipped, found):
    now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    raw_fp = (meta.get('raw_fingerprint') or '')[:12]
    bad_lines = meta.get('bad_lines', '?')

    seen_keys = set()
    passed_keys = set()
    done_keys = set()
    for event in events:
        if event['type'] == 'card_seen':
            card = event['payload'].get('card') or {}
            key = card.get('card_key') or event['card_key']
            if key:
                seen_keys.add(key)
                if (card.get('screening') or {}).get('pass'):
                    passed_keys.add(key)
        elif event['type'] == 'detail_done' and event['card_key']:
            done_keys.add(event['card_key'])

    completed = [row for row in sessions if row['stop'] != '没有收尾事件']
    cadence_steps = [step for row in sessions for step in ([row['median_step']] if row['median_step'] is not None else [])]
    over_total = sum(row['over'] for row in sessions)
    step_total = sum(row['steps'] for row in sessions)

    overview = ''.join([
        stat_card('会话', len(sessions), f'{len(completed)} 个正常收尾'),
        stat_card('列表屏', totals['screen'], '每一屏都留了节点树'),
        stat_card('看过的卡', len(seen_keys), f'事件里共 {found["seen_total"]} 次'),
        stat_card('过初筛', len(passed_keys), '广告/价区/销量门槛之后'),
        stat_card('详情采到', len(done_keys), f'{totals["product"]} 件商品去重后'),
        stat_card('参数行', totals['product_param'], f'{len(found["no_params"])} 件商品一条没读到'),
        stat_card('服务标签', totals['product_tag'], '详情页服务/评价/促销标签'),
        stat_card('坏行', bad_lines, 'raw 里读不出来的半行'),
    ])

    quality_rows = []
    for row in sessions:
        if not row['steps']:
            continue
        median = '—' if row['median_step'] is None else f'{row["median_step"] * 100:.0f}%'
        worst = '—' if row['max_step'] is None else f'{row["max_step"] * 100:.0f}%'
        cls = 'bad' if row['over'] else ''
        quality_rows.append([
            esc(row['session']),
            f'<span class="{cls}">{median}</span>',
            worst,
            row['steps'],
            f'<span class="{cls}">{row["over"]}</span>',
            esc(row['stop']),
        ])
    cadence_note = (
        f'滑一步的中位距离是容器高的 {statistics.median(cadence_steps) * 100:.0f}%；'
        f'门限 {CADENCE_MAX_STEP * 100:.0f}%，全库 {step_total} 步里有 {over_total} 步超限。'
        f'另有 {len(sessions) - len(quality_rows)} 个早期会话的 list_scan 还没带容器几何，不参与。'
        if cadence_steps else '这一批会话没有可量的 list_scan 步长。')

    keyword_rows = []
    for row in keywords:
        status = row['status'] or ('跑过' if row['done_events'] else '')
        note = row['last_reason'] or row['note'] or ''
        keyword_rows.append([
            esc(row['keyword']),
            esc(row['source'] + ('·' + str(row['depth']) if row['depth'] else '')),
            row['sessions'],
            row['screens'],
            len(row['cards']),
            len(row['passed']),
            len(row['opened']),
            len(row['done']),
            row['gone'],
            row['failed'],
            esc(status),
            esc(note),
        ])

    gone_rows = []
    for event in found['card_gone']:
        product = found['product_by_key'].get(event['card_key'])
        payload = event['payload']
        detail = '别处采到了' if product else '只有列表记录'
        if product:
            detail += f'（{product["screens"]} 屏，{product["last_ts"]}）'
        gone_rows.append([
            esc(event['ts']),
            esc(event['keyword']),
            esc(event['card_key']),
            payload.get('seen_round', '—'),
            payload.get('cards_on_screen', '—'),
            esc(detail),
        ])

    unfinished_rows = []
    for row in found['unfinished']:
        product = row['product']
        state = '会话已正常收尾' if row['stopped'] else '会话还没收尾'
        unfinished_rows.append([
            esc(row['session']),
            esc(row['key']),
            row['opens'],
            row['dones'],
            esc(row['reason']),
            esc(state + ('：' + row['stop'] if row['stop'] else '')),
        ])

    zero_rows = [[
        esc(row['keyword']), esc(row['session']), row['seen'], row['passed'],
        row['opened'], row['gone'], row['cap'], row['failed'], esc(row['note']),
    ] for row in found['zero_detail']]
    keyword_unfinished_rows = [[esc(row['keyword']), esc(row['session']), esc(row['started']), esc(row['stop'])]
                               for row in found['unfinished_keywords']]
    duplicate_rows = [[
        esc(product['title']), esc(product['keyword']), product['sessions'],
        money(product['price']), esc(product['sales_text']), esc(product['last_ts']),
    ] for product in found['duplicates']]
    no_param_rows = [[
        esc(product['title']), esc(product['keyword']), product['screens'],
        esc(product['last_ts']), len(product['services']),
    ] for product in found['no_params']]
    missing_rows = [[esc(product['title']), esc(product['missing'])] for product in found['missing_fields']]
    pending_rows = [[esc(row['keyword']), esc(row['source']), row['depth'], esc(row['note'] or '')]
                    for row in pending]
    leftover_total = sum(len(keys) for keys in found['leftover'].values())

    product_rows = []
    for index, product in enumerate(products, 1):
        params = '；'.join(f'{name}={value}' for name, value in product['params'])
        services = ' / '.join(product['services'])
        original = money(product['original'])
        if original and product['basis']:
            original += f'<span class="muted">（{esc(product["basis"])}）</span>'
        ses = f'{product["sessions"]} 个会话' if product['sessions'] > 1 else '1 个会话'
        product_rows.append([
            index,
            f'<span class="tt" title="{esc(product["title"])}">{esc(product["title"])}</span>',
            esc(product['keyword']),
            money(product['price']),
            original,
            esc(product['sales_text']),
            f'<span class="tt" title="{esc(product["shop"])}">{esc(product["shop"])}</span>',
            f'<span class="tt" title="{esc(params)}">{esc(params)}</span>' if params else '<span class="warn">没读到参数</span>',
            f'<span class="tt" title="{esc(services)}">{esc(services)}</span>',
            f'<span data-v="{product["screens"]}">{product["screens"]}</span>',
            f'<span data-v="{product["sessions"]}">{esc(ses)}</span>',
            esc(product['last_ts']),
        ])

    session_rows = [[
        esc(row['session']), esc(row['started']), esc(row['ended']),
        row['screens'], row['events'], row['keywords'],
        row['cap'] if row['cap'] is not None else '—',
        '开' if row['expansion'] else ('关' if row['expansion'] is not None else '—'),
        f'{row["scroll_ratio"] * 100:.0f}%' if row['scroll_ratio'] else '—',
        row['settle'] if row['settle'] is not None else '—',
        esc(row['stop']),
    ] for row in sessions]

    issues = []
    unexplained_zero = sum(1 for row in found['zero_detail'] if row['unexplained'])
    if found['card_gone']:
        issues.append(f'{len(found["card_gone"])} 张过筛卡回找时丢了')
    if found['unfinished']:
        issues.append(f'{len(found["unfinished"])} 次详情开了没读完')
    if unexplained_zero:
        issues.append(f'{unexplained_zero} 个关键词零详情还没解释')
    if found['unfinished_keywords']:
        issues.append(f'{len(found["unfinished_keywords"])} 个词没跑完')
    if found['no_params']:
        issues.append(f'{len(found["no_params"])} 件商品参数一条没读到')
    if found['missing_fields']:
        issues.append(f'{len(found["missing_fields"])} 件商品缺字段')
    if found['duplicates']:
        issues.append(f'{len(found["duplicates"])} 件商品跨会话重复开')
    if pending:
        issues.append(f'队列里还有 {len(pending)} 个扩展词没轮到')
    if not issues:
        issues.append(f'{len(found["zero_detail"])} 个零详情词都能被丢卡或每词上限解释')
    lead = '；'.join(issues)
    params_ratio = pct(totals['product'] - len(found['no_params']), totals['product'])

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>拼多多搜索采集报告 · {esc(now)}</title>
<style>
{CSS}
</style>
</head>
<body>
<header class="top">
  <div class="wrap">
    <div class="kicker">拼多多搜索并爬取详情页</div>
    <h1>采集报告</h1>
    <p class="lead">采到了多少、漏在哪，都按 raw 里的事件和落盘节点算。当前结论：<b>{esc(lead)}</b>。</p>
    <p class="meta">生成 {esc(now)} · raw 指纹 {esc(raw_fp)} · 数据源 <code>data/raw</code> → <code>data/analysis/pdd.sqlite</code> · 坏行 {esc(bad_lines)}</p>
  </div>
</header>
<nav class="toc"><div class="wrap">
  <a href="#overview">概览</a><a href="#quality">采集质量</a><a href="#keywords">关键词覆盖</a>
  <a href="#leaks">漏在哪</a><a href="#products">商品明细</a><a href="#sessions">会话</a>
</div></nav>
<main class="wrap">

<section id="overview">
  <h2>概览</h2>
  <div class="stats">{overview}</div>
  <p class="hint">「过初筛」是设备端按价格区间、销量下限、广告位和必含/排除词筛完还值得点开的卡；
  每个词最多开 3 件详情，所以过筛数大于详情数本身不是漏。参数覆盖 {params_ratio}（{totals['product'] - len(found['no_params'])}/{totals['product']} 件至少读到一条）。</p>
</section>

<section id="quality">
  <h2>采集质量</h2>
  <h3>结果页滚动步长</h3>
  <p class="hint">{esc(cadence_note)} 慢拖一步约 0.35 屏，相邻两屏有公共卡；整屏翻会让两列瀑布流中间那行商品两边都不在，等于没筛过。</p>
  {table(['会话', '中位步长', '最大步长', '可量步数', '超限步数', '收尾原因'], quality_rows)}
  <h3>价格读取</h3>
  <p class="hint">列表卡价格读不出来时初筛不排除、只记原因；这一批 card_seen 里价格为空的有
  <b>{found['price_blind']}</b> 次（共 {found['seen_total']} 次），list_card 里价格 NULL 的有
  <b>{sum(row['price_null'] for row in keywords)}</b> 行。</p>
</section>

<section id="keywords">
  <h2>关键词覆盖</h2>
  <p class="hint">按词聚合所有会话。卡片/过筛/详情都是去重后的卡片数；丢卡是回找预算烧完没找到；详情失败是详情页没渲染。
  末尾「队列没轮到」的扩展词单独列在漏采面板。</p>
  {table(['关键词', '来源', '会话', '列表屏', '卡片', '过筛', '详情开', '详情成', '丢卡', '失败', '状态', '最后一句'], keyword_rows)}
</section>

<section id="leaks">
  <h2>漏在哪</h2>
  <div class="callout"><b>不看估算，只列证据。</b>下面每一行都能回到具体事件或字段；同一件商品在另一个会话里采到不算漏，但会同时出现在「重复开」里。</div>

  <h3>1. 过筛卡回找丢失 <span class="tag">{len(found['card_gone'])}</span></h3>
  <p class="hint">进了详情队列，但回找预算（8 屏 × 3 轮慢滚）烧完仍未在列表里定位到。可能是滚太远、列表重排或卡被平台挪走。</p>
  {table(['时间', '关键词', '卡片', '当初在第几屏', '当屏卡数', '后台有没有'], gone_rows)}

  <h3>2. 详情开了没读完 <span class="tag">{len(found['unfinished'])}</span></h3>
  <p class="hint">同一会话里 detail_open 有、detail_done 没有。先看原因：详情页未渲染是页面没起来；没有结束标记多半是会话中途被停。</p>
  {table(['会话', '商品', '开', '读完', '原因', '会话状态'], unfinished_rows)}

  <h3>3. 关键词有卡却零详情 <span class="tag">{len(found['zero_detail'])} / 未解释 {unexplained_zero}</span></h3>
  <p class="hint">每词最多排队「每词上限」件。队列里的卡要么开出详情、要么报丢卡（或详情失败）；
  「过筛数与上限取小」减去这两项，才是真正没解释的缺口。</p>
  {table(['关键词', '会话', '看到卡', '过筛', '开过', '丢卡', '每词上限', '详情失败', '结论'], zero_rows)}

  <h3>4. 词没跑完 <span class="tag">{len(found['unfinished_keywords'])}</span></h3>
  {table(['关键词', '会话', '开始时间', '会话状态'], keyword_unfinished_rows)}

  <h3>5. 同一商品跨会话重复开 <span class="tag">{len(found['duplicates'])} 件 / 多花 {found['extra_opens']} 次</span></h3>
  <p class="hint">还没有做卡片级去重，同一个商品在不同会话里各开过一次；同一会话内重复开也算。</p>
  {table(['商品', '首次关键词', '开过几个会话', '到手价', '销量', '最近时间'], duplicate_rows)}

  <h3>6. 详情参数一条没读到 <span class="tag">{len(found['no_params'])}</span></h3>
  <p class="hint">其中 {len(found['no_params_deep'])} 件读过 5 屏以上。已抽查并修过一轮：这类页面的规格表是三列横排（标签在上、值在下），
  原解析只认「左标签右值」，现已补上多列竖排并按已知规格标签过滤营销文案；剩下的可能是页面真没有参数区，或标签不在白名单里。</p>
  {table(['商品', '关键词', '详情屏', '最近时间', '服务标签数'], no_param_rows)}

  <h3>7. 字段缺失 <span class="tag">{len(found['missing_fields'])}</span></h3>
  {table(['商品', '缺的字段'], missing_rows)}

  <h3>8. 过筛但没开也没报丢 <span class="tag">{leftover_total} 张</span></h3>
  <p class="hint">多数是每词上限 3 件后主动不排队，或会话到时收尾时还没轮到；不是坏数据，但想知道「为什么这件没采」可以按会话回看。</p>
  {table(['会话', '张数'], [[esc(session), len(keys)] for session, keys in sorted(found['leftover'].items())])}

  <h3>9. 队列里没轮到的扩展词 <span class="tag">{len(pending)}</span></h3>
  <p class="hint">扩展出来的词，会话到时上限收尾时留在 pending；下一轮接着跑就会进入覆盖表。</p>
  {table(['关键词', '来源', '深度', '备注'], pending_rows)}

  <h3>10. 被清掉的词 <span class="tag">{len(skipped)}</span></h3>
  {table(['关键词', '来源', '深度', '备注'], [[esc(row['keyword']), esc(row['source']), row['depth'], esc(row['note'] or '')] for row in skipped])}
</section>

<section id="products">
  <h2>商品明细 <span class="muted">（{len(products)} 件）</span></h2>
  <div class="tools">
    <input id="q" type="search" placeholder="搜商品名 / 店铺 / 关键词">
    <button data-sort="price">按到手价</button>
    <button data-sort="sales">按销量</button>
    <button data-sort="screens">按详情屏数</button>
    <span id="count" class="muted"></span>
  </div>
  <div class="tw big"><table id="pt" data-table>
    <thead><tr>
      <th>#</th><th>商品</th><th>关键词</th><th>到手价</th><th>原价（依据）</th><th>销量</th>
      <th>店铺</th><th>参数</th><th>服务</th><th>详情屏</th><th>命中</th><th>最近</th>
    </tr></thead>
    <tbody>{''.join('<tr>' + ''.join(f'<td>{cell}</td>' for cell in row) + '</tr>' for row in product_rows)}</tbody>
  </table></div>
</section>

<section id="sessions">
  <h2>会话</h2>
  {table(['会话', '开始', '结束', '屏数', '事件', '关键词', '每词上限', '扩展', '慢滚步长', '稳定拍数', '收尾原因'], session_rows)}
</section>

<section id="notes">
  <h2>口径</h2>
  <ul class="notes">
    <li>raw 是唯一源；本页只读规范化库。重出报告：<code>py -3 业务逻辑\\report.py --rebuild</code>。</li>
    <li>缺字段就是 NULL，没有用 0 或创建时间顶；详情页没渲染的不会写成空商品。</li>
    <li>「详情开」按 (会话, 商品) 去重；同一件商品跨会话采到会在「重复开」里提示。</li>
    <li>滚动步长量的是设备端 list_scan 的 scroll_px ÷ 容器高，门限 {CADENCE_MAX_STEP:.2f}。</li>
  </ul>
</section>

</main>
<footer class="wrap">本地报告 · {esc(now)} · 重新生成不会改动 raw 和库</footer>
<script>
{JS}
</script>
</body>
</html>
"""


CSS = """
*{box-sizing:border-box}
body{margin:0;background:#f6f7f9;color:#1d2430;font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
.wrap{max-width:1360px;margin:0 auto;padding:0 28px}
.top{background:#fff;border-bottom:1px solid #e3e6eb;padding:28px 0 22px}
.kicker{color:#7a8494;font-size:12px;letter-spacing:.12em}
h1{margin:4px 0 8px;font-size:30px;letter-spacing:.02em}
.lead{margin:0 0 6px;font-size:15px}
.meta{margin:0;color:#6b7686;font-size:12px}
code{background:#f0f2f5;padding:1px 5px;border-radius:4px;font-size:12px}
.toc{position:sticky;top:0;z-index:9;background:#fff;border-bottom:1px solid #e3e6eb}
.toc .wrap{display:flex;gap:22px;overflow:auto;padding:10px 28px}
.toc a{color:#4c5868;text-decoration:none;white-space:nowrap;font-size:13px}
.toc a:hover{color:#0b62d6}
main{padding-bottom:40px}
section{background:#fff;border:1px solid #e3e6eb;border-radius:10px;padding:20px 22px;margin:22px 0}
h2{margin:0 0 14px;font-size:20px}
h3{margin:26px 0 8px;font-size:15px;display:flex;align-items:center;gap:10px}
h3:first-of-type{margin-top:8px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
.stat{border:1px solid #e6e9ee;border-radius:8px;padding:14px 16px;background:#fbfcfd}
.stat-v{font-size:26px;font-weight:650;letter-spacing:.01em}
.stat-l{font-size:13px;color:#46505e;margin-top:2px}
.stat-n{font-size:11px;color:#8a94a3;margin-top:2px}
.hint{color:#5c6675;font-size:13px;margin:6px 0 12px}
.callout{background:#fff8ed;border:1px solid #f2ddbb;border-radius:8px;padding:10px 14px;color:#6b552f;font-size:13px}
.tag{background:#eef1f5;color:#4c5868;border-radius:20px;padding:1px 10px;font-size:12px;font-weight:500}
.muted{color:#8a94a3}
.warn{color:#b23c17}
.bad{color:#c0392b;font-weight:650}
.tw{overflow:auto;border:1px solid #e6e9ee;border-radius:8px;margin:8px 0}
.tw.big{max-height:78vh}
table{border-collapse:collapse;width:100%;font-size:12.5px}
th,td{padding:7px 10px;border-bottom:1px solid #edf0f3;text-align:left;vertical-align:top}
th{position:sticky;top:0;background:#f7f9fb;color:#59636f;font-weight:600;white-space:nowrap;z-index:1}
tbody tr:nth-child(even){background:#fcfdfe}
tbody tr:hover{background:#f1f6fd}
td.empty{text-align:center;color:#9aa3af;padding:18px}
.tt{display:inline-block;max-width:280px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;vertical-align:bottom}
.tools{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin:4px 0 8px}
.tools input{flex:1 1 280px;padding:8px 12px;border:1px solid #d7dce3;border-radius:7px;font:inherit}
.tools button{padding:7px 12px;border:1px solid #d7dce3;background:#fff;border-radius:7px;cursor:pointer;font:inherit;color:#3c4654}
.tools button:hover{border-color:#0b62d6;color:#0b62d6}
.notes{color:#5c6675;font-size:13px;margin:0;padding-left:20px}
.notes li{margin:5px 0}
footer{color:#8a94a3;font-size:12px;padding:12px 0 36px}
"""

JS = """
(function () {
  var input = document.getElementById('q');
  var table = document.getElementById('pt');
  if (!table) return;
  var body = table.tBodies[0];
  var rows = Array.prototype.slice.call(body.rows);
  var count = document.getElementById('count');
  var direction = {price: 1, sales: -1, screens: -1};
  function text(row) { return (row.textContent || '').toLowerCase(); }
  function filter() {
    var q = (input.value || '').trim().toLowerCase();
    var shown = 0;
    rows.forEach(function (row) {
      var hit = !q || text(row).indexOf(q) >= 0;
      row.style.display = hit ? '' : 'none';
      if (hit) shown++;
    });
    count.textContent = shown + ' / ' + rows.length;
  }
  function value(row, key) {
    var td = row.cells[{price: 3, sales: 5, screens: 9}[key]];
    if (!td) return 0;
    var marked = td.querySelector('[data-v]');
    var raw = marked ? marked.getAttribute('data-v') : td.textContent;
    var n = parseFloat(String(raw).replace(/[^0-9.]/g, ''));
    return isNaN(n) ? 0 : n;
  }
  Array.prototype.forEach.call(document.querySelectorAll('[data-sort]'), function (button) {
    button.addEventListener('click', function () {
      var key = button.getAttribute('data-sort');
      direction[key] = -(direction[key] || 1);
      rows.sort(function (a, b) { return (value(a, key) - value(b, key)) * direction[key]; });
      rows.forEach(function (row) { body.appendChild(row); });
    });
  });
  input.addEventListener('input', filter);
  filter();
})();
"""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--raw', default=RAW)
    parser.add_argument('--db', default=DB)
    parser.add_argument('--out', default=OUT)
    parser.add_argument('--rebuild', action='store_true', help='先从 raw 全量重建库')
    parser.add_argument('--open', action='store_true', help='出完直接打开浏览器')
    args = parser.parse_args(argv)

    if args.rebuild or not os.path.exists(args.db):
        import store
        counts = store.build(args.raw, args.db)
        print('重建库：' + '、'.join(f'{key} {value}' for key, value in counts.items()))

    meta, events, sessions, keywords, products, totals, pending, skipped = collect(args.db)
    found = audit(events, sessions, keywords, products)
    page = render(meta, events, sessions, keywords, products, totals, pending, skipped, found)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, 'w', encoding='utf-8') as handle:
        handle.write(page)

    print(f'报告 → {args.out}')
    print(f'  商品 {len(products)} 件、详情 {len({e["card_key"] for e in events if e["type"] == "detail_done"})} 件、'
          f'会话 {len(sessions)} 个、关键词 {len(keywords)} 个')
    print(f'  漏：丢卡 {len(found["card_gone"])}、详情没读完 {len(found["unfinished"])}、'
          f'零详情词 {len(found["zero_detail"])}、重复开 {len(found["duplicates"])}、'
          f'参数空 {len(found["no_params"])}、缺字段 {len(found["missing_fields"])}、待跑词 {len(pending)}')
    if args.open:
        os.startfile(args.out)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

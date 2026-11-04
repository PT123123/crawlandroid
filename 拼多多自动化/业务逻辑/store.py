"""data/raw → data/analysis/pdd.sqlite：一份能直接查、能随时重建的规范化存档。

数据库是产物，不是源：每次从 raw 全量重建，写完原子替换，所以库里既有不出
raw 里没有的东西，也不会留着旧包写的脏行。同一份 raw 连建两次内容逐行相同
（库里不放构建时刻，构建时间只打印在终端）。

字段口径一律沿用 analyze.py / pddparse.py，这里只做「整形 + 定类型」：
  · 价格 → REAL（两位小数），销量 → INTEGER，广告位 → 0/1；
  · 缺就是 NULL，绝不补 0、绝不拿创建时间顶；
  · 时间戳规范成 'YYYY-MM-DD HH:MM:SS' + date + 本地 epoch；
  · 列表/字典拆成子表（参数、标签、详情屏次），主表全是标量，方便 SQL 聚合。
"""
import argparse
import csv
import datetime
import glob
import hashlib
import json
import os
import re
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import analyze  # noqa: E402
import pddparse  # noqa: E402

RAW = os.path.join(HERE, '..', 'data', 'raw')
DB = os.path.abspath(os.path.join(HERE, '..', 'data', 'analysis', 'pdd.sqlite'))
CSV_DIR = os.path.abspath(os.path.join(HERE, '..', 'data', 'analysis', 'csv'))
SCHEMA_VERSION = 1

TS_RE = re.compile(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$')

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE session(
  session_id   TEXT PRIMARY KEY,
  started_ts   TEXT,
  ended_ts     TEXT,
  date         TEXT,
  device_size  TEXT,
  screen_count INTEGER NOT NULL,
  event_count  INTEGER NOT NULL,
  keyword_count INTEGER NOT NULL,
  source_files TEXT NOT NULL
);

CREATE TABLE keyword(
  keyword      TEXT PRIMARY KEY,
  source       TEXT NOT NULL,
  parent       TEXT NOT NULL,
  depth        INTEGER NOT NULL,
  status       TEXT NOT NULL,
  note         TEXT,
  first_ts     TEXT,
  last_ts      TEXT,
  queued_count INTEGER NOT NULL
);

CREATE TABLE screen(
  screen_id     TEXT PRIMARY KEY,
  session_id    TEXT NOT NULL,
  ts            TEXT NOT NULL,
  date          TEXT NOT NULL,
  ts_epoch      INTEGER,
  page          TEXT NOT NULL,
  keyword       TEXT,
  card_key      TEXT,
  detail_screen INTEGER,
  mode          TEXT,
  activity      TEXT,
  device_size   TEXT,
  node_count    INTEGER,
  source_file   TEXT NOT NULL
);
CREATE INDEX idx_screen_session ON screen(session_id);
CREATE INDEX idx_screen_keyword ON screen(keyword);

CREATE TABLE event(
  event_id    INTEGER PRIMARY KEY,
  session_id  TEXT NOT NULL,
  ts          TEXT NOT NULL,
  date        TEXT NOT NULL,
  ts_epoch    INTEGER,
  type        TEXT NOT NULL,
  keyword     TEXT,
  card_key    TEXT,
  rank        INTEGER,
  price       REAL,
  sales_count INTEGER,
  payload     TEXT NOT NULL
);
CREATE INDEX idx_event_type ON event(type);
CREATE INDEX idx_event_session ON event(session_id);

CREATE TABLE list_card(
  card_id     INTEGER PRIMARY KEY,
  screen_id   TEXT NOT NULL,
  session_id  TEXT NOT NULL,
  ts          TEXT NOT NULL,
  date        TEXT NOT NULL,
  keyword     TEXT,
  rank        INTEGER,
  col         INTEGER,
  title       TEXT NOT NULL,
  title_norm  TEXT NOT NULL,
  price       REAL,
  price_text  TEXT,
  sales_kind  TEXT,
  sales_count INTEGER,
  sales_text  TEXT,
  is_ad       INTEGER NOT NULL,
  x_left      INTEGER, y_top INTEGER, x_right INTEGER, y_bottom INTEGER
);
CREATE INDEX idx_card_title ON list_card(title_norm);
CREATE INDEX idx_card_keyword ON list_card(keyword);

CREATE TABLE list_card_tag(
  card_id  INTEGER NOT NULL,
  text     TEXT NOT NULL,
  position INTEGER NOT NULL,
  PRIMARY KEY(card_id, text)
);

CREATE TABLE product(
  card_key       TEXT PRIMARY KEY,
  identity_kind  TEXT NOT NULL,
  keyword        TEXT,
  title          TEXT,
  title_norm     TEXT NOT NULL,
  shop           TEXT,
  price          REAL,
  original_price REAL,
  price_text     TEXT,
  price_basis    TEXT,
  sales_kind     TEXT,
  sales_count    INTEGER,
  sales_text     TEXT,
  first_ts       TEXT,
  last_ts        TEXT,
  date           TEXT,
  screen_count   INTEGER NOT NULL,
  session_count  INTEGER NOT NULL,
  sessions       TEXT,
  node_count     INTEGER,
  activity       TEXT,
  device_size    TEXT,
  missing_fields TEXT
);
CREATE INDEX idx_product_price ON product(price);
CREATE INDEX idx_product_sales ON product(sales_count);
CREATE INDEX idx_product_title ON product(title_norm);

CREATE TABLE product_hit(
  card_key      TEXT NOT NULL,
  screen_id     TEXT NOT NULL,
  session_id    TEXT NOT NULL,
  keyword       TEXT,
  detail_screen INTEGER,
  ts            TEXT NOT NULL,
  date          TEXT NOT NULL,
  PRIMARY KEY(card_key, screen_id)
);

CREATE TABLE product_param(
  card_key TEXT NOT NULL,
  name     TEXT NOT NULL,
  value    TEXT,
  position INTEGER,
  PRIMARY KEY(card_key, name)
);

CREATE TABLE product_tag(
  card_key TEXT NOT NULL,
  kind     TEXT NOT NULL,
  text     TEXT NOT NULL,
  position INTEGER,
  PRIMARY KEY(card_key, kind, text)
);
"""


def walk(raw_dir, bad_lines=None):
    """raw 里的每条记录，带上 kind 和相对路径（数据库要留 provenance）。

    坏行不进库，但传个 list 进来就能收到条数——设备断电截出的半行不能当没发生过。
    """
    for path in sorted(glob.glob(os.path.join(raw_dir, '**', '*.jsonl'), recursive=True)):
        name = os.path.basename(path)
        kind = ('screen' if name.startswith('screens_') else
                'event' if name.startswith('events_') else
                'keyword' if name == 'keywords.jsonl' else 'other')
        rel = os.path.relpath(path, raw_dir).replace('\\', '/')
        for record in pddparse.iter_jsonl(path):
            if '__bad_line__' in record:
                if bad_lines is not None:
                    bad_lines.append(record['__bad_line__'])
                continue
            yield kind, rel, record


def normalize_ts(value):
    """设备给的是本地秒级 'YYYY-MM-DD HH:MM:SS'；规范化成 (ts, date, epoch)。

    认不出来就原样留着文本、date/epoch 给 NULL——不猜时间，也不拿别的字段顶。
    """
    text = (value or '').strip()
    if not TS_RE.match(text):
        return text, None, None
    try:
        moment = datetime.datetime.strptime(text, '%Y-%m-%d %H:%M:%S')
    except ValueError:
        return text, None, None
    return text, moment.strftime('%Y-%m-%d'), int(moment.timestamp())


def money(value):
    return round(float(value), 2) if isinstance(value, (int, float)) else None


def norm_title(value):
    return re.sub(r'\s+', '', value or '').lower()


def bounds_to_columns(text):
    parts = (text or '').split(',')
    if len(parts) != 4:
        return (None, None, None, None)
    try:
        return tuple(int(p) for p in parts)
    except ValueError:
        return (None, None, None, None)


def session_of(source_file):
    """screens_20261104_183837.jsonl → 20261104_183837；文件名就是会话号。"""
    stem = os.path.splitext(os.path.basename(source_file))[0]
    for prefix in ('screens_', 'events_'):
        if stem.startswith(prefix):
            return stem[len(prefix):]
    return stem


def build(raw_dir=RAW, db_path=DB):
    screens, events, keyword_records, bad_lines = [], [], [], []
    for kind, rel, record in walk(raw_dir, bad_lines):
        if kind == 'screen':
            screens.append((rel, record))
        elif kind == 'event':
            events.append((rel, record))
        elif kind == 'keyword':
            keyword_records.append((rel, record))

    if not screens and not events and not keyword_records:
        raise SystemExit(f'{raw_dir} 里还没有数据；先跑 console.py pull')

    temp = db_path + '.tmp'
    for leftover in (temp, temp + '-wal', temp + '-shm'):
        if os.path.exists(leftover):
            os.remove(leftover)
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(temp)
    try:
        conn.executescript(SCHEMA)
        counts = _fill(conn, screens, events, keyword_records, len(bad_lines))
        conn.execute("INSERT INTO meta VALUES('schema_version', ?)", (str(SCHEMA_VERSION),))
        conn.execute("INSERT INTO meta VALUES('raw_fingerprint', ?)", (_fingerprint(screens, events, keyword_records),))
        conn.execute("INSERT INTO meta VALUES('bad_lines', ?)", (str(counts['bad_lines']),))
        conn.commit()
    finally:
        conn.close()
    os.replace(temp, db_path)
    return counts


def _fingerprint(screens, events, keyword_records):
    """这批 raw 的内容指纹：换一台设备/重采一轮，指纹必变。"""
    digest = hashlib.sha256()
    for rel, record in screens:
        digest.update(f'S|{rel}|{record.get("screen_id")}|{record.get("ts")}|{record.get("page")}\n'.encode())
    for rel, record in events:
        digest.update(f'E|{rel}|{json.dumps(record, ensure_ascii=False, sort_keys=True)}\n'.encode())
    for rel, record in keyword_records:
        digest.update(f'K|{rel}|{json.dumps(record, ensure_ascii=False, sort_keys=True)}\n'.encode())
    return digest.hexdigest()


def _fill(conn, screens, events, keyword_records, bad_lines=0):
    # --- screen：每屏一行，节点树不复制进来（原始证据只留在 raw）---
    by_id = {}
    for rel, record in screens:
        by_id[record.get('screen_id', '')] = (rel, record)
        ts, date, epoch = normalize_ts(record.get('ts'))
        screen = record.get('screen') or {}
        conn.execute(
            'INSERT OR REPLACE INTO screen(screen_id,session_id,ts,date,ts_epoch,page,keyword,card_key,'
            'detail_screen,mode,activity,device_size,node_count,source_file) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (record.get('screen_id', ''), session_of(rel), ts, date or '', epoch,
             record.get('page', ''), record.get('keyword', '') or None,
             record.get('card_key', '') or None, int(record.get('detail_screen') or 0),
             record.get('mode', '') or None, screen.get('activity', '') or None,
             screen.get('size', '') or None, len(screen.get('nodes') or []), rel))

    for rel, record in events:
        card = record.get('card') or {}
        ts, date, epoch = normalize_ts(record.get('ts'))
        conn.execute(
            'INSERT INTO event(session_id,ts,date,ts_epoch,type,keyword,card_key,rank,price,sales_count,payload)'
            ' VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            (session_of(rel), ts, date or '', epoch, record.get('type', ''),
             record.get('keyword', '') or card.get('keyword', '') or None,
             card.get('card_key') or record.get('card_key') or None,
             _as_int(card.get('rank')), money(card.get('price')), _as_int(card.get('sales_count')),
             json.dumps(record, ensure_ascii=False, sort_keys=True)))

    # --- session：一条 screens_*.jsonl = 一轮 ---
    sessions = {}
    for rel, record in screens:
        stat = sessions.setdefault(session_of(rel), {'screens': 0, 'events': 0, 'ts': [], 'keywords': set(), 'size': set(), 'files': set()})
        stat['screens'] += 1
        if record.get('ts'):
            stat['ts'].append(record['ts'])
        if record.get('keyword'):
            stat['keywords'].add(record['keyword'])
        size = (record.get('screen') or {}).get('size')
        if size:
            stat['size'].add(size)
        stat['files'].add(rel)
    for rel, record in events:
        stat = sessions.setdefault(session_of(rel), {'screens': 0, 'events': 0, 'ts': [], 'keywords': set(), 'size': set(), 'files': set()})
        stat['events'] += 1
        if record.get('ts'):
            stat['ts'].append(record['ts'])
        stat['files'].add(rel)
    for sid, stat in sessions.items():
        stamps = sorted(stat['ts'])
        first, _, _ = normalize_ts(stamps[0]) if stamps else ('', None, None)
        last, _, _ = normalize_ts(stamps[-1]) if stamps else ('', None, None)
        conn.execute('INSERT OR REPLACE INTO session(session_id,started_ts,ended_ts,date,device_size,'
                     'screen_count,event_count,keyword_count,source_files) VALUES(?,?,?,?,?,?,?,?,?)',
                     (sid, first or None, last or None, (first or '')[:10] or None,
                      '、'.join(sorted(stat['size'])) or None, stat['screens'], stat['events'],
                      len(stat['keywords']), '、'.join(sorted(stat['files']))))

    # --- keyword：一个词一行，状态取最后一条，次数与首末时间全记 ---
    words = {}
    for rel, record in keyword_records:
        word = record.get('keyword', '')
        if not word:
            continue
        slot = words.setdefault(word, {'record': record, 'ts': [], 'count': 0})
        slot['record'] = record
        slot['count'] += 1
        if record.get('ts'):
            slot['ts'].append(record['ts'])
    for word, slot in words.items():
        record = slot['record']
        stamps = sorted(slot['ts'])
        first, _, _ = normalize_ts(stamps[0]) if stamps else ('', None, None)
        last, _, _ = normalize_ts(stamps[-1]) if stamps else ('', None, None)
        conn.execute('INSERT OR REPLACE INTO keyword(keyword,source,parent,depth,status,note,'
                     'first_ts,last_ts,queued_count) VALUES(?,?,?,?,?,?,?,?,?)',
                     (word, record.get('source', ''), record.get('parent', ''),
                      _as_int(record.get('depth')) or 0, record.get('status', ''),
                      record.get('note', '') or None, first or None, last or None, slot['count']))

    # --- list_card：搜索页看到的每张卡一行（同一屏同列同位次唯一）---
    cards = analyze.list_cards([record for _, record in screens])
    for card in cards:
        rel = by_id.get(card['screen_id'], ('', None))[0]
        ts, date, _ = normalize_ts(card['ts'])
        left, top, right, bottom = bounds_to_columns(card.get('bounds'))
        conn.execute(
            'INSERT INTO list_card(screen_id,session_id,ts,date,keyword,rank,col,title,title_norm,'
            'price,price_text,sales_kind,sales_count,sales_text,is_ad,x_left,y_top,x_right,y_bottom)'
            ' VALUES(:screen_id,:session_id,:ts,:date,:keyword,:rank,:col,:title,:title_norm,:price,'
            ':price_text,:sales_kind,:sales_count,:sales_text,:is_ad,:x_left,:y_top,:x_right,:y_bottom)',
            {'screen_id': card['screen_id'], 'session_id': session_of(rel) if rel else '',
             'ts': ts, 'date': date or '', 'keyword': card['keyword'] or None,
             'rank': _as_int(card['rank']), 'col': _as_int(card['column']),
             'title': card['title'], 'title_norm': norm_title(card['title']),
             'price': money(card['price']), 'price_text': card['price_text'] or None,
             'sales_kind': card['sales_kind'] or None, 'sales_count': _as_int(card['sales_count']),
             'sales_text': card['sales_text'] or None, 'is_ad': 1 if card['is_ad'] else 0,
             'x_left': left, 'y_top': top, 'x_right': right, 'y_bottom': bottom})
        card_id = conn.execute('SELECT last_insert_rowid()').fetchone()[0]
        for position, text in enumerate(card.get('tags') or []):
            if text:
                conn.execute('INSERT OR IGNORE INTO list_card_tag VALUES(?,?,?)',
                             (card_id, text, position))

    # --- product：一件商品一行 + 每屏一条命中 + 参数/标签子表 ---
    products = analyze.merge_details([record for _, record in screens])
    for row in products:
        identity = row['card_key'] or row['screen_id']
        hits = row.get('screens') or [row['screen_id']]
        stamps, hit_sessions = [], {}
        for screen_id in hits:
            rel, record = by_id.get(screen_id, ('', None))
            if record is None:
                continue
            ts, date, _ = normalize_ts(record.get('ts'))
            if ts:
                stamps.append(ts)
            sid = session_of(rel) if rel else ''
            hit_sessions.setdefault(sid, 0)
            hit_sessions[sid] += 1
            conn.execute('INSERT OR IGNORE INTO product_hit VALUES(?,?,?,?,?,?,?)',
                         (identity, screen_id, sid, record.get('keyword', '') or None,
                          _as_int(record.get('detail_screen')), ts, date or ''))
        stamps.sort()
        first, last = (stamps[0], stamps[-1]) if stamps else (None, None)
        missing = row.get('missing_fields') or []
        conn.execute(
            'INSERT OR REPLACE INTO product(card_key,identity_kind,keyword,title,title_norm,shop,price,'
            'original_price,price_text,price_basis,sales_kind,sales_count,sales_text,first_ts,last_ts,date,'
            'screen_count,session_count,sessions,node_count,activity,device_size,missing_fields)'
            ' VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (identity, 'card_key' if row['card_key'] else 'screen_fallback',
             row['keyword'] or None, row['title'] or None, norm_title(row['title']),
             row['shop'] or None, money(row['price']), money(row.get('original_price')),
             row['price_text'] or None, row['price_basis'] or None,
             row['sales_kind'] or None, _as_int(row['sales_count']), row['sales_text'] or None,
             first, last, first[:10] if first else None, _as_int(row.get('screen_count')) or len(hits),
             len(hit_sessions), '、'.join(sorted(hit_sessions)) or None,
             _as_int(row.get('node_count')), row.get('activity') or None,
             row.get('size') or None, ','.join(missing) or None))
        for position, param in enumerate(row.get('params') or []):
            name = (param.get('name') or '').strip()
            if name:
                conn.execute('INSERT OR IGNORE INTO product_param VALUES(?,?,?,?)',
                             (identity, name[:60], (param.get('value') or '')[:400] or None, position))
        for kind in ('promo_tags', 'services', 'review_bits', 'shop_stats'):
            for position, text in enumerate(row.get(kind) or []):
                if text:
                    conn.execute('INSERT OR IGNORE INTO product_tag VALUES(?,?,?,?)',
                                 (identity, kind, text[:200], position))

    counts = {
        'screen': conn.execute('SELECT COUNT(*) FROM screen').fetchone()[0],
        'event': conn.execute('SELECT COUNT(*) FROM event').fetchone()[0],
        'session': conn.execute('SELECT COUNT(*) FROM session').fetchone()[0],
        'keyword': conn.execute('SELECT COUNT(*) FROM keyword').fetchone()[0],
        'list_card': conn.execute('SELECT COUNT(*) FROM list_card').fetchone()[0],
        'product': conn.execute('SELECT COUNT(*) FROM product').fetchone()[0],
        'product_hit': conn.execute('SELECT COUNT(*) FROM product_hit').fetchone()[0],
        'bad_lines': bad_lines,
    }
    return counts


def _as_int(value):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return None


def verify(db_path=DB, raw_dir=RAW):
    """库里的行数必须和现算出来的 analysis 口径一致——两边不对账就报红。"""
    conn = sqlite3.connect(db_path)
    try:
        problems = []
        for table, expected in _expected_counts(raw_dir).items():
            actual = conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
            if actual != expected:
                problems.append(f'{table}：库里 {actual} 行，重算 {expected} 行')
        bad_ts = conn.execute(
            "SELECT COUNT(*) FROM screen WHERE date = '' OR ts_epoch IS NULL").fetchone()[0]
        if bad_ts:
            problems.append(f'{bad_ts} 屏时间戳没规范化')
        zero_price = conn.execute(
            "SELECT COUNT(*) FROM product WHERE price IS NULL AND missing_fields NOT LIKE ?",
            ('%price%',)).fetchone()[0]
        if zero_price:
            problems.append(f'{zero_price} 件商品缺价却没记进 missing_fields')
        return problems
    finally:
        conn.close()


def _expected_counts(raw_dir):
    screens, events, records = [], [], []
    for kind, rel, record in walk(raw_dir):
        (screens if kind == 'screen' else events if kind == 'event' else records).append(record)
    return {
        'screen': len(screens),
        'event': len(events),
        'keyword': len({r.get('keyword') for r in records if r.get('keyword')}),
        'list_card': len(analyze.list_cards(screens)),
        'product': len(analyze.merge_details(screens)),
    }


def stats(db_path=DB):
    conn = sqlite3.connect(db_path)
    try:
        lines = []
        priced = conn.execute('SELECT COUNT(price) FROM product').fetchone()[0]
        low, high = conn.execute('SELECT MIN(price), MAX(price) FROM product').fetchone()
        lines.append(f'商品有价 {priced} 件，价区 {low} – {high}')
        reused = conn.execute(
            'SELECT COUNT(*) FROM product WHERE session_count > 1').fetchone()[0]
        lines.append(f'跨会话重复点开 {reused} 件（卡片级去重还没做，先看数量）')
        missing = conn.execute(
            "SELECT COUNT(*) FROM product WHERE missing_fields IS NOT NULL AND missing_fields <> ''"
        ).fetchone()[0]
        lines.append(f'缺字段商品 {missing} 件')
        fp = conn.execute("SELECT value FROM meta WHERE key='raw_fingerprint'").fetchone()
        lines.append(f'raw 指纹 {fp[0][:12] if fp else "?"}（schema v{SCHEMA_VERSION}）')
        return lines
    finally:
        conn.close()


def export_csv(db_path=DB, out_dir=CSV_DIR):
    """几张 Excel 能直接双击打开的表（UTF-8 BOM），全部从库里 SELECT 出来。"""
    conn = sqlite3.connect(db_path)
    os.makedirs(out_dir, exist_ok=True)
    written = []
    try:
        queries = {
            'products.csv': """
                SELECT p.card_key, p.title, p.shop, p.price, p.original_price, p.sales_kind,
                       p.sales_count, p.price_text,
                       (SELECT group_concat(name || '=' || value, ' | ')
                          FROM product_param q WHERE q.card_key = p.card_key) AS params,
                       (SELECT group_concat(text, ' | ')
                          FROM product_tag t WHERE t.card_key = p.card_key AND t.kind='services') AS services,
                       p.keyword, p.first_ts, p.last_ts, p.screen_count, p.session_count, p.missing_fields
                  FROM product p ORDER BY p.price IS NULL, p.price, p.card_key""",
            'list_cards.csv': """
                SELECT c.screen_id, c.session_id, c.ts, c.keyword, c.rank, c.col, c.title,
                       c.price, c.sales_kind, c.sales_count, c.is_ad, c.bounds
                  FROM (SELECT *, x_left || ',' || y_top || ',' || x_right || ',' || y_bottom AS bounds
                          FROM list_card) c
                 ORDER BY c.ts, c.screen_id, c.col, c.rank""",
            'keywords.csv': "SELECT * FROM keyword ORDER BY depth, source, keyword",
            'sessions.csv': "SELECT * FROM session ORDER BY session_id",
        }
        for name, sql in queries.items():
            rows = conn.execute(sql).fetchall()
            header = [d[0] for d in conn.execute(sql).description]
            path = os.path.join(out_dir, name)
            with open(path, 'w', newline='', encoding='utf-8-sig') as handle:
                writer = csv.writer(handle)
                writer.writerow(header)
                writer.writerows(rows)
            written.append(f'{name} {len(rows)} 行')
        return written
    finally:
        conn.close()


def query(sql, db_path=DB):
    conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    try:
        cursor = conn.execute(sql)
        header = [d[0] for d in cursor.description]
        rows = cursor.fetchall()
    finally:
        conn.close()
    widths = [max(len(str(h)), *(len(str(r[i])) for r in rows)) if rows else len(str(h))
              for i, h in enumerate(header)]
    lines = [' | '.join(str(h).ljust(widths[i]) for i, h in enumerate(header)),
             '-+-'.join('-' * widths[i] for i in range(len(header)))]
    for row in rows:
        lines.append(' | '.join('NULL' if v is None else str(v).ljust(widths[i])
                                for i, v in enumerate(row)))
    lines.append(f'（{len(rows)} 行）')
    return '\n'.join(lines)


def run(raw_dir=RAW, db_path=DB, want_csv=False, csv_dir=CSV_DIR, sql='', check=False):
    if sql:
        print(query(sql, db_path))
        return 0
    counts = build(raw_dir, db_path)
    print(f'重建 {db_path}')
    print('  ' + '、'.join(f'{k} {v}' for k, v in counts.items() if k != 'bad_lines') +
          f'、坏行 {counts["bad_lines"]}')
    for line in stats(db_path):
        print('  ' + line)
    if want_csv:
        print('  CSV → ' + '、'.join(export_csv(db_path, csv_dir)) + f'（{csv_dir}）')
    if check:
        problems = verify(db_path, raw_dir)
        if problems:
            for problem in problems:
                print(f'!! 对账不过：{problem}')
            return 1
        print('  对账通过：库里的行数、时间戳、缺价记录和现算口径一致')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--raw', default=RAW)
    parser.add_argument('--db', default=DB)
    parser.add_argument('--csv', action='store_true', help='另外导出 Excel 可直接打开的 CSV')
    parser.add_argument('--csv-dir', default=CSV_DIR)
    parser.add_argument('--query', default='', help='不重建，只跑一条只读 SQL 并把结果打出来')
    parser.add_argument('--check', action='store_true', help='建完库再对一次账，不一致就退出码 1')
    args = parser.parse_args(argv)
    return run(args.raw, args.db, args.csv, args.csv_dir, args.query, args.check)


if __name__ == '__main__':
    raise SystemExit(main())

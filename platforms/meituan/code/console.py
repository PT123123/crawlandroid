"""Local web console for the Meituan sweep: live progress, and every knob changeable mid-run.

    python console.py                 # http://127.0.0.1:8765
    python console.py --port 9000

Why a console at all: one order costs 5~10 adb dumps and each dump is 10~27s on this phone, so a run
is measured in tens of minutes of silence. The sweep already writes data/work/progress.log, data/work/status.txt
and data/work/run.json; this serves them, and writes data/work/knobs.json back, which the sweep re-reads at every
step boundary (pause/stop/speed/size of every drag, the stop date, the order cap). Nothing here talks
to the phone: only scrape.py does. Closing this console therefore ends the sweep it started -- see
stop_own_child -- instead of leaving a phone-driven process running behind it.

Serves console.html from disk on every request, so the page can be edited without restarting it.
"""
import os, re, sys, json, time, atexit, signal, argparse, threading, subprocess, webbrowser
from collections import Counter
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
DATA = os.path.join(BASE, '..', 'data')
WORK = os.path.join(DATA, 'work')
LOG = os.path.join(WORK, 'progress.log')
STATE = os.path.join(WORK, 'run.json')
KNOBS = os.path.join(WORK, 'knobs.json')
CURSOR = os.path.join(WORK, 'cursor.txt')
HTML = os.path.join(BASE, 'console.html')
ORDERS = os.path.join(DATA, 'meituan-waimai-orders.jsonl')
ITEMS = os.path.join(DATA, 'meituan-waimai-items.jsonl')
TG = os.path.join(DATA, 'meituan-tuangou-orders.jsonl')
INCOMPLETE = os.path.join(DATA, 'meituan-incomplete.jsonl')
SEEN = os.path.join(WORK, 'seen_sig.txt')
RUNINFO = os.path.join(WORK, 'console_run.json')
#: The step-by-step narration scrape.py files (work/events.jsonl): which page, what operation.
EVENTS = os.path.join(WORK, 'events.jsonl')
H5_ORDERS = os.path.join(DATA, 'meituan-h5-orders.jsonl')
H5_ITEMS = os.path.join(DATA, 'meituan-h5-items.jsonl')
H5OCR_ORDERS = os.path.join(DATA, 'meituan-h5-ocr-orders.jsonl')

#: Every order artefact the console can show, in one place. Adding a采集源 == add one entry here and
#: reload the page: the source <select>, the stats, the export and the detail lookup are all driven
#: off this table. 'id'/'time' name the fields that source actually carries, so a source whose keys
#: differ (H5, 团购) needs no code changes downstream. 'kind' only names the export file.
SOURCES = {
    '外卖': {'file': ORDERS, 'label': '外卖（adb）', 'short': 'adb', 'id': ('order_no', 'id'),
             'time': ('order_time', 'list_time'), 'kind': 'waimai'},
    '团购': {'file': TG, 'label': '团购 / 到店', 'short': '团购', 'id': ('order_no', 'id'),
             'time': ('order_time', 'list_time'), 'kind': 'tuangou'},
    'H5': {'file': H5_ORDERS, 'label': 'H5 接口', 'short': 'H5', 'id': ('order_no', 'id'),
           'time': ('order_time', 'list_time'), 'kind': 'h5'},
    'H5-OCR': {'file': H5OCR_ORDERS, 'label': 'H5 截图 OCR', 'short': 'H5-OCR',
               'id': ('order_no', 'sig'), 'time': ('order_time',), 'kind': 'h5-ocr'},
}
#: The order the tabs appear in, and the fallback when the page asks for an unknown key.
SOURCE_ORDER = ['外卖', '团购']
#: Tabs that read several sources at once: H5 / H5-OCR 抓的是同一批外卖单，没必要单独占档，
#: 逐行标「来源」即可。文件仍然分开存，所以要单独看某一源，把它从这里删掉就行。
#: 订单表保留每个源的行（便于对照），统计在 api_stats 里跨源去重（店名+分钟级时间，先到先得）。
MERGED = {'外卖': ['外卖', 'H5', 'H5-OCR']}


def source_parts(key):
    """[(key, src)] for one tab: a merged tab spans several files, a plain tab just itself."""
    return [(k, SOURCES[k]) for k in (MERGED.get(key) or [key]) if k in SOURCES]


def src_short(key):
    return SOURCES[key].get('short') or SOURCES[key]['label']

#: scrape.py's own defaults, so the page can tell "reset" from "whatever the last run left".
import scrape                                           # noqa: E402
KNOB_DEFAULTS = scrape.KNOB_DEFAULTS
KNOB_RANGE = dict(scrape.KNOB_RANGE)
for _k, (_g, _lo, _hi) in scrape.KNOB_GLOBAL.items():
    KNOB_RANGE[_k] = (_lo, _hi)

PROC = {'p': None, 'lock': threading.Lock()}


def real_date(s):
    """A YYYY-MM-DD *shape* is not a date. '2025-13-99' compares as older than every card the list
    can hold, so a sweep told to stop there never stops -- an impossible target must be refused."""
    m = re.match(r'^(\d{4})-(\d{2})-(\d{2})$', str(s or ''))
    if not m:
        return False
    try:
        datetime(*(int(g) for g in m.groups()))
    except ValueError:
        return False
    return True


DEVICE = os.path.join(WORK, 'device.txt')
DEV_CACHE = {'key': '', 'info': [], 't': 0.0}


def device_info():
    """Every connected serial with what it actually is, cached for a minute: the page polls every 2s
    and no adb call may sit in that path. Props only -- nothing here touches the screen."""
    import mt
    devs = mt.devices()
    key = ','.join(devs)
    if key == DEV_CACHE['key'] and time.time() - DEV_CACHE['t'] < 60:
        return DEV_CACHE['info']
    out = []
    for s in devs:
        w, h = mt.screen_size(s)
        out.append({'serial': s, 'w': w, 'h': h, 'tablet': mt.is_tablet(s),
                    'model': mt.at(s, 'getprop ro.product.model').strip(),
                    'meituan': mt.has_app(s)})
    DEV_CACHE.update(key=key, info=out, t=time.time())
    return out


def chosen_device():
    try:
        with open(DEVICE, encoding='utf-8') as f:
            return f.read().strip()
    except OSError:
        return ''


def set_device(body):
    """Say which machine the *next* sweep drives. Deliberately not a live knob: a running sweep holds
    one device's page state, screen bands and card geometry, and the tablet's list is a different,
    much shorter history than the phone's."""
    s = str(body.get('serial') or '').strip()
    if s and not re.match(r'^[\w:.\-]{1,64}$', s):
        return {'error': 'serial 里有非法字符'}
    live = [d['serial'] for d in device_info()]
    if s and s not in live:
        return {'error': '%s 不在 adb 看到的设备里（现在：%s）' % (s, ', '.join(live) or '一个都没有')}
    tmp = DEVICE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(s + '\n')
    os.replace(tmp, DEVICE)
    return {'device': s, 'note': s and '下一次启动生效' or '清空：下一次自动选（优先手机）'}


def api_devices(fresh=False):
    if fresh:
        DEV_CACHE['key'] = ''                  # the page's 刷新 button: a cable just moved, re-look
    st, proc = state_blob()
    return {'devices': device_info(), 'chosen': chosen_device(),
            'current': (st.get('device') or {}).get('serial', '') if st.get('ts') else '',
            'running': proc['running'], 'env': os.environ.get('MT_ADB_SERIAL', '')}


def read_json(path, default=None):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def tail_lines(path, n=400, offset=None):
    """Last n lines, or everything appended after a byte offset: the page polls instead of re-reading."""
    if not os.path.exists(path):
        return [], 0
    size = os.path.getsize(path)
    if offset is not None and 0 <= offset <= size:
        with open(path, 'rb') as f:
            f.seek(offset)
            data = f.read()
        return decode(data).splitlines(), size
    with open(path, 'rb') as f:
        f.seek(max(0, size - 400000))
        data = f.read()
    lines = decode(data).splitlines()[-n:]
    return lines, size


def decode(raw):
    return raw.decode('utf-8', 'replace').replace('\r\n', '\n').strip('\n')


def pid_alive(pid):
    """Is this pid still alive? ctypes OpenProcess on the one pid we recorded -- no name scanning,
    so stopping a sweep can never reach the user's other python processes."""
    if not pid:
        return False
    try:
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))   # QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return bool(ok) and code.value == 259                            # STILL_ACTIVE
    except Exception:
        return False


def kill_pid(pid):
    """Hard-kill a pid we did *not* spawn (a sweep the user started in a terminal, or one a previous
    console instance started). taskkill first because it reaches the whole tree; os.kill as fallback.
    Only ever the one pid run.json names -- stopping a sweep can never reach the user's other python."""
    pid = int(pid)
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        r = subprocess.run(['taskkill', '/F', '/T', '/PID', str(pid)],
                           capture_output=True, timeout=20)
        if r.returncode == 0:
            return True
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    return True


def wait_gone(pid, tries=30):
    """terminate/kill is asynchronous; give the OS ~3s to actually reap it before we claim success."""
    for _ in range(tries):
        if not pid_alive(pid):
            return True
        time.sleep(0.1)
    return not pid_alive(pid)


def mark_stopped(pid):
    """Clear the dead pid out of run.json so the page reads '空闲' immediately instead of waiting the
    full 120s freshness window for liveness to lapse on its own."""
    st = read_json(STATE, {}) or {}
    if st.get('pid') == pid:
        st['pid'] = None
        st['stopped'] = True
        tmp = STATE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(st, f, ensure_ascii=False)
        os.replace(tmp, STATE)


def stop_own_child():
    """Kill the sweep this console spawned, so closing the console never leaves a phone-driven process
    behind. Only the Popen object counts as ours: a sweep the user started in a terminal keeps running
    (use 强制结束 for that, which reads run.json and is deliberately opt-in). Wired to atexit, and
    Ctrl+C is turned into SystemExit so that path reaches atexit too."""
    with PROC['lock']:
        p = PROC['p']
    if p is None or p.poll() is not None:
        return                                  # nothing we started is alive -- never touch run.json's pid
    pid = p.pid
    try:
        p.kill()
    except OSError:
        pass
    if wait_gone(pid):
        merge_knobs({'stop': False, 'pause': False})   # leftover stop would fell the next run on step 1
        mark_stopped(pid)
        print('采集进程 pid %d 已随控制台结束' % pid, flush=True)


def live_pids():
    """Every pid that could be the sweep, freshest source first: run.json's (scrape.py writes its own
    os.getpid()), console_run.json's (what this console spawned), and the Popen object's. Freshness is
    deliberately not consulted -- a sweep wedged inside one 27s dump can leave run.json stale for
    minutes, and 强制结束 must still find it rather than answer '没有在跑的采集进程'."""
    st = read_json(STATE, {}) or {}
    info = read_json(RUNINFO, {}) or {}
    with PROC['lock']:
        p = PROC['p']
        cands = [st.get('pid'), info.get('pid'), p.pid if p is not None else None]
    out = []
    for pid in cands:
        if pid and pid not in out and pid_alive(pid):
            out.append(pid)
    return out


def child_running():
    info = read_json(RUNINFO, {}) or {}
    pid = info.get('pid')
    with PROC['lock']:
        p = PROC['p']
        if p is not None and p.poll() is None:
            return p.pid, info
        if p is not None and pid == p.pid:
            return None, info
    return (pid, info) if pid_alive(pid) else (None, info)


def read_lines(path, cap=None):
    if not os.path.exists(path):
        return []
    with open(path, encoding='utf-8', errors='replace') as f:
        out = [l.rstrip('\n') for l in f if l.strip()]
    return out[-cap:] if cap else out


def records(path, limit=None):
    out = []
    for line in read_lines(path, limit):
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def parse_dt(s):
    """YYYY-MM-DD or YYYY.MM.DD (团购 writes dots), with an optional HH:MM. Anything else -- e.g.
    a card's '下单:2026-09-26' list_time -- is not a datetime and reads as None rather than a guess."""
    m = re.match(r'^(\d{4})[-.](\d{1,2})[-.](\d{1,2})(?:[ T](\d{1,2})(?::(\d{2}))?)?', str(s or ''))
    if not m:
        return None
    try:
        y, mo, d, h, mi = m.groups()
        return datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0))
    except ValueError:
        return None


def rec_id(r, src):
    for k in src['id']:
        v = r.get(k)
        if v:
            return str(v)
    return ''


def rec_time(r, src):
    """The best timestamp this record has, normalised-ish: order_time beats list_time, and a
    list_time that is only a date still sorts correctly. Empty when the sweep never read one."""
    for k in src['time']:
        v = r.get(k)
        if v:
            return str(v)
    return ''


_STAMP = re.compile(r'(\d{4})[-.](\d{1,2})[-.](\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?')


def rec_stamp(r, src):
    """A sortable 'YYYY-MM-DD HH:MM:SS' for a record, even when rec_time carries a '下单：…' prefix.
    Merged sources put adb and H5 in one list, so the order must come from the clock, not file order."""
    m = _STAMP.search(rec_time(r, src) or '')
    if not m:
        return ''
    y, mo, d, h, mi, s = m.groups()
    return '%04d-%02d-%02d %02d:%02d:%02d' % (int(y), int(mo), int(d), int(h or 0), int(mi or 0),
                                              int(s or 0))


def norm_shop(shop: str | None) -> str:
    """跨源店名对齐：OCR 读出来的括号可能是半角，API/adb 里见过全角。"""
    return re.sub(r'\s+', '', shop or '').replace('（', '(').replace('）', ')')


def stat_key(r, src):
    """合并档统计的去重键：店名 + 分钟级时间。adb / H5 / H5-OCR 抓的是同一批单，
    订单表一单三行（逐行标来源），但花费/单数不能加总三次。分钟级对齐是因为
    OCR 路线的时间只到分钟（秒位补 00），H5/adb 带真实秒。没有时间的记录退回
    唯一键（id/sig），宁可不合并也不误删。"""
    stamp = rec_stamp(r, src)
    if stamp:
        return (norm_shop(r.get('shop')), stamp[:16])
    return ('#%s#%s' % (norm_shop(r.get('shop')), rec_id(r, src) or r.get('sig') or ''), '')


def rec_amount(r):
    for k in ('total', 'paid'):
        v = r.get(k)
        if isinstance(v, (int, float)):
            return float(v)
    return 0.0


def month_key(r, src):
    dt = parse_dt(rec_time(r, src))
    return dt.strftime('%Y-%m') if dt else ''


def rec_items(r):
    """商品行, whatever shape this source uses: 外卖/H5 carry items[], 团购 carries a single item."""
    if r.get('items'):
        return r['items']
    if r.get('item'):
        return [{'name': r['item'], 'qty': r.get('qty'), 'paid': r.get('paid'),
                 'orig': r.get('orig'), 'spec': None}]
    return []


def coverage():
    months = Counter()
    tg = 0
    for path in (ORDERS, H5_ORDERS, H5OCR_ORDERS):   # H5/H5-OCR 抓的都是外卖单，算进同一档
        for r in records(path):
            m = ((r.get('order_time') or r.get('list_time') or '')[:7])
            if m:
                months[m] += 1
    for r in records(TG):
        tg += 1
    return months, tg


def holes():
    """What is still unread, grouped by the reason scrape.py recorded."""
    by, rows = Counter(), []
    for r in records(INCOMPLETE):
        for p in (r.get('problems') or ['?']):
            by[p] += 1
        rows.append(r)
    return by, rows


def state_blob():
    st = read_json(STATE, {}) or {}
    child, info = child_running()
    # run.json carries the sweep's own pid and is rewritten on every step, so those two together
    # prove liveness -- including for a run started from a plain terminal rather than from here.
    # 120s of silence means the sweep is between steps at worst (one dump measured 27s).
    age = 9e9
    try:
        age = time.time() - datetime.strptime(st.get('ts', ''), '%Y-%m-%d %H:%M:%S').timestamp()
    except (TypeError, ValueError):
        pass
    st['age'] = max(0, age)
    st['fresh'] = age < 120
    live = st['fresh'] and pid_alive(st.get('pid'))
    return st, {'pid': st.get('pid') if live else None, 'running': bool(live),
                'child_pid': child, 'ours': bool(child), 'started': info.get('started'),
                'args': info.get('args'), 'exit': info.get('exit')}


def api_state():
    st, proc = state_blob()
    months, tg = coverage()
    by, rows = holes()
    lines, _ = tail_lines(LOG, 250)
    knobs = dict(KNOB_DEFAULTS)
    knobs.update({k: v for k, v in (read_json(KNOBS, {}) or {}).items() if k in KNOB_DEFAULTS})
    return {
        'now': time.strftime('%F %T'),
        'run': st,
        'proc': proc,
        'knobs': knobs,
        'defaults': KNOB_DEFAULTS,
        'ranges': {k: list(v) for k, v in KNOB_RANGE.items()},
        'cursor': (open(CURSOR).read().strip() if os.path.exists(CURSOR) else ''),
        'seen': len(read_lines(SEEN)),
        # '外卖' now spans adb + H5 (see MERGED): 'H5' is the H5 share of that same tab, not a peer.
        'counts': {'外卖': sum(months.values()), '团购': tg, 'H5': len(records(H5_ORDERS)),
                   'H5-OCR': len(records(H5OCR_ORDERS)),
                   '商品': len(records(ITEMS)), '洞': len(rows)},
        'sources': [dict(key=k, label=SOURCES[k]['label'], merged=MERGED.get(k, []))
                    for k in SOURCE_ORDER if k in SOURCES],
        'months': dict(months),
        'hole_kinds': dict(by),
        'log': lines[-250:],
        'log_bytes': os.path.getsize(LOG) if os.path.exists(LOG) else 0,
    }


def api_orders(qs):
    limit = int((qs.get('limit') or ['80'])[0])
    q = (qs.get('q') or [''])[0].strip()
    month = (qs.get('month') or [''])[0]
    kind = (qs.get('kind') or ['外卖'])[0]
    if kind not in SOURCES:
        kind = '外卖'
    rows = []
    for k, src in source_parts(kind):
        for r in records(src['file']):
            if month and month_key(r, src) != month:
                continue
            if q and q not in json.dumps(r, ensure_ascii=False):
                continue
            rows.append((r, src, k))
    # merged sources interleave by time instead of 外卖-then-H5; undated records sink to the end
    rows.sort(key=lambda t: rec_stamp(t[0], t[1]), reverse=True)
    out = []
    for r, src, k in rows[:limit]:
        items = rec_items(r)
        out.append({
            'order_no': rec_id(r, src), 'shop': r.get('shop'),
            'status': r.get('status') or r.get('detail_status'),
            'total': r.get('total') if r.get('total') is not None else r.get('paid'),
            'paid': r.get('paid'),
            'time': rec_time(r, src), 'month': month_key(r, src),
            'items': len(items),
            'n': r.get('count_txt') or (('%s 件' % r['qty']) if r.get('qty') else ''),
            'problems': r.get('problems') or [], 'refund': r.get('refund'),
            'kind': kind, 'source': src_short(k), 'scraped_at': r.get('scraped_at'),
            'fees': {fk: fv for fk, fv in (r.get('fees') or {}).items()},
        })
    return {'rows': out, 'total': len(rows), 'kind': kind}


def api_detail(qs):
    no = (qs.get('order_no') or [''])[0]
    for key in SOURCES:                     # every source, merged or not: 详情 只关心订单号
        src = SOURCES[key]
        for r in records(src['file']):
            if no and no in (rec_id(r, src), str(r.get('id') or '')):
                return dict(r, _source=key)
    for r in records(INCOMPLETE):
        if no and (r.get('order_no') == no or r.get('id') == no):
            return dict(r, _source='incomplete')
    return {'error': 'not found'}


def api_stats(qs):
    """Aggregate one tab for the 概览/统计 panels: what was spent, where, and when.

    All of it is derived from the same JSONL the orders table reads, so a source added to SOURCES
    gets statistics for free -- nothing here knows the difference between 外卖 and H5. A merged tab
    sums every file it spans and reports the per-source split so the merge stays visible."""
    kind = (qs.get('kind') or ['外卖'])[0]
    if kind not in SOURCES:
        kind = '外卖'
    parts = source_parts(kind)
    months, cnt, shops_spend, shops_n = Counter(), Counter(), Counter(), Counter()
    hours, weekdays, items = [0] * 24, Counter(), 0
    total, refund, refund_amt, n, with_time = 0.0, 0, 0.0, 0, 0
    by_src, by_src_amt = Counter(), Counter()
    wk = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
    seen_keys = set()
    dropped = 0
    for k, src in parts:
        for r in records(src['file']):
            key = stat_key(r, src)
            if key in seen_keys:
                dropped += 1
                continue
            seen_keys.add(key)
            amt = rec_amount(r)
            n += 1
            total += amt
            by_src[k] += 1
            by_src_amt[k] += amt
            if r.get('refund'):
                refund += 1
                refund_amt += amt
            shop = r.get('shop') or '未知店铺'
            shops_spend[shop] += amt
            shops_n[shop] += 1
            items += len(rec_items(r))
            dt = parse_dt(rec_time(r, src))
            if dt:
                with_time += 1
                m = dt.strftime('%Y-%m')
                months[m] += amt
                cnt[m] += 1
                hours[dt.hour] += 1
                weekdays[wk[dt.weekday()]] += 1
    top = sorted(shops_spend.items(), key=lambda kv: -kv[1])[:15]
    return {
        'kind': kind, 'n': n, 'total': round(total, 2), 'avg': round(total / n, 2) if n else 0,
        'refund': refund, 'refund_amt': round(refund_amt, 2), 'items': items,
        'with_time': with_time, 'no_time': n - with_time,
        'months': {m: {'spend': round(v, 2), 'n': cnt[m]} for m, v in sorted(months.items())},
        'shops': [{'shop': s, 'spend': round(v, 2), 'n': shops_n[s]} for s, v in top],
        'hours': hours,
        'weekdays': {w: weekdays.get(w, 0) for w in wk},
        'sources': [{'key': k, 'label': src_short(k), 'n': by_src[k], 'total': round(by_src_amt[k], 2)}
                    for k, _ in parts],
        'dedup': {'dropped': dropped},
    }


def api_log(qs):
    lines, size = tail_lines(LOG, 2000, int(qs['offset'][0]) if 'offset' in qs else None)
    return {'lines': lines, 'offset': size}


def api_events(qs):
    """The browser timeline: work/events.jsonl, parsed. Same incremental shape as /api/log, so the page
    can append only what is new instead of re-reading the file every 2s."""
    lines, size = tail_lines(EVENTS, 4000, int(qs['offset'][0]) if 'offset' in qs else None)
    evs = []
    for line in lines:
        try:
            evs.append(json.loads(line))
        except ValueError:              # a half-written last line while scrape.py appends
            pass
    return {'events': evs, 'offset': size}


def api_knobs(qs=None):
    return {'knobs': read_json(KNOBS, {}), 'defaults': KNOB_DEFAULTS,
            'ranges': {k: list(v) for k, v in KNOB_RANGE.items()}}


def api_export(qs):
    """A download, not a JSON reply: (bytes, content-type, filename). CSV flattens the商品行 into one
    cell so an order is still one Excel row; JSONL is the artefact verbatim. A merged tab exports every
    file it spans, each row carrying its 来源."""
    kind = (qs.get('kind') or ['外卖'])[0]
    fmt = (qs.get('fmt') or ['csv'])[0]
    month = (qs.get('month') or [''])[0]
    if kind not in SOURCES:
        kind = '外卖'
    rows = []
    for k, src in source_parts(kind):
        for r in records(src['file']):
            if month and month_key(r, src) != month:
                continue
            rows.append((r, src, k))
    rows.sort(key=lambda t: rec_stamp(t[0], t[1]))
    stem = 'meituan-%s-orders%s' % (SOURCES[kind]['kind'], ('-' + month) if month else '')
    if fmt == 'json':
        raw = ('\n'.join(json.dumps(dict(r, _source=src_short(k)), ensure_ascii=False)
                         for r, _, k in rows) + ('\n' if rows else ''))
        return raw.encode('utf-8'), 'application/x-ndjson; charset=utf-8', stem + '.jsonl'
    import io, csv
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['下单时间', '店铺', '状态', '实付', '件数', '订单号', '来源',
                '退款', '问题', '商品明细', '抓取时间'])
    for r, src, k in rows:
        detail = '; '.join('%s×%s' % (i.get('name', ''), i.get('qty') or 1) for i in rec_items(r))
        w.writerow([rec_time(r, src), r.get('shop'), r.get('status') or r.get('detail_status'),
                    rec_amount(r), r.get('count_txt') or r.get('qty') or '', rec_id(r, src),
                    src_short(k), '是' if r.get('refund') else '', '|'.join(r.get('problems') or []),
                    detail, r.get('scraped_at')])
    return buf.getvalue().encode('utf-8-sig'), 'text/csv; charset=utf-8', stem + '.csv'


def api_holes(qs):
    limit = int((qs.get('limit') or ['200'])[0])
    _, rows = holes()
    return {'rows': rows[::-1][:limit], 'total': len(rows)}


def merge_knobs(body):
    """Write only recognised keys, clamped, preserving anything the sweep is currently holding."""
    cur = dict(KNOB_DEFAULTS)
    cur.update({k: v for k, v in (read_json(KNOBS, {}) or {}).items() if k in KNOB_DEFAULTS})
    changed = []
    for k, v in body.items():
        if k not in KNOB_DEFAULTS:
            continue
        if isinstance(KNOB_DEFAULTS[k], bool):
            v = bool(v)
        elif k == 'until':
            v = v or ''
            if v and not real_date(v):
                return {'error': 'until 需要一个真实日期（YYYY-MM-DD）'}
        else:
            try:
                v = int(v)
            except (TypeError, ValueError):
                return {'error': '%s 需要整数' % k}
            lo, hi = KNOB_RANGE.get(k, (-10 ** 9, 10 ** 9))
            v = max(lo, min(hi, v))
        if cur.get(k) != v:
            changed.append(k)
        cur[k] = v
    cur['updated_by'] = 'console %s' % time.strftime('%F %T')
    tmp = KNOBS + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(cur, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, KNOBS)
    return {'knobs': cur, 'changed': changed}


ALLOWED_FLAGS = {
    'fill': ['--fill'], 'no_ff': ['--no-ff'], 'tg': ['--tg'], 'resume': ['--resume'],
    'resume_all': ['--resume-all'], 'quiet': ['--quiet'],
}


def start_run(body):
    """Spawn scrape.py with whitelisted flags only; never a shell, never an arbitrary command."""
    if state_blob()[1]['running']:
        return {'error': '已经有一个采集进程在跑（见顶栏 pid）；先优雅停止它，两台进程抢一个手机会互相踩页面'}
    args = []
    for key, flags in ALLOWED_FLAGS.items():
        if body.get(key):
            args += flags
    for key, flag in (('serial', '--serial'), ('ff', '--ff'), ('until', '--until')):
        val = str(body.get(key) or '').strip()
        if key == 'serial' and not val:
            val = chosen_device()          # the picker on the page counts as an answer too
        if val:
            if flag in ('--ff', '--until') and not real_date(val):
                return {'error': '%s 需要一个真实日期（YYYY-MM-DD）' % flag}
            if flag == '--serial' and not re.match(r'^[\w:.\-]{1,64}$', val):
                return {'error': 'serial 里有非法字符'}
            args += [flag, val]
    for key, flag in (('max', '--max'), ('beat', '--beat'), ('start', '--start')):
        if body.get(key) not in (None, '', 0):
            try:
                args += [flag, str(int(body[key]))]
            except (TypeError, ValueError):
                return {'error': '%s 需要整数' % flag}
    cmd = [sys.executable, os.path.join(BASE, 'scrape.py')] + args
    logf = open(os.path.join(WORK, 'console_stdout.log'), 'ab')
    with PROC['lock']:
        p = subprocess.Popen(cmd, cwd=BASE, stdout=logf, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL)
        PROC['p'] = p
    json.dump({'pid': p.pid, 'args': args, 'started': time.strftime('%F %T')},
              open(RUNINFO, 'w', encoding='utf-8'))
    return {'pid': p.pid, 'cmd': ' '.join(cmd[1:])}


def stop_run(body):
    """Graceful by default: stop=true makes the sweep finish the order in hand and exit on its own.

    Force kills whatever pid the state files name -- whether this console spawned it or the user did.
    The pid is the sweep's own (scrape.py writes os.getpid()), so it is always the right process and
    never a bystander. The page reads run.json for liveness, so we clear the pid there at once instead
    of making the user wait out the 120s freshness window.
    """
    if body.get('force'):
        pids = live_pids()
        if not pids:
            return {'error': '没有在跑的采集进程'}
        killed, stuck = [], []
        for pid in pids:
            ours = False
            with PROC['lock']:
                p = PROC['p']
                if p is not None and p.poll() is None and p.pid == pid:
                    p.kill()                   # our own child: skip taskkill's process lookup
                    ours = True
            if ours or kill_pid(pid):
                (killed if wait_gone(pid) else stuck).append(pid)
            else:
                stuck.append(pid)
        if not killed:
            return {'error': '强制结束没能杀掉 pid %s：可能需要在管理员终端里 '
                             'taskkill /F /PID %s' % (', '.join(map(str, stuck)), stuck[0])}
        merge_knobs({'stop': False, 'pause': False})   # leftover stop would fell the next run on step 1
        for pid in killed:
            mark_stopped(pid)
        out = {'terminated': killed[0] if len(killed) == 1 else killed}
        if stuck:
            out['error'] = '另外这些 pid 没杀掉：%s' % ', '.join(map(str, stuck))
        return out
    st, proc = state_blob()
    if not proc['running']:
        return {'error': '没有在跑的采集进程'}
    merge_knobs({'stop': True, 'pause': False})
    return {'requested_stop': proc['pid']}


def clear_stop():
    return merge_knobs({'stop': False})


def set_cursor(body):
    d = str(body.get('date') or '').strip()
    if not real_date(d):
        return {'error': '游标需要一个真实日期（YYYY-MM-DD）'}
    if not body.get('confirm'):
        return {'error': '改动游标会让下次采集从这一天开始（更早的会被重爬）。带上 confirm 再发一次'}
    tmp = CURSOR + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(d + '\n')
    os.replace(tmp, CURSOR)
    return {'cursor': d}


# ---- H5 截图 OCR（mt_h5_ocr.py）：第二条采集线的启停与心跳 -----------------
H5_WORK = os.path.join(WORK, 'h5-ocr')
H5_STATE = os.path.join(H5_WORK, 'run.json')          # 采集进程自己每屏写的心跳
H5_RUNINFO = os.path.join(H5_WORK, 'runinfo.json')    # 本控制台 spawn 的那次的记录
H5_LOG = os.path.join(H5_WORK, 'console_stdout.log')
H5_RAW = os.path.join(H5_WORK, 'ocr-screens.jsonl')
H5_ORDERS_F = os.path.join(DATA, 'meituan-h5-ocr-orders.jsonl')
PROC_H5 = {'p': None, 'lock': threading.Lock()}
#: 速度档 → 传给 mt_h5_ocr.py 的旗标。极速 = 停顿最短 + 步长 0.85 屏（每点滚过
#: 都至少完整出现一次，解析靠重叠补全，不会因为步子大而漏卡）。
H5_SPEEDS = {
    '温和': ['--delay', '3.5', '--jitter', '3.0', '--step', '0.65'],
    '标准': ['--delay', '2.0', '--jitter', '1.6', '--step', '0.75'],
    '极速': ['--delay', '1.2', '--jitter', '1.0', '--step', '0.85'],
}


def h5_state():
    st = read_json(H5_STATE, {}) or {}
    pid = st.get('pid')
    return st, (st.get('running') is True and pid and pid_alive(pid))


def h5_tail_log(n=12):
    if not os.path.exists(H5_LOG):
        return []
    try:
        with open(H5_LOG, 'rb') as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 8000))
            raw = f.read().decode('utf-8', 'replace').splitlines()
        return [l for l in raw[-60:] if 'INFO' not in l and l.strip()][-n:]
    except OSError:
        return []


def api_h5ocr_status(qs=None):
    st, alive = h5_state()
    def nlines(p):
        return sum(1 for l in open(p, encoding='utf-8') if l.strip()) if os.path.exists(p) else 0
    return {'running': bool(alive), 'state': st, 'speeds': list(H5_SPEEDS),
            'screens': nlines(H5_RAW), 'orders': nlines(H5_ORDERS_F),
            'log': h5_tail_log()}


def api_h5ocr_start(body):
    st, alive = h5_state()
    if alive:
        return {'error': '已经在跑了（pid %s），先停止再启动' % st.get('pid')}
    speed = body.get('speed') or '标准'
    if speed not in H5_SPEEDS:
        return {'error': '速度档只能是 %s' % ' / '.join(H5_SPEEDS)}
    args = list(H5_SPEEDS[speed])
    if body.get('mode') == 'continue':
        args.append('--no-top')
    if body.get('until'):
        if not real_date(body.get('until')):
            return {'error': 'until 不是合法日期（YYYY-MM-DD）'}
        args += ['--until', str(body['until'])]
    if body.get('max_screens') not in (None, '', 0):
        try:
            args += ['--max-screens', str(int(body['max_screens']))]
        except (TypeError, ValueError):
            return {'error': 'max_screens 需要整数'}
    cmd = [sys.executable, os.path.join(BASE, 'mt_h5_ocr.py'), 'run'] + args
    os.makedirs(H5_WORK, exist_ok=True)
    logf = open(H5_LOG, 'ab')
    with PROC_H5['lock']:
        p = subprocess.Popen(cmd, cwd=BASE, stdout=logf, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL)
        PROC_H5['p'] = p
    json.dump({'pid': p.pid, 'args': args, 'started': time.strftime('%F %T')},
              open(H5_RUNINFO, 'w', encoding='utf-8'))
    return {'pid': p.pid, 'cmd': ' '.join(cmd[1:])}


def h5_stop_pid(pid):
    """杀整棵树：采集进程下还挂着 tier1 CLI 子进程（正在发滚轮的那个）。"""
    if not pid or not pid_alive(pid):
        return False
    subprocess.run(['taskkill', '/F', '/T', '/PID', str(int(pid))], capture_output=True)
    return wait_gone(int(pid))


def api_h5ocr_stop(body):
    st, _ = h5_state()
    killed = []
    if h5_stop_pid(st.get('pid')):
        killed.append(st.get('pid'))
    with PROC_H5['lock']:
        p = PROC_H5['p']
    if p is not None and p.poll() is None:      # execv 换解释器前的旧 pid 兜底
        try:
            p.kill()
            killed.append(p.pid)
        except OSError:
            pass
    if killed:
        st.update({'pid': None, 'running': False, 'reason': '控制台停止',
                   'stopped': time.strftime('%F %T')})
        tmp = H5_STATE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(st, f, ensure_ascii=False)
        os.replace(tmp, H5_STATE)
    return {'killed': killed, 'was_running': bool(killed)}


def stop_own_h5_child():
    """关控制台连带结束它启动的 H5-OCR 采集（只认 runinfo：手工起的不动）。"""
    info = read_json(H5_RUNINFO, {}) or {}
    if info.get('pid') and pid_alive(info.get('pid')):
        h5_stop_pid(info.get('pid'))
        print('H5-OCR 采集进程 pid %s 已随控制台结束' % info['pid'], flush=True)


# ---- H5 详情页采集（mt_h5_detail.py，1.5 档：点击+剪贴板）--------------------
H5D_STATE = os.path.join(WORK, 'h5-detail', 'run.json')
H5D_RUNINFO = os.path.join(WORK, 'h5-detail', 'runinfo.json')
H5D_LOG = os.path.join(WORK, 'h5-detail', 'console_stdout.log')
H5D_ORDERS = os.path.join(DATA, 'meituan-h5-detail-orders.jsonl')
PROC_H5D = {'p': None, 'lock': threading.Lock()}


def h5d_state():
    st = read_json(H5D_STATE, {}) or {}
    pid = st.get('pid')
    return st, (st.get('running') is True and pid and pid_alive(pid))


def h5d_tail_log(n=10):
    if not os.path.exists(H5D_LOG):
        return []
    try:
        with open(H5D_LOG, 'rb') as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 6000))
            raw = f.read().decode('utf-8', 'replace').splitlines()
        return [l for l in raw[-40:] if 'INFO' not in l and l.strip()][-n:]
    except OSError:
        return []


def api_h5detail_status(qs=None):
    st, alive = h5d_state()
    def nlines(p):
        return sum(1 for l in open(p, encoding='utf-8') if l.strip()) if os.path.exists(p) else 0
    return {'running': bool(alive), 'state': st,
            'orders': nlines(H5D_ORDERS), 'log': h5d_tail_log()}


def api_h5detail_start(body):
    st, alive = h5d_state()
    if alive:
        return {'error': '已经在跑了（pid %s）' % st.get('pid')}
    args = []
    if body.get('max_orders') not in (None, '', 0):
        try:
            args += ['--max-orders', str(int(body['max_orders']))]
        except (TypeError, ValueError):
            return {'error': 'max_orders 需要整数'}
    cmd = [sys.executable, os.path.join(BASE, 'mt_h5_detail.py'), 'run'] + args
    os.makedirs(os.path.dirname(H5D_LOG), exist_ok=True)
    logf = open(H5D_LOG, 'ab')
    with PROC_H5D['lock']:
        p = subprocess.Popen(cmd, cwd=BASE, stdout=logf, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL)
        PROC_H5D['p'] = p
    json.dump({'pid': p.pid, 'started': time.strftime('%F %T')},
              open(H5D_RUNINFO, 'w', encoding='utf-8'))
    return {'pid': p.pid, 'cmd': ' '.join(cmd[1:])}


def api_h5detail_stop(body):
    st, _ = h5d_state()
    killed = []
    if st.get('pid') and pid_alive(st.get('pid')):
        subprocess.run(['taskkill', '/F', '/T', '/PID', str(int(st['pid']))],
                       capture_output=True)
        killed.append(st.get('pid'))
    with PROC_H5D['lock']:
        p = PROC_H5D['p']
    if p is not None and p.poll() is None:
        try:
            p.kill()
            killed.append(p.pid)
        except OSError:
            pass
    if killed:
        st.update({'pid': None, 'running': False, 'reason': '控制台停止',
                   'stopped': time.strftime('%F %T')})
        tmp = H5D_STATE + '.tmp'
        with open(tmp, 'w', encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
        os.replace(tmp, H5D_STATE)
    return {'killed': killed, 'was_running': bool(killed)}


def stop_own_h5d_child():
    info = read_json(H5D_RUNINFO, {}) or {}
    if info.get('pid') and pid_alive(info.get('pid')):
        subprocess.run(['taskkill', '/F', '/T', '/PID', str(int(info['pid']))],
                       capture_output=True)
        print('H5 详情采集进程已随控制台结束', flush=True)


#: The two dispatch tables the page lives on. A new read endpoint is one entry; a new write one is a
#: function taking the POSTed dict. Nothing below this knows any route by name.
GET_ROUTES = {
    '/api/state': lambda qs: api_state(),
    '/api/orders': api_orders,
    '/api/order': api_detail,
    '/api/holes': api_holes,
    '/api/stats': api_stats,
    '/api/log': api_log,
    '/api/events': api_events,
    '/api/knobs': api_knobs,
    '/api/devices': lambda qs: api_devices('fresh' in qs),
    '/api/h5ocr': lambda qs: api_h5ocr_status(qs),
    '/api/h5detail': lambda qs: api_h5detail_status(qs),
}
POST_ROUTES = {
    '/api/knobs': merge_knobs,
    '/api/run': start_run,
    '/api/stop': stop_run,
    '/api/clear_stop': lambda b: clear_stop(),
    '/api/cursor': set_cursor,
    '/api/device': set_device,
    '/api/h5ocr/start': api_h5ocr_start,
    '/api/h5ocr/stop': api_h5ocr_stop,
    '/api/h5detail/start': api_h5detail_start,
    '/api/h5detail/stop': api_h5detail_stop,
}


class Handler(BaseHTTPRequestHandler):
    server_version = 'mt-console/1'

    def log_message(self, fmt, *a):
        sys.stderr.write('%s %s\n' % (time.strftime('%H:%M:%S'), fmt % a))

    def send(self, code, body, ctype='application/json; charset=utf-8', filename=None):
        raw = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        if filename:
            self.send_header('Content-Disposition', 'attachment; filename="%s"' % filename)
        self.end_headers()
        self.wfile.write(raw)

    def body(self):
        n = int(self.headers.get('Content-Length') or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode('utf-8'))
        except ValueError:
            return {}

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        try:
            if u.path in ('/', '/index.html'):
                with open(HTML, 'rb') as f:
                    self.send(200, f.read(), 'text/html; charset=utf-8')
            elif u.path == '/api/export':
                raw, ctype, name = api_export(qs)          # a download, so it answers with bytes
                self.send(200, raw, ctype, filename=name)
            elif u.path in GET_ROUTES:
                self.send(200, GET_ROUTES[u.path](qs))
            else:
                self.send(404, {'error': 'no such endpoint'})
        except Exception as e:                                  # a broken poll must not kill the server
            self.send(500, {'error': '%s: %s' % (type(e).__name__, e)})

    def do_POST(self):
        u = urlparse(self.path)
        b = self.body()
        try:
            if u.path in POST_ROUTES:
                self.send(200, POST_ROUTES[u.path](b))
            else:
                self.send(404, {'error': 'no such endpoint'})
        except Exception as e:
            self.send(500, {'error': '%s: %s' % (type(e).__name__, e)})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=8765)
    ap.add_argument('--host', default='127.0.0.1',
                    help='只绑本机；局域网里别人能改你的采集参数')
    ap.add_argument('--open', action='store_true', help='启动后在默认浏览器里打开控制台')
    a = ap.parse_args()
    atexit.register(stop_own_child)                 # 关控制台 = 连带结束它启动的采集
    atexit.register(stop_own_h5_child)
    atexit.register(stop_own_h5d_child)
    signal.signal(signal.SIGINT, lambda *_: sys.exit(0))   # SystemExit, not a traceback, so atexit runs
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    url = 'http://%s:%d' % (a.host, a.port)
    print('控制台: %s  (Ctrl+C 关闭，会连带结束它启动的采集；你在终端手工起的采集不受影响)' % url,
          flush=True)
    if a.open:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:                       # fallback if the handler above could not be armed
        pass


if __name__ == '__main__':
    main()

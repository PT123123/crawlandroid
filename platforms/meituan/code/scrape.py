import os, re, sys, json, time, argparse, threading
from collections import Counter
from datetime import datetime
from itertools import product

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mt
from parse_detail import parse_screen

#: Windows gives a cp936 pipe no way to print '¥' or an emoji, and that UnicodeEncodeError comes out
#: of log() in the middle of a seven-hour sweep. Replace the character, never kill the run.
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors='replace')
    except (AttributeError, ValueError):
        pass

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, '..', 'data')
OUT_ITEMS = os.path.join(DATA, 'meituan-waimai-items.jsonl')
OUT_ORDERS = os.path.join(DATA, 'meituan-waimai-orders.jsonl')
OUT_TG = os.path.join(DATA, 'meituan-tuangou-orders.jsonl')
LOG = os.path.join(DATA, 'work', 'progress.log')
SEEN = os.path.join(DATA, 'work', 'seen_sig.txt')
STATUS = os.path.join(DATA, 'work', 'status.txt')
#: One JSON per navigable step -- which page, what operation -- for the browser timeline in
#: console.html. Append-only and cheap; the console tails it exactly like progress.log. Kept separate
#: from progress.log because that file is a wall of text and cannot be turned back into steps.
EVENTS = os.path.join(DATA, 'work', 'events.jsonl')
INCOMPLETE = os.path.join(DATA, 'meituan-incomplete.jsonl')
EVIDENCE = os.path.join(DATA, 'work', 'evidence')
CURSOR = os.path.join(DATA, 'work', 'cursor.txt')
#: which machine the console was told to drive next; empty means "auto, prefer the phone".
DEVICE = os.path.join(DATA, 'work', 'device.txt')

STATUS_WORDS = ('待评价', '已完成', '订单完成', '待收货', '待使用', '待付款', '退款', '售后', '已取消',
                '交易关闭', '交易成功', '已评价', '退款成功', '配送中', '待接单', '已送达', '即将送达',
                '待消费', '已使用', '已退款', '已发货', '待发货', '已签收')
#: 退款/售后 cards show the money coming back, not a bill.
REFUND_WORDS = ('退款', '售后', '已退款', '退款成功', '部分退款')
KV_LABEL = re.compile(r'(时间|号码|方式|地址|备注|骑手|服务|人)$')
FIELDS = ('spec', 'qty', 'paid', 'paid_text', 'orig', 'orig_text')

# Every band below is a fraction of the screen: the same page layouts differ between phones.
W = H = X_SHOP = X_RIGHT = 0
PAGER = re.compile(r'^第\d+页，共\d+页$')
#: 'date' is the deepest 下单时间 this sweep has handled (persisted), 'window' the oldest date
#: currently on screen, 'stall' how many scrolls in a row moved neither of them, 'ffed' the jump
#: fast_forward already tried from this depth (so a covered screen cannot re-trigger it forever).
POS = {'date': '', 'window': '', 'stall': 0, 'ffed': ()}
BOTTOM_STALLS = 4
#: Fast-forward only walks past cards this sweep already has on disk, so it may drag further than
#: the sweep does: FF_CHUNKS chunks per drag, FF_RUNS drags per dump, both only while the visible
#: window stays FF_HEADROOM widest-steps above the cursor. The dump is what costs 10-33s (a drag is
#: under 1s), so every extra drag that lands inside one adb call is a whole dump saved -- hence
#: FF_RUNS defaults to the top of its range (3). FF_HEADROOM only governs the last stretch, where the
#: drag has to slow down to avoid skipping cards this sweep has not saved yet.
FF_CHUNKS = 3
FF_RUNS = 3
FF_HEADROOM = 4

#: Everything the console (console.py) may change while a run is mid-screen. data/work/knobs.json is
#: the file it writes; the sweep re-reads it by mtime at each step boundary, so an edit lands without
#: restarting a run that has 20-minute fast-forward walks in it. Defaults mirror the constants above
#: and the literals in the loops; the constants stay the documented origin of each number.
KNOBS = os.path.join(DATA, 'work', 'knobs.json')
RUN_STATE = os.path.join(DATA, 'work', 'run.json')
KNOB_DEFAULTS = {
    'pause': False,             # hold at the next step boundary, phones idle, state kept
    'stop': False,              # finish the current order, then close the run cleanly
    'beat': 60,                 # seconds between 进度 heartbeat lines
    'until': '',                # stop the sweep at this date (YYYY-MM-DD)
    'max': 0,                   # stop after this many newly saved orders
    'tg': False,                # only 团购/到店: bail out of 外卖 details
    'quiet': False,
    'bottom_stalls': BOTTOM_STALLS,
    'ff_chunks': FF_CHUNKS,     # drag chunks per fast-forward step
    'ff_runs': FF_RUNS,         # drags chained into one adb call
    'ff_headroom': FF_HEADROOM,  # widest-steps of slack the fast-forward insists on
    'list_drag_ms': 800,        # sweep's own list drag (2 chunks of 0.18H)
    'list_drag_stall_ms': 1200,
    'det_drag_rows': 1750,      # big drag while only price rows are left above the total
    'det_drag_info': 700,       # creep once inside 订单信息: every line there is one row tall
    'det_drag_default': 1200,
    'det_max_steps': 30,        # detail scroll budget
}
#: Which module global each numeric knob drives: the loops keep reading the globals, so the file
#: only has to land there. Ranges are the measured safe span (see README).
KNOB_GLOBAL = {'bottom_stalls': ('BOTTOM_STALLS', 1, 20),
               'ff_chunks': ('FF_CHUNKS', 2, 4),
               'ff_runs': ('FF_RUNS', 1, 3),
               'ff_headroom': ('FF_HEADROOM', 1, 12)}
CTL = dict(KNOB_DEFAULTS)
CTL_STATE = {'mtime': 0.0}

#: Shell globs for the on-device waits. Opening a detail does not use one: 拼好饭 pushes its detail
#: onto the very MSCActivity the list lives in, so that wait tracks the window identity instead
#: (mt.grab change=True). Whether the page really landed is settled by the dump in the same call.
PAT_LIST = '*MSCActivity*'
PAT_APP = '*meituan*'


def set_bands():
    global W, H, X_SHOP, X_RIGHT
    W, H = mt.W, mt.H
    X_SHOP, X_RIGHT = 0.20 * W, 0.80 * W - 24
    # A right-aligned card can end up a pixel inside the 80% line: data/work/ff.xml at 2026-03-19 held a
    # 退款成功 node at x1=863 with X_RIGHT=864, and the whole screen parsed as zero cards, which
    # fast_forward read as a dead list and gave up on.


set_bands()


def screen(tag='list', pre='', pat='', tries=10, poll=0.12, settle=0.0):
    """One adb call: act on the phone, wait for the page there, come back with its nodes."""
    act, xml = mt.grab(tag, pre=pre, pat=pat, tries=tries, poll=poll, settle=settle)
    return act, mt.nodes_of(xml)


def is_list(ns):
    return bool(ns) and any(n['text'] == '搜索我的订单' for n in ns)


def cx(n):
    return (n['x1'] + n['x2']) // 2, (n['y1'] + n['y2']) // 2


#: The heartbeat thread prints while the main thread is blocked inside an adb call, so two writers
#: can land on progress.log at once. One line per write, under a lock, so a beat can never tear a
#: summary line in half.
LOG_LOCK = threading.Lock()


def log(msg):
    with LOG_LOCK:
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(f'{time.strftime("%H:%M:%S")} {msg}\n')
        print(msg, flush=True)
    dash()


#: What the phase text means, so the console can colour/group a step without every call site naming it.
EVENT_WORDS = (('点开', 'TAP'), ('返回', 'BACK'), ('退回', 'BACK'), ('BACK', 'BACK'),
               ('滚动', 'SCROLL'), ('快进', 'FF'), ('详情', 'READ'), ('存盘', 'SAVE'),
               ('列表', 'LIST'), ('洞', 'HOLE'), ('盲跳', 'SKIP'), ('收工', 'DONE'))
_EV_LAST = [None]


def event_kind(line):
    for kw, kind in EVENT_WORDS:
        if kw in line:
            return kind
    return 'STEP'


def event(kind, msg, dedup=True):
    """File one navigable step for the console timeline: work/events.jsonl, one JSON per line.

    Called from phase()/status() so the narration comes for free, plus explicitly at the few moments
    a step is not a 'phase' (an order landing on disk, a hole, the run ending). dedup drops a step
    identical to the previous one -- the heartbeat re-states the same phase many times.
    """
    if dedup and msg == _EV_LAST[0]:
        return
    _EV_LAST[0] = msg
    rec = {'t': time.strftime('%H:%M:%S'), 'ts': round(time.time(), 3), 'kind': kind, 'msg': msg}
    with open(EVENTS, 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')


#: Print the wall time and tree size of every adb call. The dump on this phone costs 6-19s for the
#: same 87KB tree, so a run without a stopwatch cannot tell a slow page from a drifting device.
#: Looked up through log() at call time so the offline harness can redirect it.
mt.TRACE = lambda msg: log(msg)

#: What each adb tag is doing, in a person's words and with the page it happens on, for the pre-call
#: line. 'Where am I right now' is otherwise unanswerable from a log whose only other evidence is a
#: date, and the tag is the one piece of context every call already carries.
TAG_AT = {
    'wake': '手机屏幕：检查是否亮着',
    'cap': '刚进 App：抓当前这一屏',
    'chk': '「我的订单」列表：回退 / 确认位置',
    'nav': 'App 内：寻找「我的订单」入口',
    'list': '「我的订单」列表：滚动一屏',
    'ff': '「我的订单」列表：快进大拖',
    'det': '订单详情页：滚动一屏',
    'tg': '团购订单详情页：滚动一屏',
}


def sit_line():
    """Where the sweep stands, in one clause: how deep it got, where the cursor is, what is left.

    Read at the moment a 10~33s wait starts, so the wait itself has a context -- 'waiting' means
    nothing without knowing for what.
    """
    win = POS['window']
    goal = RUN['until'] or RUN['target']
    bits = []
    if win:
        bits.append('屏上最老 %s' % win)
    bits.append('游标 %s' % (POS['date'] or '还没开始'))
    if goal:
        left = date_days(win, goal[:10]) if win else None
        bits.append('目标 %s%s' % (goal[:10], '（还差 %d 天）' % left if left is not None else ''))
    else:
        bits.append('目标：走到列表尽头')
    bits.append('新存 %d ｜ 重复 %d ｜ 失败 %d ｜ 已扫 %d 屏'
                % (RUN['got'], RUN['dup'], RUN['fail'], RUN['screens']))
    return ' ｜ '.join(bits)


def page_name(act, ns):
    """Which screen the phone is on, judged from the focused window *and* the text in the dump.

    拼好饭 pushes its detail into the very MSCActivity the list lives in (see PAT_LIST), so the
    window name alone cannot answer 'where am I'; and an empty tree answers it wrongly, which is
    exactly how a repaint used to read as a dark screen. The text breaks the tie; the window is only
    used to name a page this sweep has no name of its own for.
    """
    # The window is checked first for the containers that can only be one thing: an MRN/Movie
    # activity is that detail page no matter what text is left in the tree. MSCActivity, on the other
    # hand, holds the list *and* the 拼好饭 detail, so there the text has to decide.
    if act and 'MRN' in act:
        return '团购/到店订单详情页'
    if act and 'Movie' in act:
        return '影演订单详情页'
    if not ns:
        return '空白：这一屏没抓到任何文字（重绘 / 熄屏 / dump 失败）'
    txt = [n['text'] for n in ns]
    if any('滑块验证' in t for t in txt):
        # The one page a machine cannot leave on its own -- worth naming for what it costs, since
        # the sweep will sit here for up to 40 minutes waiting for a person.
        return '滑块验证页（要人过一下，最多等 40min）'
    if is_list(ns):
        return '「我的订单」列表'
    if act and 'meituan' not in act:
        return '不在美团 App（%s）' % (act.split('/')[-1] or '未知窗口')
    if any(t in ('就餐方式', '券码', '待使用券码') for t in txt):
        return '团购/到店订单详情页'
    if any(t in ('订单号码', '下单时间', '支付方式', '配送地址') for t in txt):
        return '外卖订单详情页'
    if '扫一扫按钮' in txt or ('搜索' in txt and '我的' in txt):
        return '美团首页（还没进「我的订单」）'
    if act:
        return '其它页面（%s）' % act.split('/')[-1]
    return '其它页面（连焦点也没抓到）'


def held(ns):
    """What a dump actually holds -- the half of the story a pre-call line can never tell."""
    cards = parse_cards(ns)
    if cards:
        real = orders(cards)
        win = card_dates(real)
        span = ('%s ~ %s' % (win[0], win[-1])) if win else '都没带日期（多半还在加载）'
        return '%d 张卡，其中真单 %d ｜ %s ｜ 推广/券卡 %d' % (
            len(cards), len(real), span, len(cards) - len(real))
    kv = kv_pairs(ns)
    if kv:
        return '没有卡片，是详情页 ｜ 字段 %d 个（%s）' % (len(kv), '、'.join(list(kv)[:6]))
    head = '、'.join(n['text'] for n in ns[:5])
    return '既没有卡片也没有详情字段 ｜ 屏上最先的文字：%s' % (head or '（空）')


def announce(tag, pre=''):
    """Say what the phone is about to be asked to do, and where the sweep stands while it waits.

    phase() only writes the dashboard, so until this existed the terminal said nothing between the
    previous step's result and the next one's result -- a step looked exactly like a hang. No adb
    call is made here: an announcement must never cost the dump it is announcing.
    """
    log('  … 要做的：%s' % RUN['phase'])
    log('     在哪：%s ｜ 拖动%s ｜ 现在：%s'
        % (TAG_AT.get(tag, tag), '有' if 'swipe' in pre else '无', sit_line()))
    exp = mt.tag_stats(tag)
    log('     %s正在抓屏，一次 dump 约 10~33s，稍等' % (('%s ｜ ' % exp) if exp else ''))


def announce_beat(tag, secs):
    """The line that proves the run is alive while the phone is still thinking.

    A dump has no intermediate output at all, so without this a 33s dump and a hung process look
    exactly the same from the terminal -- which is what '等待也没告诉我一声' was about.
    """
    exp = mt.tag_stats(tag)
    log('     … 还在抓屏（已 %.0fs%s），没卡死' % (secs, '；这类此前 ' + exp if exp else ''))


def after(tag, act, xml):
    """The result half of every adb call: the page it landed on, and what that page held.

    Parsing the tree a second time costs CPU only -- tens of milliseconds against a 10~33s dump -- so
    it is worth paying to have the attempt and its outcome both on the record.
    """
    ns = mt.nodes_of(xml)
    page = page_name(act, ns)
    RUN['page'] = page
    log('     └─ 这一屏：%s ｜ %s' % (page, held(ns)))


mt.BEFORE = announce
mt.DURING = announce_beat
mt.AFTER = after


def awake():
    """Make sure the phone is actually lit before a blank dump is read as a blank list.

    The old test was 'the dump came back empty (or no focus was captured)', which is equally true of
    a repaint, a flaky uiautomator run and a mid-fling frame -- all with the screen plainly on. It
    then called mt.wake(), whose unlock swipe is a ~0.5 screen drag: on the order list that throws
    the scroll position away, and the fling makes the next dump empty as well, so every false
    positive bred another one. progress.log 2026-10-01 02:04-02:06 has 21 of these in a row
    ('屏幕熄了，先唤醒', all 0KB dumps, the screen never once dark). Ask the device its power state
    instead -- one 200ms adb call, no dump -- and never swipe at a screen that is already on.
    """
    if mt.screen_on():
        return True
    log('  屏幕确实熄了（设备报的电源状态不是 Awake），唤醒后重抓一屏')
    mt.wake()
    time.sleep(1.0)
    act, ns = screen('wake', tries=1)
    if act and ns:
        return True
    log('  唤醒后还是空屏，改按空白重试/复原处理，不再反复唤醒')
    return False


def back_to_list(limit=3):
    """Reach the list with BACK. A blind BACK on the list itself leaves the app, so focus
    (200ms) says whether to press before any dump is spent."""
    ns = None
    for _ in range(limit + 1):
        if is_list(ns):
            event('LIST', '回到 我的订单 列表（BACK，屏幕已在列表上，没花 dump）')
            return ns
        f = mt.focus()
        if 'MSCActivity' in f:
            act, ns = screen('chk', pat=PAT_LIST, tries=6, poll=0.12)
            if is_list(ns):
                event('LIST', '回到 我的订单 列表（BACK，focus 确认）')
                return ns
        act, ns = screen('chk', pre='input keyevent 4; ', pat=PAT_LIST, tries=16, poll=0.12)
    if is_list(ns):
        event('LIST', '回到 我的订单 列表（BACK）')
        return ns
    return None


def goto_list(limit=4):
    """Reach the 我的订单 list page from anywhere inside the app."""
    ns = None
    for _ in range(limit):
        act, ns = screen('nav', pat=PAT_APP, tries=8, poll=0.2)
        if is_list(ns):
            event('LIST', '进入 我的订单 / 全部订单 列表')
            return ns
        tgt = next((n for n in ns if n['text'] in ('全部订单', '我的订单') and n['x1'] < 0.5 * W), None)
        if tgt is None:
            tgt = next((n for n in ns if n['text'] == '我的' and n['y1'] > 0.85 * H), None)
        if tgt is None:
            act, ns = screen('nav', pre='monkey -p com.sankuai.meituan 1; ', pat=PAT_APP,
                             tries=14, poll=0.3)
            continue
        act, ns = screen('nav', pre='input tap %d %d; ' % cx(tgt), pat=PAT_APP, tries=12, poll=0.25)
    return ns if is_list(ns) else None


def card_top(ns):
    """Bottom edge of the fixed list header, taken from its 第N页，共M页 accessibility node.

    That node also proves the list is on screen at all, so any other page reads as zero cards.
    N is the selected chip of 全部/待付款/待使用/待评价/退款售后, never a page number: horizontal
    'page turn' drags move nothing, which is why the sweep follows 下单时间 instead (advance_state).
    """
    p = next((n for n in ns if PAGER.match(n['text'])), None)
    return (p['y1'] + 15) if p else None


#: Promotional cards sit between orders and copy the same layout (name left, a status-looking
#: word right, a ¥ amount). Most real orders add at least one of COUPON / 共N件 / a time row --
#: but not all: data/work/ff.xml holds 金曼岛酒店 and data/work/ra.xml 影宿公寓, both paid orders with none of
#: the three, mid-screen and fully visible. Those were being filed as ads and never opened, so a
#: card that simply sits whole and clear of the bottom edge counts as an order unless its name
#: reads like a channel entry.
COUPON = re.compile(r'有效期|查看券码|立即预约|券码|待使用')

#: Channel entries the app injects into the order list; their name says what they are.
PROMO_CARD = re.compile(r'优惠专区|秒杀|频道|神券|红包|领券|借钱|提现|外卖会员|大牌|吃喝玩乐|推荐|你可能喜欢')


CARD_NOISE = re.compile(r'^(更多|领神券|再来一单|查看券码|立即预约|评价|去评价|开发票|申请退款|删除订单|去打卡|分享'
                       r'|下单|消费时间|付款时间|有效期|送至|距您|周一至周日|免预约|多店可用|随时退|过期退'
                       r'|待使用券码|第\d+页|查看全部|常见问题|实付|合计|共[\s\u2006]*\d)')


def card_dish(body, t):
    """The product line of a card: it shares the left indent of the 下单时间 line, one step in
    from the shop name. A 团购 card shows only this one line, which is exactly the 套餐 name its
    detail page sometimes keeps out of reach."""
    if t is None:
        return ''
    cands = [n for n in body if abs(n['x1'] - t['x1']) < 40 and 3 < len(n['text']) <= 60
             and n is not t and not CARD_NOISE.match(n['text'])
             and not re.match(r'^[\d.,¥￥/|]+$', n['text'])]
    return min(cands, key=lambda n: n['y1'])['text'].replace('\u2006', ' ').strip() if cands else ''


def card_valid(body):
    """有效期至 on the card: the 团购 detail repeats it, but not always before the page ends."""
    n = next((x for x in body if x['text'].startswith('有效期')), None)
    m = re.search(r'\d{4}-\d{2}-\d{2}', n['text']) if n else None
    return m.group() if m else ''


def parse_cards(ns):
    """One card per order, anchored on the shop row (shop name left, status right)."""
    top = card_top(ns)
    if top is None:
        return []
    anchors = []
    for n in ns:
        if n['x1'] > X_SHOP or n['y1'] < top or re.match(r'^(下单|消费时间|付款时间)', n['text']):
            continue
        st = [m for m in ns if m['x1'] > X_RIGHT and abs(m['y1'] - n['y1']) < 40
              and any(w in m['text'] for w in STATUS_WORDS)]
        if st:
            anchors.append((n, st[0]['text']))
    anchors.sort(key=lambda a: a[0]['y1'])
    cards = []
    for i, (a, st) in enumerate(anchors):
        y_lo = a['y1']
        y_hi = anchors[i + 1][0]['y1'] if i + 1 < len(anchors) else 10 ** 9
        body = [n for n in ns if y_lo <= n['y1'] < y_hi]
        price = next((n for n in body if n['text'] == '¥' and n['x1'] > X_RIGHT), None)
        if not price:
            continue
        cnt = next((n for n in body if re.match(r'^共[\s\u2006]*\d+[\s\u2006]*件$', n['text'])), None)
        row = [n for n in body if n['x1'] > X_RIGHT
               and abs((n['y1'] + n['y2']) / 2 - (price['y1'] + price['y2']) / 2) < 30]
        amt = ''.join(n['text'] for n in sorted(row, key=lambda n: n['x1'])).replace('¥', '')
        m = re.search(r'[\d.]+', amt)
        t = next((n for n in body if re.match(r'^(下单|消费时间|付款时间)', n['text'])), None)
        dish = card_dish(body, t)
        coupon = bool(next((n for n in body if COUPON.search(n['text'])), None))
        tg = coupon or st in ('待消费', '待使用') or bool(dish and not cnt)
        # a minus sign, or a 退款/售后 status, is money coming back: keep the sign rather than
        # filing the refund as a second expense
        minus = bool(re.search(r'[-\u2212\uff0d]', amt))
        total = float(m.group()) if m else None
        py = (price['y1'] + price['y2']) // 2
        cards.append({
            'shop': a['text'], 'status': st,
            'refund': minus or any(w in st for w in REFUND_WORDS),
            # under 0.8H is where the bottom-edge rule in main() defers a card to the next drag,
            # which is also the only reason a real order can read as undated
            'order': bool(t or cnt or coupon) or (py < 0.8 * H and not PROMO_CARD.search(a['text'])),
            'total': -total if (minus and total is not None) else total,
            'count_txt': cnt['text'].replace('\u2006', ' ') if cnt else '',
            'list_time': t['text'].replace('下单：', '下单:').replace('\u2006', ' ') if t else '',
            'dish': dish, 'valid': card_valid(body), 'tg': tg,
            'tap': ((price['x1'] + max(n['x2'] for n in row)) // 2, py),
            'price_y': py,
            'sig': f"{a['text']}|{amt}|{cnt['text'] if cnt else ''}|{t['text'] if t else ''}",
        })
    return cards


def orders(cards):
    """The cards that are actually orders.

    Tapping a promotional card burns a detail read and then remembers its sig as handled, so a
    later --resume blind-skips the real order that shares shop and amount -- which is how whole
    months stopped getting opened.
    """
    return [c for c in cards if c.get('order')]


def kv_pairs(ns):
    out = {}
    for lab in ns:
        if lab['x1'] > 200 or len(lab['text']) > 12 or not KV_LABEL.search(lab['text']):
            continue
        yc = (lab['y1'] + lab['y2']) / 2
        vals = [n for n in ns if n['x1'] >= 200 and abs((n['y1'] + n['y2']) / 2 - yc) < 20
                and n['text'] != '¥' and not re.match(r'^[\d.,]+$', n['text'])]
        if vals:
            v = sorted(vals, key=lambda n: n['x1'])[0]['text'].replace('\u2006', ' ').strip()
            if v and lab['text'] not in out:
                out[lab['text']] = v
    return out


class Bag:
    """Items keyed by product name, first-seen order kept, later screens fill missing fields."""

    def __init__(self):
        self.d = {}
        self.locked = False

    def add(self, rows):
        new = 0
        for r in rows:
            cur = self.d.get(r['name'])
            if cur is None:
                if self.locked:
                    continue
                self.d[r['name']] = dict(r)
                new += 1
            else:
                for f in FIELDS:
                    if cur.get(f) in (None, '') and r.get(f) not in (None, ''):
                        cur[f] = r[f]
        return new

    def rows(self):
        out = list(self.d.values())
        for i, r in enumerate(out):
            r['idx'] = i + 1
        return out


def gestures(dist, per=600, dur=700):
    """Chunked gentle drags: one long drag flings and silently skips product rows."""
    n = max(1, int(round(dist / float(per))))
    step = dist / n
    return [(W / 2.0, 0.83 * H, W / 2.0, 0.83 * H - step, dur) for _ in range(n)]


def scrape_detail(act, xml, expected=None, tg_only=False, card=None):
    """Read the detail whose first screen is already in hand: rows, fees, then 订单信息."""
    if not act:
        return None
    if 'Movie' in act:
        return {'unsupported': True, 'act': act}
    if 'MRN' in act:                                 # 团购/到店 order: one 套餐, coupon layout
        return scrape_tuangou(act, xml, card)
    if tg_only:                                   # 外卖 detail while only 团购 was asked for
        return {'notg': True, 'act': act}
    ns = mt.nodes_of(xml)
    if 'MSCActivity' in act and is_list(ns):
        return None                                 # the tap has not landed: retry waits longer
    close = [n for n in ns if 'emo_feedback_close' in n['rid']]
    if close:
        act, xml = mt.tap_dump(*cx(close[0]), tag='det', settle=0.3)
        ns = mt.nodes_of(xml)
    rows, meta = parse_screen(ns)
    bag, info, fees, fee_vals = Bag(), {}, {}, {}

    def consume(nodes_here):
        rows, meta = parse_screen(nodes_here)
        for k in ('打包费', '配送费', '实付款', 'shop_detail'):
            if meta.get(k) is not None and k not in fees:
                fees[k] = meta[k]
        for k, line in (meta.get('fee_lines') or {}).items():
            seen = fee_vals.setdefault(k, {'text': '', 'values': []})
            seen['text'] = seen['text'] or line['text']
            for v in line['values']:
                if v not in seen['values']:
                    seen['values'].append(v)
        if meta.get('expand'):
            info['_expand'] = meta['expand']
        for key, val in kv_pairs(nodes_here).items():
            info.setdefault(key, val)
        head = next((n['text'] for n in nodes_here if n['text'].startswith('订单') and n['y1'] < 0.19 * H), '')
        if head:
            info.setdefault('订单状态', head)
        more = next((n for n in nodes_here if n['text'].startswith('查看更多') and n['x1'] < 0.75 * W), None)
        return rows, more

    # The screen in hand is the one the last gesture produced, so a detail costs one dump per
    # screen instead of one for the tap and one for the read.
    same = ('*' + act.split('/')[-1] + '*') if act else PAT_APP
    expand = meta.get('expand_xy')
    bag.add(rows)                            # items shown before expanding carry the same prices
    # 展开商品信息 costs a full dump. When the card's 共N件 is already on screen the collapsed rows
    # are the whole order, so the tap would buy nothing.
    if expand and not (expected and len(bag.d) >= expected):
        act2, xml2 = mt.tap_dump(*expand, tag='det', pat=same, tries=8, poll=0.1, settle=0.3)
        if act2 and act2 != act:
            return None
        if xml2:
            ns = mt.nodes_of(xml2)

    if '实付款' in fees:
        bag.locked = True
    saw_more = done_rows = stall = grace = 0
    prev_keys = 0
    for step in range(CTL['det_max_steps']):
        rows, more = consume(ns)
        added = bag.add(rows)
        if '实付款' in fees:
            bag.locked = True                  # below the total lies 订单信息 and the recommendation feed
        if more and not saw_more:
            saw_more = 1
            act2, xml2 = mt.tap_dump(*cx(more), tag='det', pat=same, tries=8, poll=0.1, settle=0.3)
            if act2 and act2 != act:
                return None
            ns = mt.nodes_of(xml2)
            continue
        pieces = sum((it.get('qty') or 1) for it in bag.d.values())
        grace = grace + 1 if '实付款' in fees and not added else 0
        rows_ok = '实付款' in fees and (
            expected is None or len(bag.d) >= expected
            or (pieces >= expected and grace >= 1) or grace >= 2)
        done_rows = 1 if rows_ok else done_rows
        info_ok = ('下单时间' in info or '订单时间' in info) and '订单号码' in info
        have = [k for k in info if not k.startswith('_')]
        phase(f'详情第 {step + 1} 屏 {(card or {}).get("shop") or "外卖单"} ｜ 商品 {len(bag.d)}'
              + (f'/{expected}' if expected else '') + f' ｜ 订单信息 {len(have)} 项 ｜ {mt.cost_line()}')
        log(f'    · 详情第 {step + 1} 屏：新增 {added} 项 / 共 {len(bag.d)} 项 '
            f'｜ 费用 { {k: v for k, v in fees.items() if k != "shop_detail"} } ｜ 信息 {have} ｜ {mt.cost_line()}')
        if done_rows and info_ok:
            break
        keys = len([k for k in info if not k.startswith('_')])
        stall = stall + 1 if not added and keys == prev_keys else 0
        prev_keys = keys
        if saw_more and (done_rows or '配送地址' in info) and not info_ok and step >= 10:
            break                            # no 查看更多 on this order type; stop hunting
        # A page that yielded no rows and no total at all is still drawing, not empty: 15 of the
        # 37 holes on disk are two 7KB dumps and a break, one screen of a detail that needed a
        # second to render. Do not let the stall counter end that read.
        drawing = not bag.d and '实付款' not in fees
        if (stall >= 2 and not drawing) or (drawing and (stall >= 3 or step >= 8)) or step >= 24:
            break                        # two identical screens: the page is at its end, not lagging
        # Once every item row is on hand the rest of the page is 订单信息 text lines. Above the
        # total a big drag can only skip a price, so that phase drags 1750px and saves dumps; but
        # inside 订单信息 every line is one row tall and 1750px jumps clean over 下单时间 and
        # 订单号码 -- which is exactly what check() then reports as a hole. Creep there instead.
        in_info = any(k in info for k in ('配送地址', '订单号码', '下单时间', '订单时间'))
        drag = (CTL['det_drag_info'] if done_rows and in_info else
                CTL['det_drag_rows'] if done_rows else CTL['det_drag_default'])
        gate('详情第 %d 屏' % (step + 1))          # pause here is safe: the page is already read
        act2, xml2 = mt.swipe_dump(gestures(drag),
                                   tag='det', pat=same, tries=6, poll=0.1,
                                   settle=0.4 if drawing else 0.1)
        if not xml2:
            break
        ns = mt.nodes_of(xml2)
        if act2 and act2 != act:
            break          # the page popped on its own; keep what we read and hand the screen back

    items = bag.rows()
    return {'items': items, 'fees': fees, 'fee_lines': fee_vals, 'info': info, 'act': act,
            'screen': ns, 'expand_txt': info.pop('_expand', None)}
TG_STATUS = re.compile(r'^(待使用|待消费|已完成|已使用|退款成功|已退款|交易成功)$')
#: 团购/到店 pages spell the same block several ways; keep every spelling so a page variant
#: does not read as "this order has no order number".
TG_LABELS = ('实际付款', '实付金额', '手机号码', '联系电话', '订单编号', '订单号', '券号',
             '付款时间', '下单时间', '有效期', '备注')
TG_ORDER_NO = ('订单编号', '订单号', '券号')
TG_TIME = ('付款时间', '下单时间', '订单时间')
TG_PAID = ('实际付款', '实付金额')


def norm_shop(s):
    return re.sub(r'[（）()\s·・\-—_,，.。/|]', '', s or '')


TG_NOISE = re.compile(r'请问|？|单选|体验|随时退|过期退|今日可用|随时可退|查看全部|常见问题|使用须知|订单信息|保障须知|营业中|距您'
                      r'|周一至周日|到店吃|多店可用|免预约|分享美好生活|赚取|赚最多|评价|推荐|猜你喜欢|热销|抢购|门店|商家|在线|距你')


def tg_kv(ns):
    """订单信息 block of a 团购 order: label at the left margin, value on the same row.
    Some page layouts write the label as '订单编号：', so compare on the stripped text."""
    out = {}
    for lab in ns:
        key = lab['text'].rstrip('：: ')
        if lab['x1'] > X_SHOP or key not in TG_LABELS or key in out:
            continue
        yc = (lab['y1'] + lab['y2']) / 2
        vals = [n for n in ns if n['x1'] >= lab['x2'] and n is not lab and n['text'] != '复制'
                and abs((n['y1'] + n['y2']) / 2 - yc) < 20]
        if vals:
            out[key] = sorted(vals, key=lambda n: n['x1'])[0]['text'].replace('\u2006', ' ').strip()
    return out


def tg_first(info, keys):
    for k in keys:
        if info.get(k):
            return info[k]
    return None


def list_dt(txt):
    m = re.search(r'(\d{4}-\d{2}-\d{2})(?:\s+(\d{2}:\d{2}))?', txt or '')
    return ' '.join(x for x in m.groups() if x) if m else ''


def fnum(s):
    m = re.search(r'\d[\d,]*(?:\.\d+)?', s or '')
    return float(m.group().replace(',', '')) if m else None


def tg_row(ns, yc, x_lo, x_hi, tol=22):
    v = [n for n in ns if abs((n['y1'] + n['y2']) / 2 - yc) < tol and x_lo <= n['x1'] < x_hi]
    return ''.join(n['text'] for n in sorted(v, key=lambda n: n['x1'])).replace('　', ' ')


def right_of(ns, node, tol=25):
    yc = (node['y1'] + node['y2']) / 2
    vals = [n for n in ns if n['x1'] > node['x1'] and abs((n['y1'] + n['y2']) / 2 - yc) < tol]
    return sorted(vals, key=lambda n: n['x1'])


def tg_paid(ns):
    """实付 as its own label with the amount beside it, or one node that already holds both."""
    for n in ns:
        m = re.match(r'^实付\s*[:：]?\s*¥?\s*([\d,.]+)$', n['text'].replace('\u2006', ' '))
        if m:
            return n['text'], fnum(m.group(1))
    lab = next((n for n in ns if n['text'] == '实付' and n['x1'] > 0.55 * W), None)
    if lab:
        txt = tg_row(ns, (lab['y1'] + lab['y2']) / 2, lab['x1'], 10 ** 9)
        return txt, fnum(txt)
    return None, None


def tg_shop(ns, hint=''):
    """Shop row of a 团购 detail. The same page recommends other shops, and the topmost name is
    not the one that was ordered, so the list card wins whenever a node matches it."""
    cands = [n for n in ns if n['x1'] < 0.40 * W and 3 < len(n['text']) <= 30
             and not TG_NOISE.search(n['text']) and re.search(r'店|（|\)|馆|院|中心|吧|社|心', n['text'])]
    want = norm_shop(hint)
    if want:
        hit = [n for n in cands if norm_shop(n['text']).startswith(want[:6]) or want in norm_shop(n['text'])]
        if hit:
            return hit[0]['text']
    return min(cands, key=lambda n: n['y1'])['text'] if cands else None


def tg_head(ns, hint=''):
    """Top block: status, expiry, shop, then the 套餐 row (name / 原价 / x份 / 实付)."""
    out = {'qty': 1}
    for n in ns:
        t = n['text']
        if TG_STATUS.match(t) and n['x1'] < 0.75 * W and n['y1'] < 0.4 * H and 'status' not in out:
            out['status'] = t
        if '有效期' in t and 'expiry' not in out:
            m = re.search(r'\d{4}-\d{2}-\d{2}', t)
            if m:
                out['expiry'] = m.group()
    shop = tg_shop(ns, hint)
    if shop:
        out['shop'] = shop
    ptxt, paid = tg_paid(ns)
    if ptxt:
        out['paid_text'] = ptxt
    if paid is not None:
        out['paid'] = paid
    # the 套餐 row carries a long name at the left and one or two prices on the right
    for n in sorted(ns, key=lambda n: n['y1']):
        if n['x1'] > 0.76 * W or len(n['text']) < 4 or '实付' in n['text'] or n['text'] == shop \
                or TG_NOISE.search(n['text']) or re.match(r'^(有效期|保单|券号|手机号码|订单编号|在线|门店|商家)', n['text']):
            continue
        prices_txt = tg_row(ns, (n['y1'] + n['y2']) / 2, 0.60 * W, 10 ** 9, tol=45)
        prices = re.findall(r'\d[\d,]*(?:\.\d+)?', prices_txt)
        if '实付' in prices_txt and len(prices) < 2:
            continue          # the pay row repeats the 套餐 name; it carries no 原价
        if prices and '¥' in prices_txt:
            out['item'] = n['text']
            out['orig'] = float(prices[0].replace(',', ''))
            out['orig_text'] = prices_txt
            if len(prices) > 1:
                out['unit'] = float(prices[-1].replace(',', ''))
            break
    q = next((n for n in ns if re.search(r'共\s*\d+\s*份', n['text'])), None)
    if q:
        out['qty'] = int(re.search(r'\d+', q['text']).group())
    else:
        xnode = next((n for n in ns if re.fullmatch(r'[xX×]', n['text']) and n['x1'] > 0.9 * W), None)
        if xnode:
            v = fnum(tg_row(ns, (xnode['y1'] + xnode['y2']) / 2, xnode['x1'], 10 ** 9))
            if v:
                out['qty'] = int(v)
    cp = next((n for n in ns if n['text'] == '待使用券码'), None)
    if cp:
        d = [n for n in right_of(ns, cp, 20) if re.fullmatch(r'\d+', n['text'])]
        if d:
            out['unused_codes'] = int(d[0]['text'])
    return out


def scrape_tuangou(act, xml, card=None):
    """团购/到店 detail: one 套餐 + coupon state; the 订单信息 block only exists on some pages."""
    same = '*' + act.split('/')[-1] + '*'
    hint = (card or {}).get('shop') or ''
    ns = mt.nodes_of(xml)
    if len(ns) < 8:                        # the MRN container paints later than the activity switch
        act2, xml2 = mt.grab('tg', pat=same, tries=10, poll=0.15)
        if act2 and act2 != act:
            return None
        ns = mt.nodes_of(xml2)
    head, info = tg_head(ns, hint), tg_kv(ns)
    stall = 0
    for step in range(8):
        if tg_first(info, TG_ORDER_NO) and tg_first(info, TG_TIME):
            break
        more = next((n for n in ns if n['text'].startswith('查看更多') and n['x1'] < 0.75 * W), None)
        before = len(info)
        if more:
            act2, xml2 = mt.tap_dump(*cx(more), tag='tg', pat=same, tries=8, poll=0.12, settle=0.25)
        else:
            act2, xml2 = mt.swipe_dump(gestures(600), tag='tg', pat=same, tries=8, poll=0.12, settle=0.15)
        ns = mt.nodes_of(xml2)
        if act2 and act2 != act:
            break            # left the page on its own: report what was read, reuse this screen
        info.update(tg_kv(ns))
        for k, v in tg_head(ns, hint).items():
            head.setdefault(k, v)
        stall = 0 if more or len(info) > before else stall + 1
        if stall >= 2:
            break                          # this order type carries no 订单信息 block
    head.update(info)
    return {'kind': 'tuangou', 'act': act, 'head': head, 'info': info, 'screen': ns}
def check_tg(rec):
    probs = []
    if not rec.get('order_no'):
        probs.append('no-订单编号')
    if not rec.get('order_time'):
        probs.append('no-付款时间')
    if rec.get('paid') is None and rec.get('total') is None:
        probs.append('no-实付')
    if rec.get('paid') is not None and rec.get('total') is not None and abs(rec['paid'] - rec['total']) > 0.02:
        probs.append(f'实付 {rec["paid"]:.2f} != 实际付款 {rec["total"]:.2f}')
    if rec.get('orig') is not None and rec.get('paid') is not None and rec['paid'] > rec['orig'] * rec['qty'] + 0.02:
        probs.append('paid above 原价')
    if not rec.get('item'):
        probs.append('no-套餐名')
    return probs


def fee_options(order):
    """Candidate amounts per fee row, cheapest reading first.

    A waived fee prints the struck-through original next to the grant ('¥10免配送费'), so the
    number on screen is not what was charged: 0 is always a candidate and 免 picks it.
    """
    lines = order.get('fee_lines') or {}
    out = {}
    for label in ('打包费', '配送费'):
        line = lines.get(label) or {}
        vals = sorted({v for v in (line.get('values') or []) if v is not None and v > 0})
        free = '免' in (line.get('text') or '')
        out[label] = ([0.0] if free else []) + vals
        if not out[label]:
            out[label] = [0.0]
    return out


def pick_fees(order):
    """Close item lines + one fee reading against 实付款.

    A detail row's 实付 is already that line's total, so qty never multiplies it (checked against
    every saved order: none needs the unit-price reading).
    """
    items = order['items']
    target = (order.get('fees') or {}).get('实付款')
    opts = fee_options(order)
    labels = [l for l in ('打包费', '配送费') if l in opts]
    base = sum(it['paid'] or 0 for it in items)
    best = None
    if target is not None:
        for combo in product(*[opts[l] for l in labels]):
            diff = abs(base + sum(combo) - target)
            if diff < 0.02 and (best is None or sum(combo) < best[0]):
                best = (sum(combo), combo)
    if best:
        chosen = dict(zip(labels, best[1]))
    else:
        chosen = {l: opts[l][0] for l in labels}
    order['fee_waived'] = [l for l, v in chosen.items() if v == 0.0
                           and any(x for x in ((order.get('fee_lines') or {}).get(l) or {}).get('values') or []
                                   if x)]
    return chosen, base + sum(chosen.values())


def keep_evidence(rec, tag='det'):
    """A detail that yields no item rows is a layout the record alone cannot explain: copy the dump
    we already have into data/work/evidence/ so the parse gets fixed offline, without the phone."""
    if rec.get('items'):
        return
    src_xml = os.path.join(mt.WORK, tag + '.xml')
    if not os.path.isfile(src_xml):
        return
    key = re.sub(r'\W', '', (rec.get('order_no') or rec.get('sig') or '')[:24]) or 'unkeyed'
    os.makedirs(EVIDENCE, exist_ok=True)
    dst = os.path.join(EVIDENCE, key + '.xml')
    if os.path.isfile(dst):
        return
    with open(src_xml, encoding='utf-8') as f, open(dst, 'w', encoding='utf-8') as g:
        g.write(f.read())
    log(f'  已留证：{key}（{rec["shop"]}）')


def check(order):
    probs = []
    n = re.findall(r'\d+', (order.get('expand_txt') or order.get('count_txt') or '').replace(' ', ''))
    pieces = sum(it.get('qty') or 1 for it in order['items'])
    if n and order['items'] and int(n[0]) > pieces:
        probs.append(f'count {n[0]} > pieces {pieces} (detail rows missing)')
    if any(w in (order.get('status') or '') + (order.get('detail_status') or '') for w in REFUND_WORDS):
        order['refund'] = True
    f = order.get('fees') or {}
    chosen, total = pick_fees(order)
    order['fees_selected'] = chosen
    # a refund shows the money back, not items + fees, so its sum cannot be reconciled
    if f.get('实付款') and order['items'] and not order.get('refund'):
        if abs(total - f['实付款']) > 0.02:
            probs.append(f'sum {total:.2f} != 实付款 {f["实付款"]:.2f}')
    if not order['items']:
        probs.append('no-商品行')
    if any(it['paid'] is None for it in order['items']):
        probs.append('item without paid price')
    if not order.get('order_time'):
        probs.append('no-下单时间')
    if not order.get('order_no'):
        probs.append('no-订单号码')
    return probs


def emit(order):
    event('SAVE', '存盘 %s ¥%s | 商品 %d 行 | %s' % (order.get('shop') or '?', order.get('total'),
                                                   len(order.get('items') or []),
                                                   order.get('order_time') or order.get('list_time') or ''))
    with open(OUT_ORDERS, 'a', encoding='utf-8') as f:
        f.write(json.dumps(order, ensure_ascii=False) + '\n')
    for it in order['items']:
        rec = {k: it[k] for k in ('idx', 'name', 'spec', 'qty', 'paid', 'paid_text', 'orig', 'orig_text')}
        rec.update({'shop': order['shop'], 'order_no': order.get('order_no'),
                    'order_time': order.get('order_time'), 'list_time': order.get('list_time'),
                    'order_total': order.get('total'),
                    'order_status': order.get('detail_status') or order.get('status'),
                    'scraped_at': order['scraped_at']})
        with open(OUT_ITEMS, 'a', encoding='utf-8') as f:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')


def emit_tg(rec):
    event('SAVE', '存盘(团购) %s ¥%s | %s' % (rec.get('shop') or '?', rec.get('total'),
                                             rec.get('order_time') or rec.get('list_time') or ''))
    with open(OUT_TG, 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')


def load_done():
    done = set()
    for path in (OUT_ORDERS, OUT_TG, SEEN):
        if os.path.exists(path):
            for line in open(path, encoding='utf-8'):
                line = line.strip()
                if not line:
                    continue
                try:
                    o = json.loads(line)
                except Exception:
                    # seen_sig.txt holds bare sigs; an undated one cannot identify an order, and
                    # letting it into done is how a real order gets skipped without being opened
                    if re.search(r'\d{4}-\d{2}-\d{2}', line):
                        done.add(line)
                    continue
                done.add(o.get('sig'))
                if o.get('order_no'):
                    done.add(o['order_no'])
    return done


def load_saved_keys(flawed=False):
    """(shop, total, 下单日期) of every order already on disk, with how many copies.
    Lets a phone re-run skip the orders another device already saved without opening them:
    the card sigs differ between devices, the order identity does not.

    Records carrying problems stay out of this set unless asked for: a saved-but-empty order is
    exactly what the phone should re-read.
    """
    c = Counter()
    for path in (OUT_ORDERS, OUT_TG) if flawed else (OUT_ORDERS,):
        if not os.path.exists(path):
            continue
        for line in open(path, encoding='utf-8'):
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            d = (r.get('order_time') or r.get('list_time') or '')[:10]
            if r.get('problems') and not flawed:
                continue
            if r.get('shop') and r.get('total') is not None and re.match(r'\d{4}-\d{2}-\d{2}', d):
                c[(r['shop'], round(float(r['total']), 2), d)] += 1
    return c


def read_cursor():
    try:
        d = open(CURSOR, encoding='utf-8').read().strip()
    except OSError:
        return ''
    return d if re.match(r'^\d{4}-\d{2}-\d{2}$', d) else ''


def coverage():
    """Orders saved per month, and the 团购 count: shows the holes a fast-forward jumps over."""
    months, tg = Counter(), 0
    if os.path.exists(OUT_ORDERS):
        for line in open(OUT_ORDERS, encoding='utf-8'):
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            m = (r.get('order_time') or r.get('list_time') or '')[:7]
            if re.match(r'^\d{4}-\d{2}$', m):
                months[m] += 1
    if os.path.exists(OUT_TG):
        tg = sum(1 for line in open(OUT_TG, encoding='utf-8') if line.strip())
    return months, tg


def frontier():
    """The deepest date already on disk -- where a new run has to pick up.

    The sweep walks newest to oldest, so everything above this gets re-read and dropped as a dup
    while everything below it is what is actually missing. Cards that reached a detail and failed
    still prove the depth, hence INCOMPLETE counts.
    """
    ds = [read_cursor()]
    for path in (OUT_ORDERS, OUT_TG, INCOMPLETE):
        if not os.path.exists(path):
            continue
        for line in open(path, encoding='utf-8'):
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            d = (r.get('order_time') or r.get('list_time') or '')[:10]
            if re.match(r'^\d{4}-\d{2}-\d{2}$', d):
                ds.append(d)
    ds = [d for d in ds if d]
    return min(ds) if ds else ''


def set_pos(date):
    """Persist the depth reached; it only ever moves older, so a crash cannot lose the frontier.

    The move is logged because it is the one piece of state that decides what the *next* run
    resumes from, and it used to change silently: only the 进度 heartbeat showed it.
    """
    if date and (not POS['date'] or date < POS['date']):
        was = POS['date'] or '（还没开始）'
        POS['date'] = date
        with open(CURSOR, 'w', encoding='utf-8') as f:
            f.write(date + '\n')
        log('  ↓ 游标推进：%s → %s ｜ 已写进 cursor.txt' % (was, date))


def status(line):
    """The one line the run is busy with right now: printed as well as filed.

    Fast-forward used to write this to data/work/status.txt only, which is how a 45-minute walk back
    down to the resume point looked like a hang from the terminal.
    """
    RUN['phase'] = line
    event('STEP', line)
    if not RUN['quiet']:
        log(f'  · {line}')
    else:
        dash()


def phase(line):
    """Name the step currently being paid for, and put it on the dashboard before it starts.

    The calls that take 10~27s (opening a card, one detail screen) log nothing until they return,
    so without this data/work/status.txt would keep showing the previous order while the phone is busy.
    """
    RUN['phase'] = line
    event(event_kind(line), line)     # the timeline: 进了哪个页面 / 正在做什么操作
    write_dash()


#: Ranges for the knobs that live only in CTL. The upper bounds on the drags are the measured ones:
#: past the visible window a list drag flings and silently skips cards (see README).
KNOB_RANGE = {'beat': (0, 3600), 'max': (0, 100000),
              'list_drag_ms': (200, 3000), 'list_drag_stall_ms': (200, 3000),
              'det_drag_rows': (300, 2400), 'det_drag_info': (200, 2400),
              'det_drag_default': (300, 2400), 'det_max_steps': (4, 40)}


def clamp(key, val):
    if isinstance(KNOB_DEFAULTS[key], bool):
        return bool(val)
    if key == 'until':
        m = re.match(r'^(\d{4})-(\d{2})-(\d{2})$', str(val or '').strip())
        if not m:
            return ''
        try:
            return datetime(*(int(g) for g in m.groups())).strftime('%Y-%m-%d')
        except ValueError:
            return ''            # 13 月 99 日比列表最老的一单还深，拿它当目标就是永不收摊
    val = int(val or 0)
    lo, hi = KNOB_GLOBAL[key][1:] if key in KNOB_GLOBAL else KNOB_RANGE[key]
    return max(lo, min(hi, val))


def read_knobs():
    """Pull data/work/knobs.json into CTL, and into the globals the loops read, if it changed.

    A stat until the mtime moves: this runs at every step boundary and an adb call already costs
    10~27s, so the check has to be free. Every value is clamped -- a typo in the browser must never
    become a drag that silently skips cards, which is the one failure mode worth guarding here.
    """
    try:
        m = os.path.getmtime(KNOBS)
    except OSError:
        return False
    if m == CTL_STATE['mtime']:
        return False
    CTL_STATE['mtime'] = m
    try:
        with open(KNOBS, encoding='utf-8') as f:
            data = json.load(f)
    except (ValueError, OSError) as e:
        log(f'  knobs.json 读不出来（{e}），继续用当前参数')
        return False
    if not isinstance(data, dict):
        return False
    changed = []
    for k, v in data.items():
        if k not in CTL or v == CTL[k]:
            continue
        CTL[k] = clamp(k, v)
        changed.append(k)
    for k, (gname, _, _) in KNOB_GLOBAL.items():
        globals()[gname] = CTL[k]
    RUN['secs'], RUN['quiet'] = CTL['beat'], CTL['quiet']
    if CTL['until'] != RUN['until']:
        RUN['until'] = CTL['until']
    if changed:
        log('  参数已生效：' + ' '.join('%s=%s' % (k, CTL[k]) for k in changed))
    return True


def write_knobs():
    """Publish what this run is actually using, so the console opens on truth rather than defaults."""
    try:
        os.makedirs(os.path.dirname(KNOBS), exist_ok=True)
        tmp = KNOBS + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(dict(CTL, updated_by='scrape.py %s' % time.strftime('%F %T')),
                      f, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(tmp, KNOBS)
    except OSError as e:
        log(f'  knobs.json 没写成（{e}）')


def gate(where=''):
    """Honour the console's pause/stop at a step boundary; True means wind down.

    Pausing between adb calls (never during one) is what makes it safe to stop and look at the
    phone by hand: the sweep holds no half-read order and the cursor stays where it was.
    """
    read_knobs()
    if CTL['pause']:
        t = time.time()
        log(f'  ⏸ 已暂停 {where}（控制台里继续，或把 knobs.json 的 pause 改成 false）')
        while CTL['pause']:
            time.sleep(2)
            read_knobs()
            write_dash()
        log(f'  ▶ 已恢复，暂停了 {time.time() - t:.0f}s')
    return CTL['stop']


def state():
    """The machine-readable twin of data/work/status.txt: one JSON per refresh, for console.py."""
    last = dict(mt.LAST or {})
    last.pop('xml', None)
    return {
        'ts': time.strftime('%F %T'), 'pid': os.getpid(),
        'phase': RUN['phase'], 'page': RUN['page'], 'progress': progress_line(),
        'device': {'serial': mt.SERIAL, 'w': mt.W, 'h': mt.H, 'tablet': RUN.get('tablet', False)},
        'pos': dict(POS), 'run': {'t0': RUN['t0'], 'elapsed': time.time() - RUN['t0'] if RUN['t0'] else 0,
                                  'start_win': RUN['start_win'], 'target': RUN['target'],
                                  'until': RUN['until'], 'got': RUN['got'], 'dup': RUN['dup'],
                                  'fail': RUN['fail'], 'skip': RUN['skip'], 'blind': RUN['blind'],
                                  'merged': RUN['merged'], 'miss': RUN['miss'], 'ads': RUN['ads'],
                                  'screens': RUN['screens'], 'todo': RUN['todo'],
                                  'beat': RUN['secs'], 'quiet': RUN['quiet']},
        'knobs': dict(CTL), 'adb_last': last, 'adb_steps': list(mt.STEPS)[-40:],
        'adb_stats': mt.STATS, 'adb_summary': mt.stats_line(),
        'cursor': read_cursor(), 'frontier': POS['date'] or read_cursor(),
    }


def write_state():
    """Never let the console break a run: a half-written or locked run.json is not worth a stack."""
    try:
        tmp = RUN_STATE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(state(), f, ensure_ascii=False)
        os.replace(tmp, RUN_STATE)
    except (OSError, TypeError, ValueError):
        pass


#: Live progress. 'phase' is whatever status() last said, 'beat' when the last 进度 line went out,
#: and the counters mirror main()'s tallies so a summary can be printed from anywhere.
RUN = {'phase': 'startup', 'beat': 0.0, 'quiet': False, 'secs': 60, 'tablet': False,
       't0': 0.0, 'start_win': '', 'target': '', 'until': '', 'page': '',
       'got': 0, 'dup': 0, 'fail': 0, 'skip': 0, 'blind': 0, 'merged': 0,
       'miss': 0, 'ads': 0, 'screens': 0, 'todo': 0}


def progress_line():
    """One honest summary of where the sweep stands: depth reached, work left, cost per order.

    The estimate is in the units the run actually pays -- days of order history left to walk and
    dumps per day -- because a dump is 10s on this phone and 27s once the list has loaded enough.

    Phrased as a Chinese sentence for a person reading a terminal, not a machine tally dump.
    """
    el = time.time() - RUN['t0']
    win = POS['window'] or POS['date']
    line = []
    if win and RUN['start_win']:
        gone = date_days(RUN['start_win'], win)
        line.append(f'已走过 {gone} 天（{el/60:.1f}min，{el/max(gone,1):.0f}s/天）')
    line.append(f'屏上最老 {win or "?"} ｜ 游标 {POS["date"] or "?"}')
    goal = RUN['until'] or RUN['target'] or '列表尽头'
    if (RUN['until'] or RUN['target']) and win:
        left = date_days(win, (RUN['until'] or RUN['target'])[:10])
        rate = el / max(date_days(RUN['start_win'], win), 1) if RUN['start_win'] else 0
        line.append(f'目标{goal} 还差 {left} 天' + (f'（约 {left*rate/60:.0f}min）' if rate and left > 0 else ''))
    elif goal == '列表尽头':
        line.append('目标 走到列表尽头')
    n = RUN['got'] + RUN['dup'] + RUN['fail']
    line.append('新存 %d ｜ 重复 %d ｜ 失败 %d ｜ 已扫 %d 屏' % (
        RUN['got'], RUN['dup'], RUN['fail'], RUN['screens']))
    line.append('盲跳 %d ｜ 合并 %d ｜ 漏 %d ｜ 广告 %d ｜ 屏上待办 %d' % (
        RUN['blind'], RUN['merged'], RUN['miss'], RUN['ads'], RUN['todo']))
    if n:
        line.append(f'均 {el/n:.0f}s/单')
    if mt.LAST:
        line.append(f'上次 adb {mt.LAST["secs"]:.1f}s {mt.LAST["bytes"]//1024}KB {mt.LAST["tag"]}')
    return ' ｜ '.join(str(x) for x in line)


def write_dash():
    """data/work/status.txt: where the sweep is, what it is paying for right now, what it has got.

    Four lines, rewritten on every step, so a second terminal can watch a run that otherwise prints
    nothing but scrolling adb timings. Separate from the heartbeat because the phase changes far
    more often than a summary is worth.
    """
    if RUN['phase'] == 'startup':
        return
    line = progress_line()
    with open(STATUS, 'w', encoding='utf-8') as f:
        f.write('\n'.join(['[' + time.strftime('%H:%M:%S') + '] ' + line,
                           '进行中: ' + RUN['phase'],
                           '当前屏幕: %s' % (RUN['page'] or '还不知道（还没抓过一屏）'),
                           '设备: %s %sx%s' % (mt.SERIAL or '-', mt.W, mt.H),
                           '产物: 外卖 +%d 重复%d 失败%d 列表屏%d 盲跳%d 合并%d 漏%d 广告%d 屏上待办%d' % (
                               RUN['got'], RUN['dup'], RUN['fail'], RUN['screens'],
                               RUN['blind'], RUN['merged'], RUN['miss'], RUN['ads'],
                               RUN['todo'])]) + '\n')
    write_state()

def dash():
    """Refresh data/work/status.txt, and put a 进度 line on the terminal every RUN['secs'] seconds.

    The heartbeat is what makes a 45-minute fast-forward readable: the run is never silent for
    longer than one beat, and the line carries the two numbers that matter -- how many days of
    history are left and what a day costs right now.
    """
    now = time.time()
    if RUN['t0'] and now - RUN['beat'] >= RUN['secs']:
        RUN['beat'] = now
        msg = '进度 ' + progress_line()
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(f'{time.strftime("%H:%M:%S")} {msg}\n')
        if not RUN['quiet']:
            print(msg, flush=True)
    write_dash()


def report():
    """End of run: what is on disk now, what is still a hole, and where the minutes went."""
    RUN['beat'] = float('inf')          # no heartbeat in the middle of the closing lines
    months, tg = coverage()
    holes = sum(1 for l in open(INCOMPLETE, encoding='utf-8') if l.strip()) if os.path.exists(INCOMPLETE) else 0
    el = time.time() - RUN['t0'] if RUN['t0'] else 0.0
    log(f'覆盖：{sum(months.values())} 外卖 + {tg} 团购，跨 {len(months)} 个月'
        f'（{min(months) if months else "-"}..{max(months) if months else "-"}），{holes} 条待补洞')
    log('每月 ' + ' '.join('%s:%d' % (m, months[m]) for m in sorted(months, reverse=True)))
    log(f'耗时 {el/60:.1f}min，扫了 {RUN["screens"]} 屏、碰了 {RUN["got"]+RUN["dup"]+RUN["fail"]} '
        f'张卡' + (f'（{el/(RUN["got"]+RUN["dup"]+RUN["fail"]):.0f}s/张）' if RUN['got'] + RUN['dup'] + RUN['fail'] else ''))
    event('DONE', '收工 %.1fmin | 新存 %d 重复 %d 失败 %d | 还剩 %d 条洞' % (
        el / 60, RUN['got'], RUN['dup'], RUN['fail'], holes))
    return months, tg, holes


def remember(sig):
    """Card sigs seen on screen: dumps render cards partially, so persist them or a restart re-opens them.

    A sig with no 下单时间 cannot tell two same-shop same-amount orders apart, so it must not become
    a resume key; those undated sigs are what made --resume skip real orders.
    """
    if not sig or not re.search(r'\d{4}-\d{2}-\d{2}', sig):
        return
    with open(SEEN, 'a', encoding='utf-8') as f:
        f.write(sig + '\n')


def card_dates(cards):
    """Dates on the cards in hand, newest first: the list runs strictly newest to oldest, so this
    window is the only honest proof that a scroll actually moved us down."""
    out = set()
    for c in cards:
        m = re.search(r'\d{4}-\d{2}-\d{2}', c.get('list_time') or '')
        if m:
            out.add(m.group())
    return sorted(out, reverse=True)


def date_days(a, b):
    """Whole days from b up to a: positive when a is the newer date, 0 when either is unreadable."""
    try:
        return (datetime.strptime(a[:10], '%Y-%m-%d') - datetime.strptime(b[:10], '%Y-%m-%d')).days
    except (ValueError, TypeError):
        return 0


def at_captcha():
    """The slider page is a near-empty transparent activity, so its text is unreliable; the
    activity name is the honest signal and costs no dump."""
    f = mt.focus()
    if not f:
        return False
    if 'YodaRouterTransparentActivity' in f:
        return True
    if 'meituan' not in f:
        return False
    act, ns = screen('cap', tries=1)
    return any(CAPTCHA.search(n['text']) for n in ns)


CAPTCHA = re.compile(r'身份核实|安全验证|滑动滑块|请向右滑动')


def wait_captcha(minutes=40):
    """Meituan interrupts the sweep now and then with a human-only slider: pause, never fight it."""
    deadline, warned = time.time() + minutes * 60, False
    while time.time() < deadline:
        if not at_captcha():
            if warned:
                log('  验证已通过，继续爬取')
            return True
        if not warned:
            log('  需要人工完成"身份核实"滑块验证：请在手机上滑一下，程序会自动接着跑')
            status('等待人工滑块验证')
            warned = True
        time.sleep(8)
    return False


def recover():
    """Get back onto the list. After a fresh re-entry the scroll resets to the newest card,
    so jump straight down to the 下单时间 already reached instead of re-walking the sweep.
    Returns the list screen, which is the very next thing the sweep reads."""
    ns = back_to_list()
    if ns is None:
        ns = goto_list()
    if ns is None:
        return None
    if POS['date']:
        reached, ns2, _oldest = fast_forward(POS['date'], ns=ns)
        if not reached:
            log(f'回到列表够不到 {POS["date"]}，就从列表实际停的地方接着走')
        else:
            ns = ns2
    return ns


def leave_to_list():
    """Come back to the list without throwing the scroll position away.

    BACK is what preserves depth, but pressing it while the list is already in front of us leaves
    the app, and MSCActivity is the name of both the list and a 拼好饭 detail, so the focus line
    cannot tell the two apart. One dump can, and it is the dump the next iteration needs anyway.
    Recovering straight to the newest card cost the 2026-09-29 run a re-walk of covered months.
    """
    phase('确认详情页已退回列表（抓一屏验证）')
    act, ns = screen('nav', pat=PAT_LIST, tries=8, poll=0.2)
    if is_list(ns) and card_top(ns):
        return ns
    return return_to_list()


def return_to_list():
    """BACK once, then the dump that proves the list came back is also the next iteration's
    screen: the sweep reads every list page exactly once. Never used when the list is already
    on screen -- a BACK there leaves the app."""
    phase('按 BACK 返回列表并重新抓屏')
    act, ns = screen('list', pre='input keyevent 4; ', pat=PAT_LIST, tries=16, poll=0.12)
    if is_list(ns) and card_top(ns):
        return ns
    return recover()


#: The list screen captured before a detail opened, kept while that screen still has cards to
#: open. Compared by identity: any other path that hands over a screen silently disarms the merged
#: return-and-tap, so a stale pointer can never press BACK on the list itself (that leaves the app).
NAV = {'screen': None}


def blind_next(ns, done):
    """The next card a stale screen could still hand us, if its time proves the tap afterwards."""
    rest = [c for c in orders(parse_cards(ns)) if c['sig'] not in done]
    return rest[0] if rest and len(list_dt(rest[0]['list_time'])) == 16 else None


def next_screen(d, ns, done, trust=True):
    """Where the next iteration reads its cards, and whether its tap carries a BACK.

    Coming back to the list costs a whole dump (~10s). While the screen in hand still has a dated
    card, that BACK rides along with the tap into the dump of the card's detail instead, and the
    detail's own 下单时间 then proves the tap landed on the intended card -- so a list that reflowed
    under us re-reads itself rather than quietly dropping the order it skipped.
    """
    if not trust:
        NAV['screen'] = None
        log('  判断：上一张盲跳没命中，直接回列表重新读一屏（手上这屏的卡位置不作数）')
        return return_to_list()
    home = (d or {}).get('screen')
    if home is not None and is_list(home) and card_top(home):
        NAV['screen'] = None
        log('  判断：详情页自己带回一屏列表（%s 张卡）——直接用它，省一次 dump'
            % len(orders(parse_cards(home))))
        return home
    nxt = blind_next(ns, done)
    if nxt is not None:
        NAV['screen'] = ns
        log('  判断：手上这屏还有没存的卡 —— 把「返回」并进下一次点开，省一次 dump'
            ' ｜ 下一张「%s」%s' % (nxt['shop'], nxt['list_time']))
        return ns
    NAV['screen'] = None
    log('  判断：手上这屏没有可点开的卡了（都已存过或没带日期）—— 回列表重新读一屏')
    return return_to_list()


def blind_due(ns):
    """True while the screen in hand is the stale one, i.e. the tap must leave the detail first."""
    return NAV['screen'] is not None and NAV['screen'] is ns


def detail_time(d):
    """The 下单时间 the detail page states, from either order type."""
    if not d:
        return ''
    i = d.get('info') or {}
    return (i.get('下单时间') or i.get('订单时间') or tg_first(d.get('head') or {}, TG_TIME) or '')


def verify_blind(c, d, ns):
    """Did the merged tap open the card it aimed at? None = nothing was merged, no proof needed."""
    if not blind_due(ns):
        return None
    t = list_dt(detail_time(d))
    return bool(t) and t == list_dt(c.get('list_time') or '')
def list_scroll(dur=700, chunks=2):
    """Gentle chunks of 0.18*H each, inside the one adb call that dumps afterwards.

    A single long drag flings and silently skips rows (see gestures), so the total has to stay
    shorter than the visible window to guarantee that the next dump still overlaps this one.
    Two chunks -- 0.36*H, about 3 cards on the phone -- is the size measured to overlap, and is what
    the sweep walks by. Only fast-forward dares a third chunk, and only where nothing can be lost
    (see fast_forward and FF_CHUNKS).
    """
    return mt.swipes(gestures(chunks * 0.18 * H, per=0.18 * H, dur=dur))


def open_detail(c, tgo=False, back=False):
    digits = re.sub(r'\D', '', c.get('count_txt') or '')
    expected = int(digits) if digits else None
    d = None
    for attempt in range(2):
        # back=True merges 'leave the previous detail' into this call: the snapshot is taken after
        # the BACK so the wait fires on the detail opening, and the one dump is the detail's first
        # screen. A retry never repeats the BACK -- the first attempt already made the round trip.
        merged = back and not attempt
        pre = ('input keyevent 4; sleep 0.9; ' + mt.FOC_SNAP + '; ' if merged else '')
        phase(('返回并点开' if merged else '点开') + f' {c["shop"]} {c["total"]} 元 ｜ 共'
              f'{expected or "?"}件 ｜ {c["list_time"]}' + (f' ｜ 第 {attempt + 1} 次尝试' if attempt else ''))
        act, xml = mt.grab('det', pre=pre + 'input tap %d %d; ' % (int(c['tap'][0]), int(c['tap'][1])),
                           change=True, snap=not merged, tries=20, poll=0.12,
                           settle=(0.25, 0.6)[attempt])
        d = scrape_detail(act, xml, expected, tgo, c)
        if d:
            return d
        log(f'  重试详情页（第 {attempt + 1} 次没读出页面）')
    return None


def refit():
    """Re-run reconciliation over already saved records; costs no device time."""
    recs = [json.loads(l) for l in open(OUT_ORDERS, encoding='utf-8') if l.strip()]
    for r in recs:
        r['problems'] = check(r)
    tmp = OUT_ORDERS + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        for r in recs:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    os.replace(tmp, OUT_ORDERS)
    log(f'重扫：{len(recs)} 单，{sum(1 for r in recs if r["problems"])} 单仍有问题，'
        f'{sum(1 for r in recs if r.get("fee_waived"))} 单有减免费用行')


def advance_state(cards, sigs_seen):
    """Track how deep the list has moved, by date.

    There are no page numbers to follow (see card_top), so the honest proof a scroll did anything
    is that the oldest 下单时间 on screen got older, or the cards changed at all -- lazy loading
    inserts same-day orders without moving the window.
    """
    oldest = (card_dates(orders(cards)) or [''])[-1]
    sigs = tuple(sorted(c['sig'] for c in cards))
    deeper = bool(oldest and (not POS['window'] or oldest < POS['window']))
    if oldest:
        POS['window'] = min(x for x in (oldest, POS['window']) if x)
    return deeper or sigs != sigs_seen, sigs, oldest


def settle_cards(ns, tag, act=''):
    """Keep the list moving until it shows cards: a repaint reads as an empty tree, the list end never does.

    Re-dumping the same frozen frame is what used to end a fast-forward: 4 identical 79KB dumps in a
    row at 12:03 today, after which the sweep spent an hour crawling covered ground. A drag costs ~1s
    against a 15-27s dump and is the only thing that makes the MSC container draw again, so every
    retry after the first one drags. On giving up, the frame is copied to data/work/evidence/ because
    'zero cards' is a claim about the parser as much as about the page.
    """
    cards = parse_cards(ns)
    tries = 0
    while not cards and tries < 4:
        pre = list_scroll(CTL['list_drag_ms']) if tries else ''
        phase(f'列表没画出卡片：第 {tries + 1} 次重新抓屏' + ('（先滚动）' if tries else ''))
        act2, ns2 = screen(tag, pre=pre, pat=PAT_LIST, tries=8, poll=0.2)
        if ns2:
            ns, act = ns2, act2 or act
        cards = parse_cards(ns)
        tries += 1
        if not cards and not act2 and not mt.screen_on():
            # 'no focus captured' alone is not proof of a dark screen -- confirm with the device
            # before spending the unlock swipe, which is a half-screen drag if nothing was wrong.
            mt.wake()
    if not cards:
        src = os.path.join(mt.WORK, tag + '.xml')
        if os.path.exists(src):
            keep = os.path.join(EVIDENCE, 'blank-%s-%s.xml' % (tag, time.strftime('%H%M%S')))
            try:
                os.makedirs(EVIDENCE, exist_ok=True)
                with open(src, encoding='utf-8') as f, open(keep, 'w', encoding='utf-8') as g:
                    g.write(f.read())
                log('  已留空白帧：' + keep)
            except OSError:
                pass
    return cards, ns, act


def fast_forward(target, limit=400, ns=None, tag='ff', fresh=True):
    """Scroll down to the first card dated <= target without opening anything.

    Returns (reached, screen, oldest date seen): the screen in hand comes back so the sweep does
    not pay a second dump for it, and the depth actually reached lets the caller continue from
    there -- reaching the target is a shortcut, never a precondition.

    Three speeds, because every card this walk passes is already on disk: while the window is far
    above the cursor it chains FF_RUNS drags of FF_CHUNKS chunks into one adb call (one dump per
    ~6 chunks of ground), then one 3-chunk drag per dump, then the sweep's own 2-chunk drag for the
    last stretch. One invariant covers both: a hard or blind step only runs while the whole visible
    window stays above the cursor by more headroom than the widest step measured so far, so the
    cards a blind run can skip are all dated above it, i.e. already saved. See FF_CHUNKS.

    fresh=False keeps the depth already reached (the sweep calls this mid-run, after a detail page
    threw the list back to the newest card) instead of starting the count from scratch.
    """
    if fresh:
        POS['window'] = ''
    sigs_seen, stall, act = None, 0, ''
    worst, hard, blind = 0, 0, 0
    ns = ns or []
    mt.reset_steps()
    t = time.time()
    for i in range(limit):
        if gate('快进第 %d 屏' % (i + 1)):
            # `oldest` is only known after the screen is read, and the gate runs before that: the
            # window POS holds is the depth the caller has to continue from, so report that.
            log(f'快进第 {i} 次：控制台喊停，停在 {POS["window"] or "?"} 之上')
            return False, ns, POS['window']
        cards, ns, act = settle_cards(ns, tag, act)
        if not cards:
            log(f'快进第 {i} 次：滚了 4 次仍是空屏（当前焦点 {act}），'
                f'就从 {POS["window"] or "?"} 接着走')
            return False, ns, POS['window']
        before = POS['window']
        moved, sigs_seen, oldest = advance_state(orders(cards), sigs_seen)
        worst = max(worst, date_days(before, POS['window']))
        if oldest and oldest <= target:
            log(f'快进第 {i} 次：已到 {oldest} 及其更新处（目标 {target}）｜ '
                f'{i+1} 次 dump {(time.time()-t)/60:.1f}min ｜ {hard} 次 3 格、{blind} 次盲跳、'
                f'最大步幅 {worst} 天 ｜ {mt.breakdown() or "-"}')
            return True, ns, oldest
        if not moved:
            stall += 1
            if stall >= BOTTOM_STALLS:
                log(f'快进：列表到 {oldest or "?"} 就不再喂新卡，没能到 {target} ｜ '
                    f'{i+1} 次 dump {(time.time()-t)/60:.1f}min ｜ {hard} 次 3 格、{blind} 次盲跳、'
                    f'最大步幅 {worst} 天 ｜ {mt.breakdown() or "-"}')
                return False, ns, oldest
        else:
            stall = 0
        # room = days still above the cursor; one dump may eat at most `worst` of them, and
        # FF_HEADROOM steps of slack cover a step whose span nothing has measured yet.
        need = max(FF_HEADROOM * worst, 2)
        room = date_days(oldest, target) if oldest else 0
        chunks = FF_CHUNKS if room > need else 2
        runs = FF_RUNS if room > need * FF_RUNS else 1
        hard += chunks == FF_CHUNKS
        blind += runs > 1
        win = card_dates(orders(cards))
        status(f'快进第 {i} 次：屏上 {win[0] if win else "?"} ~ {oldest or "?"} ｜ 均 {(time.time()-t)/(i+1):.1f}s/次 ｜ 一屏 {int(chunks * 0.18 * H)}px 拖 {runs} 次 ｜ 距目标 {room} 天（单步余量 {need} 天）｜ 目标 {target}')
        act, ns = screen(tag, pre=list_scroll(CTL['list_drag_ms'], chunks) * runs,
                         pat=PAT_LIST, tries=8, poll=0.15)
    return False, ns, POS['window']


def chosen_device():
    """The serial data/work/device.txt names, or '' -- written by the console's picker, read once at startup."""
    try:
        with open(DEVICE, encoding='utf-8') as f:
            return f.read().strip()
    except OSError:
        return ''


def pick_device(serial=''):
    """Point the sweep at a device and re-derive every screen band from its metrics.

    Order: --serial, $MT_ADB_SERIAL, the console's picker, then auto (prefer the phone). A name that
    is not plugged in is not fatal -- it says which machine to drive when it shows up, not a promise
    that it is on the USB bus right now.
    """
    devs = mt.devices()
    want = (serial or os.environ.get('MT_ADB_SERIAL', '') or chosen_device() or mt.SERIAL).strip()
    if want and want not in devs:
        log('  %s 不在 adb 的设备里（%s），改自动选' % (want, ' '.join(devs) or '一个都没有'))
        want = ''
    want = want or mt.resolve()
    if not want:
        raise SystemExit('adb 看不到任何设备：先插上手机并允许调试')
    mt.set_device(want)
    set_bands()
    pad = mt.is_tablet(mt.SERIAL)
    RUN['tablet'] = pad
    log(f'设备 {mt.SERIAL} {mt.W}x{mt.H}'
        + (' ｜ 注意：这是平板，订单列表比手机短得多' if pad else ' ｜ 手机：完整订单历史'))
    return mt.SERIAL


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--max', type=int, default=0)
    ap.add_argument('--start', type=int, default=0)
    ap.add_argument('--refit', action='store_true')
    ap.add_argument('--serial', default='', help='adb serial; 默认自动选手机（平板只有很短的历史）')
    ap.add_argument('--ff', default='', metavar='DATE',
                    help='先滚到 <=DATE 的第一单再开跑；默认自动用盘上最早的一单当天')
    ap.add_argument('--no-ff', action='store_true', help='不做快进，从最新一单开始逐张判断')
    ap.add_argument('--until', default='', metavar='DATE',
                    help='处理到 <=DATE 的订单就收工（默认一路到底）')
    ap.add_argument('--resume-all', action='store_true',
                    help='--resume 时连 problems 非空的旧记录也盲跳（默认重读它们）')
    ap.add_argument('--tg', action='store_true', help='only 团购/到店 orders: bail out of 外卖 details without reading them')
    ap.add_argument('--resume', action='store_true', help='blind-skip cards whose (shop, total, date) is already saved on disk')
    ap.add_argument('--fill', action='store_true', help='从最新一单开始补洞：跳过已存的，把没存的都点开（不快进）')
    ap.add_argument('--beat', type=int, default=60, metavar='SECS',
                    help='每隔多少秒打一行 进度 汇总（默认 60；0 = 每次都打）')
    ap.add_argument('--quiet', action='store_true',
                    help='不打 进度 汇总行，也不把 进行中 那行刷到终端（data/work/status.txt 照样更新）')
    a = ap.parse_args()
    # The console talks to a live run through data/work/knobs.json, so the flags below are only the
    # starting values: every one of them can be moved while the sweep is mid-screen.
    CTL.update(beat=max(a.beat, 0), quiet=a.quiet, until=a.until, max=a.max, tg=a.tg)
    RUN.update(quiet=a.quiet, secs=max(a.beat, 0), phase='startup')
    write_knobs()
    if a.start:
        time.sleep(a.start)
    if a.refit:
        refit()
        return
    pick_device(a.serial)
    done = load_done()
    t0 = time.time()
    RUN['t0'] = t0
    log(f'开始：已知 {len(done)} 个卡片指纹 ｜ {os.path.basename(sys.argv[0])} '
        + ' '.join(x for x in sys.argv[1:]) + (f' ｜ 进度行每 {a.beat}s 打一次' if not a.quiet else ' ｜ --quiet'))
    event('START', '启动采集 %s | 设备 %s | 已知 %d 键' % (
        ' '.join(sys.argv[1:]) or '(无参数)', mt.SERIAL or '-', len(done)))
    awake()
    if at_captcha() and not wait_captcha():
        log('滑块验证 40min 没通过，退出')
        return
    ns = back_to_list() or goto_list()
    if ns is None:
        log(f'不在订单列表页（{mt.focus()}），退出')
        return
    log('  已站在列表页：%s' % (RUN['page'] or '「我的订单」列表'))
    POS['date'] = frontier()
    cov = coverage()
    log('盘上现有 %d 外卖 + %d 团购 ｜ 每月 %s' % (
        sum(cov[0].values()), cov[1],
        ' '.join('%s:%d' % (m, cov[0][m]) for m in sorted(cov[0], reverse=True))))
    if a.fill:
        target = ''
        log('--fill：从最新一张开始扫列表，凡是没有存过的都点开')
    else:
        target = a.ff or ('' if (a.no_ff or not POS['date']) else POS['date'])
    RUN['target'], RUN['until'] = target, CTL['until']
    if target:
        log(f'续爬点 {POS["date"] or target}：直接快滚过去，中途不点开卡片')
        reached, ns, oldest = fast_forward(target, ns=ns)
        if not reached:
            log(f'到不了 {target}：列表最老只到 {oldest or "?"}，'
                f'就从手上这一屏接着往下扫')
    # the day-count in the 进度 line measures from where this sweep actually starts walking
    RUN['start_win'] = POS['window'] or ''
    # Once we have jumped to the resume point the cards above it are covered by design, and the
    # ones under it were already saved -- blind-skip them instead of paying a detail read each.
    skip_known = a.resume or a.fill or bool(target)
    got = fails = dups = blank = unsupported = tgs = notg = blind = ads = merged = misses = 0
    saved, used = load_saved_keys(a.resume_all), Counter()
    prev = None
    promo_seen = set()
    for it in range(6000):
        # ns arrives from the previous step: BACK, a drag and a page turn each bring their own dump
        if gate('列表第 %d 屏' % (it + 1)):
            log('  控制台点了停止：这一屏之后收工，游标留在原地')
            break
        raw = parse_cards(ns)
        cards = orders(raw)
        # Record the visible depth on every screen, not only on screens with nothing left to open:
        # otherwise the whole opening phase reports 'depth ?' and a crash loses the frontier.
        win = card_dates(cards)
        if win:
            POS['window'] = min(x for x in (win[-1], POS['window']) if x)
        promo = [c for c in raw if not c.get('order')]
        for c in promo:
            if c['sig'] not in promo_seen:
                promo_seen.add(c['sig'])
                ads += 1
        todo = [c for c in cards if c['sig'] not in done]
        if skip_known:
            keep = []
            for c in todo:
                d = list_dt(c['list_time'])[:10]
                k = (c['shop'], round(c['total'], 2), d) if d and c['total'] is not None else None
                if k and not c['tg'] and used[k] < saved.get(k, 0):
                    used[k] += 1
                    done.add(c['sig'])
                    remember(c['sig'])
                    blind += 1
                else:
                    keep.append(c)
            todo = keep
        # A card clipped by the bottom edge has no 下单时间 yet: opening it wastes a duplicate,
        # and the next drag shows it in full.
        if len(todo) > 1 and not todo[-1]['list_time'] and todo[-1]['price_y'] > 0.8 * H:
            todo = todo[:-1]
        # Mirror the tallies so the 进度 line and data/work/status.txt can be written from anywhere.
        RUN.update(got=got, dup=dups, fail=fails, skip=unsupported, blind=blind, merged=merged,
                   miss=misses, ads=ads, screens=it + 1, todo=len(todo))
        if CTL['tg']:
            # 共N件 only ever appears on 外卖 cards, so those need no tap to classify
            skip = [c for c in todo if c['count_txt']]
            for c in skip:
                done.add(c['sig'])
                remember(c['sig'])
            todo = [c for c in todo if not c['count_txt']]
            if skip:
                log(f'  --tg：{len(skip)} 张外卖卡只跳过、不点开')
        if not todo:
            if not raw:                       # loading or transition: never read this as page end
                blank += 1
                log(f'第 {it} 轮：屏幕没画出卡片（第 {blank} 次空白）')
                if blank >= 2 and not wait_captcha():
                    log('滑块一直没消掉，停止这次采集')
                    return
                if blank >= 8:
                    log('列表连续渲染为空，退出')
                    return
                if blank >= 4:
                    ns = recover()
                    if ns is None:
                        log('列表页丢了，退出')
                        return
                else:
                    awake()
                    phase(f'列表空白重试：唤醒后滚动、重新抓屏（第 {blank} 次空白）')
                    act, ns = screen('list', pre=list_scroll(CTL['list_drag_ms']),
                                     pat=PAT_LIST, tries=10, poll=0.15)
                continue
            if not cards:
                # Ads only: the list is alive, so scroll. Reading it as a blank would send us to
                # recover(), and ignoring the stall would loop forever on a promo-only tail.
                blank = 0
                POS['stall'] += 1
                log(f'第 {it} 轮：屏上只有 {len(promo)} 张推广卡，没有真单（连续第 {POS["stall"]} 次）')
                if POS['stall'] >= BOTTOM_STALLS:
                    log(f'列表到底了：连续 {POS["stall"]} 屏只有推广卡，停在 {POS["window"] or "?"}')
                    break
                phase(f'屏上只有推广卡，滚动找真单（连续第 {POS["stall"]} 次）')
                act, ns = screen('list', pre=list_scroll(CTL['list_drag_stall_ms']),
                                 pat=PAT_LIST, tries=10, poll=0.15)
                continue
            blank = 0
            moved, prev, oldest = advance_state(cards, prev)
            POS['stall'] = 0 if moved else POS['stall'] + 1
            log(f'第 {it} 轮：{len(cards)} 张卡已处理完 ｜ 屏上最老到 {oldest or "?"}'
                f' ｜ 滚动{"前进" if moved else "没动"} ｜ 停滞 {POS["stall"]} ｜ 推广卡 {len(promo)}')
            if POS['stall'] >= BOTTOM_STALLS:
                log(f'列表到底了：连续 {POS["stall"]} 次滚动都没越过 {oldest or "?"}')
                break
            if (POS['date'] and oldest and oldest > POS['date']
                    and POS['ffed'] not in ((POS['date'], oldest), (POS['date'], 'stop'))):
                # Some detail pages put the list back at the newest card when you return to it (23
                # times in the 2026-09-29 run), and crawling the covered months back down cost that
                # run 1072 dumps of 15-27s each. Nothing on this screen is left to open, so cover
                # the ground the way fast_forward does: drag, do not read.
                POS['ffed'] = (POS['date'], oldest)
                log(f'  这段区间（{oldest} → 游标 {POS["date"]}）没有可读的卡，直接快滚过去，不逐单爬')
                reached, ns2, deep = fast_forward(POS['date'], ns=ns, tag='ff', fresh=False)
                if ns2:
                    ns = ns2
                if not reached:
                    # The walk gave up (the list stopped feeding, or would not draw): crawling is
                    # all that is left, and repeating a failed walk from every screen is a loop.
                    # The key only clears once a capture moves the cursor deeper.
                    POS['ffed'] = (POS['date'], 'stop')
                    log(f'  快滚只推进到 {deep or "?"}，后面改为逐屏走')
                continue
            POS['ffed'] = ()
            if not moved:
                awake()
            dur = CTL['list_drag_stall_ms'] if POS['stall'] >= 2 else CTL['list_drag_ms']
            phase(f'滚动列表 {int(2 * 0.18 * H)}px（{dur}ms，两段）后重新抓屏 '
                  f'｜ 屏上最老 {oldest or "?"} ｜ 游标 {POS["date"] or "?"}')
            act, ns = screen('list', pre=list_scroll(dur),
                             pat=PAT_LIST, tries=10, poll=0.15)
            continue
        blank = 0
        POS['stall'] = 0
        prev = None
        c = todo[0]
        cd = list_dt(c['list_time'])[:10]
        if CTL['until'] and cd and cd <= CTL['until']:
            log(f'碰到停止日期 {CTL["until"]}（{cd} {c["shop"]}），停在这里')
            break
        log(f'第 {it} 轮 · 打开「{c["shop"]}」｜{c["status"]}｜{c["total"]} 元｜{c["count_txt"]}｜{c["list_time"]}')
        t_ord = time.time()
        mt.reset_steps()                       # the per-order adb breakdown starts here
        d = open_detail(c, CTL['tg'], blind_due(ns))
        # A merged return-and-tap has to prove it opened the card it aimed at: the detail's own
        # 下单时间 carries the same minute the card shows. No proof, no claim -- the card stays
        # unprocessed and the list re-reads itself, which is what keeps a reflowed screen from
        # quietly dropping the order that was supposed to be there.
        ok = verify_blind(c, d, ns)
        keep = ok is not False
        if ok is not None:
            merged += 1
        if ok is False:
            misses += 1
            log(f'  盲跳没命中：卡片 {c["list_time"]} ｜ 详情 {detail_time(d) or "-"} '
                f'｜ {c["shop"]}：点的时候屏幕动了')
        if d and d.get('notg'):                      # 外卖 detail while only 团购 was asked for
            notg += 1
            if keep:
                done.add(c['sig'])
                remember(c['sig'])
            log(f'  跳过：外卖单（{d["act"].split("/")[-1]}）{c["shop"]} ｜ {c["total"]} 元')
            set_pos(list_dt(c['list_time'])[:10])
            ns = next_screen(d, ns, done, keep)
            if ns is None:
                return
            continue
        if d and d.get('unsupported'):
            unsupported += 1
            if keep:
                done.add(c['sig'])
                remember(c['sig'])
            log(f'  跳过：影演单（{d["act"].split("/")[-1]}）{c["shop"]} ｜ {c["total"]} 元')
            set_pos(list_dt(c['list_time'])[:10])
            ns = next_screen(d, ns, done, keep)
            if ns is None:
                return
            continue
        if d and d.get('kind') == 'tuangou':
            h = d['head']
            paid_txt = tg_first(h, TG_PAID)
            no = re.sub(r'\s', '', tg_first(h, TG_ORDER_NO) or '')
            rec = {'sig': c['sig'], 'shop': h.get('shop') or c['shop'],
                   'status': h.get('status') or c['status'], 'refund': c['refund'],
                   'item': h.get('item') or c.get('dish'), 'qty': h.get('qty') or 1,
                   'orig': h.get('orig'), 'orig_text': h.get('orig_text'),
                   'paid': h.get('paid'), 'paid_text': h.get('paid_text'),
                   'total': fnum(paid_txt) if paid_txt is not None else c['total'],
                   'order_no': no,
                   'order_time': tg_first(h, TG_TIME),
                   'expiry': h.get('expiry') or h.get('有效期') or c.get('valid'),
                   'unused_codes': h.get('unused_codes'),
                   'phone': h.get('手机号码') or h.get('联系电话'),
                   'list_time': c['list_time'],
                   'container': d['act'].split('/')[-1],
                   'scraped_at': time.strftime('%F %T')}
            rec['problems'] = check_tg(rec)
            el = time.time() - t0
            if not keep:
                # The merged tap opened some other order: it is real data and stays, but it must
                # not be recorded under the card we aimed at, or next run blind-skips that card.
                rec['sig'] = 'opened:' + (no or detail_time(d))
            if not rec['order_no']:
                # 秒提/网咖 pages carry no 订单信息 block at all: keep them, identified by card,
                # with the minute-level time the list card shows
                rec['order_time'] = rec['order_time'] or list_dt(c['list_time'])
                rec['id'] = 'sig:' + c['sig']
                rec['problems'] = check_tg(rec)
            if rec['order_no'] and rec['order_no'] in done:
                dups += 1
                note = f'重复团购单 {rec["order_no"]}'
            else:
                emit_tg(rec)
                tgs += 1
                note = (f'团购 → 单号 {rec["order_no"] or rec["id"]} ｜ {rec["shop"]} ｜ {rec["item"]} '
                        f'{rec["qty"]} 份 原价 {rec["orig"]} 实付 {rec["paid"]} {rec["order_time"]}')
            line = (f'新存团购 {tgs} ｜ 外卖跳 {notg} ｜ 重复 {dups} ｜ 失败 {fails} ｜ {el/60:.1f}min ｜ '
                    f'本单 {time.time()-t_ord:.0f}s ｜ 详情 {mt.breakdown() or "-"} ｜ '
                    f'最新→最老 {rec["order_time"] or c["list_time"]}')
            status(line)
            log(f'  {note} ｜ {line}')
            if keep:
                done.add(c['sig'])
                remember(c['sig'])
            if rec['order_no']:
                done.add(rec['order_no'])
            set_pos(list_dt(rec['order_time'] or c['list_time'])[:10])
            ns = next_screen(d, ns, done, keep)
            if ns is None:
                log('  致命：回不到列表页')
                return
            continue
        if not d:
            log('  失败：详情页读不出来')
            fails += 1
            if keep:
                done.add(c['sig'])      # for this run only -- see below why not remember()
            # This used to `remember()` the card and move on, which is how an order that was never
            # read disappeared from every later run while the cursor kept advancing past it. It
            # goes to INCOMPLETE instead, where the hole is visible and --fill retries it.
            event('HOLE', '记洞(详情读不出) %s ¥%s | %s' % (c['shop'], c['total'], c['list_time']))
            with open(INCOMPLETE, 'a', encoding='utf-8') as f:
                f.write(json.dumps({'sig': c['sig'], 'shop': c['shop'], 'status': c['status'],
                                    'total': c['total'], 'refund': c['refund'],
                                    'count_txt': c['count_txt'], 'list_time': c['list_time'],
                                    'scraped_at': time.strftime('%F %T'),
                                    'problems': ['detail-unreadable']}, ensure_ascii=False) + '\n')
            log('  先记成"详情读不出"，之后 --fill 会重试')
            set_pos(list_dt(c['list_time'])[:10])
            if at_captcha() and not wait_captcha():
                log('  滑块一直没消掉，停止这次采集')
                return
            ns = leave_to_list()
            if ns is None:
                log('  致命：回不到列表页')
                return
            continue
        rec = {'sig': c['sig'], 'shop': c['shop'], 'status': c['status'], 'total': c['total'],
               'refund': c['refund'],
               'count_txt': c['count_txt'], 'list_time': c['list_time'],
               'scraped_at': time.strftime('%F %T'),
               'order_no': d['info'].get('订单号码', '').replace(' ', ''),
               'order_time': d['info'].get('下单时间') or d['info'].get('订单时间'),
               'detail_status': d['info'].get('订单状态'),
               'fees': {k: v for k, v in d['fees'].items() if k != 'shop_detail'},
               'fee_lines': d['fee_lines'],
               'shop_detail': d['fees'].get('shop_detail'),
               'expand_txt': d['expand_txt'],
               'info': {k: v for k, v in d['info'].items() if not k.startswith('_')},
               'items': d['items']}
        rec['problems'] = check(rec)
        if not keep:
            rec['sig'] = 'opened:' + (rec['order_no'] or detail_time(d))
        keep_evidence(rec)
        el, seen_n = time.time() - t0, got + dups + 1
        avg = el / seen_n
        last = rec['order_time'] or c['list_time']
        if rec['order_no'] and rec['order_no'] in done:
            dups += 1
            note = f'重复单 {rec["order_no"]}'
        elif not rec['order_no']:
            # without an order number identity cannot be reconciled later; keep it out of the dataset
            event('HOLE', '记洞(无订单号) %s ¥%s | 商品 %d 行' % (rec['shop'], rec['total'],
                                                              len(rec['items'])))
            with open(INCOMPLETE, 'a', encoding='utf-8') as f:
                f.write(json.dumps(rec, ensure_ascii=False) + '\n')
            fails += 1
            note = f'未完成（无订单号）：商品 {len(rec["items"])} 行'
        else:
            emit(rec)
            got += 1
            note = f'-> 单号 {rec["order_no"]} ｜ 商品 {len(rec["items"])} 件 ｜ 问题 {rec["problems"]}'
        line = (f'扫到 {POS["window"] or "?"} ｜ 新存 {got} ｜ 重复 {dups} ｜ 失败 {fails} ｜ 跳过 {unsupported} '
                f'｜ 盲跳 {blind} ｜ 合并 {merged} ｜ 漏 {misses} ｜ 广告 {ads} ｜ {el/60:.1f}min {avg:.0f}s/单 ｜ '
                f'本单 {time.time()-t_ord:.0f}s ｜ 详情 {mt.breakdown() or "-"} ｜ '
                f'最新→最老 {last}')
        status(line)
        log(f'  {note} ｜ {line}')
        RUN.update(got=got, dup=dups, fail=fails, skip=unsupported, blind=blind,
                   merged=merged, miss=misses, ads=ads)
        if keep:
            done.add(c['sig'])
            if rec['order_no']:
                remember(c['sig'])
        done.add(rec['order_no'])
        set_pos(list_dt(last)[:10])
        ns = next_screen(d, ns, done, keep)
        if ns is None:
            log('  致命：回不到列表页')
            return
        # The list keeps its scroll position, so the next unprocessed card is already on screen.
        if CTL['max'] and got >= CTL['max']:
            log(f'到达单数上限 {CTL["max"]}')
            break
    log(f'收工：新存 {got} 单，重复 {dups}，失败 {fails}，跳过 {unsupported}（团购/到店），'
        f'忽略 {ads} 张推广卡；列表读到 {POS["window"] or "?"}，'
        f'游标 {POS["date"] or "?"}')
    log(f'合并点开 {merged} 次（返回列表的动作顺带进了下一次详情读取），'
        f'其中 {misses} 次没能证明它打开的是哪一单')
    # Where the minutes actually went, per tag, with the fast..slow range: a widening range over a
    # long run is the dump drifting, not the pages getting heavier.
    log(f'adb 总花费：{mt.stats_line() or "没有调用"}')
    report()


if __name__ == '__main__':
    main()
"""Offline test of the new continuation logic: no adb, no device, no writes to the real datasets.

Screens are scripted; every side effect (emit/remember/log) is captured so the sweep can be
asserted on the exact things that used to go wrong: stopping at the resume point, ad cards
eating the queue, and a repaint being read as the end of the list.
"""
import io, json, os, re, sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('MT_ADB_SERIAL', '')          # resolve() must not pick a device here
import mt                                            # noqa: E402
import scrape                                        # noqa: E402
# Keep timeline output isolated along with the other mocked I/O.
scrape.event = lambda *args, **kwargs: None

mt.W, mt.H = 1080, 2400
scrape.set_bands()

HEAD = {'text': '第1页，共5页', 'x1': 0, 'y1': 375, 'x2': 1080, 'y2': 2416,
        'rid': '', 'cls': 'android.view.ViewGroup', 'clickable': False}


def node(t, x1, y1, x2=None, y2=None):
    return {'text': t, 'x1': x1, 'y1': y1, 'x2': x2 or x1 + 200, 'y2': y2 or y1 + 45,
            'rid': '', 'cls': 'android.widget.TextView', 'clickable': False}


def card(y, shop, amount, day, status='已完成', promo=False, coupon=False, minus=False):
    """One order card: shop left, status right, ¥ + digits right, dated line under the shop."""
    n = [node(shop, 60, y, 400), node(status, 900, y, 1020),
         node('¥', 960, y + 120, 990, y + 160),
         node(('-' if minus else '') + amount, 995, y + 120, 1080, y + 160)]
    if promo:
        return n
    if coupon:
        n.append(node('有效期 2026-12-31', 60, y + 200, 400))
        n.append(node('查看券码', 900, y + 200, 1020))
    else:
        n.append(node('共 2 件', 60, y + 200, 200))
    n.append(node('下单时间：' + day, 60, y + 260, 500))
    return n


def screen_of(cards):
    # 搜索我的订单 is what is_list() accepts as proof the order list is the screen in hand
    return [dict(HEAD), node('搜索我的订单', 223, 162, 463, 217)] + [n for r in cards for n in r]


STATE = {'screens': [], 'i': 0, 'opened': [], 'saved': [], 'seen': [], 'log': [],
         'backs': [], 'drags': [], 'off': False, 'wrong': (), 'nodo': False}

SWIPE = re.compile(r'input swipe (\d+) (\d+) (\d+) (\d+) (\d+)')


def drag_px(pre):
    """Total finger travel in one adb script: what a dump buys in ground covered."""
    return sum(int(m.group(2)) - int(m.group(4)) for m in SWIPE.finditer(pre))


def fake_screen(tag='list', pre='', pat='', tries=10, poll=0.12, settle=0.0):
    i = min(STATE['i'], len(STATE['screens']) - 1)
    if tag in ('list', 'ff', 'nav') and pre:
        STATE['i'] = min(STATE['i'] + 1, len(STATE['screens']) - 1)
        i = STATE['i']
        if tag == 'ff':
            STATE['drags'].append(drag_px(pre))
    return 'com.sankuai.meituan/.MSCActivity', STATE['screens'][i]


def fake_open_detail(c, tgo=False, back=False):
    STATE['opened'].append(c)
    STATE['backs'].append(back)
    if STATE.get('nodo'):
        return None                              # the tap never produced a page: open_detail fails
    day = (c['list_time'] or '').split('：')[-1]
    if c['shop'] in STATE['wrong']:
        day = '2026-01-01 00:00'                # the tap opened somebody else's order
    # two rows whose line totals plus the delivery fee add up to 实付款, so a clean harness run
    # reports problems=[] and only a real capture gap can show up as a flag
    half = round(c['total'] - 1.0, 2)
    return {'items': [{'idx': 1, 'name': 'x', 'spec': '', 'qty': 1, 'paid': half,
                       'paid_text': '', 'orig': None, 'orig_text': ''},
                      {'idx': 2, 'name': 'y', 'spec': '', 'qty': 1, 'paid': 1.0,
                       'paid_text': '', 'orig': None, 'orig_text': ''}],
            'fees': {'实付款': c['total'], '打包费': None, '配送费': None},
            'fee_lines': {}, 'info': {'订单号码': 'NO%04d' % len(STATE['opened']),
                                      '下单时间': '下单时间：' + day},
            'act': 'com.sankuai.meituan/.WMOrderDetailActivity',
            # off=True: the detail read ends on the detail page, so the next card has to be
            # reached by the merged BACK-and-tap, not by a screen the app handed back
            'screen': [] if STATE['off'] else STATE['screens'][STATE['i']],
            'expand_txt': '共 2 件'}


def fake_emit(rec):
    STATE['saved'].append(rec)


def fake_remember(sig):
    if not sig or not re.search(r'\d{4}-\d{2}-\d{2}', sig):
        return
    STATE['seen'].append(sig)


def collect_log(msg):
    STATE['log'].append(str(msg))


scrape.screen = fake_screen
scrape.open_detail = fake_open_detail
scrape.emit = fake_emit
scrape.remember = fake_remember
scrape.log = collect_log
scrape.status = lambda line: None
scrape.awake = lambda: None
scrape.at_captcha = lambda: False
scrape.wait_captcha = lambda minutes=40: True
scrape.back_to_list = lambda limit=3: STATE['screens'][0]
scrape.goto_list = lambda limit=4: STATE['screens'][0]
REAL_FRONTIER, REAL_KEYS = scrape.frontier, scrape.load_saved_keys
scrape.INCOMPLETE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'incomplete.test.jsonl')


def fake_recover():
    STATE['log'].append('RECOVER CALLED')
    return STATE['screens'][min(STATE['i'], len(STATE['screens']) - 1)]


scrape.recover = fake_recover
scrape.mt.focus = lambda: 'com.sankuai.meituan/.MSCActivity'
scrape.mt.W, scrape.mt.H = 1080, 2400
scrape.mt.SERIAL = 'FAKE'
scrape.pick_device = lambda serial='': 'FAKE'
scrape.CURSOR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'cursor.test.txt')
scrape.SEEN = scrape.CURSOR + '.seen'
scrape.STATUS = scrape.CURSOR + '.status'      # phase()/dash() must not clobber a real run's dashboard
# ...and neither must the live-tunable files: a real run re-reads knobs.json every step boundary,
# so an offline sweep writing there would move the phone's controls out from under a running job.
scrape.KNOBS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'knobs.test.json')
scrape.RUN_STATE = scrape.KNOBS + '.state'


def days(n, start='2026-09-20'):
    import datetime
    d = datetime.date.fromisoformat(start)
    return [(d - datetime.timedelta(days=k)).isoformat() for k in range(n)]


def build(dates, promo_at=(), stop_at=None):
    """2 cards per screen, dates newest first; promo_at marks screen indexes carrying an ad card."""
    out, k = [], 0
    y = 420
    for s, day in enumerate(dates):
        row = [card(y, '测试门店%d' % k, '1%d.%d' % (k % 9, s), day)]
        k += 1
        y += 700
        if s in promo_at:
            row.append(card(y, '美团优惠专区', '99.00', day, promo=True))
            y += 700
        row.append(card(y, '测试门店%d' % k, '1%d.%d' % (k % 9, s), day))
        k += 1
        y = 420
        out.append(screen_of(row))
    tail = out[-1] if stop_at is None else screen_of(
        [card(420, '测试门店99', '10.00', stop_at)])
    return out + [tail]


def run(argv, screens, label, off=False, wrong=(), saved=None, cursor=None):
    STATE.update(screens=screens, i=0, opened=[], saved=[], seen=[], log=[],
                 backs=[], drags=[], off=off, wrong=wrong)
    scrape.NAV['screen'] = None
    scrape.POS.update({'date': '', 'window': '', 'stall': 0, 'ffed': ()})
    scrape.frontier = (lambda: cursor) if cursor is not None else REAL_FRONTIER
    scrape.load_saved_keys = (lambda flawed=False: saved) if saved is not None else REAL_KEYS
    if os.path.exists(scrape.INCOMPLETE):
        os.remove(scrape.INCOMPLETE)
    sys.argv = ['scrape.py'] + argv
    try:
        scrape.main()
    except SystemExit as e:
        STATE['log'].append('SystemExit %s' % e)
    txt = '\n'.join(STATE['log'])
    print('\n===== %s =====' % label)
    keep = len(STATE['log']) if os.environ.get('MT_TEST_VERBOSE') else 10
    for line in STATE['log'][:keep]:
        print('  |', line[:150])
    if len(STATE['log']) > keep + 4:
        print('  ... %d more lines ...' % (len(STATE['log']) - keep - 4))
        for line in STATE['log'][-4:]:
            print('  |', line[:150])
    return txt


# --- case 1: the resume point sits mid-list; the sweep must keep going below it ---
d = days(14)
scr = build(d, promo_at={3})
out = run(['--ff', d[6]], scr[:1] + scr, 'case1 ff to %s then continue' % d[6])
print('  opened %d cards; oldest opened %s; cursor=%s' % (
    len(STATE['opened']), STATE['opened'][-1]['list_time'] if STATE['opened'] else '-',
    open(scrape.CURSOR).read().strip() if os.path.exists(scrape.CURSOR) else '-'))
assert '已到' in out and '及其更新处' in out, 'fast_forward never reported reaching the target'
assert not any('优惠专区' in c['shop'] for c in STATE['opened']), 'an ad card was opened'
assert STATE['opened'], 'nothing was opened after the jump'
assert '到不了' not in out, 'the run still aborts when the target is missed'

# --- case 2: the list stops feeding: must bottom out, not spin forever ---
scr = build(d[:4], stop_at=d[3]) + [scr[-1], scr[-1], scr[-1], scr[-1], scr[-1]]
out = run(['--ff', '2020-01-01'], scr, 'case2 bottom out')
print('  ' + [l for l in STATE['log'] if '不再喂新卡' in l or '到不了' in l][-1][:150])
assert '就不再喂新卡' in out, 'did not detect a non-advancing list'
assert '仍是空屏' not in out, 'old abort-on-empty wording still in play'

# --- case 3: --fill starts at the newest and opens every unsaved card ---
scr = build(d, promo_at={0})
out = run(['--fill'], scr, 'case3 fill from the newest')
assert STATE['opened'] and STATE['opened'][0]['list_time'].endswith(d[0]), 'did not start newest'
assert not any('优惠专区' in c['shop'] for c in STATE['opened']), 'ad card opened under --fill'
print('  opened %d, blind-skipped %s' % (len(STATE['opened']),
                                         [l for l in STATE['log'] if '盲跳' in l][:1]))

# --- case 4: a screen holding only ads is a scroll, not an empty list ---
d = days(14)
scr = build(d[:6])
ad_only = screen_of([card(420, '美团优惠专区', '99.00', '2026-01-01', promo=True),
                     card(1400, '限时秒杀频道', '9.90', '2026-01-01', promo=True)])
out = run(['--fill'], scr[:2] + [ad_only] + scr[2:], 'case4 ad-only screen')
assert 'RECOVER CALLED' not in out, 'an ad-only screen was read as a broken list'
assert not any('优惠专区' in c['shop'] or '秒杀' in c['shop'] for c in STATE['opened']), 'an ad opened'
opened_days = [c['list_time'] for c in STATE['opened']]
assert any(x.endswith(d[5]) for x in opened_days), 'the sweep stopped at the ad-only screen: %s' % opened_days
print('  opened %d past the ad-only screen; ads tally: %s' % (
    len(STATE['opened']), [l.split('推广卡 ')[1][:2] for l in STATE['log'] if '推广卡 ' in l][-1:]))

# --- case 5: refund sign survives parsing and reaches the record ---
ns = screen_of([card(420, '退款测试店', '23.90', '2026-05-05', status='已退款', minus=True)])
c = scrape.parse_cards(ns)[0]
print('  refund card ->', c['total'], c['refund'], c['status'], c['sig'][:40])
assert c['total'] == -23.9 and c['refund'] is True
out = run(['--fill'], [ns, screen_of([card(420, '测试门店A', '10.00', '2026-05-04')])],
          'case5 refund reaches the record')
ref = [r for r in STATE['saved'] if r['shop'] == '退款测试店'][0]
print('  saved refund rec -> total=%s refund=%s problems=%s' % (ref['total'], ref['refund'], ref['problems']))
assert ref['refund'] is True and ref['total'] == -23.9
assert not [r for r in STATE['saved'] if r['problems']], 'clean harness records flagged: %s' % (
    [r['problems'] for r in STATE['saved'] if r['problems']])

# --- case 6: the merged return-and-tap: BACK rides along with the next card's tap ---
scr = build(['2026-09-20 14:05', '2026-09-19 18:31', '2026-09-18 09:12'])
out = run(['--fill'], scr, 'case6 merged BACK and tap', off=True)
print('  backs=%s | list dumps=%d | opened=%d' % (
    STATE['backs'], STATE['i'] + 1, len(STATE['opened'])))
assert STATE['backs'][0] is False, 'the first tap pressed BACK on a fresh list screen'
assert STATE['backs'][1] is True, 'the second card of one screen did not merge its BACK'
assert STATE['backs'].count(True) >= len(STATE['backs']) // 2, 'barely any tap was merged'
assert '合并 %d' % STATE['backs'].count(True) in out, 'the run line does not count merged taps'
assert not [r['problems'] for r in STATE['saved'] if r['problems']], \
    'a merged record came out flagged: %s' % [
        (r['shop'], r['problems']) for r in STATE['saved'] if r['problems']]

# --- case 7: a merged tap that cannot prove which order it opened leaves no hole ---
scr = build(['2026-09-20 14:05', '2026-09-19 18:31', '2026-09-18 09:12'])
out = run(['--fill'], scr, 'case7 blind miss', off=True, wrong={'测试门店1'})
missed = [c for c in STATE['opened'] if c['shop'] == '测试门店1'][0]
rec = [r for r in STATE['saved'] if r['shop'] == '测试门店1'][0]
print('  card remembered? %s | record sig=%s' % (missed['sig'] in STATE['seen'], rec['sig'][:14]))
assert '盲跳没命中' in out, 'a merged tap that opened another order went unnoticed'
assert missed['sig'] not in STATE['seen'], 'the card that was never opened was remembered'
assert rec['sig'].startswith('opened:'), "another order was filed under the aimed card's sig"
assert STATE['backs'][2] is False, 'blind tapping kept going right after a miss'

# --- case 8: an undated sig can never become a resume key ---
STATE['seen'] = []
scrape.remember('某店|12.00||')
assert not STATE['seen'], 'undated sig was persisted again'

# --- case 9: fast-forward eases its drag as it closes on the cursor ---
d = days(25)
scr = build(d)
STATE.update(screens=scr, i=0, drags=[], log=[], opened=[])
scrape.POS.update({'date': '', 'window': '', 'stall': 0, 'ffed': ()})
target = '2026-08-31'                       # d[20]: the last stretch must be walked gently
reached, ns_ff, oldest = scrape.fast_forward(target, ns=scr[0])
unit = 0.18 * scrape.H
ladder = {int(scrape.FF_RUNS * scrape.FF_CHUNKS * unit), int(scrape.FF_CHUNKS * unit), int(2 * unit)}
blind_px = int(scrape.FF_RUNS * scrape.FF_CHUNKS * unit)
soft_px = int(2 * unit)
print('  drags=%s | reached=%s oldest=%s' % (STATE['drags'], reached, oldest))
print('  | ' + STATE['log'][-1][:150])
assert reached and oldest == target, 'ff %s/%s' % (reached, oldest)
assert set(STATE['drags']) <= ladder, 'ff invented a drag size the ladder does not allow: %s' % (
    set(STATE['drags']))
assert STATE['drags'] == sorted(STATE['drags'], reverse=True), \
    'the walk sped up again once the cursor was in reach: %s' % STATE['drags']
assert STATE['drags'][-1] == soft_px, 'the last step into the cursor was not the overlapping drag'
assert STATE['drags'][-scrape.FF_HEADROOM:] == [soft_px] * scrape.FF_HEADROOM, \
    'the frontier was crossed by a step that can skip an unread order'
assert blind_px in STATE['drags'], 'nothing was saved by the blind phase'
# Measure the blind phase by ground covered, not by step count: raising FF_RUNS makes each blind
# step carry more pixels, so the walk reaches the cursor in *fewer* dumps. Counting steps would
# call that a regression, though it is the very thing the knob is for.
blind_px_total = blind_px * STATE['drags'].count(blind_px)
print('  blind carried %d of %d px' % (blind_px_total, sum(STATE['drags'])))
assert set(STATE['drags']) <= ladder and blind_px_total > sum(STATE['drags']) / 2, \
    'the blind phase only ever covered a fraction of the walk'
assert '盲跳' in STATE['log'][-1], 'the ff summary does not report the blind phase'

# --- case 10: covered screens walk back down instead of crawling a dump per screen ---
d = days(20)
scr = build(d)
covered = {}
for i in range(12):                       # the first 12 screens hold only cards already on disk
    for c in scrape.orders(scrape.parse_cards(scr[i])):
        k = (c['shop'], round(c['total'], 2), d[i])
        covered[k] = covered.get(k, 0) + 1
out = run(['--no-ff', '--resume'], scr, 'case10 walk, do not crawl',
          saved=covered, cursor=d[11])
scrape.frontier, scrape.load_saved_keys = REAL_FRONTIER, REAL_KEYS
first = [l for l in STATE['log'] if '张卡已处理完' in l]
print('  %s | jumps=%d | ff dumps=%d | opened=%s' % (
    (first[0][:78] if first else 'no processed screen'),
    sum(1 for l in STATE['log'] if '不逐单爬' in l),
    len(STATE['drags']), [c['list_time'][-10:] for c in STATE['opened'][:3]]))
assert any('不逐单爬' in l for l in STATE['log']), \
    'a fully covered screen was crawled screen by screen again: %s' % (first[:2],)
assert not any(l.startswith('  快滚只推进到') for l in STATE['log']), \
    'the walk back down failed on a list that clearly reaches the cursor'
assert STATE['opened'] and STATE['opened'][0]['list_time'].endswith(d[12]), \
    'the sweep did not resume opening just below the cursor: %s' % (
        [c['list_time'] for c in STATE['opened'][:3]],)
assert sum(1 for l in STATE['log'] if '不逐单爬' in l) == 1, \
    'the walk was re-triggered from the same depth -- that is the loop this guard forbids'

# --- case 11: right-aligned status words one pixel inside the band still make a card ---
ns = screen_of([card(420, '小象超市-黄埔云埔站', '37.06', '2026-03-19 10:23', status='订单完成'),
                card(1200, 'AK 健身', '1.77', '2026-03-19 09:00', status='退款成功')])
# the real 2026-03-19 frame (data/work/ff.xml) sits 28px inside the 0.80 column line, and the dated
# 下单时间 node was left of that line: the tolerance has to cover both, or the screen reads empty.
for n in ns:
    if n['x1'] >= 850:
        n['x1'] -= 28
    elif n['x1'] >= 780:
        n['x1'] -= 70
cs = scrape.parse_cards(ns)
print('  parsed %d cards: %s' % (len(cs), [(c['status'], c['total'], c['refund']) for c in cs]))
assert len(cs) == 2, 'a status word inside the right edge lost the whole screen: %s' % cs
assert [c['order'] for c in cs] == [True, True], '订单完成 / 退款成功 cards are not orders'
assert cs[1]['refund'] is True, '退款成功 did not reach the refund flag'

# --- case 12: an order whose detail never opened stays a hole on disk, not a cursor excuse ---
d = days(4)
scr = build(d)
STATE['nodo'] = True
out = run(['--no-ff'], scr, 'case12 unread detail stays retryable')
STATE['nodo'] = False
lines = [json.loads(l) for l in open(scrape.INCOMPLETE, encoding='utf-8')] if \
    os.path.exists(scrape.INCOMPLETE) else []
missed = STATE['opened'][0]
print('  | %s' % [l for l in STATE['log'] if '详情页读不出来' in l][0][:70])
print('  incomplete on disk: %s | remembered? %s' % (
      [(r['shop'], r['problems']) for r in lines], missed['sig'] in STATE['seen']))
assert any('detail-unreadable' in str(r.get('problems')) for r in lines), \
    'an order that was never read left no trace: %s' % lines
assert missed['sig'] not in STATE['seen'], \
    'the failed card was written to seen_sig, so no later run will ever retry it'

# --- case 13: a hotel card, which carries no time row at all, is still an order ---
def undated(y, shop, amount, status='已完成'):
    """What 金曼岛酒店 / 影宿公寓 look like on the list: name, status, a price, and nothing else."""
    return [node(shop, 60, y, 400), node(status, 900, y, 1020),
            node('¥', 960, y + 120, 990, y + 160), node(amount, 995, y + 120, 1080, y + 160)]


ns = screen_of([undated(1200, '金曼岛酒店(深圳龙华清湖地铁站店)', '122.00', '已评价'),
                undated(2100, '胖橘闪送超市(萝岗店)', '12.51'),
                undated(1700, '美团优惠专区', '99.00'),
                card(420, '测试门店A', '10.00', '2026-09-20')])
cs = {c['shop']: c['order'] for c in scrape.parse_cards(ns)}
print('  undated cards -> %s' % cs)
assert cs['金曼岛酒店(深圳龙华清湖地铁站店)'] is True, 'a paid hotel order was filed as an ad and never opened'
assert cs['胖橘闪送超市(萝岗店)'] is False, 'the card clipped by the bottom edge is not deferred any more'
assert cs['美团优惠专区'] is False, 'a channel entry without a date row became an order'

d = days(4)
scr = build(d)
scr[0] = screen_of([card(420, '测试门店A', '10.00', d[0]),
                    undated(1200, '金曼岛酒店(深圳龙华清湖地铁站店)', '122.00', '已评价')])
out = run(['--no-ff'], scr, 'case13 the sweep opens the undated order')
opened = [c['shop'] for c in STATE['opened']]
print('  opened: %s' % opened[:4])
assert any('金曼岛' in s for s in opened), 'the sweep still walks past the hotel order: %s' % opened[:6]

print('\nALL CASES PASS')

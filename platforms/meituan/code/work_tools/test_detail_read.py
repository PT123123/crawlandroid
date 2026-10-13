"""Offline test of the detail-page read loop: no adb, no device, no writes.

What it pins down is the two ways an order used to be filed as a hole on disk:

  a page that renders late  -- the read stopped at "two identical screens" while the screen in
                               hand was still blank, so a perfectly good order became items=0;
  the 订单信息 block          -- once every product row was in, the loop dragged 1750px, which is
                               wider than the block and skipped 下单时间 / 订单号码 outright.

The screens are XML written to the same shape uiautomator dumps, so parse_screen, kv_pairs and
nodes_of all run for real. Only the two adb calls are faked, and they record the drag distance so
the ladder can be asserted rather than trusted.
"""
import os, re, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('MT_ADB_SERIAL', '')
import mt                                          # noqa: E402
import scrape                                      # noqa: E402
# Keep timeline output isolated along with the other mocked I/O.
scrape.event = lambda *args, **kwargs: None

mt.W, mt.H = 1080, 2400
scrape.set_bands()
# This test measures the *defaults*, so it must not read whatever data/work/knobs.json a live session
# left behind -- a console tweak would otherwise move the drag ladder under the assertions.
scrape.KNOBS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'detail.knobs.absent.json')

CALLS = {'swipes': [], 'logs': []}


def page(nodes):
    """nodes: (text, x1, y1, x2, y2). Emit the XML a real dump would carry."""
    body = ''.join('<node text="%s" resource-id="" class="android.widget.TextView" '
                   'bounds="[%d,%d][%d,%d]"/>' % (t, x1, y1, x2, y2)
                   for t, x1, y1, x2, y2 in nodes)
    return '<hierarchy rotation="0">%s</hierarchy>' % body


def item(name, paid, y, qty='1'):
    return [(name, 300, y, 760, y + 50), ('数量 ' + qty, 300, y + 60, 420, y + 100),
            ('¥' + paid, 830, y, 1000, y + 50)]


HEAD = [('订单已完成', 60, 200, 300, 250)]
TOTAL = [('实付款', 60, 1500, 200, 1550), ('¥17.04', 830, 1500, 1000, 1550)]
ROWS = page(HEAD + item('红星 二锅头 100ml', '6.8', 800) + item('劲仔 小鱼仔 12g', '1.2', 1100) + TOTAL)
ADDR = page(HEAD + [('配送地址', 60, 700, 200, 750), ('示例路1号A栋', 220, 700, 600, 750)] + TOTAL)
INFO = page(HEAD + [('订单号码', 60, 500, 200, 550), ('9000000000000000001 复制', 220, 500, 700, 550),
                    ('下单时间', 60, 620, 200, 670), ('2026-03-26 04:05:26 复制', 220, 620, 700, 670)] + TOTAL)
# what a detail page that has not drawn yet looks like: one header, no rows, no fees
BLANK = page([('订单已完成', 60, 200, 300, 250), ('加载中', 480, 1100, 600, 1150)])
from parse_detail import parse_screen                                # noqa: E402
_c_rows, _c_meta = parse_screen(mt.nodes_of(BLANK))
assert not _c_rows and '实付款' not in _c_meta, \
    'the blank arm is not blank (%s rows, %s) -- the test would prove nothing' % (_c_rows, _c_meta)
_r, _m = parse_screen(mt.nodes_of(ROWS))
assert len(_r) == 2 and _m.get('实付款') == 17.04, \
    'the item arm does not carry its two rows and total: %s %s' % (_r, _m)

scrape.log = lambda msg: CALLS['logs'].append(str(msg))
scrape.STATUS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'detail.status.test.txt')
# a live run's console reads data/work/run.json every 2s: an offline test must not put fake state in it
scrape.RUN_STATE = scrape.STATUS + '.state.json'
mt.cost_line = lambda: 'adb 0.0s 0KB det'
mt.STEPS = []
mt.STATS = {}

ACT = 'com.sankuai.meituan/.WMOrderDetailActivity'


def dist(gestures):
    """Finger travel a swipe_dump was asked for: the sum of its chunk heights."""
    return round(sum(g[1] - g[3] for g in gestures))


def script(screens):
    """swipe_dump hands back the next scripted screen and remembers how far the finger went."""
    q = list(screens)

    def fake(gestures, tag='det', **kw):
        CALLS['swipes'].append(dist(gestures))
        return ACT, (q.pop(0) if q else screens[-1])
    mt.swipe_dump = fake
    mt.tap_dump = lambda *a, **k: (ACT, screens[0])


def read(first, screens, expected=None):
    CALLS.update(swipes=[], logs=[])
    script(screens)
    return scrape.scrape_detail(ACT, first, expected=expected), list(CALLS['swipes'])


# --- 1: the drag shrinks to a creep once the read is inside 订单信息 ---
d, drags = read(ROWS, [ADDR, INFO])
print('case1 drags=%s info=%s' % (drags, sorted(k for k in (d or {}).get('info', {}))))
assert d and drags == [1750, 700], 'the ladder is not 1750 above the block / 700 inside it: %s' % drags
assert d['info'].get('下单时间') and d['info'].get('订单号码'), 'the info block was still skipped'
assert len(d['items']) == 2, 'the product rows were lost: %s' % d['items']

# --- 2: a page that draws late is not an empty order ---
d, drags = read(BLANK, [BLANK, BLANK, ROWS, ADDR, INFO], expected=2)
print('case2 drags=%s items=%d info=%s' % (drags, len((d or {}).get('items') or []),
                                           sorted((d or {}).get('info', {}))))
assert d and len(d['items']) == 2, 'the read gave up on a blank screen instead of waiting for it'
assert d['info'].get('下单时间'), 'a late-rendering page never reached 订单信息'
assert len(drags) >= 4, 'it broke at the first two identical screens again: %s' % drags

# --- 3: a page that never draws is still bounded ---
d, drags = read(BLANK, [BLANK] * 30, expected=1)
print('case3 dumps=%d items=%d' % (len(drags), len((d or {}).get('items') or [])))
assert len(drags) <= 9, 'a dead detail burned %d dumps' % len(drags)

print('\nDETAIL READ OK')

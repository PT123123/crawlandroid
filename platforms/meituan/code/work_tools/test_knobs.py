"""The console's live-tunable layer, offline: no adb, no device, nothing written to data/work/.

What has to be proven is that a file edit mid-run changes what the very next step does -- the speed
ladder, the pause, the stop -- because that is the whole reason the console writes a file instead of
taking an argument at launch.
"""
import io, json, os, re, sys, threading, time
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
os.environ.setdefault('MT_ADB_SERIAL', '')
import mt                                          # noqa: E402
import scrape                                      # noqa: E402
# Keep timeline output isolated along with the other mocked I/O.
scrape.event = lambda *args, **kwargs: None

mt.W, mt.H = 1080, 2460
scrape.set_bands()
scrape.KNOBS = os.path.join(HERE, 'knobs.unit.json')
scrape.RUN_STATE = os.path.join(HERE, 'knobs.unit.state.json')
scrape.STATUS = os.path.join(HERE, 'knobs.unit.status.txt')
LOGS = []
scrape.log = lambda m: LOGS.append(str(m))         # a unit run must not touch data/work/progress.log

C = lambda d: {'sig': 's%s|%s' % (d, d), 'order': True, 'tg': False, 'shop': '店%s' % d,
               'list_time': '下单时间：%s 12:00' % d, 'total': 10.0, 'count_txt': '',
               'price_y': 500, 'tap': (500, 500)}


def silence(fn, *a, **kw):
    with redirect_stdout(io.StringIO()):
        return fn(*a, **kw)


def reset(**knobs):
    """Put CTL back to scrape's defaults, then apply the knobs this case cares about."""
    scrape.CTL.clear()
    scrape.CTL.update(scrape.KNOB_DEFAULTS)
    scrape.CTL.update(**knobs)
    for k, (g, _, _) in scrape.KNOB_GLOBAL.items():
        setattr(scrape, g, scrape.CTL[k])
    scrape.CTL_STATE['mtime'] = os.path.getmtime(scrape.KNOBS) if os.path.exists(scrape.KNOBS) else 0.0


def write_knobs(**knobs):
    with open(scrape.KNOBS, 'w', encoding='utf-8') as f:
        json.dump(knobs, f)
    os.utime(scrape.KNOBS, (time.time() + 2, time.time() + 2))     # beat the 1s mtime granularity


# ---------------------------------------------------------------- 1. file -> globals, clamped
reset()
write_knobs(ff_chunks=4, ff_runs=3, bottom_stalls=2, beat=5, det_drag_info=99999, until='2025-1-1')
assert silence(scrape.read_knobs) is True, 'a new knobs.json must be picked up'
assert scrape.FF_CHUNKS == 4 and scrape.FF_RUNS == 3 and scrape.BOTTOM_STALLS == 2, \
    'the fast-forward globals did not move: %s %s %s' % (scrape.FF_CHUNKS, scrape.FF_RUNS, scrape.BOTTOM_STALLS)
assert scrape.CTL['det_drag_info'] == 2400, 'out-of-range drag must clamp, not pass through'
assert scrape.CTL['until'] == '', 'a malformed date must be dropped, not half-parsed'
assert scrape.clamp('until', '2025-13-99') == '', 'an impossible date is deeper than the list bottom'
assert scrape.clamp('until', '2025-9-3') == '', 'the comparison is a string, so it has to stay padded'
assert scrape.clamp('until', '2025-09-03') == '2025-09-03'
assert scrape.RUN['secs'] == 5, 'the heartbeat interval is a knob too'
assert silence(scrape.read_knobs) is False, 'an unchanged file must not re-apply (or spam the log)'

# a corrupt file is the console's problem, not the sweep's
with open(scrape.KNOBS, 'w', encoding='utf-8') as f:
    f.write('{"ff_chunks": ')
scrape.CTL_STATE['mtime'] = 0.0
assert silence(scrape.read_knobs) is False and scrape.FF_CHUNKS == 4, 'half-written json must be ignored'

# ---------------------------------------------------------------- 2. the ladder follows the knob
SCREENS = [[C('2026-08-%02d' % d) for d in range(20, 26)],
           [C('2026-08-%02d' % d) for d in range(14, 20)],
           [C('2026-08-%02d' % d) for d in range(8, 14)],
           [C('2026-07-%02d' % d) for d in range(25, 32)]]
DRAGS = []


def fake_screen(tag='list', pre='', pat='', tries=10, poll=0.12, settle=0.0):
    """Record the finger travel each step asked for, and hand back the next scripted screen."""
    px = sum(int(y1) - int(y2) for _, y1, _, y2, _ in
             re.findall(r'input swipe (\d+) (\d+) (\d+) (\d+) (\d+)', pre or ''))
    DRAGS.append(px)
    scrape.__dict__['_i'][0] += 1
    i = scrape.__dict__['_i'][0]
    ns = SCREENS[min(i, len(SCREENS) - 1)]
    return 'com.sankuai.meituan/.MSCActivity', ns


scrape.__dict__['_i'] = [0]
scrape.orders = lambda cs: [c for c in cs if c.get('order')]
scrape.parse_cards = lambda ns: list(ns)
orig_screen, orig_awake, orig_focus = scrape.screen, scrape.awake, scrape.mt.focus
scrape.awake = lambda: True
scrape.mt.focus = lambda: 'com.sankuai.meituan/.MSCActivity'
scrape.screen = fake_screen


def run_ff(target, **knobs):
    reset(**knobs)
    DRAGS.clear()
    scrape.__dict__['_i'][0] = -1
    with redirect_stdout(io.StringIO()):
        reached, ns, oldest = scrape.fast_forward(target, limit=4, ns=[C('2026-08-20')], fresh=True)
    return reached, oldest, list(DRAGS)


_, _, wide = run_ff('2025-01-01', ff_chunks=3, ff_runs=2)
_, _, soft = run_ff('2025-01-01', ff_chunks=2, ff_runs=1)
assert wide and soft, 'both arms must walk: %s %s' % (wide, soft)
# one chunk is 0.18*H = 443px here: chunks=3 runs=2 is six of them in one adb call, 2x1 is two
assert max(wide) >= 6 * 0.17 * mt.H, 'ff_chunks=3 ff_runs=2 should drag ~6 chunks: %s' % (wide,)
assert 2 * 0.16 * mt.H <= max(soft) <= 3 * 0.18 * mt.H, 'ff_chunks=2 ff_runs=1 should drag 2 chunks: %s' % (soft,)
assert max(wide) > 2 * max(soft), 'the ladder did not widen with the knobs: %s vs %s' % (wide, soft)
print('ff drags with chunks=3 runs=2:', wide)
print('ff drags with chunks=2 runs=1:', soft)

# ---------------------------------------------------------------- 3. pause holds, stop winds down
reset(pause=True)
start = time.time()
threading.Timer(1.2, lambda: scrape.CTL.update(pause=False)).start()
assert silence(scrape.gate, '列表第 1 屏') is False, 'pause must not read as stop'
assert 1.0 < time.time() - start < 8, 'gate should wait for the pause to clear, not spin or hang'

reset(stop=True)
assert silence(scrape.gate, '列表第 1 屏') is True, 'stop must reach the caller at the step boundary'
reached, oldest, drags = run_ff('2025-01-01', stop=True)
# fresh=True clears POS['window'] before the first read, so a stop at step zero honestly claims no
# depth -- and it must not have paid a single dump to get there.
assert reached is False and oldest == '' and drags == [], \
    'a stopped fast-forward must report nothing it did not read: %s %s %s' % (reached, oldest, drags)

# ---------------------------------------------------------------- 4. scrape writes its truth back
reset(beat=11, ff_chunks=2)
silence(scrape.write_knobs)
back = json.load(open(scrape.KNOBS, encoding='utf-8'))
assert back['beat'] == 11 and back['ff_chunks'] == 2, 'the console opens on the run\'s real values'
assert set(back) >= set(scrape.KNOB_DEFAULTS), 'a knob the page cannot see would be invisible to tune'

# ---------------------------------------------------------------- 5. state file feeds the page
reset()
scrape.RUN.update(phase='详情第 2 屏 某店 | 商品 3/4', t0=time.time() - 120, got=7, screens=31)
scrape.POS.update(date='2025-11-01', window='2026-01-05')
silence(scrape.write_dash)
st = json.load(open(scrape.RUN_STATE, encoding='utf-8'))
assert st['pid'] == os.getpid() and st['phase'].startswith('详情第 2 屏'), st.get('phase')
assert st['run']['got'] == 7 and st['pos']['window'] == '2026-01-05'
assert '还差' in st['progress'] or '目标' in st['progress'], st['progress']
assert 'age' not in st, 'age is the console\'s job; the sweep only stamps ts'

# ---------------------------------------------------------------- 6. the picker says who drives next
scrape.DEVICE = os.path.join(HERE, 'device.unit.txt')
mt.SERIAL = ''
mt.devices = lambda: ['PHONE', 'PAD']
mt.resolve = lambda: 'PHONE'                     # auto = the phone, never silently the pad
mt.set_device = lambda s: setattr(mt, 'SERIAL', s)
mt.is_tablet = lambda s: s == 'PAD'
scrape.set_bands = lambda: None


def pick(serial='', env=None):
    """Which machine pick_device lands on, and whether the file it read was honoured."""
    if env is None:
        os.environ.pop('MT_ADB_SERIAL', None)
    else:
        os.environ['MT_ADB_SERIAL'] = env
    mt.SERIAL = ''
    LOGS.clear()
    with open(scrape.DEVICE, 'w', encoding='utf-8') as f:
        f.write(serial)
    silence(scrape.pick_device)
    return mt.SERIAL, ' '.join(LOGS)


assert pick('')[0] == 'PHONE', 'no preference must auto-pick the phone, not the first adb line'
assert pick('PAD')[0] == 'PAD', 'the console picker has to reach the sweep, or the page lies'
assert pick('PAD', env='PHONE')[0] == 'PHONE', '$MT_ADB_SERIAL is the louder voice'
gone, msg = pick('GONEONE')
assert gone == 'PHONE' and '不在 adb' in msg, 'a pad that was unplugged falls back with a word, not a crash'

for p in (scrape.KNOBS, scrape.RUN_STATE, scrape.STATUS, scrape.DEVICE):
    if os.path.exists(p):
        os.remove(p)
print('\nKNOBS OK')

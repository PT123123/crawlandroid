"""One adb call per screen: the sweep pays ~250ms for every spawn and one 9-19s uiautomator dump
per screen, so waiting happens on the device, not in Python round trips."""
import os, re, subprocess, threading, time, xml.etree.ElementTree as ET

ENV = dict(os.environ, MSYS2_ARG_CONV_EXCL='*')
WORK = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'data', 'work')
PKG = 'com.sankuai.meituan'
LIST_ACT = 'MSCActivity'
DETAIL_ACT = 'WMOrderDetailActivity'
REMOTE_XML = '/sdcard/u.xml'
F_MARK = '###FOCUS###'
X_MARK = '###XML###'

SERIAL = ''
W = H = 0


def text(b):
    """adb hands shell stdout back with CRLF line endings; the XML is not ASCII."""
    return b.decode('utf-8', 'replace').replace('\r\n', '\n').replace('\r', '')


def run_adb(args):
    p = subprocess.run(['adb'] + list(args), env=ENV, capture_output=True)
    return text(p.stdout)


def call(*args):
    return run_adb(list(args))


def adb(*args, shell=False):
    return run_adb(['-s', SERIAL] + (['shell'] + list(args) if shell else list(args)))


def at(serial, script):
    """Run a shell script on one specific device, before SERIAL is settled."""
    return run_adb(['-s', serial, 'shell', script])


def run(script):
    return adb('shell', script)


def devices():
    out = []
    for line in call('devices').split('\n')[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == 'device':
            out.append(parts[0])
    return out


def screen_size(serial=None):
    out = adb('wm', 'size', shell=True) if serial is None else at(serial, 'wm size')
    m = re.findall(r'(\d+)x(\d+)', out)
    w, h = (int(m[-1][0]), int(m[-1][1])) if m else (1080, 2400)
    return (w, h) if h > w else (h, w)


def is_tablet(serial):
    """Meituan orders live on the phone: a pad logs in too but its history is a different,
    much shorter list, so never pick one silently."""
    char = at(serial, 'getprop ro.build.characteristics').strip().lower()
    if char and char != 'nosuffix':
        return 'tablet' in char or 'tv' in char
    return min(screen_size(serial)) >= 1200


def has_app(serial):
    return bool(at(serial, f'pm list packages {PKG}').strip())


def resolve():
    """$MT_ADB_SERIAL wins; otherwise the phone that carries the Meituan login."""
    devs = devices()
    if not devs:
        return ''
    want = os.environ.get('MT_ADB_SERIAL', '').strip()
    if want:
        if want in devs:
            return want
        print(f'MT_ADB_SERIAL={want} is not connected; using {devs[0]}', flush=True)
        return devs[0]
    pool = [d for d in devs if has_app(d)] or devs
    phones = [d for d in pool if not is_tablet(d)]
    if not phones and len(devs) > 1:
        print(f'warning: no phone among {devs}; a tablet list is not the full order history',
              flush=True)
    return (phones or pool)[0]


def set_device(serial):
    global SERIAL, W, H
    SERIAL = serial
    W, H = screen_size()
    return SERIAL


def init():
    serial = resolve()
    if serial:
        set_device(serial)
    return serial


SERIAL = init()


def compile_script(parts):
    """Parts arrive with their own trailing semicolons; '; '.join would emit '; ;', which this
    shell rejects outright, so every part is trimmed before it is strung together."""
    return '; '.join(p.strip().strip(';').strip() for p in parts if p.strip().strip(';').strip())


def sh_wait_focus(pat, tries, poll):
    """Poll the focused window on the device: one grep costs ~18ms there, an adb call ~200ms here."""
    return ('i=0; f=""; while [ $i -lt %d ]; do f=$(dumpsys window | grep -m1 mCurrentFocus); '
            'case "$f" in %s) break;; esac; i=$((i+1)); sleep %g; done' % (tries, pat, poll))


def sh_wait_change(tries, poll):
    """Wait for the focused window identity to change. 拼好饭 opens its detail inside the very
    MSCActivity the list uses, so an activity glob cannot tell 'landed' from 'still on the list';
    the window token differs even when the activity name does not."""
    return ('i=0; while [ $i -lt %d ]; do f=$(dumpsys window | grep -m1 mCurrentFocus); '
            '[ -n "$f" ] && [ "$f" != "$FOC0" ] && break; i=$((i+1)); sleep %g; done'
            % (tries, poll))


SH_DUMP = ('rm -f %s; i=0; while [ $i -lt 3 ]; do uiautomator dump %s >/dev/null 2>&1; '
           's=$(wc -c <%s 2>/dev/null); case "$s" in ""|*[!0-9]*) s=0;; esac; '
           '[ $s -gt 3000 ] && break; i=$((i+1)); sleep 0.4; done' % (REMOTE_XML, REMOTE_XML, REMOTE_XML))

#: The markers are quoted: an unquoted # opens a shell comment and eats the rest of the script.
SH_TAIL = "echo '%s'; dumpsys window | grep -m1 mCurrentFocus; echo '%s'; cat %s" % (F_MARK, X_MARK, REMOTE_XML)

#: Snapshot taken before the action so sh_wait_change has something to compare against.
FOC_SNAP = 'FOC0=$(dumpsys window | grep -m1 mCurrentFocus)'

FOCUS_RE = re.compile(r'mCurrentFocus=Window\{[0-9a-f]+ u\d (\S+?)[}\s]')

#: Wall time and tree size of every adb call. The cost is not a constant: the same 87KB tree has
#: been read in 6.4s and, an hour of continuous dumping later, in 19s. Without a stopwatch inside
#: the run that drift is invisible and any speed work aims at the wrong number.
STATS = {}
STEPS = []
LAST = None
#: scrape.py installs its log() here; mt must not import scrape.
TRACE = None
#: Fired with (tag, pre) *before* the adb call, not after. A dump prints nothing while it runs, so
#: without a pre-call line each 10-33s step reads as a freeze -- which is how a 45-minute walk back
#: to the resume point used to look like a hang.
BEFORE = None
#: Fired with (tag, act, xml) once the tree is back in hand: the 'this is what I actually got' half
#: of the same story. BEFORE can only say what was attempted; a run is only readable if the attempt
#: and its result are both on the record.
AFTER = None
#: Fired with (tag, elapsed_secs) *while* the call is still running. A dump blocks for 10-33s and
#: prints nothing in the meantime, which is indistinguishable from a hang at the terminal -- this is
#: the heartbeat that turns that silence into a growing number.
DURING = None
#: Seconds between DURING lines. Five is short enough that a slow dump reports itself twice, and long
#: enough that a normal one (~4s) never costs a line at all.
BEAT = 5.0


def note(tag, secs, nbytes):
    global LAST
    LAST = {'tag': tag, 'secs': secs, 'bytes': nbytes}
    STEPS.append(LAST)
    s = STATS.setdefault(tag, {'n': 0, 'secs': 0.0, 'fast': secs, 'slow': secs, 'bytes': 0})
    s['n'] += 1
    s['secs'] += secs
    s['bytes'] += nbytes
    s['fast'], s['slow'] = min(s['fast'], secs), max(s['slow'], secs)
    if TRACE:
        TRACE('    adb %.1fs %dKB %s' % (secs, nbytes / 1024, tag))


def reset_steps():
    """Start a fresh window so the next breakdown covers one order instead of the whole run."""
    del STEPS[:]


def cost_line():
    """The adb call that just finished, for the log line that reports its result."""
    if not LAST:
        return 'adb -'
    return 'adb %.1fs %dKB %s' % (LAST['secs'], LAST['bytes'] / 1024, LAST['tag'])


def breakdown():
    """adb calls made since reset_steps(), heaviest first: 'det 5x 51.9s | chk 1x 10.1s'."""
    agg = {}
    for st in STEPS:
        a = agg.setdefault(st['tag'], [0, 0.0, 0])
        a[0] += 1
        a[1] += st['secs']
        a[2] += st['bytes']
    return ' | '.join('%s %dx %.1fs %dKB' % (t, n, secs, b / max(n, 1) / 1024)
                      for t, (n, secs, b) in sorted(agg.items(), key=lambda kv: -kv[1][1]))


def stats_line():
    """Cumulative per-tag cost, with the fastest and slowest call: that range is the drift."""
    return ' | '.join(
        '%s %dx avg %.1fs (%.1f-%.1f) %dKB' % (t, s['n'], s['secs'] / s['n'], s['fast'],
                                               s['slow'], s['bytes'] / s['n'] / 1024)
        for t, s in sorted(STATS.items(), key=lambda kv: -kv[1]['secs']))


def tag_stats(tag):
    """What this kind of call has cost so far, for the line printed just before the next one: '12x
    均 14.2s（6.4~33.0s）'. A wait with no expected value attached cannot be judged as slow."""
    s = STATS.get(tag)
    if not s or not s['n']:
        return ''
    return '%dx 均 %.1fs（%.1f~%.1fs，%dKB）' % (s['n'], s['secs'] / s['n'], s['fast'], s['slow'],
                                               s['bytes'] / s['n'] / 1024)


def _beat_loop(tag, t0, stop):
    """Started per adb call; dies with the call. Never touches the device -- an announcement that
    cost a dump would be paying for the very wait it is narrating."""
    while not stop.wait(BEAT):
        if DURING:
            DURING(tag, time.time() - t0)


def grab(tag='cur', pre='', pat='', tries=20, poll=0.15, settle=0.0, change=False, snap=True):
    """Action -> wait on the phone -> dump, in a single adb call.

    pre runs first (taps/swipes), pat is a shell glob for the activity we want to land on,
    change waits instead for the focused window to differ from what it was before pre ran,
    and the dump retries while the tree is not ready. Returns (activity, xml); the xml is also
    saved as data/work/<tag>.xml so a bad parse can be replayed without the device.

    snap=False leaves the built-in snapshot out, for a caller whose pre takes FOC0 itself: a
    gesture that only clears the way (the BACK of a merged return-and-tap) is not the landing.
    """
    parts = []
    if change and snap:
        parts.append(FOC_SNAP)
    if pre:
        parts.append(pre)
    if change:
        parts.append(sh_wait_change(tries, poll))
    elif pat:
        parts.append(sh_wait_focus(pat, tries, poll))
    if settle:
        parts.append('sleep %g' % settle)
    parts.append(SH_DUMP)
    parts.append(SH_TAIL)
    if BEFORE:
        BEFORE(tag, pre)
    stop = threading.Event()
    t = time.time()
    if DURING:
        threading.Thread(target=_beat_loop, args=(tag, t, stop), daemon=True).start()
    out = run(compile_script(parts))
    stop.set()
    act, xml = '', ''
    if F_MARK in out and X_MARK in out:
        head, xml = out.split(X_MARK, 1)
        act = FOCUS_RE.search(head.split(F_MARK, 1)[1]).group(1) if FOCUS_RE.search(head) else ''
        xml = xml.strip()
        if xml:
            with open(os.path.join(WORK, tag + '.xml'), 'w', encoding='utf-8') as f:
                f.write(xml)
    note(tag, time.time() - t, len(xml.encode('utf-8', 'replace')))
    if AFTER:
        AFTER(tag, act, xml)
    return act, xml


def dump(tag='cur'):
    """Legacy path-returning dump, kept for the hand-driven probe scripts."""
    act, xml = grab(tag)
    p = os.path.join(WORK, tag + '.xml')
    if xml:
        return p
    adb('shell', 'uiautomator', 'dump', REMOTE_XML)
    adb('pull', REMOTE_XML, p)
    return p


def tap(x, y):
    adb('input', 'tap', str(int(x)), str(int(y)), shell=True)


def tap_dump(x, y, tag='cur', **kw):
    return grab(tag, pre='input tap %d %d; ' % (int(x), int(y)), **kw)


def swipe(x1, y1, x2, y2, ms=400):
    adb('input', 'swipe', *[str(int(v)) for v in (x1, y1, x2, y2, ms)], shell=True)


def swipes(gestures):
    """ gestures: [(x1, y1, x2, y2, ms), ...] chained on-device, one spawn for the whole scroll."""
    return '; '.join('input swipe %d %d %d %d %d' % tuple(int(v) for v in g) for g in gestures) + '; '


def swipe_dump(gestures, tag='cur', **kw):
    return grab(tag, pre=swipes(gestures), **kw)


def keyevent(code):
    adb('input', 'keyevent', str(code), shell=True)


def key_dump(code, tag='cur', **kw):
    return grab(tag, pre='input keyevent %d; ' % int(code), **kw)


def focus():
    out = run('dumpsys window | grep -m1 mCurrentFocus')
    m = FOCUS_RE.search(out)
    return m.group(1) if m else ''


#: The real power state, read on the device: one ~200ms adb call and no dump at all. 'A dump came
#: back empty' is NOT an answer -- a repaint, a flaky uiautomator run and a mid-fling frame all read
#: as empty while the screen is plainly lit. Android 9+ prints mWakefulness; older builds only have
#: the legacy Display Power line, so that is tried second (and only then, so the modern path stays
#: one call).
WAKE_RE = re.compile(r'mWakefulness=(\w+)')
DP_RE = re.compile(r'Display Power: state=(\w+)')


def screen_on():
    """True while the display is genuinely lit: authoritative, unlike guessing from a dump.

    An inconclusive answer counts as lit -- the cost of a missed real wake is one blank retry, while
    the cost of a false 'dark' is an unlock swipe across a live list."""
    m = WAKE_RE.search(run('dumpsys power | grep -m1 mWakefulness'))
    if m:
        return m.group(1).lower() not in ('asleep', 'dozing')
    m = DP_RE.search(run('dumpsys power | grep -m1 "Display Power"'))
    if m:
        return m.group(1).upper() == 'ON'
    return True


def keyguard_up():
    """Only the lock screen needs the unlock swipe -- and that swipe is a ~0.5 screen drag."""
    return 'Keyguard' in focus()


def wake():
    """Light a blanked screen back up, and clear the lock slide only if there really is one.

    The swipe is deliberately conditional: it is a half-screen drag, so firing it at a lit list
    throws the scroll position away and its fling makes the very next dump come back empty -- which
    is exactly what used to chain one bogus wake into the next. A dozing screen needs the WAKEUP
    key and nothing more."""
    run('input keyevent 224; sleep 0.8')
    if not keyguard_up():
        return
    run('input swipe %d %d %d %d 300' % (W / 2.0, H * 0.82, W / 2.0, H * 0.3))
    time.sleep(0.6)


def nodes_of(xml):
    """Parse a hierarchy string; junk from a failed dump reads as an empty screen."""
    i = xml.find('<hierarchy')
    if i < 0:
        return []
    try:
        root = ET.fromstring(xml[i:])
    except ET.ParseError:
        return []
    out = []
    for n in root.iter():
        t = (n.attrib.get('text') or '').strip()
        d = (n.attrib.get('content-desc') or '').strip()
        if not t and not d:
            continue
        x1, y1, x2, y2 = rect(n)
        if x2 <= x1 or y2 <= y1:
            continue
        out.append({'text': t or d, 'x1': x1, 'y1': y1, 'x2': x2, 'y2': y2,
                    'rid': n.attrib.get('resource-id', ''), 'cls': n.attrib.get('class', ''),
                    'clickable': n.attrib.get('clickable') == 'true'})
    return out


def rect(node):
    return tuple(int(x) for x in re.findall(r'\d+', node.attrib.get('bounds', '[0,0][0,0]')))


def nodes(path):
    return nodes_of(open(path, encoding='utf-8').read())


def wait_act(needle, tries=12, sleep=0.4):
    for _ in range(tries):
        if needle in focus():
            return True
        time.sleep(sleep)
    return needle in focus()


def num(s):
    return float(s.replace(',', '').replace('¥', '').replace('￥', ''))


def price_from(yen, parts):
    """yen: the '¥' node; parts: ordered digit nodes on the same row."""
    txt = ''.join(p['text'] for p in parts)
    m = re.search(r'(\d[\d,]*(?:\.\d+)?)', txt)
    return float(m.group(1).replace(',', '')) if m else None

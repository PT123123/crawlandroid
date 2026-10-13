import subprocess, sys, os, time, hashlib

WORK = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'data', 'work')
ENV = dict(os.environ, MSYS2_ARG_CONV_EXCL='*')

def adb(*args):
    return subprocess.run(['adb', *args], env=ENV, capture_output=True, text=True,
                          encoding='utf-8', errors='replace').stdout

def dump(tag):
    adb('shell', 'uiautomator', 'dump', '--compressed', '/sdcard/u.xml')
    out = os.path.join(WORK, tag + '.xml')
    adb('pull', '/sdcard/u.xml', out)
    return out

def tap(x, y):
    adb('shell', 'input', 'tap', str(x), str(y))

def swipe(x1, y1, x2, y2, ms=350):
    adb('shell', 'input', 'swipe', str(x1), str(y1), str(x2), str(y2), str(ms))

def back():
    adb('shell', 'input', 'keycode', '4')

if __name__ == '__main__':
    cmd = sys.argv[1]
    if cmd == 'tap':
        tap(int(sys.argv[2]), int(sys.argv[3])); time.sleep(float(sys.argv[4]) if len(sys.argv) > 4 else 2.0)
    elif cmd == 'swipe':
        a = list(map(int, sys.argv[2:6])); swipe(*a, int(sys.argv[6]) if len(sys.argv) > 6 else 350)
        time.sleep(1.2)
    elif cmd == 'back':
        back(); time.sleep(1.5)
    if len(sys.argv) > 1 and cmd in ('tap', 'swipe', 'back'):
        dump(sys.argv[-1] if sys.argv[-1].isalpha() else 'after')

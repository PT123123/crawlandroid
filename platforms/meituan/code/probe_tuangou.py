import os, re, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mt, scrape

MARK = sys.argv[1] if len(sys.argv) > 1 else '有效期'
SCREENS = int(sys.argv[2]) if len(sys.argv) > 2 else 3

ns = mt.nodes(mt.dump('tp_list'))
hit = next((n for n in ns if MARK in n['text']), None)
if not hit:
    print(f'marker {MARK!r} not on screen')
    sys.exit(1)
row = [n for n in ns if abs(n['y1'] - hit['y1']) < 60 and n['x1'] > 1100]
print('marker', hit['text'], 'row', [(n['text'], n['x1'], n['y1']) for n in row])
yen = next((n for n in row if n['text'] == '¥'), None)
if not yen:
    sys.exit(1)
x = (yen['x1'] + max(n['x2'] for n in row)) // 2
mt.tap(x, (yen['y1'] + yen['y2']) // 2)
time.sleep(1.8)
print('focus', mt.focus())
for step in range(SCREENS):
    print(f'--- screen {step} ---')
    for n in mt.nodes(mt.dump(f'tg{step}')):
        print(f"  y{n['y1']:5} x{n['x1']:5} {n['text'][:80]!r}")
    if step + 1 < SCREENS:
        scrape.scroll(900)

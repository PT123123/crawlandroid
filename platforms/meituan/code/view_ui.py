import re, sys, xml.etree.ElementTree as ET

def bounds(a):
    m = re.findall(r'\d+', a)
    return tuple(int(x) for x in m[:2]), tuple(int(x) for x in m[2:])

def walk(n, d=0, out=None):
    if out is None: out = []
    t = n.attrib
    txt = (t.get('text') or '').strip()
    cd = (t.get('content-desc') or '').strip()
    if txt or cd or t.get('clickable') == 'true':
        (x, y), (x2, y2) = bounds(t.get('bounds', '[0,0][0,0]'))
        out.append((d, t.get('class'), t.get('resource-id'), t.get('clickable'),
                    txt[:80] or cd[:80], x, y, x2, y2))
    for c in n:
        walk(c, d + 1, out)
    return out

root = ET.parse(sys.argv[1]).getroot()
for d, cls, rid, clk, label, x, y, x2, y2 in walk(root):
    print(f"{'  '*d}{'C' if clk=='true' else ' '} [{x},{y}][{x2},{y2}] {cls.split('.')[-1]:<12} {rid or '-':<30} {label!r}")

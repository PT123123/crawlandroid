"""把 .recon-pdd 的 uiautomator dump 转成设备端同款的扁平节点 JSON 夹具。

设备落盘只留 i/p/c/r/b/t/d/k/s 九个字段，夹具也照这个形状存，
离线回归才能真的打在解析器上，而不是打在另一种格式上。
"""
import json
import os
import re
import sys
import xml.etree.ElementTree as ET

BOUNDS_RE = re.compile(r'-?\d+')


def flatten(xml_path):
    root = ET.parse(xml_path).getroot()
    nodes = []

    def walk(element, parent):
        if len(nodes) >= 1200:
            return
        index = len(nodes)
        attrs = element.attrib
        bounds = attrs.get('bounds', '[0,0][0,0]')
        numbers = BOUNDS_RE.findall(bounds)
        while len(numbers) < 4:
            numbers.append('0')
        nodes.append({
            'i': index,
            'p': parent,
            'c': attrs.get('class', ''),
            'r': attrs.get('resource-id', '').split('/')[-1],
            'b': ','.join(numbers[:4]),
            't': attrs.get('text', ''),
            'd': attrs.get('content-desc', ''),
            'k': attrs.get('clickable') == 'true',
            's': attrs.get('scrollable') == 'true',
        })
        for child in list(element):
            walk(child, index)

    walk(root, -1)
    return nodes


def record(xml_path, page, keyword='', card_key='', size='1600x2560'):
    return {
        'screen_id': f'fixture-{os.path.splitext(os.path.basename(xml_path))[0]}',
        'ts': '2026-11-04 00:00:00',
        'page': page,
        'keyword': keyword,
        'entry_text': keyword,
        'card_key': card_key,
        'detail_screen': 1,
        'mode': 'full',
        'screen': {'package': 'com.xunmeng.pinduoduo', 'activity': 'MainFrameActivity',
                   'size': size, 'nodes': flatten(xml_path)},
    }


def build(recon_dir, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    fixtures = {
        'detail_d0.json': record(os.path.join(recon_dir, 'd0.xml'), 'detail', '充电宝', 'cp13'),
        'list_pdd.json': record(os.path.join(recon_dir, 'pdd_list.xml'), 'list', '充电宝'),
        'entry_e1.json': record(os.path.join(recon_dir, 'e1.xml'), 'entry', '充电宝'),
        'suggest_s1.json': record(os.path.join(recon_dir, 's1.xml'), 'suggest', '充电宝'),
    }
    for name, payload in fixtures.items():
        with open(os.path.join(out_dir, name), 'w', encoding='utf-8') as handle:
            json.dump(payload, handle, ensure_ascii=False)
        print(f'{name}: {len(payload["screen"]["nodes"])} 节点')
    return fixtures


if __name__ == '__main__':
    here = os.path.dirname(os.path.abspath(__file__))
    recon = sys.argv[1] if len(sys.argv) > 1 else os.path.abspath(
        os.path.join(here, '..', '..', '..', '.recon-pdd'))
    build(recon, os.path.join(here, 'fixtures'))

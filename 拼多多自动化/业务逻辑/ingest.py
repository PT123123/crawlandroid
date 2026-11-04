"""手机暂存 → 电脑 data/raw，按 screen_id 幂等合并。

设备只追加、不回收，所以每轮都要重拉整个目录；这里靠 screen_id 去重，
重复行只计数不重写。坏行单独进 _rejects.jsonl，不悄悄丢掉。
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from adb_bridge import Bridge  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.abspath(os.path.join(HERE, '..', 'data', 'raw'))


def load_keys(path, key_fields):
    seen = set()
    if not os.path.exists(path):
        return seen
    with open(path, encoding='utf-8') as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            if key_fields is None:
                seen.add(line)
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            seen.add(tuple(str(record.get(field, '')) for field in key_fields))
    return seen


def row_key(line, key_fields):
    """key_fields=None 时按整行文本去重：只折叠真正一模一样的两行。"""
    if key_fields is None:
        return line
    try:
        record = json.loads(line)
    except json.JSONDecodeError:
        return None
    return tuple(str(record.get(field, '')) for field in key_fields)


def merge(local_path, incoming_path, key_fields):
    """把 incoming 里没见过的行追加到 local；返回 (新增, 重复, 坏行)。"""
    os.makedirs(os.path.dirname(local_path), exist_ok=True)
    seen = load_keys(local_path, key_fields)
    added = duplicated = rejected = 0
    with open(incoming_path, encoding='utf-8') as source:
        lines = source.readlines()
    pending = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            json.loads(stripped)
        except json.JSONDecodeError:
            pending.append(('__rejects__', json.dumps(
                {'reason': 'bad_json', 'raw': stripped[:400]}, ensure_ascii=False)))
            rejected += 1
            continue
        key = row_key(stripped, key_fields)
        if key in seen:
            duplicated += 1
            continue
        seen.add(key)
        pending.append((os.path.basename(local_path), stripped))
        added += 1
    for name, payload in pending:
        target = os.path.join(os.path.dirname(local_path), name) if name == '__rejects__' else local_path
        with open(target, 'a', encoding='utf-8') as handle:
            handle.write(payload + '\n')
    return added, duplicated, rejected


def target_for(name):
    """设备文件名 → data/raw 里的落点（和目录约定一致，不另造 session 层）。

    事件流没有主键，按整行去重：同一秒里两条 card_seen 是不同商品，
    之前按 (ts,type,keyword) 折叠会把真数据当重复丢掉。
    """
    if name.startswith('screens_'):
        return os.path.join(RAW, 'screens', name), ['screen_id']
    if name.startswith('events_'):
        return os.path.join(RAW, 'events', name), None
    if name == 'keywords.jsonl':
        return os.path.join(RAW, 'keywords', 'keywords.jsonl'), ['ts', 'keyword', 'status']
    return os.path.join(RAW, 'meta', name), None


def run(serial, local_port, only=None):
    bridge = Bridge(serial, local_port)
    names = bridge.list_files()
    if not names:
        print('设备暂存目录为空或还没装好 App（adb shell ls 没有输出）')
        return 1
    staging = os.path.join(RAW, '_staging')
    os.makedirs(staging, exist_ok=True)
    total_added = 0
    for name in names:
        if not (name.endswith('.jsonl') or name in ('config.json', 'state.json', 'crawler.log')):
            continue
        if only and name not in only:
            continue
        target, fields = target_for(name)
        try:
            pulled = bridge.pull(name, staging)
        except RuntimeError as error:
            print(f'!! {error}')
            continue
        if fields is None:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            os.replace(pulled, target)
            print(f'{name} → {os.path.relpath(target, RAW)}')
            continue
        added, duplicated, rejected = merge(target, pulled, fields)
        total_added += added
        print(f'{name} → {os.path.relpath(target, RAW)}：新增 {added}，重复 {duplicated}，坏行 {rejected}')
        os.remove(pulled)
    print(f'合计新增 {total_added} 行；原始数据在 {RAW}')
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', default=os.environ.get('PDD_ADB_SERIAL', ''),
                        help='adb devices 里的平板 ID')
    parser.add_argument('--local-port', type=int, default=18778)
    parser.add_argument('files', nargs='*', help='只拉指定文件名，默认全部')
    args = parser.parse_args()
    raise SystemExit(run(args.serial, args.local_port, args.files or None))


if __name__ == '__main__':
    main()

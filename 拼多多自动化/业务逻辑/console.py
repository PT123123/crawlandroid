"""拼多多自动化的电脑端控制台。

手机只做页面操作和暂存，看数据、改配置、拉取、分析都在这台电脑上：

    py -3 业务逻辑/console.py status --serial ***REMOVED***
    py -3 业务逻辑/console.py start --serial ***REMOVED*** --keyword 充电宝 --max-products 3
    py -3 业务逻辑/console.py pull --serial ***REMOVED***      # 手机暂存 → data/raw
    py -3 业务逻辑/console.py analyze                     # data/raw → data/analysis
    py -3 业务逻辑/console.py store --csv                 # data/raw → pdd.sqlite（规范化存档）+ Excel 用的 CSV

采集期间这条命令只读状态、不碰页面；要人工介入先 stop。
"""
import argparse
import json
import os
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import analyze as analyze_mod  # noqa: E402
import ingest as ingest_mod  # noqa: E402
import store as store_mod  # noqa: E402
from adb_bridge import Bridge, print_json  # noqa: E402

KNOB_FLAGS = {
    'mode': '--mode', 'sort_by': '--sort-by', 'max_products_per_keyword': '--max-products',
    'detail_max_screens': '--detail-screens', 'list_max_screens': '--list-screens',
    'list_scroll_ratio': '--scroll-ratio', 'list_scroll_ms': '--scroll-ms',
    'list_settle_beats': '--list-settle',
    'price_min': '--price-min', 'price_max': '--price-max', 'min_total_sales': '--min-sales',
    'skip_ad': '--skip-ad', 'must_contain': '--must-contain', 'exclude_any': '--exclude-any',
    'expansion_enabled': '--expansion', 'expansion_max_depth': '--expansion-depth',
    'expansion_history': '--expansion-history',
    'expansion_max_per_source': '--expansion-per-source',
    'expansion_max_queue': '--expansion-max-queue',
    'max_runtime_minutes': '--max-minutes', 'poll_interval_ms': '--poll-ms',
    'start_paused': '--start-paused',
}


def build_query(params):
    pairs = [(key, value) for key, value in params.items() if value not in (None, '')]
    return '?' + urllib.parse.urlencode(pairs) if pairs else ''


def gather_knobs(args, extra=None):
    params = {}
    for dest, flag in (
        ('mode', 'mode'), ('sort_by', 'sort_by'), ('max_products', 'max_products_per_keyword'),
        ('detail_screens', 'detail_max_screens'), ('list_screens', 'list_max_screens'),
        ('scroll_ratio', 'list_scroll_ratio'), ('scroll_ms', 'list_scroll_ms'),
        ('list_settle', 'list_settle_beats'),
        ('price_min', 'price_min'), ('price_max', 'price_max'), ('min_sales', 'min_total_sales'),
        ('skip_ad', 'skip_ad'), ('must_contain', 'must_contain'), ('exclude_any', 'exclude_any'),
        ('expansion', 'expansion_enabled'), ('expansion_depth', 'expansion_max_depth'),
        ('expansion_history', 'expansion_history'),
        ('expansion_per_source', 'expansion_max_per_source'),
        ('expansion_max_queue', 'expansion_max_queue'), ('max_minutes', 'max_runtime_minutes'),
        ('poll_ms', 'poll_interval_ms'), ('start_paused', 'start_paused'),
    ):
        value = getattr(args, dest, None)
        if value is None:
            continue
        if isinstance(value, bool):
            value = '1' if value else '0'
        params[flag] = str(value)
    if extra:
        params.update(extra)
    return params


def cmd_simple(bridge, path, label):
    payload = bridge.json_request(path)
    if isinstance(payload, dict) and payload.get('ok') is False:
        print(f'{label}失败：{payload.get("error", payload)}')
        return 1
    print_json(payload)
    return 0


def watch(bridge, interval, pull_every):
    """只看状态、不改页面；每隔 pull_every 轮顺手把暂存数据拉到电脑。"""
    rounds = 0
    while True:
        try:
            state = bridge.json_request('/status')
        except (OSError, RuntimeError) as error:
            print(f'{error}；4 秒后重试', file=sys.stderr, flush=True)
            time.sleep(4)
            continue
        if isinstance(state, dict):
            running = state.get('running')
            print(
                f'[{time.strftime("%H:%M:%S")}] {state.get("phase")}｜运行 {running}｜'
                f'词 {state.get("keywords_done")}/{state.get("keywords_done", 0) + state.get("keywords_pending", 0)}'
                f'｜卡片 {state.get("cards_seen")}（过筛 {state.get("cards_passed_screening")}）'
                f'｜详情 {state.get("details_done")}｜扩展 {state.get("expansion_keywords_found")}'
                f'｜写队列 {state.get("writer_backlog_lines")}',
                flush=True
            )
            if state.get('last_error'):
                print(f'   最近错误：{state["last_error"]}', flush=True)
            if not running and rounds > 0:
                print('采集已停止。', flush=True)
                break
            rounds += 1
            if pull_every and rounds % pull_every == 0:
                ingest_mod.run(bridge.serial, bridge.local_port)
        else:
            print(state, flush=True)
            break
        time.sleep(interval)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=[
        'status', 'start', 'stop', 'pause', 'resume', 'screen', 'log', 'knobs', 'targets',
        'enqueue', 'clear', 'overlay', 'pull', 'analyze', 'store', 'run'
    ])
    parser.add_argument('--serial', default=os.environ.get('PDD_ADB_SERIAL', ''),
                        help='adb devices 里的平板 ID（也读环境变量 PDD_ADB_SERIAL）')
    parser.add_argument('--local-port', type=int, default=18778)
    parser.add_argument('--keyword', default='', help='多个词用 | 分隔')
    parser.add_argument('--parent', default='')
    parser.add_argument('--source', default='manual')
    parser.add_argument('--depth', type=int, default=1)
    parser.add_argument('--force', action='store_true', help='订单采集器也在跑时仍然启动（会抢屏，自担风险）')
    parser.add_argument('--fresh', action='store_true',
                        help='只跑本次 --keyword 给的词，丢掉设备侧记的「已采完」；换一批选品时用')
    parser.add_argument('--reason', default='电脑端停止')
    parser.add_argument('--file', default='', help='targets/enqueue 从文件读，一行一个')
    parser.add_argument('--watch', action='store_true', help='循环打印状态直到采集停止')
    parser.add_argument('--interval', type=float, default=4.0)
    parser.add_argument('--pull-every', type=int, default=6, help='每 N 轮 status 拉一次数据，0=不拉')
    parser.add_argument('--mode', choices=['full', 'expand', 'focus'])
    for flag, dest, cast in [
        ('--sort-by', 'sort_by', str), ('--must-contain', 'must_contain', str),
        ('--exclude-any', 'exclude_any', str),
        ('--max-products', 'max_products', int), ('--detail-screens', 'detail_screens', int),
        ('--list-screens', 'list_screens', int), ('--min-sales', 'min_sales', int),
        ('--scroll-ratio', 'scroll_ratio', float), ('--scroll-ms', 'scroll_ms', int),
        ('--list-settle', 'list_settle', int),
        ('--expansion-depth', 'expansion_depth', int),
        ('--expansion-per-source', 'expansion_per_source', int),
        ('--expansion-max-queue', 'expansion_max_queue', int),
        ('--max-minutes', 'max_minutes', int), ('--poll-ms', 'poll_ms', int),
        ('--price-min', 'price_min', float), ('--price-max', 'price_max', float),
    ]:
        parser.add_argument(flag, dest=dest, type=cast, default=None)
    parser.add_argument('--skip-ad', dest='skip_ad', action='store_true', default=None)
    parser.add_argument('--keep-ad', dest='skip_ad', action='store_false')
    parser.add_argument('--expansion', dest='expansion', action='store_true', default=None)
    parser.add_argument('--no-expansion', dest='expansion', action='store_false')
    # 入口页的「最近搜索/搜索发现」默认不收：那是这台设备的历史和平台热搜，与本轮关键词无关
    parser.add_argument('--expansion-history', dest='expansion_history', action='store_true', default=None)
    parser.add_argument('--hide', action='store_true', help='overlay：收起悬浮进度条')
    parser.add_argument('--csv', action='store_true', help='store：另外导出 Excel 能直接打开的 CSV')
    parser.add_argument('--query', default='', help='store：不重建，只对现有库跑一条只读 SQL')
    parser.add_argument('--start-paused', dest='start_paused', action='store_true', default=None)
    args = parser.parse_args(argv)

    knobs = gather_knobs(args)

    if args.command == 'analyze':
        raise SystemExit(analyze_mod.run())
    if args.command == 'store':
        raise SystemExit(store_mod.run(want_csv=args.csv, sql=args.query, check=not args.query))
    if not args.serial:
        parser.error('--serial 必填（或设环境变量 PDD_ADB_SERIAL）')

    bridge = Bridge(args.serial, args.local_port)

    if args.command == 'pull':
        raise SystemExit(ingest_mod.run(args.serial, args.local_port))
    if args.command == 'status':
        if args.watch:
            raise SystemExit(watch(bridge, args.interval, args.pull_every))
        raise SystemExit(cmd_simple(bridge, '/status', '读状态'))
    if args.command == 'screen':
        raise SystemExit(cmd_simple(bridge, '/screen', '读页面'))
    if args.command == 'log':
        print(bridge.request('/tail?n=120'))
        return 0
    if args.command == 'knobs':
        if not knobs:
            raise SystemExit(cmd_simple(bridge, '/knobs', '读配置'))
        body = '\n'.join(f'{key}={value}' for key, value in knobs.items())
        print(bridge.request('/knobs', body))
        raise SystemExit(0)
    if args.command == 'targets':
        if not args.file:
            parser.error('targets 需要 --file')
        with open(args.file, encoding='utf-8') as handle:
            body = handle.read()
        print(bridge.request('/targets', body))
        raise SystemExit(0)
    if args.command == 'pause':
        raise SystemExit(cmd_simple(bridge, '/pause', '暂停'))
    if args.command == 'resume':
        raise SystemExit(cmd_simple(bridge, '/resume', '继续'))
    if args.command == 'stop':
        raise SystemExit(cmd_simple(bridge, '/stop' + build_query({'reason': args.reason}), '停止'))
    if args.command == 'clear':
        raise SystemExit(cmd_simple(bridge, '/clear', '清空待采队列'))
    if args.command == 'overlay':
        raise SystemExit(cmd_simple(bridge, '/overlay' + build_query({'off': '1' if args.hide else ''}),
                                    '悬浮条'))
    if args.command == 'enqueue':
        words = [w for w in args.keyword.replace(',', '|').split('|') if w.strip()]
        if args.file:
            with open(args.file, encoding='utf-8') as handle:
                words += [line.strip() for line in handle if line.strip()]
        if not words:
            parser.error('enqueue 需要 --keyword 或 --file')
        query = build_query({'keyword': '|'.join(words), 'source': args.source,
                             'parent': args.parent, 'depth': args.depth})
        raise SystemExit(cmd_simple(bridge, '/enqueue' + query, '入队'))

    if args.command == 'start':
        peer = bridge.json_request('/order-crawler')
        if not args.force and isinstance(peer, dict) and peer.get('order_crawler_running'):
            print('拼多多订单采集器正在同一台设备上跑，两个采集器会抢页面。\n'
                  '先用 platforms/pinduoduo/monitor.py stop 停它，或确认不冲突后加 --force。')
            raise SystemExit(1)
        params = dict(knobs)
        if args.keyword:
            params['keyword'] = args.keyword
        if args.force:
            params['force'] = '1'
        if args.fresh:
            params['fresh'] = '1'
        result = bridge.json_request('/start' + build_query(params))
        print_json(result)
        if isinstance(result, dict) and not result.get('ok'):
            return 1
        if args.watch:
            return watch(bridge, args.interval, args.pull_every)
        return 0
    raise SystemExit(2)


if __name__ == '__main__':
    sys.exit(main())

"""把设备存下来的原始节点树还原成商品字段。

设备端只写「整屏节点 + 事件」，一个字段的业务解释都放在这里：
改口径只要重跑这个文件，不用重新装机。每个字段都带原文，
解析不出来就留空并记进 missing_fields，不拿 0 或猜测填空。
"""
import json
import re

PRICE_RE = re.compile(r'[¥￥]\s*([0-9]+(?:\.[0-9]{1,2})?)')
COUNT_UNITS = {'万': 10000, '千': 1000, '亿': 100000000}
SALES_PATTERNS = [
    ('store_total', re.compile(r'全店总售\s*([0-9]+(?:\.[0-9]{1,2})?\s*[万千]?)')),
    ('total', re.compile(r'总售\s*([0-9]+(?:\.[0-9]{1,2})?\s*[万千]?)')),
    ('grabbed', re.compile(r'已抢\s*([0-9]+(?:\.[0-9]{1,2})?\s*[万千]?)')),
    ('grouped', re.compile(r'已拼\s*([0-9]+(?:\.[0-9]{1,2})?\s*[万千]?)\s*件')),
    ('hot', re.compile(r'热销\s*([0-9]+(?:\.[0-9]{1,2})?\s*[万千]?)')),
    ('ordered_people', re.compile(r'([0-9]+(?:\.[0-9]{1,2})?\s*[万千]?)\s*人下单')),
    ('buy_people', re.compile(r'([0-9]+(?:\.[0-9]{1,2})?\s*[万千]?)\s*[+人]*人买过')),
    ('collect_people', re.compile(r'([0-9]+(?:\.[0-9]{1,2})?\s*[万千]?)\s*人收藏')),
]
ORIGINAL_PATTERNS = [
    re.compile(r'优惠前\s*[¥￥]?\s*([0-9]+(?:\.[0-9]{1,2})?)'),
    re.compile(r'原拼单价\s*[¥￥]?\s*([0-9]+(?:\.[0-9]{1,2})?)'),
    re.compile(r'(?:划线价|日常价|参考价)\s*[¥￥]?\s*([0-9]+(?:\.[0-9]{1,2})?)'),
]
SERVICE_WORDS = ('三包承诺', '7天无理由退货', '只换不修', '假一赔十', '全场包邮', '先用后付',
                 '48小时内发货', '24小时内发货', '运费险', '正品险', '专属售后保障')
SHOP_HINTS = ('旗舰店', '专卖店', '企业店', '工厂店', '严选', '直营')
# 店铺卡在详情页里的锚点是那颗「进店」按钮；店名就在同一行左边。
# 只按 SHOP_HINTS 找的话，「一粒蓝莓」「倍佳烧烤网基地」这类个人店名全部漏掉。
SHOP_ANCHOR = '进店'
SHOP_ROW_NOISE = re.compile(
    r'(进店|本店已拼|全店总售|回头客|粉丝|年老店|店铺评分|关注|店铺保障|返回|工具栏|去逛逛|进入店铺)')
SHOP_STATS = re.compile(r'(本店已拼|全店总售|回头客|粉丝|店铺评分|年老店|人收藏)')
# 「店铺」「运力保障中」这种是徽标，不是店名；店名尾巴上常粘着「100%正品」这类承诺文案。
SHOP_GENERIC = re.compile(r'^(店铺|进店|进入店铺|运力保障中|正品保障|品牌|官方正品)$')
SHOP_SUFFIX = re.compile(r'(100%正品|假一赔十|正品险|运费险|无忧|官方补贴|保障)+$')


def clean_shop(text):
    """把徽标和承诺文案从店名上剥掉；剥完不像店名的返回空串，让调用方接着找下一个候选。"""
    operated = re.match(r'^由「(.+)」运营$', text)
    if operated:
        text = operated.group(1)
    text = SHOP_SUFFIX.sub('', text).strip()
    if len(text) < 2 or SHOP_GENERIC.match(text):
        return ''
    return text


def to_count(text):
    """'30.1万' → 301000；解析不了返回 None。"""
    if not text:
        return None
    match = re.search(r'([0-9]+(?:\.[0-9]{1,2})?)\s*([万千亿])?', text)
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2)
    return int(value * COUNT_UNITS[unit]) if unit else int(value)


def bounds(node):
    parts = [int(x) for x in (node.get('b') or '0,0,0,0').split(',')]
    return parts[0], parts[1], parts[2], parts[3]


def read(node):
    return (node.get('t') or node.get('d') or '').strip()


def full_title(node):
    """列表标题：text 是被截断的一行，desc 才是完整商品名，取长的那个。"""
    text = (node.get('t') or '').strip()
    desc = (node.get('d') or '').strip()
    return desc if len(desc) >= len(text) else text


def screen_nodes(record):
    screen = record.get('screen') or {}
    return screen.get('nodes') or []


def parse_sales(texts):
    """按口径优先级找一个销量数；同一口径里取最短的那句原文，避免整块容器文案。"""
    for name, pattern in SALES_PATTERNS:
        hits = [(text.count(' '), text) for text in texts if pattern.search(text or '')]
        if not hits:
            continue
        _, best = min(hits, key=lambda pair: (len(pair[1]), pair[0]))
        count = to_count(pattern.search(best).group(1))
        if count is not None:
            return {'sales_kind': name, 'sales_count': count, 'sales_text': best}
    return {'sales_kind': '', 'sales_count': None, 'sales_text': ''}


PRICE_LABELS = ('到手价', '券后价', '万人团价', '秒杀价', '拼单价', '大促价', '日常价', '券后')
PRICE_NODE_RE = re.compile(r'^[¥￥]?\s*([0-9]+(?:\.[0-9]{1,2})?)\s*元?$')
# 秒杀倒计时把「24:33:09」拆成一个数字格夹一个冒号格；不整行剔掉就会当价格参与取最低。
TIME_SEP_RE = re.compile(r'^[:：]$')


def is_countdown_row(cell_texts):
    """一行里有独立冒号格、又不止一个裸数字，就是倒计时/时钟，不是价格行。"""
    colons = sum(1 for text in cell_texts if TIME_SEP_RE.match(text or ''))
    if not colons:
        return False
    digits = sum(1 for text in cell_texts if PRICE_NODE_RE.match(text or ''))
    return digits >= 2


def price_candidates(nodes, height):
    """详情价格区里的候选价。

    先按行分组：带「万人团价/券后价」这类标签的行最可信，其次是同一行出现过 ¥ 的；
    容量、补贴这种裸数字不挨着 ¥ 就不算价，省得把「10000」读成到手价。
    """
    rows = {}
    for node in nodes:
        top, bottom = bounds(node)[1], bounds(node)[3]
        if top > max(1200, height * 0.45):
            continue
        text = read(node)
        if not text or len(text) > 60:
            continue
        rows.setdefault(top // 24, []).append(node)
    labeled, yen, bare = [], [], []
    for cells in rows.values():
        cell_texts = [read(node) for node in cells]
        if is_countdown_row(cell_texts):
            continue
        has_label = any(label in text for text in cell_texts for label in PRICE_LABELS)
        has_yen = any(('¥' in text or '￥' in text) for text in cell_texts)
        for node in cells:
            match = PRICE_NODE_RE.match(read(node))
            if not match:
                continue
            value = float(match.group(1))
            bucket = labeled if has_label else (yen if has_yen else bare)
            bucket.append((value, read(node), ' | '.join(t for t in cell_texts if t)[:120]))
    return labeled or yen or bare


def original_from_context(candidates, price):
    """划线价只认「优惠前/原拼单价/划线价」这类字样后面的数字。

    之前取候选里的最大值当原价，结果把同屏推荐位的 ¥679、¥221 读成了划线价；
    详情页滚过之后屏幕上根本不止一个商品。
    """
    values = []
    for _, _, ctx in candidates:
        for pattern in ORIGINAL_PATTERNS:
            for hit in pattern.findall(ctx or ''):
                number = float(hit)
                if price is None or number > price:
                    values.append(number)
    return min(values) if values else None


def parse_price(nodes, height):
    """详情价格区：到手价取候选里最低的一档，原价只按文案判定，原文一起留。"""
    candidates = price_candidates(nodes, height)
    if not candidates:
        return {'price': None, 'original_price': None, 'price_text': '', 'price_basis': ''}
    values = sorted({value for value, _, _ in candidates})
    price = values[0]
    context = next((ctx for _, _, ctx in candidates if ctx), '')
    labeled = any(label in ctx for _, _, ctx in candidates for label in PRICE_LABELS)
    return {
        'price': price,
        'original_price': original_from_context(candidates, price),
        'price_text': context[:300],
        'price_basis': 'labeled_row' if labeled else 'yen_row',
    }


STOP_LABELS = ('来自', '图片', '更多', '查看', '进入', '广告', '返回', '客服', '店铺', '收藏',
               # 价格说明浮层和翻页行也是「短标签 + 长值」，值是规则解释不是商品参数
               '被比较价格', '单独购买价', '发起拼单价', '特别提示', '查看详细内容', '商品详情')

# 规格区还有一种是「多列竖排」：三列并排，每列标签在上、值在下（少数反过来）。
# 不认这种版式的话，「品牌/生产企业/电池类型」整块都会漏——实拍 614 屏详情里
# 有 125 屏是这种版式，56 件商品的参数因此一条都没读到。
SPEC_LABELS = frozenset("""
品牌 生产企业 生产厂家 产地 发货地 材质 材质种类 电池类型 电芯类型 产品类型 商品类型
适用人群 风格 款式 颜色 尺寸 型号 规格 净重 毛重 重量 容量 电池容量 电压 功率 电流
充电时间 快充协议 是否可折叠 是否可升降 是否支持快充 适用电动车型 门开合方式 工艺
承重能力 调节设计 散热结构 磨料材质 用途 功能 保质期 生产日期 执行标准 许可证号 货号
上市时间 接口类型 连接方式 传输速率 分辨率 屏幕尺寸 内存 存储 操作系统 充电方式 续航
适用面积 适用季节 尺码 面料 填充物 食品工艺 净含量 储存方式 包装方式 套餐 分类 系列
颜色分类 尺寸规格 安装方式 驱动方式 能效等级 认证 适用场景 适用对象 出品地区 上市年份季节
""".split())
SPEC_LABEL_SUFFIX = re.compile(r'(类型|材质|型号|规格|产地|品牌|尺寸|重量|容量|电压|功率|方式|人群|风格|颜色|期限|标准|等级)$')
SPEC_LABEL_NOISE = re.compile(r'(结束|发货|退货|保障|好评|评价|团|券|补贴|秒杀|抢光|拼单|直接拼成|店铺|收藏|客服)')
SPEC_VALUE_BAD = re.compile(r'[。！？]')
# 横向参数行里的促销/评价标签：「立享9.5折」「满80减10」「464人好评」不是规格。
PARAM_LABEL_NOISE = re.compile(r'([0-9.]+\s*折|满[0-9]+减|补贴价|[0-9]+元|直降|好评|收藏|人下单|人买过|包邮|券)')
PARAM_LABEL_JUNK = re.compile(r'[。！？；]|^[0-9A-Za-z.]+$')


def is_spec_label(text):
    return text in SPEC_LABELS or bool(
        SPEC_LABEL_SUFFIX.search(text) and not SPEC_LABEL_NOISE.search(text))


def grid_pairs(nodes):
    """多列竖排规格表：同一列里标签和值上下相邻，同一行至少并排两组。

    只认常见规格标签（白名单 + 后缀），否则详情页顶部的大段卖点文案会被逐行拆成
    「采用碳 / 素钢材质打造」这种假参数。value 也排除规格标签本身，避免把下一列的
    标签当成上一列的值；标签在上、值在下和反过来两种排版都认。
    """
    cells = []
    for node in nodes:
        text = read(node)
        if not text:
            continue
        left, top, right, bottom = bounds(node)
        cells.append((left, top, right, bottom, text))
    candidates = []
    for label in cells:
        if not is_spec_label(label[4]):
            continue
        center = (label[0] + label[2]) / 2
        best = None
        for value in cells:
            if value is label or value[4] == label[4] or is_spec_label(value[4]):
                continue
            if len(value[4]) > 60 or '¥' in value[4] or '￥' in value[4] or SPEC_VALUE_BAD.search(value[4]):
                continue
            if abs((value[0] + value[2]) / 2 - center) > 60:
                continue
            gap = value[1] - label[3]
            if not (-4 <= gap <= 20):
                gap = label[1] - value[3]
                if not (-4 <= gap <= 20):
                    continue
            if best is None or abs(gap) < abs(best[0]):
                best = (gap, value)
        if best:
            candidates.append((label[1], label[4], best[1][4], label[1] // 40))
    bands = {}
    for _, _, _, band in candidates:
        bands[band] = bands.get(band, 0) + 1
    return [{'name': label, 'value': value[:200]}
            for _, label, value, band in candidates if bands[band] >= 2]


def group_pairs(nodes):
    """详情参数/卖点区：横向「左标签右值」和多列竖排规格表都收，同名只留一条。

    横向真实 dump 里标题折行、价格行、店铺行都会被误当成参数，所以四条硬门槛：
    标签贴左边、值从 x>=180 起、整行不出现 ¥、右边只能有一类文字（多格的是标签条）。
    """
    pairs = []
    rows = {}
    for node in nodes:
        text = node.get('t') or ''
        if not text:
            continue
        rows.setdefault(bounds(node)[1] // 24, []).append(node)
    for cells in rows.values():
        cells.sort(key=lambda node: bounds(node)[0])
        if len(cells) < 2:
            continue
        label = read(cells[0])
        left = bounds(cells[0])[0]
        value_cells = [node for node in cells[1:] if bounds(node)[0] >= 180]
        if not value_cells:
            continue
        # 右边只有一类文字才是「参数名 + 参数值」。一行里横着排三四个格子的是标签条：
        # 售后承诺（三包承诺 7天无理由退货 只换不修 …）、店铺徽章（731人好评 3008人收藏 汽车级电芯 …）。
        # 售后那几项 services 已经收过一遍，再当参数存一遍既重复又误导选品。
        if len({read(node) for node in value_cells}) != 1:
            continue
        if not (2 <= len(label) <= 6) or left > 60 or label in STOP_LABELS:
            continue
        if PARAM_LABEL_NOISE.search(label) or PARAM_LABEL_JUNK.search(label):
            continue
        if any('¥' in read(node) or '￥' in read(node) for node in cells):
            continue
        value = ' '.join(read(node) for node in value_cells)
        if len(value) < 4 or PRICE_NODE_RE.match(label):
            continue
        pairs.append({'name': label, 'value': value[:200]})
    seen = {pair['name'] for pair in pairs}
    for pair in grid_pairs(nodes):
        if pair['name'] not in seen:
            pairs.append(pair)
            seen.add(pair['name'])
    return pairs


def find_shop(nodes):
    """店名：定位到「进店」按钮所在那一行，取该行最左、又不像统计文案的一段。"""
    anchor = next((n for n in nodes if SHOP_ANCHOR in read(n) and len(read(n)) <= 6), None)
    if anchor is None:
        return ''
    top = bounds(anchor)[1]
    row = [n for n in nodes if abs(bounds(n)[1] - top) <= 40]
    for node in sorted(row, key=lambda n: bounds(n)[0]):
        text = read(node)
        if not text or len(text) > 30 or '¥' in text or '￥' in text:
            continue
        if SHOP_ROW_NOISE.search(text):
            continue
        shop = clean_shop(text)
        if shop:
            return shop
    return ''


def parse_detail(record):
    nodes = screen_nodes(record)
    texts = [read(n) for n in nodes]
    texts = [t for t in texts if t]
    title = ''
    for node in nodes:
        if node.get('r') == 'tv_title':
            title = (node.get('d') or node.get('t') or '').strip()
            if title:
                break
    if not title:
        image = next((n for n in nodes if 'viewpager' in (n.get('c') or '').lower()), None)
        if image is not None:
            title = read(image)
    height = max((bounds(n)[3] for n in nodes), default=0)
    promo = [t for t in texts if re.search(r'(补贴|券|立减|秒杀|万人团|大促|限时)', t) and len(t) <= 60]
    services = [t for t in texts if any(word in t for word in SERVICE_WORDS) and len(t) <= 60]
    review_bits = [t for t in texts if re.search(r'(评价|回头客|人看过|人下单|人买过|好评榜|热销)', t) and len(t) <= 80]
    shop = find_shop(nodes) or clean_shop(next((t for t in texts
                                                if any(h in t for h in SHOP_HINTS) and len(t) <= 60
                                                and '¥' not in t and '￥' not in t), ''))
    shop_stats = [t for t in texts if SHOP_STATS.search(t) and len(t) <= 40][:8]
    sales = parse_sales(texts)
    price = parse_price(nodes, height)
    used = {sales['sales_text'], price['price_text']}
    promo = [t for t in promo if t not in used]
    services = list(dict.fromkeys(s for s in services if s not in used))[:12]
    missing = [name for name, value in [('title', title), ('price', price['price']),
                                        ('sales_count', sales['sales_count'])] if value in (None, '')]
    return {
        'screen_id': record.get('screen_id', ''),
        'ts': record.get('ts', ''),
        'keyword': record.get('keyword', ''),
        'card_key': record.get('card_key', ''),
        'detail_screen': record.get('detail_screen', 0),
        'activity': (record.get('screen') or {}).get('activity', ''),
        'size': (record.get('screen') or {}).get('size', ''),
        'node_count': len(nodes),
        'title': title,
        'price': price['price'],
        'original_price': price['original_price'],
        'price_text': price['price_text'],
        'price_basis': price['price_basis'],
        'sales_kind': sales['sales_kind'],
        'sales_count': sales['sales_count'],
        'sales_text': sales['sales_text'],
        'shop': shop,
        'shop_stats': shop_stats,
        'promo_tags': promo[:12],
        'services': services[:12],
        'review_bits': review_bits[:12],
        'params': group_pairs(nodes)[:30],
        'missing_fields': missing,
    }


def screen_width(record, nodes):
    size = (record.get('screen') or {}).get('size') or ''
    match = re.match(r'(\d+)x(\d+)', size)
    if match:
        return int(match.group(1))
    return max((bounds(node)[2] for node in nodes), default=0)


def card_price_candidates(scope, title_node):
    """一张搜索卡的价格候选：(离标题的纵向距离, 价格, 原文)。

    两种写法都要认：
    - 价区在无障碍树里被拆成「11.11券后 | ¥ | 78.8」三个格子——只按「¥紧跟数字」
      匹配的话 432 张卡里只有 16 张读到价；
    - 少数卡把「¥59全店总售500万+件」写在一个格子里。

    同一列的带区会盖到上一张卡的价行，所以候选一律要求在标题下方，
    并保留距离让调用方取最近的一条，不按最低价挑——最低价常常是隔壁卡的。
    """
    title_top = bounds(title_node)[1]
    out = []
    for yen in [n for n in scope if (read(n) or '') in ('¥', '￥')]:
        ytop, yleft = bounds(yen)[1], bounds(yen)[0]
        if ytop < title_top - 4:
            continue
        row = [n for n in scope if n is not yen and abs(bounds(n)[1] - ytop) <= 40]
        numbers = []
        for node in row:
            text = read(node)
            match = PRICE_NODE_RE.match(text) if text else None
            if match and bounds(node)[0] >= yleft:
                numbers.append((bounds(node)[0] - yleft, float(match.group(1))))
        if not numbers:
            continue
        joined = ' '.join(filter(None, (read(n) for n in [yen] + row))).strip()
        out.append((ytop - title_top, min(numbers)[1], joined[:200]))
    for node in scope:
        text = read(node)
        if not text or len(text) > 80 or bounds(node)[1] < title_top - 4:
            continue
        hits = PRICE_RE.findall(text)
        if hits:
            out.append((bounds(node)[1] - title_top, min(float(v) for v in hits), text[:200]))
    return out


def card_price(scope, title_node):
    """取离本卡标题最近的那一档价格。"""
    candidates = card_price_candidates(scope, title_node)
    if not candidates:
        return None, ''
    distance, value, text = min(candidates, key=lambda c: (c[0], c[1]))
    return value, text


def parse_list_card_nodes(record):
    """结果页原始 dump → 卡片列表；和手机端的初筛各自独立算，方便对账。

    拼多多是两列瀑布流，标题按 (top,left) 排会把左右两列串行成一列，
    价格和广告角标就挂到隔壁卡片上了。所以先按屏幕中线分列，再在列内切带。
    """
    nodes = screen_nodes(record)
    width = screen_width(record, nodes) or 1
    half = width // 2
    titles = [n for n in nodes if n.get('r') == 'tv_title' and read(n)]
    columns = {}
    for node in titles:
        columns.setdefault(0 if bounds(node)[0] < half else 1, []).append(node)
    out = []
    for column in sorted(columns):
        ordered = sorted(columns[column], key=lambda n: bounds(n)[1])
        for index, title_node in enumerate(ordered):
            left, top, right, bottom = bounds(title_node)
            band_top = top - 400
            band_bottom = bounds(ordered[index + 1])[1] if index + 1 < len(ordered) else 10 ** 6
            col_left, col_right = (0, half) if column == 0 else (half, 10 ** 6)
            scope = [n for n in nodes
                     if band_top <= bounds(n)[1] < band_bottom
                     and col_left <= bounds(n)[0] < col_right]
            texts = [read(n) for n in scope if read(n)]
            price, price_text = card_price(scope, title_node)
            sales = parse_sales(texts)
            out.append({
                'screen_id': record.get('screen_id', ''),
                'ts': record.get('ts', ''),
                'keyword': record.get('keyword', ''),
                'rank': index,
                'column': column,
                'title': full_title(title_node),
                'price_text': price_text,
                'price': price,
                'sales_kind': sales['sales_kind'],
                'sales_count': sales['sales_count'],
                'sales_text': sales['sales_text'],
                'is_ad': any(t == '广告' for t in texts),
                'tags': [t for t in dict.fromkeys(texts) if 2 <= len(t) <= 20 and t != '广告'][:12],
                'bounds': f'{left},{top},{right},{bottom}',
            })
    return sorted(out, key=lambda row: (row['rank'], row['column']))


def iter_jsonl(path):
    with open(path, encoding='utf-8') as handle:
        for line_number, line in enumerate(handle, 1):
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as error:
                yield {'__bad_line__': f'{path}:{line_number}: {error}'}

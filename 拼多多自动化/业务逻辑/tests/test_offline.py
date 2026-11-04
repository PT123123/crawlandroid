"""离线回归：夹具全部来自平板上真实拼多多的 dump，不是手写的假节点。

跑法：py -3 -m unittest discover -s 拼多多自动化/业务逻辑/tests -t 拼多多自动化/业务逻辑
夹具重生成：py -3 tests/fixture_build.py <recon目录>
"""
import csv
import datetime
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
FIXTURES = os.path.join(HERE, 'fixtures')
sys.path.insert(0, ROOT)

import analyze  # noqa: E402
import audit  # noqa: E402
import pddparse  # noqa: E402
import store  # noqa: E402


def load(name):
    with open(os.path.join(FIXTURES, name), encoding='utf-8') as handle:
        return json.load(handle)


class DetailParseTest(unittest.TestCase):
    def setUp(self):
        self.row = pddparse.parse_detail(load('detail_d0.json'))

    def test_title_prefers_full_description(self):
        self.assertIn('CP13电能块电芯10000毫安', self.row['title'])
        self.assertTrue(self.row['title'].startswith('【酷态科】'))

    def test_price_is_deal_price_not_subsidy(self):
        self.assertEqual(self.row['price'], 78.9)
        self.assertEqual(self.row['original_price'], 109.0)
        self.assertEqual(self.row['price_basis'], 'labeled_row')

    def test_sales_reports_calibre_and_count(self):
        self.assertEqual(self.row['sales_kind'], 'total')
        self.assertEqual(self.row['sales_count'], 301000)
        self.assertIn('总售', self.row['sales_text'])

    def test_shop_and_services(self):
        self.assertIn('官方旗舰店', self.row['shop'])
        self.assertIn('三包承诺', self.row['services'])
        self.assertIn('7天无理由退货', self.row['services'])

    def test_param_rows_only_take_the_real_label_column(self):
        names = [row['name'] for row in self.row['params']]
        self.assertIn('防护功能', names)
        self.assertIn('线材设计', names)
        for banned in ('万人团价', '来自', '果17'):
            self.assertNotIn(banned, names)

    def test_horizontal_badge_strip_is_not_a_param(self):
        # 三包承诺那一行右边横着排了 6 个格子，是售后承诺条，不是参数；services 里已经有一份
        names = [row['name'] for row in self.row['params']]
        self.assertNotIn('三包承诺', names)
        self.assertEqual(len(self.row['params']), 2, names)
        self.assertIn('三包承诺', self.row['services'])


class ListParseTest(unittest.TestCase):
    def setUp(self):
        self.cards = pddparse.parse_list_card_nodes(load('list_pdd.json'))

    def test_two_column_grid_is_split_by_column(self):
        self.assertEqual(len(self.cards), 4)
        self.assertEqual([card['column'] for card in self.cards], [0, 1, 0, 1])

    def test_price_and_sales_stay_on_their_own_card(self):
        first = next(card for card in self.cards if card['column'] == 0 and card['rank'] == 0)
        self.assertEqual(first['price'], 78.9)
        kafei = next(card for card in self.cards if '卡斐乐' in card['title'])
        self.assertEqual(kafei['price'], 35.0)
        self.assertTrue(kafei['is_ad'])
        beimo = next(card for card in self.cards if '倍魔' in card['title'])
        self.assertEqual(beimo['price'], 75.9)
        self.assertFalse(beimo['is_ad'])

    def test_sales_calibre_differs_by_card(self):
        kafei = next(card for card in self.cards if '卡斐乐' in card['title'])
        self.assertEqual((kafei['sales_kind'], kafei['sales_count']), ('grabbed', 52000))


class AnalyzePipelineTest(unittest.TestCase):
    def test_raw_to_analysis_is_repeatable_and_idempotent(self):
        raw = tempfile.mkdtemp(prefix='pdd-raw-')
        out = tempfile.mkdtemp(prefix='pdd-out-')
        try:
            session = os.path.join(raw, 'screens')
            os.makedirs(session)
            screens = os.path.join(session, 'screens_test_session.jsonl')
            with open(screens, 'w', encoding='utf-8') as handle:
                for record in (load('detail_d0.json'), load('list_pdd.json')):
                    handle.write(json.dumps(record, ensure_ascii=False) + '\n')
            keywords = os.path.join(raw, 'keywords', 'keywords.jsonl')
            os.makedirs(os.path.dirname(keywords))
            with open(keywords, 'w', encoding='utf-8') as handle:
                handle.write(json.dumps({'ts': '1', 'keyword': '充电宝', 'source': 'seed',
                                         'parent': '', 'depth': 0, 'status': 'done', 'note': ''},
                                        ensure_ascii=False) + '\n')
            self.assertEqual(analyze.run(raw, out), 0)
            with open(os.path.join(out, 'products', 'products.jsonl'), encoding='utf-8') as handle:
                products = [json.loads(line) for line in handle]
            with open(os.path.join(out, 'products', 'list_cards.jsonl'), encoding='utf-8') as handle:
                cards = [json.loads(line) for line in handle]
            self.assertEqual(len(products), 1)
            self.assertEqual(products[0]['price'], 78.9)
            self.assertEqual(len(cards), 4)
            report_path = os.path.join(out, 'report.md')
            with open(report_path, encoding='utf-8') as handle:
                first_report = handle.read()
            self.assertEqual(analyze.run(raw, out), 0)
            with open(report_path, encoding='utf-8') as handle:
                second_report = handle.read()
            self.assertEqual(first_report, second_report)
        finally:
            shutil.rmtree(raw, ignore_errors=True)
            shutil.rmtree(out, ignore_errors=True)


class CountHelperTest(unittest.TestCase):
    def test_chinese_units(self):
        self.assertEqual(pddparse.to_count('30.1万'), 301000)
        self.assertEqual(pddparse.to_count('500万+件'), 5000000)
        self.assertEqual(pddparse.to_count('1234'), 1234)
        self.assertIsNone(pddparse.to_count('没有数字'))


def synthetic_detail(nodes, screen_id='synthetic'):
    return {'screen_id': screen_id, 'ts': 'x', 'page': 'detail', 'keyword': '铁丝球',
            'card_key': 'wire', 'detail_screen': 5,
            'screen': {'package': 'com.xunmeng.pinduoduo', 'activity': 'MainFrameActivity',
                       'size': '1600x2560', 'nodes': nodes}}


class DealPriceRuleTest(unittest.TestCase):
    """真机跑出来的两个坑钉成门：推荐位的价不能被当划线价，已拼/热销要算销量口径。"""

    def test_recommendation_price_is_not_treated_as_strike_price(self):
        nodes = [
            {'i': 0, 'p': -1, 'c': 'android.widget.FrameLayout', 'r': '', 'b': '0,0,1600,2560',
             't': '', 'd': '', 'k': False, 's': False},
            {'i': 1, 'p': 0, 'c': 'android.widget.TextView', 'r': 'tv_title', 'b': '30,1155,1570,1263',
             't': '', 'd': '不锈钢钢丝球清洁球大号食品级', 'k': True, 's': False},
            {'i': 2, 'p': 0, 'c': 'android.widget.TextView', 'r': '', 'b': '68,911,140,960',
             't': '¥', 'd': '', 'k': False, 's': False},
            {'i': 3, 'p': 0, 'c': 'android.widget.TextView', 'r': '', 'b': '150,911,300,960',
             't': '1.11', 'd': '', 'k': False, 's': False},
            {'i': 4, 'p': 0, 'c': 'android.widget.TextView', 'r': '', 'b': '68,2001,200,2060',
             't': '¥679', 'd': '', 'k': False, 's': False},
        ]
        row = pddparse.parse_detail(synthetic_detail(nodes))
        self.assertEqual(row['price'], 1.11)
        self.assertIsNone(row['original_price'])

    def test_strike_price_needs_the_words_discount(self):
        nodes = [
            {'i': 0, 'p': -1, 'c': 'android.widget.FrameLayout', 'r': '', 'b': '0,0,1600,2560',
             't': '', 'd': '', 'k': False, 's': False},
            {'i': 1, 'p': 0, 'c': 'android.view.ViewGroup', 'r': 'pdd', 'b': '15,880,1585,1045',
             't': '', 'd': '优惠前¥9秒杀价2.9限时直降6.1元', 'k': True, 's': False},
            {'i': 2, 'p': 0, 'c': 'android.widget.TextView', 'r': '', 'b': '242,880,353,960',
             't': '2.9', 'd': '', 'k': False, 's': False},
        ]
        row = pddparse.parse_detail(synthetic_detail(nodes))
        self.assertEqual(row['price'], 2.9)
        self.assertEqual(row['original_price'], 9.0)

    def test_grouped_and_hot_sales_calibres(self):
        self.assertEqual(pddparse.parse_sales(['¥1.01已拼876件'])['sales_kind'], 'grouped')
        self.assertEqual(pddparse.parse_sales(['¥2.58热销1.7万+件'])['sales_count'], 17000)

    def test_detail_merge_keeps_both_screens(self):
        raw = tempfile.mkdtemp(prefix='pdd-merge-')
        out = tempfile.mkdtemp(prefix='pdd-merge-out-')
        try:
            os.makedirs(os.path.join(raw, 'screens'))
            first = load('detail_d0.json')
            second = json.loads(json.dumps(first))
            second['screen_id'] = 'detail-d0-2'
            second['screen']['nodes'] = [n for n in second['screen']['nodes'] if n['r'] != 'tv_title']
            with open(os.path.join(raw, 'screens', 'screens_a.jsonl'), 'w', encoding='utf-8') as handle:
                for record in (first, second):
                    handle.write(json.dumps(record, ensure_ascii=False) + '\n')
            self.assertEqual(analyze.run(raw, out), 0)
            with open(os.path.join(out, 'products', 'products.jsonl'), encoding='utf-8') as handle:
                products = [json.loads(line) for line in handle]
            self.assertEqual(len(products), 1)
            self.assertEqual(products[0]['screen_count'], 2)
            self.assertIn('CP13', products[0]['title'])
            self.assertEqual(products[0]['price'], 78.9)
        finally:
            shutil.rmtree(raw, ignore_errors=True)
            shutil.rmtree(out, ignore_errors=True)


def text_node(index, text, left, top, width=200):
    return {'i': index, 'p': 0, 'c': 'android.widget.TextView', 'r': '',
            'b': f'{left},{top},{left + width},{top + 40}', 't': text, 'd': '',
            'k': False, 's': False}


def shop_row_store(texts, screen_id='shop'):
    """店铺卡那一行：左边店名、右边统计和「进店」按钮。"""
    nodes = [text_node(0, '', 0, 0, 1600)]
    for offset, text in enumerate(texts):
        nodes.append(text_node(offset + 1, text, 60 + offset * 300, 1500))
    return {'screen_id': screen_id, 'ts': 'x', 'page': 'detail', 'keyword': '电池',
            'card_key': 'shop-card', 'detail_screen': 1,
            'screen': {'package': 'com.xunmeng.pinduoduo', 'activity': 'X',
                       'size': '1600x2560', 'nodes': nodes}}


class ShopFieldTest(unittest.TestCase):
    """店名靠「进店」锚点找：个人店名不含「旗舰店」字样，只按字样找会漏掉一大半。"""

    def test_personal_shop_name_found_by_enter_button(self):
        row = pddparse.parse_detail(shop_row_store(
            ['一粒蓝莓', '近期本店已拼5.1万件', '进店']))
        self.assertEqual(row['shop'], '一粒蓝莓')
        self.assertIn('近期本店已拼5.1万件', row['shop_stats'])

    def test_badges_are_not_mistaken_for_shop_names(self):
        row = pddparse.parse_detail(shop_row_store(['店铺', '运力保障中', '进店']))
        self.assertEqual(row['shop'], '')

    def test_operated_by_prefix_stripped(self):
        row = pddparse.parse_detail(shop_row_store(['由「名创优品厨具专卖店」运营', '进店']))
        self.assertEqual(row['shop'], '名创优品厨具专卖店')

    def test_promise_suffix_stripped(self):
        row = pddparse.parse_detail(shop_row_store(['CUKTECH酷态科官方旗舰店100%正品', '进店']))
        self.assertEqual(row['shop'], 'CUKTECH酷态科官方旗舰店')

    def test_fixture_shop_still_parses(self):
        self.assertIn('CUKTECH', pddparse.parse_detail(load('detail_d0.json'))['shop'])


def title_node(index, text, left, top):
    """结果页的标题格：r=tv_title 才是卡片解析认的锚点。"""
    node = text_node(index, text, left, top, 700)
    node['r'] = 'tv_title'
    node['d'] = text
    return node


def synthetic_list(nodes, screen_id='list-synthetic'):
    return {'screen_id': screen_id, 'ts': 'x', 'page': 'list', 'keyword': '铁丝网',
            'screen': {'package': 'com.xunmeng.pinduoduo', 'activity': 'MainFrameActivity',
                       'size': '1600x2560', 'nodes': nodes}}


def detail_screen(screen_no, texts, card_key='card'):
    nodes = [text_node(0, '', 0, 0, 1600)]
    nodes += [text_node(i + 1, t, 40, 200 + i * 60) for i, t in enumerate(texts)]
    return {'screen_id': f'20261104_000000-{screen_no}', 'ts': 'x', 'page': 'detail',
            'keyword': '电池', 'card_key': card_key, 'detail_screen': screen_no,
            'screen': {'package': 'com.xunmeng.pinduoduo', 'activity': 'X',
                       'size': '1600x2560', 'nodes': nodes}}


class DetailDumpRuleTest(unittest.TestCase):
    """设备端的详情落盘门槛在电脑上复放：重复帧不落，有一条新文案也要落。"""

    def test_repeated_frames_are_not_dumped(self):
        records = [detail_screen(1, ['电压48V', '容量20AH', '品牌X'])]
        records += [detail_screen(n, ['电压48V', '容量20AH', '品牌X']) for n in range(2, 8)]
        kept, skipped = audit.replay(records)
        self.assertEqual(len(kept), 1)
        self.assertEqual(skipped, 6)

    def test_single_new_line_still_gets_dumped(self):
        records = [detail_screen(1, ['电压48V', '容量20AH']),
                   detail_screen(2, ['电压48V', '容量20AH', '质保三年'])]
        kept, skipped = audit.replay(records)
        self.assertEqual(len(kept), 2)
        self.assertEqual(skipped, 0)

    def test_stops_after_four_dead_frames(self):
        records = [detail_screen(1, ['电压48V', '容量20AH'])]
        records += [detail_screen(n, ['电压48V', '容量20AH']) for n in (2, 3, 4, 5)]
        records.append(detail_screen(6, ['电压48V', '容量20AH', '新文案']))
        kept, skipped = audit.replay(records)
        self.assertEqual(len(kept), 1)
        self.assertEqual(skipped, 5)


class GridParamTest(unittest.TestCase):
    """多列竖排规格表：三列并排，每列标签和值上下相邻。

    实拍里 614 屏详情有 125 屏是这种版式，原来只认「左标签右值」，导致 56 件商品
    的参数一条都没读到。营销文案的两行碎片也在同一列，必须靠规格标签白名单挡掉。
    """

    def cells(self, rows):
        nodes = []
        for index, (text, left, top, width) in enumerate(rows):
            nodes.append(text_node(index, text, left, top, width))
        return nodes

    def test_three_column_label_above_value(self):
        nodes = self.cells([
            ('品牌', 240, 1900, 90), ('保鼎', 240, 1960, 90),
            ('生产企业', 700, 1900, 200), ('品鑫能源有限公司', 640, 1960, 320),
            ('电池类型', 1200, 1900, 200), ('三元锂电池', 1200, 1960, 200),
        ])
        pairs = {row['name']: row['value'] for row in pddparse.group_pairs(nodes)}
        self.assertEqual(pairs['品牌'], '保鼎')
        self.assertEqual(pairs['生产企业'], '品鑫能源有限公司')
        self.assertEqual(pairs['电池类型'], '三元锂电池')

    def test_value_above_label_is_also_a_param(self):
        nodes = self.cells([
            ('酷态科', 240, 1900, 90), ('品牌', 240, 1960, 90),
            ('195g', 700, 1900, 100), ('净重', 700, 1960, 100),
        ])
        pairs = {row['name']: row['value'] for row in pddparse.group_pairs(nodes)}
        self.assertEqual(pairs['品牌'], '酷态科')
        self.assertEqual(pairs['净重'], '195g')

    def test_single_column_is_not_a_spec_grid(self):
        nodes = self.cells([('品牌', 240, 1900, 90), ('保鼎', 240, 1960, 90)])
        self.assertEqual(pddparse.group_pairs(nodes), [])

    def test_marketing_fragments_are_not_params(self):
        nodes = self.cells([
            ('采用碳', 30, 300, 200), ('素钢材质打造 支撑重', 30, 360, 400),
            ('无需工具', 30, 420, 200), ('即可单手调节 支持', 30, 480, 400),
        ])
        self.assertEqual(pddparse.group_pairs(nodes), [])

    def test_horizontal_param_still_works(self):
        nodes = self.cells([('循环寿命', 30, 1900, 120), ('2000次以上循环 5-8年使用期', 200, 1900, 400)])
        pairs = {row['name']: row['value'] for row in pddparse.group_pairs(nodes)}
        self.assertIn('循环寿命', pairs)

    def test_promo_label_is_not_a_param(self):
        nodes = self.cells([('立享9.5折', 30, 1900, 120), ('即将恢复99元起', 200, 1900, 300)])
        self.assertEqual(pddparse.group_pairs(nodes), [])


class CardSplitPriceTest(unittest.TestCase):
    """搜索卡的价区在无障碍树里是拆开的：「11.11券后 | ¥ | 78.8」。
    只认「¥紧跟数字」的话 432 张卡只读到 16 张的价，价格区间等于没设。"""

    def test_yen_and_number_in_separate_nodes_are_joined(self):
        nodes = [title_node(0, '长方形烧烤网方孔组笼网格', 30, 1000),
                 text_node(1, '11.11券后', 20, 1356, 120),
                 text_node(2, '¥', 147, 1356, 20),
                 text_node(3, '1.61', 169, 1343, 80),
                 text_node(4, '全店总售136万+件', 260, 1356, 300)]
        card = pddparse.parse_list_card_nodes(synthetic_list(nodes))[0]
        self.assertEqual(card['price'], 1.61)
        self.assertIn('1.61', card['price_text'])

    def test_neighbour_card_price_above_the_title_is_ignored(self):
        """带区会盖到上一张卡的价行；取最低价会把隔壁卡的 ¥5 算到本卡头上。"""
        nodes = [title_node(0, '本卡标题', 30, 1000),
                 text_node(1, '¥', 40, 620, 20),
                 text_node(2, '5', 62, 620, 60),
                 text_node(3, '¥', 40, 1350, 20),
                 text_node(4, '893', 62, 1350, 80)]
        card = pddparse.parse_list_card_nodes(synthetic_list(nodes))[0]
        self.assertEqual(card['price'], 893.0)


class CountdownPriceTest(unittest.TestCase):
    """秒杀倒计时「24:33:09」是三个数字夹两个冒号，不剔掉就会当价格参与取最低。"""

    def test_countdown_row_is_not_a_price(self):
        nodes = [text_node(0, '', 0, 0, 1600),
                 title_node(1, '震烁时代锂实标电池60v50ah', 30, 1155),
                 text_node(2, '券后1899限时狂降2449元已抢3008件', 68, 900, 900),
                 text_node(3, '1899', 200, 900, 90),
                 text_node(4, '已抢3008件', 320, 900, 200),
                 text_node(5, '24', 700, 960, 40),
                 text_node(6, ':', 745, 960, 12),
                 text_node(7, '33', 762, 960, 40),
                 text_node(8, ':', 807, 960, 12),
                 text_node(9, '09', 824, 960, 40)]
        row = pddparse.parse_detail(synthetic_detail(nodes))
        self.assertEqual(row['price'], 1899.0)
        self.assertEqual(row['price_basis'], 'labeled_row')


class ReconcileGateTest(unittest.TestCase):
    """对账门要能真的拦下来：最新一轮设备漏读或读歪就 FAIL，两边一致时必须放行。"""

    def _gate(self, price_for):
        """把夹具的电脑端解析结果按 price_for(card, rank) 伪装成设备上报，再跑门。

        夹具里两张卡同名不同价，所以逐张造事件、不能用 title 当字典键。
        """
        tmp = tempfile.mkdtemp(prefix='pdd-reconcile-')
        original = audit.RAW
        try:
            os.makedirs(os.path.join(tmp, 'screens'))
            os.makedirs(os.path.join(tmp, 'events'))
            record = load('list_pdd.json')
            with open(os.path.join(tmp, 'screens', 'screens_fixture.jsonl'), 'w', encoding='utf-8') as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + '\n')
            lines = []
            for rank, card in enumerate(pddparse.parse_list_card_nodes(record)):
                lines.append(json.dumps({
                    'type': 'card_seen',
                    'keyword': card['keyword'],
                    'card': {'card_key': (card['title'] or '').lower(),
                             'title': card['title'],
                             'price': price_for(card, rank)},
                }, ensure_ascii=False))
            with open(os.path.join(tmp, 'events', 'events_fixture.jsonl'), 'w', encoding='utf-8') as handle:
                handle.write('\n'.join(lines) + '\n')
            audit.RAW = tmp
            with redirect_stdout(io.StringIO()):
                return audit.main(['--reconcile'])
        finally:
            audit.RAW = original
            shutil.rmtree(tmp, ignore_errors=True)

    def test_agreeing_device_passes(self):
        self.assertEqual(self._gate(lambda card, rank: card['price']), 0)

    def test_device_blind_price_fails(self):
        # 设备上这张卡读不到价：价格旋钮对它形同不存在，必须拦
        self.assertEqual(self._gate(lambda card, rank: None if rank == 0 else card['price']), 1)

    def test_mismatched_price_fails(self):
        self.assertEqual(self._gate(
            lambda card, rank: (card['price'] or 0) + 5.0 if rank == 0 else card['price']), 1)


class CadenceGateTest(unittest.TestCase):
    """慢滚门：结果页一滑超过半屏就是漏读，整屏翻页必须被拦下来。

    夹具只给标题节点的纵坐标（容器高 2530 和平板实测一致），门自己造两屏对量位移。
    整屏那一档就是 control：它要是不红，说明这道门看不见像素。
    """

    CONTAINER = 2530

    def _frame(self, screen_id, tops):
        nodes = [
            {'i': 0, 'p': -1, 'c': 'FrameLayout', 'r': '', 'b': '0,0,1600,2560',
             't': '', 'd': '', 'k': False, 's': False},
            {'i': 1, 'p': 0, 'c': 'RecyclerView', 'r': 'pdd', 'b': f'0,0,1600,{self.CONTAINER}',
             't': '', 'd': '', 'k': False, 's': True},
        ]
        for offset, (title, top) in enumerate(tops, start=2):
            nodes.append({'i': offset, 'p': 1, 'c': 'View', 'r': 'tv_title',
                          'b': f'0,{top},700,{top + 60}', 't': title, 'd': title,
                          'k': False, 's': False})
        return {'screen_id': screen_id, 'ts': '2026-11-04 20:00:00', 'page': 'list',
                'keyword': '夹具词', 'screen': {'nodes': nodes}}

    def _gate(self, frames):
        tmp = tempfile.mkdtemp(prefix='pdd-cadence-')
        original = audit.RAW
        try:
            os.makedirs(os.path.join(tmp, 'screens'))
            with open(os.path.join(tmp, 'screens', 'screens_20261104_200000.jsonl'),
                      'w', encoding='utf-8') as handle:
                for frame in frames:
                    handle.write(json.dumps(frame, ensure_ascii=False) + '\n')
            audit.RAW = tmp
            with redirect_stdout(io.StringIO()) as out:
                code = audit.main(['--cadence'])
            return code, out.getvalue()
        finally:
            audit.RAW = original
            shutil.rmtree(tmp, ignore_errors=True)

    _FIRST = [(f'商品{i}', 100 + 400 * i) for i in range(6)]

    def test_full_page_jump_fails(self):
        # 走一整个容器高：只剩顶上两张卡还在屏里，位移 100% —— 这就是改之前 2530px 那一版
        jumped = [(f'商品{i}', 100 + 400 * i - self.CONTAINER) for i in (4, 5)]
        jumped += [(f'新款{i}', 100 + 400 * i) for i in range(6)]
        code, text = self._gate([
            self._frame('20261104_200000-1', self._FIRST),
            self._frame('20261104_200000-2', jumped),
        ])
        self.assertEqual(code, 1)
        self.assertIn('滑过头', text)

    def test_row_high_step_passes(self):
        # 走 35%（两列瀑布流一行）：上一屏六张卡全留在这一屏，只是各往上挪了 885px
        moved = [(title, top - 885) for title, top in self._FIRST]
        moved += [(f'新款{i}', 1615 + 400 * i) for i in range(2)]
        code, text = self._gate([
            self._frame('20261104_200000-1', self._FIRST),
            self._frame('20261104_200000-2', moved),
        ])
        self.assertEqual(code, 0, text)
        self.assertIn('35%', text)

    def test_pairs_without_shared_card_are_the_worst_case(self):
        # 相邻两屏一张同名卡都对不上 = 每一滑都把中间整屏商品跳过去了；
        # 没有锚点就量不出位移，这一项不能让它悄悄放行
        fresh = [(f'别的{i}', 100 + 400 * i) for i in range(6)]
        code, text = self._gate([
            self._frame('20261104_200000-1', self._FIRST),
            self._frame('20261104_200000-2', fresh),
        ])
        self.assertEqual(code, 1)
        self.assertIn('无公共卡 1 对', text)
        self.assertIn('滑过头', text)


class StoreTest(unittest.TestCase):
    """规范化存档：同一份 raw 建两次内容逐行相同；行数、时间戳、缺字段都得和现算口径对上。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='pdd-store-')
        cls.raw = os.path.join(cls.tmp, 'raw')
        cls._write_raw(cls.raw)
        cls.db = os.path.join(cls.tmp, 'pdd.sqlite')
        cls.counts = store.build(cls.raw, cls.db)
        cls.conn = sqlite3.connect(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @staticmethod
    def _write_raw(raw):
        for kind in ('screens', 'events', 'keywords'):
            os.makedirs(os.path.join(raw, kind), exist_ok=True)
        detail = load('detail_d0.json')
        # 同一张卡片滚到第二屏：库里应该是一件商品 + 两条命中
        second = dict(detail, screen_id='fixture-d1', detail_screen=1, ts='2026-11-04 00:00:04')
        # 节点全空的详情屏：什么字段都解析不出来，只能留 NULL，不能补 0
        empty = {'screen_id': 'fixture-d2', 'ts': '2026-11-04 00:00:08', 'page': 'detail',
                 'keyword': '充电宝', 'entry_text': '', 'card_key': '', 'detail_screen': 0,
                 'mode': 'full',
                 'screen': {'package': 'com.xunmeng.pinduoduo', 'activity': 'FrameLayout',
                            'size': '1600x2560', 'nodes': []}}
        screens = [load('list_pdd.json'), detail, second, empty]
        with open(os.path.join(raw, 'screens', 'screens_20261104_000000.jsonl'), 'w',
                  encoding='utf-8') as handle:
            for record in screens:
                handle.write(json.dumps(record, ensure_ascii=False) + '\n')
        events = [
            {'type': 'session_start', 'ts': '2026-11-04 00:00:00', 'keyword': '充电宝'},
            {'type': 'card_seen', 'ts': '2026-11-04 00:00:01', 'keyword': '充电宝',
             'card': {'rank': 0, 'title': detail['card_key'], 'card_key': detail['card_key'],
                      'price': 78.9, 'sales_count': 301000}},
        ]
        with open(os.path.join(raw, 'events', 'events_20261104_000000.jsonl'), 'w',
                  encoding='utf-8') as handle:
            for record in events:
                handle.write(json.dumps(record, ensure_ascii=False) + '\n')
            handle.write('{"type":"card_seen","ts":\n')  # 设备断电留下的半行
        keywords = [
            {'ts': '2026-11-04 00:00:00', 'keyword': '充电宝', 'source': 'seed', 'parent': '',
             'depth': 0, 'status': 'pending', 'note': ''},
            {'ts': '2026-11-04 00:00:09', 'keyword': '充电宝', 'source': 'seed', 'parent': '',
             'depth': 0, 'status': 'done', 'note': '详情队列已清空'},
            {'ts': '2026-11-04 00:00:10', 'keyword': '钢丝球', 'source': 'suggest', 'parent': '充电宝',
             'depth': 1, 'status': 'running', 'note': ''},
        ]
        with open(os.path.join(raw, 'keywords', 'keywords.jsonl'), 'w', encoding='utf-8') as handle:
            for record in keywords:
                handle.write(json.dumps(record, ensure_ascii=False) + '\n')

    def _one(self, sql, *args):
        return self.conn.execute(sql, args).fetchone()

    def test_rebuild_is_byte_for_byte_identical(self):
        again = os.path.join(self.tmp, 'again.sqlite')
        store.build(self.raw, again)
        with sqlite3.connect(self.db) as first, sqlite3.connect(again) as second:
            self.assertEqual('\n'.join(first.iterdump()), '\n'.join(second.iterdump()))

    def test_verify_agrees_with_recomputed_counts(self):
        self.assertEqual([], store.verify(self.db, self.raw))
        self.assertEqual(4, self.counts['screen'])
        self.assertEqual(2, self.counts['event'])
        self.assertEqual(1, self.counts['bad_lines'])

    def test_gate_blocks_when_a_row_is_missing(self):
        """control：库里少一行，--check 必须报红，不能闷声放行。"""
        broken = os.path.join(self.tmp, 'broken.sqlite')
        store.build(self.raw, broken)
        handle = sqlite3.connect(broken)
        try:
            handle.execute('DELETE FROM product WHERE price IS NOT NULL')
            handle.commit()
        finally:
            handle.close()
        problems = store.verify(broken, self.raw)
        self.assertTrue(any('product' in line for line in problems), problems)

    def test_detail_screens_merge_into_one_product_with_hits(self):
        row = self._one('SELECT screen_count, session_count, sessions FROM product WHERE card_key = ?',
                        'cp13')
        self.assertEqual((2, 1, '20261104_000000'), row)
        hits = self.conn.execute(
            'SELECT screen_id, detail_screen, ts FROM product_hit WHERE card_key = ? ORDER BY screen_id',
            ('cp13',)).fetchall()
        # 夹具本身是详情第 2 屏，副本也是 1：两屏各留一条命中，商品只有一行
        self.assertEqual([('fixture-d0', 1, '2026-11-04 00:00:00'),
                          ('fixture-d1', 1, '2026-11-04 00:00:04')], hits)

    def test_missing_fields_stay_null_and_are_recorded(self):
        row = self._one('SELECT identity_kind, title, price, sales_count, missing_fields '
                        "FROM product WHERE card_key = 'fixture-d2'")
        self.assertEqual('screen_fallback', row[0])
        self.assertIsNone(row[1])
        self.assertIsNone(row[2])   # 缺价就是 NULL
        self.assertIsNone(row[3])
        self.assertEqual('title,price,sales_count', row[4])

    def test_timestamps_are_normalized_with_date_and_epoch(self):
        ts, date, epoch = self._one("SELECT ts, date, ts_epoch FROM screen WHERE screen_id = 'fixture-d1'")
        expected = int(datetime.datetime.strptime('2026-11-04 00:00:04', '%Y-%m-%d %H:%M:%S').timestamp())
        self.assertEqual(('2026-11-04 00:00:04', '2026-11-04', expected), (ts, date, epoch))
        self.assertEqual(0, self._one('SELECT COUNT(*) FROM screen WHERE date <> ? OR ts_epoch IS NULL',
                                      '2026-11-04')[0])

    def test_types_are_normalized(self):
        price, is_ad, sales = self._one(
            'SELECT price, is_ad, sales_count FROM list_card ORDER BY card_id LIMIT 1')
        self.assertIsInstance(price, float)
        self.assertIn(is_ad, (0, 1))
        self.assertTrue(sales is None or isinstance(sales, int))
        self.assertEqual(0, self._one('SELECT COUNT(*) FROM list_card WHERE price = 0 AND price_text NOT LIKE ?',
                                      '%0%')[0])

    def test_lists_live_in_child_tables(self):
        params = self.conn.execute(
            'SELECT name, value FROM product_param WHERE card_key = ? ORDER BY position', ('cp13',)).fetchall()
        self.assertTrue(any(name == '防护功能' for name, _ in params), params)
        kinds = {row[0] for row in self.conn.execute(
            'SELECT DISTINCT kind FROM product_tag WHERE card_key = ?', ('cp13',))}
        self.assertIn('services', kinds)
        tags = self.conn.execute(
            'SELECT COUNT(*) FROM list_card_tag WHERE text = ?', ('限购1件!',)).fetchone()[0]
        self.assertGreater(tags, 0)

    def test_keyword_status_takes_the_latest_record(self):
        row = self._one("SELECT status, queued_count, first_ts, last_ts FROM keyword WHERE keyword = '充电宝'")
        self.assertEqual(('done', 2, '2026-11-04 00:00:00', '2026-11-04 00:00:09'), row)
        self.assertEqual(2, self._one('SELECT COUNT(*) FROM keyword')[0])
        self.assertEqual(1, self._one('SELECT COUNT(*) FROM session')[0])

    def test_csv_export_reads_back_from_the_database(self):
        out = os.path.join(self.tmp, 'csv')
        written = store.export_csv(self.db, out)
        self.assertEqual(4, len(written))
        with open(os.path.join(out, 'products.csv'), encoding='utf-8-sig') as handle:
            rows = list(csv.reader(handle))
        expected = self.conn.execute('SELECT COUNT(*) FROM product').fetchone()[0]
        self.assertEqual(expected, len(rows) - 1)
        self.assertIn('card_key', rows[0])
        self.assertEqual(expected, 2)


if __name__ == '__main__':
    unittest.main()

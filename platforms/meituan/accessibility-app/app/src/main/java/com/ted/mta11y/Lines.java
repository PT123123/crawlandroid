package com.ted.mta11y;

import java.util.ArrayList;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 解析共享口径：文本行结构 + 金额/正则。全部移植自 meituan/code/scrape.py / parse_detail.py。
 * 本类是纯 Java（不 import android.*），让 tools/SelfTest.java 可以用 javac 直接编译，
 * 拿 data/work/ 里留存的真机 uiautomator dump 离线验证解析结果。
 */
public final class Lines {

    private Lines() {}

    /** 一行可见文本。字段语义与 python 侧 nodes_of 的节点字典一致。 */
    public static final class Ln {
        public String t = "";
        public int x1, y1, x2, y2;
        public String rid = "";

        public int cx() { return (x1 + x2) / 2; }
        public int cy() { return (y1 + y2) / 2; }

        @Override public String toString() {
            return "\"" + t + "\"[" + x1 + "," + y1 + "][" + x2 + "," + y2 + "]";
        }
    }

    /** python：s.replace('\u2006', ' ') —— 美团把数字里的窄空格当千分位用 */
    public static String norm(String s) {
        return s == null ? "" : s.replace("\u2006", " ");
    }

    private static final Pattern AMOUNT = Pattern.compile("(\\d[\\d,]*(?:\\.\\d+)?)");

    /** python _amount：第一个数字串（可含千分位逗号），没有则 null */
    public static Double amount(String s) {
        Matcher m = AMOUNT.matcher(norm(s));
        if (!m.find()) return null;
        try {
            return Double.parseDouble(m.group(1).replace(",", ""));
        } catch (NumberFormatException e) {
            return null;
        }
    }

    public static double round2(double v) {
        return Math.round(v * 100.0) / 100.0;
    }

    public static boolean matches(Pattern p, String s) {
        return p.matcher(s).find();
    }

    public static boolean lookingAt(Pattern p, String s) {
        return p.matcher(s).lookingAt();
    }

    // ---- 以下正则逐字取自 scrape.py ----

    /** scrape.py STATUS_WORDS：少了任何一个写法，整屏就解析成 0 张卡 */
    public static final String[] STATUS_WORDS = {
            "待评价", "已完成", "订单完成", "待收货", "待使用", "待付款", "退款", "售后", "已取消",
            "交易关闭", "交易成功", "已评价", "退款成功", "配送中", "待接单", "已送达", "即将送达",
            "待消费", "已使用", "已退款", "已发货", "待发货", "已签收"};

    /** 退款/售后卡片显示的是退回的钱，不是账单 */
    public static final String[] REFUND_WORDS = {"退款", "售后", "已退款", "退款成功", "部分退款"};

    /** scrape.py PAGER：列表容器的无障碍描述，N 是选中的 chip，不是页码 */
    public static final Pattern PAGER = Pattern.compile("^第\\d+页，共\\d+页$");

    /** 推广卡店名特征（scrape.py PROMO_CARD） */
    public static final Pattern PROMO_CARD = Pattern.compile(
            "优惠专区|秒杀|频道|神券|红包|领券|借钱|提现|外卖会员|大牌|吃喝玩乐|推荐|你可能喜欢");

    /** scrape.py CARD_NOISE：卡面上不是商品名的行 */
    public static final Pattern CARD_NOISE = Pattern.compile(
            "^(更多|领神券|再来一单|查看券码|立即预约|评价|去评价|开发票|申请退款|删除订单|去打卡|分享"
                    + "|下单|消费时间|付款时间|有效期|送至|距您|周一至周日|免预约|多店可用|随时退|过期退"
                    + "|待使用券码|第\\d+页|查看全部|常见问题|实付|合计|共[\\s\\u2006]*\\d)");

    /** scrape.py COUPON */
    public static final Pattern COUPON = Pattern.compile("有效期|查看券码|立即预约|券码|待使用");

    /** 卡面时间行（下单/消费时间/付款时间） */
    public static final Pattern CARD_TIME = Pattern.compile("^(下单|消费时间|付款时间)");

    /** 共N件 */
    public static final Pattern COUNT_TXT = Pattern.compile("^共[\\s\\u2006]*\\d+[\\s\\u2006]*件$");

    /** 纯数字标点行（card_dish 排除） */
    public static final Pattern ONLY_NUMS = Pattern.compile("^[\\d.,¥￥/|]+$");

    /** parse_detail.py STOP_WORDS */
    public static final boolean isStopWord(String t) {
        switch (t) {
            case "商品费用": case "专属权益": case "订单信息": case "更多推荐": case "实付":
            case "实付款": case "查看更多": case "展开更多":
            case "更多超值套餐即将上架，敬请期待！":
                return true;
            default:
                return false;
        }
    }

    /** parse_detail.py 名字行排除（starts-with 语义） */
    public static final Pattern NAME_EXCLUDE = Pattern.compile(
            "^(规格|数量|实付|¥|￥|[0-9]|第|\\[|查看更多|展开商品|发现同款)");

    /** parse_detail.py 店铺行（详情页头部的店铺名） */
    public static final Pattern SHOP_DETAIL = Pattern.compile("(超市|小吃|店)）|(超市|小吃|店)\\)");

    /** scrape.py KV_LABEL：订单信息区的标签词尾 */
    public static final Pattern KV_LABEL = Pattern.compile("(时间|号码|方式|地址|备注|骑手|服务|人)$");

    /** 纯数字标点（kv 值排除） */
    public static final Pattern KV_NUMS = Pattern.compile("^[\\d.,]+$");

    /** 展开商品信息 */
    public static final Pattern EXPAND = Pattern.compile("^展开商品");

    /** 从文本行文件加载（tools/xml_to_lines.py 的输出格式），供离线自测 */
    public static List<Ln> loadFile(String path) throws Exception {
        List<Ln> out = new ArrayList<>();
        for (String line : java.nio.file.Files.readAllLines(java.nio.file.Paths.get(path), java.nio.charset.StandardCharsets.UTF_8)) {
            if (line.isEmpty()) continue;
            String[] parts = new String[5];
            int idx = 0, start = 0;
            for (int i = 0; i < line.length() && idx < 4; i++) {
                if (line.charAt(i) == '\t' && (i == 0 || line.charAt(i - 1) != '\\')) {
                    parts[idx++] = line.substring(start, i);
                    start = i + 1;
                }
            }
            parts[4] = line.substring(start);
            Ln n = new Ln();
            n.x1 = Integer.parseInt(parts[0]);
            n.y1 = Integer.parseInt(parts[1]);
            n.x2 = Integer.parseInt(parts[2]);
            n.y2 = Integer.parseInt(parts[3]);
            n.t = unescape(parts[4]);
            out.add(n);
        }
        return out;
    }

    static String unescape(String s) {
        StringBuilder sb = new StringBuilder(s.length());
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '\\' && i + 1 < s.length()) {
                char d = s.charAt(++i);
                switch (d) {
                    case 't': sb.append('\t'); break;
                    case 'n': sb.append('\n'); break;
                    case 'r': sb.append('\r'); break;
                    case '\\': sb.append('\\'); break;
                    default: sb.append(d);
                }
            } else {
                sb.append(c);
            }
        }
        return sb.toString();
    }
}

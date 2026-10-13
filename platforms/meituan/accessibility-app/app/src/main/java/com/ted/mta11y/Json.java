package com.ted.mta11y;

import java.util.List;
import java.util.Map;

/**
 * 保序 JSON 写入器。org.json 的 JSONObject 用 HashMap，字段顺序不稳定，
 * 而这里的记录要和 adb/H5 侧的 jsonl 并排读，字段顺序保持一致可读性天差地别。
 * 只支持本工程用到的类型：Json / String / Number / Boolean / null / Map / List。
 */
public final class Json {

    private final java.util.LinkedHashMap<String, Object> m = new java.util.LinkedHashMap<>();

    public static Json o() {
        return new Json();
    }

    public Json put(String k, Object v) {
        m.put(k, v);
        return this;
    }

    public Object get(String k) {
        return m.get(k);
    }

    public String render() {
        StringBuilder sb = new StringBuilder(256);
        write(sb, this);
        return sb.toString();
    }

    static void write(StringBuilder sb, Object v) {
        if (v == null) {
            sb.append("null");
        } else if (v instanceof Json) {
            sb.append('{');
            boolean first = true;
            for (Map.Entry<String, Object> e : ((Json) v).m.entrySet()) {
                if (!first) sb.append(',');
                first = false;
                str(sb, e.getKey());
                sb.append(':');
                write(sb, e.getValue());
            }
            sb.append('}');
        } else if (v instanceof Map) {
            Json tmp = o();
            for (Map.Entry<String, Object> e : ((Map<String, Object>) v).entrySet()) {
                tmp.m.put(e.getKey(), e.getValue());
            }
            write(sb, tmp);
        } else if (v instanceof List) {
            sb.append('[');
            boolean first = true;
            for (Object x : (List<Object>) v) {
                if (!first) sb.append(',');
                first = false;
                write(sb, x);
            }
            sb.append(']');
        } else if (v instanceof String) {
            str(sb, (String) v);
        } else if (v instanceof Boolean || v instanceof Number) {
            sb.append(v);
        } else if (v instanceof Double || v instanceof Float) {
            double d = ((Number) v).doubleValue();
            if (d == Math.rint(d) && !Double.isInfinite(d) && Math.abs(d) < 1e15) {
                long l = (long) d;
                sb.append(d == l ? String.valueOf(l) : String.valueOf(d));
            } else {
                sb.append(d);
            }
        } else {
            str(sb, String.valueOf(v));
        }
    }

    static void str(StringBuilder sb, String s) {
        sb.append('"');
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"': sb.append("\\\""); break;
                case '\\': sb.append("\\\\"); break;
                case '\n': sb.append("\\n"); break;
                case '\r': sb.append("\\r"); break;
                case '\t': sb.append("\\t"); break;
                default:
                    if (c < 0x20) sb.append(String.format("\\u%04x", (int) c));
                    else sb.append(c);
            }
        }
        sb.append('"');
    }
}

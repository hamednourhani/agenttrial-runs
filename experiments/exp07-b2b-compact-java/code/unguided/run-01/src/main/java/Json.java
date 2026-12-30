import java.math.BigInteger;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Minimal, dependency-free JSON value model plus serializer.
 *
 * Numbers keep their raw literal text so that integrality can be checked
 * strictly (e.g. "100.0" and "1e2" are NOT integers).
 */
public final class Json {

    public enum Kind { OBJECT, ARRAY, STRING, NUMBER, BOOL, NULL }

    public final Kind kind;
    private final LinkedHashMap<String, Json> obj;
    private final ArrayList<Json> arr;
    private final String text;      // string value, or raw numeric literal
    private final boolean boolValue;

    private Json(Kind kind, LinkedHashMap<String, Json> obj, ArrayList<Json> arr, String text, boolean boolValue) {
        this.kind = kind;
        this.obj = obj;
        this.arr = arr;
        this.text = text;
        this.boolValue = boolValue;
    }

    public static Json object() {
        return new Json(Kind.OBJECT, new LinkedHashMap<>(), null, null, false);
    }

    public static Json array() {
        return new Json(Kind.ARRAY, null, new ArrayList<>(), null, false);
    }

    public static Json of(String s) {
        return new Json(Kind.STRING, null, null, s, false);
    }

    public static Json of(boolean b) {
        return new Json(Kind.BOOL, null, null, null, b);
    }

    public static Json of(BigInteger v) {
        return new Json(Kind.NUMBER, null, null, v.toString(), false);
    }

    public static Json of(long v) {
        return of(BigInteger.valueOf(v));
    }

    /** Creates a number node from a raw literal (as captured by the parser). */
    public static Json number(String raw) {
        return new Json(Kind.NUMBER, null, null, raw, false);
    }

    public static Json nullValue() {
        return new Json(Kind.NULL, null, null, null, false);
    }

    // ---------- builders ----------

    public Json put(String key, Json value) {
        obj.put(key, value);
        return this;
    }

    public Json put(String key, String value) {
        obj.put(key, Json.of(value));
        return this;
    }

    public Json put(String key, BigInteger value) {
        obj.put(key, Json.of(value));
        return this;
    }

    public Json put(String key, long value) {
        obj.put(key, Json.of(value));
        return this;
    }

    public Json add(Json value) {
        arr.add(value);
        return this;
    }

    // ---------- accessors ----------

    public Json get(String key) {
        if (kind != Kind.OBJECT || obj == null) return null;
        return obj.get(key);
    }

    public boolean has(String key) {
        return kind == Kind.OBJECT && obj != null && obj.containsKey(key);
    }

    public List<Json> items() {
        return kind == Kind.ARRAY ? arr : null;
    }

    public String asString() {
        return text;
    }

    public boolean asBoolean() {
        return boolValue;
    }

    /** True only when this node is a JSON number written as an integer literal. */
    public boolean isStrictInteger() {
        if (kind != Kind.NUMBER || text == null) return false;
        String t = text;
        int i = 0;
        if (i < t.length() && t.charAt(i) == '-') i++;
        if (i >= t.length()) return false;
        if (t.charAt(i) == '0' && i + 1 != t.length()) return false;
        for (int j = i; j < t.length(); j++) {
            char c = t.charAt(j);
            if (c < '0' || c > '9') return false;
        }
        return true;
    }

    public BigInteger bigInt() {
        return new BigInteger(text);
    }

    // ---------- serialization ----------

    public String toJson() {
        StringBuilder sb = new StringBuilder();
        write(sb);
        return sb.toString();
    }

    private void write(StringBuilder sb) {
        switch (kind) {
            case OBJECT -> {
                sb.append('{');
                boolean first = true;
                for (Map.Entry<String, Json> e : obj.entrySet()) {
                    if (!first) sb.append(',');
                    first = false;
                    quote(sb, e.getKey());
                    sb.append(':');
                    e.getValue().write(sb);
                }
                sb.append('}');
            }
            case ARRAY -> {
                sb.append('[');
                for (int i = 0; i < arr.size(); i++) {
                    if (i > 0) sb.append(',');
                    arr.get(i).write(sb);
                }
                sb.append(']');
            }
            case STRING -> quote(sb, text);
            case NUMBER -> sb.append(text);
            case BOOL -> sb.append(boolValue ? "true" : "false");
            case NULL -> sb.append("null");
        }
    }

    private static void quote(StringBuilder sb, String s) {
        sb.append('"');
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"' -> sb.append("\\\"");
                case '\\' -> sb.append("\\\\");
                case '\b' -> sb.append("\\b");
                case '\f' -> sb.append("\\f");
                case '\n' -> sb.append("\\n");
                case '\r' -> sb.append("\\r");
                case '\t' -> sb.append("\\t");
                default -> {
                    if (c < 0x20) {
                        sb.append(String.format("\\u%04x", (int) c));
                    } else {
                        sb.append(c);
                    }
                }
            }
        }
        sb.append('"');
    }
}

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Dependency-free JSON value model with a strict parser and serializer.
 * Numbers keep their raw source text so callers can tell strict integer
 * literals (100) from non-integral ones (100.0, 1e2).
 */
public final class Json {

    public static final int OBJECT = 0;
    public static final int ARRAY = 1;
    public static final int STRING = 2;
    public static final int NUMBER = 3;
    public static final int BOOLEAN = 4;
    public static final int NULL = 5;

    private static final char QU = (char) 34;
    private static final char BS = (char) 92;

    public static final Json NULL_VALUE = new Json(NULL, null, null, null, false);

    public final int kind;
    public final LinkedHashMap<String, Json> members;
    public final List<Json> elements;
    public final String text;
    public final boolean flag;

    private Json(int kind, LinkedHashMap<String, Json> members, List<Json> elements, String text, boolean flag) {
        this.kind = kind;
        this.members = members;
        this.elements = elements;
        this.text = text;
        this.flag = flag;
    }

    public static Json object() {
        return new Json(OBJECT, new LinkedHashMap<String, Json>(), null, null, false);
    }

    public static Json array() {
        return new Json(ARRAY, null, new ArrayList<Json>(), null, false);
    }

    public static Json of(String value) {
        return new Json(STRING, null, null, value == null ? "" : value, false);
    }

    public static Json of(long value) {
        return new Json(NUMBER, null, null, Long.toString(value), false);
    }

    public static Json of(boolean value) {
        return new Json(BOOLEAN, null, null, null, value);
    }

    public Json put(String key, Json value) {
        members.put(key, value);
        return this;
    }

    public Json put(String key, String value) {
        return put(key, of(value));
    }

    public Json put(String key, long value) {
        return put(key, of(value));
    }

    public Json add(Json value) {
        elements.add(value);
        return this;
    }

    public Json get(String key) {
        return members == null ? null : members.get(key);
    }

    public boolean has(String key) {
        return members != null && members.containsKey(key);
    }

    /**
     * Returns the value as a long when this node is a NUMBER whose raw literal is
     * a strict JSON integer (no decimal point, no exponent). Returns null for
     * non-number nodes, fractions, exponents and out-of-range values.
     */
    public Long strictLong() {
        if (kind != NUMBER || text == null) {
            return null;
        }
        if (!isIntegerLiteral(text)) {
            return null;
        }
        try {
            return Long.valueOf(Long.parseLong(text));
        } catch (NumberFormatException e) {
            return null;
        }
    }

    private static boolean isIntegerLiteral(String s) {
        int n = s.length();
        if (n == 0) {
            return false;
        }
        int i = 0;
        if (s.charAt(0) == '-') {
            i = 1;
            if (n == 1) {
                return false;
            }
        }
        char c = s.charAt(i);
        if (c == '0') {
            i++;
        } else if (c >= '1' && c <= '9') {
            i++;
            while (i < n && s.charAt(i) >= '0' && s.charAt(i) <= '9') {
                i++;
            }
        } else {
            return false;
        }
        return i == n;
    }

    // ---------------------------------------------------------------
    // Serialization
    // ---------------------------------------------------------------

    public static String write(Json value) {
        StringBuilder sb = new StringBuilder();
        writeValue(value, sb);
        return sb.toString();
    }

    private static void writeValue(Json value, StringBuilder sb) {
        if (value == null) {
            sb.append("null");
            return;
        }
        switch (value.kind) {
            case NULL:
                sb.append("null");
                break;
            case BOOLEAN:
                sb.append(value.flag ? "true" : "false");
                break;
            case NUMBER:
                sb.append(value.text);
                break;
            case STRING:
                writeString(value.text, sb);
                break;
            case ARRAY:
                sb.append('[');
                for (int i = 0; i < value.elements.size(); i++) {
                    if (i > 0) {
                        sb.append(',');
                    }
                    writeValue(value.elements.get(i), sb);
                }
                sb.append(']');
                break;
            case OBJECT:
                sb.append('{');
                boolean first = true;
                for (Map.Entry<String, Json> entry : value.members.entrySet()) {
                    if (!first) {
                        sb.append(',');
                    }
                    first = false;
                    writeString(entry.getKey(), sb);
                    sb.append(':');
                    writeValue(entry.getValue(), sb);
                }
                sb.append('}');
                break;
            default:
                sb.append("null");
        }
    }

    private static void writeString(String s, StringBuilder sb) {
        sb.append(QU);
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == QU) {
                sb.append(BS).append(QU);
            } else if (c == BS) {
                sb.append(BS).append(BS);
            } else if (c == 8) {
                sb.append(BS).append('b');
            } else if (c == 12) {
                sb.append(BS).append('f');
            } else if (c == 10) {
                sb.append(BS).append('n');
            } else if (c == 13) {
                sb.append(BS).append('r');
            } else if (c == 9) {
                sb.append(BS).append('t');
            } else if (c < 32) {
                sb.append(BS).append('u');
                String hex = Integer.toHexString(c);
                for (int p = hex.length(); p < 4; p++) {
                    sb.append('0');
                }
                sb.append(hex);
            } else {
                sb.append(c);
            }
        }
        sb.append(QU);
    }

    // ---------------------------------------------------------------
    // Parsing
    // ---------------------------------------------------------------

    public static final class JsonException extends RuntimeException {
        private static final long serialVersionUID = 1L;

        public JsonException(String message) {
            super(message);
        }
    }

    public static Json parse(String input) {
        if (input == null) {
            throw new JsonException("empty input");
        }
        Parser parser = new Parser(input);
        parser.skipWhitespace();
        Json value = parser.parseValue();
        parser.skipWhitespace();
        if (!parser.atEnd()) {
            throw new JsonException("unexpected trailing content at index " + parser.position);
        }
        return value;
    }

    private static final class Parser {
        private final String source;
        private int position;

        Parser(String source) {
            this.source = source;
        }

        boolean atEnd() {
            return position >= source.length();
        }

        void skipWhitespace() {
            while (position < source.length()) {
                char c = source.charAt(position);
                if (c == ' ' || c == 9 || c == 10 || c == 13) {
                    position++;
                } else {
                    break;
                }
            }
        }

        private static boolean isDigit(char c) {
            return c >= '0' && c <= '9';
        }

        Json parseValue() {
            if (position >= source.length()) {
                throw new JsonException("unexpected end of input");
            }
            char c = source.charAt(position);
            switch (c) {
                case '{':
                    return parseObject();
                case '[':
                    return parseArray();
                case QU:
                    return Json.of(parseString());
                case 't':
                    expectLiteral("true");
                    return Json.of(true);
                case 'f':
                    expectLiteral("false");
                    return Json.of(false);
                case 'n':
                    expectLiteral("null");
                    return NULL_VALUE;
                default:
                    if (c == '-' || isDigit(c)) {
                        return parseNumber();
                    }
                    throw new JsonException("unexpected character at index " + position);
            }
        }

        private void expectLiteral(String literal) {
            if (!source.startsWith(literal, position)) {
                throw new JsonException("invalid literal at index " + position);
            }
            position += literal.length();
        }

        private Json parseObject() {
            position++;
            Json obj = Json.object();
            skipWhitespace();
            if (position < source.length() && source.charAt(position) == '}') {
                position++;
                return obj;
            }
            while (true) {
                skipWhitespace();
                if (position >= source.length() || source.charAt(position) != QU) {
                    throw new JsonException("expected string key at index " + position);
                }
                String key = parseString();
                skipWhitespace();
                if (position >= source.length() || source.charAt(position) != ':') {
                    throw new JsonException("expected ':' at index " + position);
                }
                position++;
                skipWhitespace();
                Json value = parseValue();
                obj.members.put(key, value);
                skipWhitespace();
                if (position >= source.length()) {
                    throw new JsonException("unterminated object");
                }
                char c = source.charAt(position);
                if (c == ',') {
                    position++;
                    continue;
                }
                if (c == '}') {
                    position++;
                    return obj;
                }
                throw new JsonException("expected ',' or '}' at index " + position);
            }
        }

        private Json parseArray() {
            position++;
            Json arr = Json.array();
            skipWhitespace();
            if (position < source.length() && source.charAt(position) == ']') {
                position++;
                return arr;
            }
            while (true) {
                skipWhitespace();
                Json value = parseValue();
                arr.elements.add(value);
                skipWhitespace();
                if (position >= source.length()) {
                    throw new JsonException("unterminated array");
                }
                char c = source.charAt(position);
                if (c == ',') {
                    position++;
                    continue;
                }
                if (c == ']') {
                    position++;
                    return arr;
                }
                throw new JsonException("expected ',' or ']' at index " + position);
            }
        }

        private Json parseNumber() {
            int start = position;
            if (source.charAt(position) == '-') {
                position++;
            }
            if (position >= source.length()) {
                throw new JsonException("invalid number at index " + start);
            }
            char c = source.charAt(position);
            if (c == '0') {
                position++;
            } else if (c >= '1' && c <= '9') {
                position++;
                while (position < source.length() && isDigit(source.charAt(position))) {
                    position++;
                }
            } else {
                throw new JsonException("invalid number at index " + start);
            }
            if (position < source.length() && source.charAt(position) == '.') {
                position++;
                if (position >= source.length() || !isDigit(source.charAt(position))) {
                    throw new JsonException("invalid number at index " + start);
                }
                while (position < source.length() && isDigit(source.charAt(position))) {
                    position++;
                }
            }
            if (position < source.length() && (source.charAt(position) == 'e' || source.charAt(position) == 'E')) {
                position++;
                if (position < source.length() && (source.charAt(position) == '+' || source.charAt(position) == '-')) {
                    position++;
                }
                if (position >= source.length() || !isDigit(source.charAt(position))) {
                    throw new JsonException("invalid number at index " + start);
                }
                while (position < source.length() && isDigit(source.charAt(position))) {
                    position++;
                }
            }
            return new Json(NUMBER, null, null, source.substring(start, position), false);
        }

        private String parseString() {
            position++;
            StringBuilder sb = new StringBuilder();
            while (true) {
                if (position >= source.length()) {
                    throw new JsonException("unterminated string");
                }
                char c = source.charAt(position++);
                if (c == QU) {
                    return sb.toString();
                }
                if (c == BS) {
                    if (position >= source.length()) {
                        throw new JsonException("unterminated escape sequence");
                    }
                    char e = source.charAt(position++);
                    if (e == QU) {
                        sb.append(QU);
                    } else if (e == BS) {
                        sb.append(BS);
                    } else if (e == '/') {
                        sb.append('/');
                    } else if (e == 'b') {
                        sb.append((char) 8);
                    } else if (e == 'f') {
                        sb.append((char) 12);
                    } else if (e == 'n') {
                        sb.append((char) 10);
                    } else if (e == 'r') {
                        sb.append((char) 13);
                    } else if (e == 't') {
                        sb.append((char) 9);
                    } else if (e == 'u') {
                        if (position + 4 > source.length()) {
                            throw new JsonException("invalid unicode escape");
                        }
                        int code = 0;
                        for (int k = 0; k < 4; k++) {
                            char h = source.charAt(position + k);
                            int d;
                            if (h >= '0' && h <= '9') {
                                d = h - '0';
                            } else if (h >= 'a' && h <= 'f') {
                                d = h - 'a' + 10;
                            } else if (h >= 'A' && h <= 'F') {
                                d = h - 'A' + 10;
                            } else {
                                throw new JsonException("invalid unicode escape");
                            }
                            code = code * 16 + d;
                        }
                        position += 4;
                        sb.append((char) code);
                    } else {
                        throw new JsonException("invalid escape sequence at index " + (position - 1));
                    }
                } else if (c < 32) {
                    throw new JsonException("unescaped control character in string");
                } else {
                    sb.append(c);
                }
            }
        }
    }
}

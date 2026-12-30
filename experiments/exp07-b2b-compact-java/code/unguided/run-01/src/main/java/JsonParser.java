/**
 * Recursive-descent JSON parser (RFC 8259 grammar) producing {@link Json} values.
 * Throws IllegalArgumentException on malformed input.
 */
public final class JsonParser {

    private final String s;
    private int pos;

    private JsonParser(String s) {
        this.s = s;
    }

    public static Json parse(String input) {
        if (input == null) throw new IllegalArgumentException("null input");
        JsonParser p = new JsonParser(input);
        p.skipWs();
        Json v = p.parseValue();
        p.skipWs();
        if (p.pos != p.s.length()) throw new IllegalArgumentException("trailing content at position " + p.pos);
        return v;
    }

    private void skipWs() {
        while (pos < s.length()) {
            char c = s.charAt(pos);
            if (c == ' ' || c == '\t' || c == '\n' || c == '\r') pos++;
            else break;
        }
    }

    private Json parseValue() {
        skipWs();
        if (pos >= s.length()) throw new IllegalArgumentException("unexpected end of input");
        char c = s.charAt(pos);
        switch (c) {
            case '{':
                return parseObject();
            case '[':
                return parseArray();
            case '"':
                return Json.of(parseString());
            case 't':
                expectLiteral("true");
                return Json.of(true);
            case 'f':
                expectLiteral("false");
                return Json.of(false);
            case 'n':
                expectLiteral("null");
                return Json.nullValue();
            default:
                if (c == '-' || (c >= '0' && c <= '9')) return parseNumber();
                throw new IllegalArgumentException("unexpected character '" + c + "' at position " + pos);
        }
    }

    private void expectLiteral(String lit) {
        if (!s.startsWith(lit, pos)) throw new IllegalArgumentException("invalid literal at position " + pos);
        pos += lit.length();
    }

    private Json parseObject() {
        pos++; // consume '{'
        Json result = Json.object();
        skipWs();
        if (pos < s.length() && s.charAt(pos) == '}') {
            pos++;
            return result;
        }
        while (true) {
            skipWs();
            if (pos >= s.length() || s.charAt(pos) != '"') {
                throw new IllegalArgumentException("expected object key at position " + pos);
            }
            String key = parseString();
            skipWs();
            if (pos >= s.length() || s.charAt(pos) != ':') {
                throw new IllegalArgumentException("expected ':' at position " + pos);
            }
            pos++;
            Json value = parseValue();
            result.put(key, value);
            skipWs();
            if (pos >= s.length()) throw new IllegalArgumentException("unterminated object");
            char c = s.charAt(pos);
            if (c == ',') {
                pos++;
                continue;
            }
            if (c == '}') {
                pos++;
                return result;
            }
            throw new IllegalArgumentException("expected ',' or '}' at position " + pos);
        }
    }

    private Json parseArray() {
        pos++; // consume '['
        Json result = Json.array();
        skipWs();
        if (pos < s.length() && s.charAt(pos) == ']') {
            pos++;
            return result;
        }
        while (true) {
            Json value = parseValue();
            result.add(value);
            skipWs();
            if (pos >= s.length()) throw new IllegalArgumentException("unterminated array");
            char c = s.charAt(pos);
            if (c == ',') {
                pos++;
                continue;
            }
            if (c == ']') {
                pos++;
                return result;
            }
            throw new IllegalArgumentException("expected ',' or ']' at position " + pos);
        }
    }

    private String parseString() {
        pos++; // consume '"'
        StringBuilder sb = new StringBuilder();
        while (true) {
            if (pos >= s.length()) throw new IllegalArgumentException("unterminated string");
            char c = s.charAt(pos++);
            if (c == '"') return sb.toString();
            if (c == '\\') {
                if (pos >= s.length()) throw new IllegalArgumentException("unterminated escape");
                char e = s.charAt(pos++);
                switch (e) {
                    case '"' -> sb.append('"');
                    case '\\' -> sb.append('\\');
                    case '/' -> sb.append('/');
                    case 'b' -> sb.append('\b');
                    case 'f' -> sb.append('\f');
                    case 'n' -> sb.append('\n');
                    case 'r' -> sb.append('\r');
                    case 't' -> sb.append('\t');
                    case 'u' -> {
                        if (pos + 4 > s.length()) throw new IllegalArgumentException("bad unicode escape");
                        String hex = s.substring(pos, pos + 4);
                        for (int i = 0; i < hex.length(); i++) {
                            char h = hex.charAt(i);
                            boolean ok = (h >= '0' && h <= '9') || (h >= 'a' && h <= 'f') || (h >= 'A' && h <= 'F');
                            if (!ok) throw new IllegalArgumentException("bad unicode escape");
                        }
                        sb.append((char) Integer.parseInt(hex, 16));
                        pos += 4;
                    }
                    default -> throw new IllegalArgumentException("invalid escape '\\" + e + "'");
                }
            } else if (c < 0x20) {
                throw new IllegalArgumentException("unescaped control character in string");
            } else {
                sb.append(c);
            }
        }
    }

    private Json parseNumber() {
        int start = pos;
        if (pos < s.length() && s.charAt(pos) == '-') pos++;
        if (pos >= s.length()) throw new IllegalArgumentException("invalid number");
        char c = s.charAt(pos);
        if (c == '0') {
            pos++;
        } else if (c >= '1' && c <= '9') {
            while (pos < s.length() && isDigit(s.charAt(pos))) pos++;
        } else {
            throw new IllegalArgumentException("invalid number at position " + start);
        }
        if (pos < s.length() && s.charAt(pos) == '.') {
            pos++;
            int digitsStart = pos;
            while (pos < s.length() && isDigit(s.charAt(pos))) pos++;
            if (pos == digitsStart) throw new IllegalArgumentException("invalid number fraction");
        }
        if (pos < s.length() && (s.charAt(pos) == 'e' || s.charAt(pos) == 'E')) {
            pos++;
            if (pos < s.length() && (s.charAt(pos) == '+' || s.charAt(pos) == '-')) pos++;
            int digitsStart = pos;
            while (pos < s.length() && isDigit(s.charAt(pos))) pos++;
            if (pos == digitsStart) throw new IllegalArgumentException("invalid number exponent");
        }
        return Json.number(s.substring(start, pos));
    }

    private static boolean isDigit(char c) {
        return c >= '0' && c <= '9';
    }
}

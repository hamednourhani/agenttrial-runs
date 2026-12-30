import java.util.List;
import java.util.Map;

/**
 * Accessors that enforce the request validation rules shared by every operation:
 * non-empty (trimmed) strings, strict integral numbers, and structural types.
 */
public final class Req {

    private final Map<String, Object> body;

    public Req(Map<String, Object> body) {
        if (body == null) {
            throw new ApiException(ApiException.INVALID_REQUEST, "request must be a JSON object");
        }
        this.body = body;
    }

    @SuppressWarnings("unchecked")
    public static Map<String, Object> asObject(Object value, String what) {
        if (value instanceof Map<?, ?> m) {
            return (Map<String, Object>) m;
        }
        throw ApiException.validation(what + " must be a JSON object");
    }

    /** Raw value for the key, or null when absent. */
    public Object raw(String key) {
        return body.get(key);
    }

    /** A non-empty string after trimming whitespace. */
    public String nonEmptyString(String key) {
        Object value = body.get(key);
        if (!(value instanceof String s)) {
            throw ApiException.validation("'" + key + "' must be a string");
        }
        String trimmed = s.trim();
        if (trimmed.isEmpty()) {
            throw ApiException.validation("'" + key + "' must be a non-empty string");
        }
        return trimmed;
    }

    /**
     * Optional non-empty string: an absent key or explicit JSON null yields null, while
     * any present non-null value must be a non-empty string (trimmed).
     */
    public String optionalNonEmptyString(String key) {
        Object value = body.get(key);
        if (value == null) {
            return null;
        }
        if (!(value instanceof String s)) {
            throw ApiException.validation("'" + key + "' must be a string");
        }
        String trimmed = s.trim();
        if (trimmed.isEmpty()) {
            throw ApiException.validation("'" + key + "' must be a non-empty string");
        }
        return trimmed;
    }

    /** Strict JSON integer (no float, boolean, string or null) that is >= min. */
    public long integerAtLeast(String key, long min) {
        long value = strictLong(body.get(key), "'" + key + "'");
        if (value < min) {
            throw ApiException.validation("'" + key + "' must be an integer >= " + min);
        }
        return value;
    }

    /** Strict JSON integer > 0. */
    public long positiveInteger(String key) {
        long value = strictLong(body.get(key), "'" + key + "'");
        if (value <= 0) {
            throw ApiException.validation("'" + key + "' must be an integer > 0");
        }
        return value;
    }

    /**
     * Optional strict JSON integer: an absent key or an explicit JSON null yields null,
     * while any present non-null value must be a strict integral literal >= min.
     */
    public Long optionalIntegral(String key, long min) {
        Object value = body.get(key);
        if (value == null) {
            return null;
        }
        long parsed = strictLong(value, "'" + key + "'");
        if (parsed < min) {
            throw ApiException.validation("'" + key + "' must be an integer >= " + min);
        }
        return parsed;
    }

    public List<Object> requireList(String key) {
        Object value = body.get(key);
        if (value instanceof List<?> list) {
            @SuppressWarnings("unchecked")
            List<Object> result = (List<Object>) list;
            return result;
        }
        throw ApiException.validation("'" + key + "' must be a JSON array");
    }

    /** Accepts only strict integral JSON number literals; rejects everything else. */
    public static long strictLong(Object value, String what) {
        if (value instanceof Json.JsonNumber n) {
            Long parsed = n.asStrictLong();
            if (parsed != null) {
                return parsed.longValue();
            }
            throw ApiException.validation(what + " must be a strict JSON integer");
        }
        throw ApiException.validation(what + " must be a strict JSON integer");
    }

    /** Accepts only a real JSON boolean (true/false); rejects strings, numbers and null. */
    public static boolean strictBool(Object value, String what) {
        if (value instanceof Boolean b) {
            return b.booleanValue();
        }
        throw ApiException.validation(what + " must be a boolean");
    }

    /**
     * Optional boolean flag: an absent key yields the default, while a present key (even
     * null) must be a strict JSON boolean.
     */
    public boolean optionalBool(String key, boolean defaultValue) {
        if (!body.containsKey(key)) {
            return defaultValue;
        }
        return strictBool(body.get(key), "'" + key + "'");
    }

    /** Validates a non-empty string field inside a nested object (e.g. a PO line). */
    public static String nonEmptyStringFrom(Map<String, Object> map, String key, String what) {
        Object value = map.get(key);
        if (!(value instanceof String s)) {
            throw ApiException.validation(what + " must be a string");
        }
        String trimmed = s.trim();
        if (trimmed.isEmpty()) {
            throw ApiException.validation(what + " must be a non-empty string");
        }
        return trimmed;
    }

    /**
     * Optional non-empty string inside a nested object (e.g. a PO line): absent or null
     * yields null; a present non-null value must be a non-empty string.
     */
    public static String optionalNonEmptyStringFrom(Map<String, Object> map, String key, String what) {
        Object value = map.get(key);
        if (value == null) {
            return null;
        }
        if (!(value instanceof String s)) {
            throw ApiException.validation(what + " must be a string");
        }
        String trimmed = s.trim();
        if (trimmed.isEmpty()) {
            throw ApiException.validation(what + " must be a non-empty string");
        }
        return trimmed;
    }

    public static long positiveIntegerFrom(Map<String, Object> map, String key, String what) {
        long value = strictLong(map.get(key), what);
        if (value <= 0) {
            throw ApiException.validation(what + " must be an integer > 0");
        }
        return value;
    }
}

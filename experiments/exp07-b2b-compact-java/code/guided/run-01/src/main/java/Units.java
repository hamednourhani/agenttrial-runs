import java.util.Set;

/** Unit-of-measure rules shared by every feature that accepts a quantity + unit. */
public final class Units {

    public static final String EACH = "EACH";
    public static final String CASE = "CASE";
    public static final String PALLET = "PALLET";

    private static final Set<String> VALID = Set.of(EACH, CASE, PALLET);

    private Units() {
    }

    /** Validates a unit value and returns it trimmed. */
    public static String requireUnit(Object value, String what) {
        if (!(value instanceof String s)) {
            throw ApiException.validation(what + " must be a string");
        }
        String trimmed = s.trim();
        if (!VALID.contains(trimmed)) {
            throw ApiException.validation(what + " must be one of EACH, CASE, PALLET");
        }
        return trimmed;
    }

    public static long toEach(String unit, long quantity, long unitsPerCase, long casesPerPallet) {
        try {
            switch (unit) {
                case EACH:
                    return quantity;
                case CASE:
                    return Math.multiplyExact(quantity, unitsPerCase);
                case PALLET:
                    return Math.multiplyExact(Math.multiplyExact(quantity, casesPerPallet), unitsPerCase);
                default:
                    throw ApiException.validation("invalid unit: " + unit);
            }
        } catch (ArithmeticException e) {
            throw ApiException.validation("quantity conversion overflow");
        }
    }
}

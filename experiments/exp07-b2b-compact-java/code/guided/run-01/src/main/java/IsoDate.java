import java.time.LocalDate;
import java.time.format.DateTimeFormatter;
import java.time.format.DateTimeParseException;
import java.util.regex.Pattern;

/**
 * Strict ISO calendar-date rules shared by lot expiry tracking and availability queries:
 * exactly ten characters of "YYYY-MM-DD" that resolve to a real calendar day.
 */
public final class IsoDate {

    private static final Pattern SHAPE = Pattern.compile("[0-9]{4}-[0-9]{2}-[0-9]{2}");

    private IsoDate() {
    }

    /**
     * Validates a required date field: only a string of shape "YYYY-MM-DD" naming an
     * existing calendar day is accepted (no trimming, no fractional/incomplete shapes).
     */
    public static String require(Object value, String what) {
        if (!(value instanceof String s)) {
            throw ApiException.validation(what + " must be a string in YYYY-MM-DD format");
        }
        if (!SHAPE.matcher(s).matches()) {
            throw ApiException.validation(what + " must be a strict YYYY-MM-DD date: " + s);
        }
        try {
            LocalDate.parse(s, DateTimeFormatter.ISO_LOCAL_DATE);
        } catch (DateTimeParseException e) {
            throw ApiException.validation(what + " is not a valid calendar date: " + s);
        }
        return s;
    }

    /** Chronological comparison of two already-validated dates (fixed-width, zero-padded). */
    public static int compare(String a, String b) {
        return a.compareTo(b);
    }

    /** Calendar-day arithmetic on an already validated date, rendered back as YYYY-MM-DD. */
    public static String plusDays(String date, long days) {
        LocalDate base = LocalDate.parse(date, DateTimeFormatter.ISO_LOCAL_DATE);
        LocalDate shifted;
        try {
            shifted = base.plusDays(days);
        } catch (java.time.DateTimeException e) {
            throw ApiException.validation("date out of supported range: " + date + " + " + days + " days");
        }
        return shifted.format(DateTimeFormatter.ISO_LOCAL_DATE);
    }
}

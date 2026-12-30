/**
 * Deterministic, monotonic business clock: a single ISO calendar date that may only move
 * forward. Every module that needs "today" (reservation TTLs, optional as_of_date
 * defaulting) reads it from here instead of the wall clock.
 */
public final class BusinessClock {

    /** The current clock date, or null when the clock has never been set. */
    private String today;

    /** Current clock date, or null when unset. */
    public String now() {
        return today;
    }

    public boolean isSet() {
        return today != null;
    }

    /** Moves the clock to an already validated date (callers enforce monotonicity). */
    public void setTo(String date) {
        today = date;
    }

    /** The clock date, or INVALID_STATE when the clock was never set. */
    public String requireSet() {
        if (today == null) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "business clock is not set; call set_clock first");
        }
        return today;
    }

    /** {@code current_clock + days} in ISO form, or INVALID_STATE when the clock is unset. */
    public String requirePlusDays(long days) {
        return IsoDate.plusDays(requireSet(), days);
    }

    /**
     * Optional as_of_date resolution: an explicit (present, non-null) value always wins and
     * is validated as a strict ISO date; otherwise the current business clock date is used.
     * Rejected when both are unset.
     */
    public String resolveAsOfDate(Object explicit, String what) {
        if (explicit != null) {
            return IsoDate.require(explicit, what);
        }
        if (today == null) {
            throw new ApiException(ApiException.INVALID_STATE,
                    what + " is required when the business clock is not set");
        }
        return today;
    }
}

/** A domain or validation failure that maps directly to an error response. */
public final class ApiException extends RuntimeException {

    public static final String INVALID_REQUEST = "INVALID_REQUEST";
    public static final String VALIDATION_ERROR = "VALIDATION_ERROR";
    public static final String UNKNOWN_OP = "UNKNOWN_OP";
    public static final String NOT_FOUND = "NOT_FOUND";
    public static final String DUPLICATE = "DUPLICATE";
    public static final String INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK";
    public static final String INSUFFICIENT_CREDIT = "INSUFFICIENT_CREDIT";
    public static final String INVALID_STATE = "INVALID_STATE";
    public static final String OVER_RECEIPT = "OVER_RECEIPT";
    public static final String FORBIDDEN = "FORBIDDEN";
    public static final String INTERNAL_ERROR = "INTERNAL_ERROR";

    public final String code;

    public ApiException(String code, String message) {
        super(message);
        this.code = code;
    }

    public static ApiException validation(String message) {
        return new ApiException(VALIDATION_ERROR, message);
    }

    public static ApiException notFound(String message) {
        return new ApiException(NOT_FOUND, message);
    }

    public static ApiException duplicate(String message) {
        return new ApiException(DUPLICATE, message);
    }
}

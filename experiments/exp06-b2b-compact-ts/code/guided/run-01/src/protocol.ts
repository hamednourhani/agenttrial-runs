/**
 * Wire protocol helpers: domain errors and JSON-line response envelopes.
 */

export class DomainError extends Error {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = "DomainError";
    this.code = code;
  }
}

export type ResponseData = Record<string, unknown>;

export type SuccessResponse = { ok: true; data: ResponseData };
export type ErrorResponse = { ok: false; error: { code: string; message: string } };
export type Response = SuccessResponse | ErrorResponse;

export function successResponse(data: ResponseData): SuccessResponse {
  return { ok: true, data };
}

export function errorResponse(code: string, message: string): ErrorResponse {
  return { ok: false, error: { code, message } };
}

export const ERROR_CODES = {
  invalidJson: "INVALID_JSON",
  unknownOperation: "UNKNOWN_OPERATION",
  validation: "VALIDATION_ERROR",
  duplicateId: "DUPLICATE_ID",
  duplicateMovementId: "DUPLICATE_MOVEMENT_ID",
  notFound: "NOT_FOUND",
  invalidUnit: "INVALID_UNIT",
  invalidState: "INVALID_STATE",
  insufficientStock: "INSUFFICIENT_STOCK",
  creditLimitExceeded: "CREDIT_LIMIT_EXCEEDED",
  overReceipt: "OVER_RECEIPT",
  supplierMismatch: "SUPPLIER_MISMATCH",
  forbidden: "FORBIDDEN",
  internal: "INTERNAL_ERROR",
} as const;

/**
 * Deterministic, monotonic business clock plus the reservation-TTL and
 * `as_of_date` defaulting helpers built on top of it.
 *
 * The clock is a single ISO `YYYY-MM-DD` date stored on `AppState.clockNow`
 * (`null` until first set). `set_clock` initialises it or moves it forward;
 * `advance_clock` (see `expiry.ts`) moves it forward and expires due
 * reservations. Neither operation reads wall-clock time: every value derives
 * from request input.
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type { AppState } from "../state.ts";
import { readStrictInteger, validationError } from "../validation.ts";
import { readIsoDate } from "./dates.ts";

const ISO_DATE_PATTERN = /^(\d{4})-(\d{2})-(\d{2})$/;

function pad(value: number, width: number): string {
  return String(value).padStart(width, "0");
}

/** Calendar-date addition on a canonical `YYYY-MM-DD` date. */
export function addCalendarDays(isoDate: string, days: number): string {
  const match = ISO_DATE_PATTERN.exec(isoDate);
  if (match === null) {
    throw new DomainError(ERROR_CODES.internal, `Invalid business clock date '${isoDate}'`);
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const date = new Date(0);
  date.setUTCFullYear(year, month - 1, day + days);
  date.setUTCHours(0, 0, 0, 0);
  return `${pad(date.getUTCFullYear(), 4)}-${pad(date.getUTCMonth() + 1, 2)}-${pad(
    date.getUTCDate(),
    2,
  )}`;
}

/**
 * Reads the optional `ttl_days` field of a reservation request.
 * Returns the resulting `expires_at` date, or `null` when the reservation
 * never expires (`ttl_days` omitted or `null`).
 */
export function readOptionalTtlExpiresAt(
  state: AppState,
  request: Record<string, unknown>,
): string | null {
  const raw = request["ttl_days"];
  if (raw === undefined || raw === null) {
    return null;
  }
  const ttlDays = readStrictInteger(request, "ttl_days", 1);
  const clock = state.clockNow;
  if (clock === null) {
    throw validationError("'ttl_days' requires the business clock to be set");
  }
  return addCalendarDays(clock, ttlDays);
}

/**
 * Resolves `as_of_date` defaulting to the business clock.
 * Returns `null` only when the field is omitted/null AND the clock is unset.
 */
export function resolveOptionalAsOfDate(
  state: AppState,
  request: Record<string, unknown>,
  field = "as_of_date",
): string | null {
  const raw = request[field];
  if (raw !== undefined && raw !== null) {
    return readIsoDate(request, field);
  }
  return state.clockNow;
}

/** Same as `resolveOptionalAsOfDate`, but rejects when no date is resolvable. */
export function resolveRequiredAsOfDate(
  state: AppState,
  request: Record<string, unknown>,
  field = "as_of_date",
): string {
  const resolved = resolveOptionalAsOfDate(state, request, field);
  if (resolved === null) {
    throw validationError(`'${field}' is required when the business clock is not set`);
  }
  return resolved;
}

/** `set_clock` operation: initialise the clock or move it forward. */
export function setClock(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const now = readIsoDate(request, "now");
  const current = state.clockNow;
  if (current !== null && now < current) {
    throw validationError(
      `Business clock cannot move backwards from '${current}' to '${now}'`,
    );
  }
  state.clockNow = now;
  return { now };
}

/** `get_clock` operation. */
export function getClock(
  state: AppState,
  _request: Record<string, unknown>,
): Record<string, unknown> {
  return { now: state.clockNow };
}

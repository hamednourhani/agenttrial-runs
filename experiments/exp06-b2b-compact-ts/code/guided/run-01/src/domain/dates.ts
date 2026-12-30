/**
 * Strict ISO calendar date handling.
 *
 * Only exact 10-character `YYYY-MM-DD` strings naming a real calendar day are
 * accepted: malformed shapes, out-of-range months/days and impossible dates
 * (e.g. `2026-02-30`, `2025-02-29`) are rejected. Because the canonical form is
 * fixed width, plain string comparison is a valid chronological comparison.
 */

import { validationError } from "../validation.ts";

const ISO_DATE_PATTERN = /^(\d{4})-(\d{2})-(\d{2})$/;

function isLeapYear(year: number): boolean {
  return (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0;
}

function daysInMonth(year: number, month: number): number {
  switch (month) {
    case 2:
      return isLeapYear(year) ? 29 : 28;
    case 4:
    case 6:
    case 9:
    case 11:
      return 30;
    default:
      return 31;
  }
}

export function isValidIsoDate(value: string): boolean {
  const match = ISO_DATE_PATTERN.exec(value);
  if (match === null) {
    return false;
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  if (month < 1 || month > 12) {
    return false;
  }
  if (day < 1 || day > daysInMonth(year, month)) {
    return false;
  }
  return true;
}

/** Reads a required strict ISO date field, throwing a validation error. */
export function readIsoDate(obj: Record<string, unknown>, field: string): string {
  const value = obj[field];
  if (typeof value !== "string") {
    throw validationError(`'${field}' must be a string`);
  }
  if (value.length !== 10) {
    throw validationError(`'${field}' must be a 10-character ISO date (YYYY-MM-DD)`);
  }
  if (!isValidIsoDate(value)) {
    throw validationError(`'${field}' is not a valid ISO calendar date`);
  }
  return value;
}

/** Chronological comparison of two canonical ISO dates. */
export function compareIsoDates(left: string, right: string): number {
  if (left < right) {
    return -1;
  }
  if (left > right) {
    return 1;
  }
  return 0;
}

/** Ascending comparison for string identifiers (code-unit order). */
export function compareIds(left: string, right: string): number {
  if (left < right) {
    return -1;
  }
  if (left > right) {
    return 1;
  }
  return 0;
}

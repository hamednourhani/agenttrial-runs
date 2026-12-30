/**
 * Cross-cutting request field validation.
 *
 * All integer fields must arrive as plain JSON integer literals: the parser
 * wraps every number in a `NumberLiteral`, and only wrappers whose raw source
 * text was an integer literal are accepted here. Booleans, strings, null,
 * arrays, objects, floats (`100.0`, `1.5`) and exponent forms (`1e2`) are
 * rejected.
 */

import { DomainError, ERROR_CODES } from "./protocol.ts";
import { NumberLiteral } from "./strict_json.ts";

export function validationError(message: string): DomainError {
  return new DomainError(ERROR_CODES.validation, message);
}

export function asObject(value: unknown, label = "request"): Record<string, unknown> {
  if (
    value === null ||
    typeof value !== "object" ||
    Array.isArray(value) ||
    value instanceof NumberLiteral
  ) {
    throw validationError(`${label} must be a JSON object`);
  }
  return value as Record<string, unknown>;
}

export function readString(obj: Record<string, unknown>, field: string): string {
  const value = obj[field];
  if (typeof value !== "string") {
    throw validationError(`'${field}' must be a string`);
  }
  return value;
}

export function readNonEmptyString(obj: Record<string, unknown>, field: string): string {
  const value = readString(obj, field);
  if (value.trim().length === 0) {
    throw validationError(`'${field}' must be a non-empty string`);
  }
  return value;
}

export function readStrictInteger(
  obj: Record<string, unknown>,
  field: string,
  minimum?: number,
): number {
  const value = obj[field];
  if (!(value instanceof NumberLiteral)) {
    throw validationError(`'${field}' must be a JSON integer`);
  }
  if (!value.isIntegerLiteral) {
    throw validationError(`'${field}' must be a JSON integer literal (no fraction or exponent)`);
  }
  const amount = value.value;
  if (!Number.isSafeInteger(amount)) {
    throw validationError(`'${field}' must be an integer in the safe range`);
  }
  if (minimum !== undefined && amount < minimum) {
    throw validationError(`'${field}' must be >= ${minimum}`);
  }
  return amount;
}

/** Optional strict integer field: `undefined`/`null` yields the default. */
export function readOptionalStrictInteger(
  obj: Record<string, unknown>,
  field: string,
  minimum: number,
  defaultValue: number,
): number {
  const value = obj[field];
  if (value === undefined || value === null) {
    return defaultValue;
  }
  return readStrictInteger(obj, field, minimum);
}

export function readOptionalBoolean(
  obj: Record<string, unknown>,
  field: string,
  defaultValue: boolean,
): boolean {
  const value = obj[field];
  if (value === undefined) {
    return defaultValue;
  }
  if (typeof value !== "boolean") {
    throw validationError(`'${field}' must be a JSON boolean`);
  }
  return value;
}

export function readArray(obj: Record<string, unknown>, field: string): unknown[] {
  const value = obj[field];
  if (!Array.isArray(value)) {
    throw validationError(`'${field}' must be an array`);
  }
  return value;
}

export function readEnumString(
  obj: Record<string, unknown>,
  field: string,
  allowed: readonly string[],
  code: string = ERROR_CODES.validation,
): string {
  const value = obj[field];
  if (typeof value !== "string" || !allowed.includes(value)) {
    throw new DomainError(code, `'${field}' must be one of ${allowed.join(", ")}`);
  }
  return value;
}

export function ensureSafeIntegerProduct(amount: number, label: string): number {
  if (!Number.isSafeInteger(amount)) {
    throw validationError(`${label} exceeds the supported integer range`);
  }
  return amount;
}

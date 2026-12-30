package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"strconv"
	"strings"
)

// AppError is a domain or protocol level failure carrying a stable machine code.
type AppError struct {
	Code    string
	Message string
}

func (e *AppError) Error() string { return e.Message }

func errf(code, format string, args ...any) *AppError {
	return &AppError{Code: code, Message: fmt.Sprintf(format, args...)}
}

// Request is a decoded JSON request object.
type Request map[string]any

// decodeRequest parses one JSON line into a request object. Numbers are kept as
// json.Number so that float literals can be rejected downstream.
func decodeRequest(line []byte) (Request, *AppError) {
	dec := json.NewDecoder(bytes.NewReader(line))
	dec.UseNumber()
	var raw any
	if err := dec.Decode(&raw); err != nil {
		return nil, errf("MALFORMED_REQUEST", "invalid JSON request: %v", err)
	}
	var trailing any
	if err := dec.Decode(&trailing); err != io.EOF {
		return nil, errf("MALFORMED_REQUEST", "unexpected trailing data after request object")
	}
	obj, ok := raw.(map[string]any)
	if !ok {
		return nil, errf("MALFORMED_REQUEST", "request must be a JSON object")
	}
	return Request(obj), nil
}

func (r Request) raw(key string) (any, *AppError) {
	v, ok := r[key]
	if !ok {
		return nil, errf("MISSING_FIELD", "missing required field %q", key)
	}
	return v, nil
}

// str requires the field to be a JSON string.
func (r Request) str(key string) (string, *AppError) {
	v, ap := r.raw(key)
	if ap != nil {
		return "", ap
	}
	s, ok := v.(string)
	if !ok {
		return "", errf("INVALID_TYPE", "field %q must be a string", key)
	}
	return s, nil
}

// nonEmptyStr requires a string that is non-empty after trimming whitespace.
// The trimmed value is returned so identifiers normalize consistently.
func (r Request) nonEmptyStr(key string) (string, *AppError) {
	s, ap := r.str(key)
	if ap != nil {
		return "", ap
	}
	trimmed := strings.TrimSpace(s)
	if trimmed == "" {
		return "", errf("INVALID_VALUE", "field %q must be a non-empty string", key)
	}
	return trimmed, nil
}

// parseIntValue validates that an already-decoded JSON value is a strict
// integer literal and converts it to int64. Floats (including exact ones like
// 100.0), exponents, booleans, strings and nulls are all rejected.
func parseIntValue(v any, key string) (int64, *AppError) {
	n, ok := v.(json.Number)
	if !ok {
		return 0, errf("INVALID_TYPE", "field %q must be a JSON integer", key)
	}
	lit := n.String()
	if !isIntegerLiteral(lit) {
		return 0, errf("INVALID_TYPE", "field %q must be an integer literal, got %q", key, lit)
	}
	i, err := strconv.ParseInt(lit, 10, 64)
	if err != nil {
		return 0, errf("INVALID_VALUE", "field %q is out of range", key)
	}
	return i, nil
}

// intStrict accepts only JSON integer literals (no floats, exponents, booleans,
// strings, or nulls).
func (r Request) intStrict(key string) (int64, *AppError) {
	v, ap := r.raw(key)
	if ap != nil {
		return 0, ap
	}
	return parseIntValue(v, key)
}

// optionalIntStrictNullable accepts an absent field or an explicit JSON null as
// "not provided" (present=false). When present the value must be a strict JSON
// integer literal: floats, exponents, booleans and strings are rejected.
func (r Request) optionalIntStrictNullable(key string) (value int64, present bool, ap *AppError) {
	v, ok := r[key]
	if !ok || v == nil {
		return 0, false, nil
	}
	i, ap := parseIntValue(v, key)
	if ap != nil {
		return 0, false, ap
	}
	return i, true, nil
}

// optionalNonEmptyStr accepts an absent field or an explicit JSON null as
// "not provided" (present=false). Any other value must be a non-empty string.
func (r Request) optionalNonEmptyStr(key string) (value string, present bool, ap *AppError) {
	v, ok := r[key]
	if !ok || v == nil {
		return "", false, nil
	}
	s, ok := v.(string)
	if !ok {
		return "", false, errf("INVALID_TYPE", "field %q must be a string", key)
	}
	trimmed := strings.TrimSpace(s)
	if trimmed == "" {
		return "", false, errf("INVALID_VALUE", "field %q must be a non-empty string", key)
	}
	return trimmed, true, nil
}

// optionalIntStrict accepts an absent field as "not provided" (present=false).
// When present the value must be a strict JSON integer literal: null, floats,
// exponents, booleans and strings are all rejected.
func (r Request) optionalIntStrict(key string) (value int64, present bool, ap *AppError) {
	if _, ok := r[key]; !ok {
		return 0, false, nil
	}
	i, ap := r.intStrict(key)
	if ap != nil {
		return 0, false, ap
	}
	return i, true, nil
}

// optionalBool accepts an absent field as false (present=false). When present
// the value must be a strict JSON boolean (null, strings, numbers rejected).
func (r Request) optionalBool(key string) (value bool, ap *AppError) {
	v, ok := r[key]
	if !ok {
		return false, nil
	}
	b, ok := v.(bool)
	if !ok {
		return false, errf("INVALID_TYPE", "field %q must be a boolean", key)
	}
	return b, nil
}

func (r Request) positiveInt(key string) (int64, *AppError) {
	i, ap := r.intStrict(key)
	if ap != nil {
		return 0, ap
	}
	if i <= 0 {
		return 0, errf("INVALID_VALUE", "field %q must be > 0", key)
	}
	return i, nil
}

func (r Request) nonNegativeInt(key string) (int64, *AppError) {
	i, ap := r.intStrict(key)
	if ap != nil {
		return 0, ap
	}
	if i < 0 {
		return 0, errf("INVALID_VALUE", "field %q must be >= 0", key)
	}
	return i, nil
}

func (r Request) object(key string) (Request, *AppError) {
	v, ap := r.raw(key)
	if ap != nil {
		return nil, ap
	}
	m, ok := v.(map[string]any)
	if !ok {
		return nil, errf("INVALID_TYPE", "field %q must be a JSON object", key)
	}
	return Request(m), nil
}

func (r Request) array(key string) ([]any, *AppError) {
	v, ap := r.raw(key)
	if ap != nil {
		return nil, ap
	}
	arr, ok := v.([]any)
	if !ok {
		return nil, errf("INVALID_TYPE", "field %q must be a JSON array", key)
	}
	return arr, nil
}

// isIntegerLiteral reports whether s is a plain base-10 integer literal with no
// fractional part and no exponent.
func isIntegerLiteral(s string) bool {
	if s == "" {
		return false
	}
	i := 0
	if s[0] == '-' {
		i = 1
		if len(s) == 1 {
			return false
		}
	}
	for ; i < len(s); i++ {
		if s[i] < '0' || s[i] > '9' {
			return false
		}
	}
	return true
}

func errorResponse(ap *AppError) map[string]any {
	return map[string]any{
		"ok": false,
		"error": map[string]any{
			"code":    ap.Code,
			"message": ap.Message,
		},
	}
}

func successResponse(data any) map[string]any {
	return map[string]any{"ok": true, "data": data}
}

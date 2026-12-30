package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"strconv"
	"strings"
)

// apiErr is an error that maps directly onto the response error object.
type apiErr struct {
	Code    string
	Message string
}

func (e *apiErr) Error() string { return e.Code + ": " + e.Message }

func errCode(code, format string, args ...any) *apiErr {
	return &apiErr{Code: code, Message: fmt.Sprintf(format, args...)}
}

// reqMap wraps the decoded JSON request object.
type reqMap map[string]any

// parseRequestObject decodes exactly one JSON object from the line, using
// json.Number so that float literals (e.g. 100.0) can be detected later.
func parseRequestObject(line string) (map[string]any, error) {
	dec := json.NewDecoder(strings.NewReader(line))
	dec.UseNumber()

	var v any
	if err := dec.Decode(&v); err != nil {
		return nil, errors.New("invalid JSON request: " + err.Error())
	}

	var extra any
	if err := dec.Decode(&extra); err != io.EOF {
		return nil, errors.New("invalid JSON request: unexpected trailing data")
	}

	obj, ok := v.(map[string]any)
	if !ok {
		return nil, errors.New("invalid JSON request: request must be a JSON object")
	}
	return obj, nil
}

// raw returns the value for key, failing when the key is absent.
func (r reqMap) raw(key string) (any, *apiErr) {
	v, ok := r[key]
	if !ok {
		return nil, errCode("MISSING_FIELD", "missing required field: %q", key)
	}
	return v, nil
}

// str requires a JSON string value.
func (r reqMap) str(key string) (string, *apiErr) {
	v, e := r.raw(key)
	if e != nil {
		return "", e
	}
	s, ok := v.(string)
	if !ok {
		return "", errCode("INVALID_TYPE", "field %q must be a string", key)
	}
	return s, nil
}

// trimmedStr requires a JSON string whose trimmed value is non-empty.
func (r reqMap) trimmedStr(key string) (string, *apiErr) {
	s, e := r.str(key)
	if e != nil {
		return "", e
	}
	t := strings.TrimSpace(s)
	if t == "" {
		return "", errCode("INVALID_VALUE", "field %q must be a non-empty string", key)
	}
	return t, nil
}

// enumStr requires a JSON string exactly matching one of allowed.
func (r reqMap) enumStr(key string, allowed map[string]bool) (string, *apiErr) {
	s, e := r.str(key)
	if e != nil {
		return "", e
	}
	if !allowed[s] {
		return "", errCode("INVALID_VALUE", "field %q has unsupported value %q", key, s)
	}
	return s, nil
}

// integer requires a strict JSON integer literal: numbers written with a
// fractional part or exponent, booleans, strings and null are all rejected.
func (r reqMap) integer(key string) (int64, *apiErr) {
	v, e := r.raw(key)
	if e != nil {
		return 0, e
	}
	n, ok := v.(json.Number)
	if !ok {
		return 0, errCode("INVALID_TYPE", "field %q must be an integer", key)
	}
	lit := n.String()
	if strings.ContainsAny(lit, ".eE") {
		return 0, errCode("INVALID_TYPE", "field %q must be an integer literal, got %s", key, lit)
	}
	iv, perr := strconv.ParseInt(lit, 10, 64)
	if perr != nil {
		return 0, errCode("INVALID_TYPE", "field %q must be an integer within range, got %s", key, lit)
	}
	return iv, nil
}

// array requires a JSON array value.
func (r reqMap) array(key string) ([]any, *apiErr) {
	v, e := r.raw(key)
	if e != nil {
		return nil, e
	}
	a, ok := v.([]any)
	if !ok {
		return nil, errCode("INVALID_TYPE", "field %q must be an array", key)
	}
	return a, nil
}

// mulInt64 multiplies two non-negative integers with overflow detection.
func mulInt64(a, b int64) (int64, *apiErr) {
	if a == 0 || b == 0 {
		return 0, nil
	}
	if a > 0 && b > 0 && a > math.MaxInt64/b {
		return 0, errCode("OVERFLOW", "integer overflow while computing quantity")
	}
	return a * b, nil
}

// addInt64 adds two non-negative integers with overflow detection.
func addInt64(a, b int64) (int64, *apiErr) {
	if a > 0 && b > 0 && a > math.MaxInt64-b {
		return 0, errCode("OVERFLOW", "integer overflow while computing quantity")
	}
	return a + b, nil
}

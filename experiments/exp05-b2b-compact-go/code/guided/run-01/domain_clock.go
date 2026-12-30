package main

import "sort"

// Deterministic business clock and reservation TTL.
//
// The clock is a single monotonic "YYYY-MM-DD" date that never moves backwards.
// set_clock seeds or advances it without side effects; advance_clock advances it
// and auto-expires every reservation (RESERVED POs and ACTIVE fair-share
// allocations) whose expires_at has been reached, in (expires_at, id) order.

// opSetClock sets the initial business clock or moves it forward. It never
// triggers reservation expiry.
func (a *App) opSetClock(req Request) (any, *AppError) {
	now, ap := req.isoDate("now")
	if ap != nil {
		return nil, ap
	}
	if a.clockNow != "" && now < a.clockNow {
		return nil, errf("INVALID_VALUE", "clock cannot move backwards from %q to %q", a.clockNow, now)
	}
	a.clockNow = now
	return map[string]any{"now": now}, nil
}

// opGetClock reports the current business clock, or null when it is unset.
func (a *App) opGetClock(req Request) (any, *AppError) {
	if a.clockNow == "" {
		return map[string]any{"now": nil}, nil
	}
	return map[string]any{"now": a.clockNow}, nil
}

// resolveTTLDays parses the optional reservation ttl_days field. Omitted/null
// means "never expires" (empty string). A provided value must be a strict
// integer >= 1 and requires the business clock to be set.
func (a *App) resolveTTLDays(req Request) (string, *AppError) {
	days, present, ap := req.optionalIntStrictNullable("ttl_days")
	if ap != nil {
		return "", ap
	}
	if !present {
		return "", nil
	}
	if days < 1 {
		return "", errf("INVALID_VALUE", "field \"ttl_days\" must be >= 1")
	}
	if a.clockNow == "" {
		return "", errf("CLOCK_NOT_SET", "the business clock must be set before using \"ttl_days\"")
	}
	return addDaysISO("ttl_days", a.clockNow, days)
}

// resolveAsOfDate resolves the optional as_of_date field, falling back to the
// business clock date. It fails when both are unset.
func (a *App) resolveAsOfDate(req Request) (string, *AppError) {
	date, present, ap := req.optionalISODate("as_of_date")
	if ap != nil {
		return "", ap
	}
	if present {
		return date, nil
	}
	if a.clockNow == "" {
		return "", errf("CLOCK_NOT_SET", "field \"as_of_date\" is required when the business clock is unset")
	}
	return a.clockNow, nil
}

// expiryCandidate is one reservation (PO or allocation) eligible for expiry.
type expiryCandidate struct {
	expiresAt string
	id        string
	isPO      bool
}

// opAdvanceClock moves the clock forward to `to` and expires every active
// reservation whose expires_at is on or before `to`, in (expires_at, id) order.
func (a *App) opAdvanceClock(req Request) (any, *AppError) {
	to, ap := req.isoDate("to")
	if ap != nil {
		return nil, ap
	}
	if a.clockNow == "" {
		return nil, errf("CLOCK_NOT_SET", "the business clock must be set before advancing it")
	}
	if to < a.clockNow {
		return nil, errf("INVALID_VALUE", "clock cannot move backwards from %q to %q", a.clockNow, to)
	}

	candidates := make([]expiryCandidate, 0)
	for _, po := range a.pos {
		if po.Status != "RESERVED" || po.ExpiresAt == "" {
			continue
		}
		if po.ExpiresAt <= to {
			candidates = append(candidates, expiryCandidate{expiresAt: po.ExpiresAt, id: po.POID, isPO: true})
		}
	}
	for _, rec := range a.allocations {
		if rec.Status != "ACTIVE" || rec.ExpiresAt == "" {
			continue
		}
		if rec.ExpiresAt <= to {
			candidates = append(candidates, expiryCandidate{expiresAt: rec.ExpiresAt, id: rec.AllocationID})
		}
	}
	sort.Slice(candidates, func(i, j int) bool {
		if candidates[i].expiresAt != candidates[j].expiresAt {
			return candidates[i].expiresAt < candidates[j].expiresAt
		}
		if candidates[i].id != candidates[j].id {
			return candidates[i].id < candidates[j].id
		}
		return candidates[i].isPO && !candidates[j].isPO
	})

	expiredIDs := make([]string, 0, len(candidates))
	var released, refunded int64
	for _, cand := range candidates {
		if cand.isPO {
			po := a.pos[cand.id]
			if po == nil || po.Status != "RESERVED" {
				continue
			}
			r, f, ap := a.applyPORelease(po, "EXPIRE", "EXPIRED")
			if ap != nil {
				return nil, ap
			}
			a.recordEvent(eventPOExpired, po.POID, po.StoreID, po.DCID,
				poSingleSKUID(po.Lines), r, f)
			a.refreshRootAfterChild(po.POID)
			total, ap := addInt64(released, r)
			if ap != nil {
				return nil, ap
			}
			released = total
			refundSum, ap := addInt64(refunded, f)
			if ap != nil {
				return nil, ap
			}
			refunded = refundSum
		} else {
			rec := a.allocations[cand.id]
			if rec == nil || rec.Status != "ACTIVE" {
				continue
			}
			r, ap := a.releaseAllocationStock(rec, "EXPIRE")
			if ap != nil {
				return nil, ap
			}
			rec.Status = "EXPIRED"
			total, ap := addInt64(released, r)
			if ap != nil {
				return nil, ap
			}
			released = total
		}
		expiredIDs = append(expiredIDs, cand.id)
	}

	a.clockNow = to
	return map[string]any{
		"now":             to,
		"expired_ids":     expiredIDs,
		"released_each":   released,
		"refunded_credit": refunded,
	}, nil
}

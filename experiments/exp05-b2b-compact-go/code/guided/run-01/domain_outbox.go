package main

// Append-only, gap-free event outbox plus the read-side settlement summary.
//
// Every successful state- or money-changing transition appends exactly one
// immutable event with a strictly sequential `seq` (1, 2, 3, ...). Failed calls
// and replayed idempotent requests append nothing. Domain modules record events
// through `recordEvent` only after their own validation succeeded.

// OutboxEvent is one immutable outbox record. StoreID, DCID and SKUID are
// pointers so an event without a store/dc/sku serializes as an explicit JSON
// null rather than an empty string.
type OutboxEvent struct {
	Seq          int64   `json:"seq"`
	EventType    string  `json:"event_type"`
	EntityID     string  `json:"entity_id"`
	StoreID      *string `json:"store_id"`
	DCID         *string `json:"dc_id"`
	SKUID        *string `json:"sku_id"`
	QuantityEach int64   `json:"quantity_each"`
	Amount       int64   `json:"amount"`
}

// Outbox event types.
const (
	eventPOReserved          = "PO_RESERVED"
	eventPOStaged            = "PO_STAGED"
	eventPOCancelled         = "PO_CANCELLED"
	eventPOAmended           = "PO_AMENDED"
	eventPOExpired           = "PO_EXPIRED"
	eventPODispatched        = "PO_DISPATCHED"
	eventGoodsReceived       = "GOODS_RECEIVED"
	eventDiscrepancyRecorded = "DISCREPANCY_RECORDED"
	eventRMACreated          = "RMA_CREATED"
	eventRMADisposed         = "RMA_DISPOSED"
	eventSPOReceived         = "SPO_RECEIVED"
)

// outboxID turns an empty identifier into a JSON null pointer.
func outboxID(id string) *string {
	if id == "" {
		return nil
	}
	v := id
	return &v
}

// recordEvent appends one gap-free sequential event to the outbox. It is the
// single write boundary for every domain module.
func (a *App) recordEvent(eventType, entityID, storeID, dcID, skuID string, quantityEach, amount int64) {
	a.outboxSeq++
	a.outbox = append(a.outbox, OutboxEvent{
		Seq:          a.outboxSeq,
		EventType:    eventType,
		EntityID:     entityID,
		StoreID:      outboxID(storeID),
		DCID:         outboxID(dcID),
		SKUID:        outboxID(skuID),
		QuantityEach: quantityEach,
		Amount:       amount,
	})
}

// poSingleSKUID returns the SKU of a single-SKU PO, or "" when the PO spans
// several SKUs (multi-SKU events carry a null sku_id).
func poSingleSKUID(lines []POLine) string {
	if len(lines) != 1 {
		return ""
	}
	return lines[0].SKUID
}

// opGetOutbox pages through the append-only outbox in ascending seq order.
func (a *App) opGetOutbox(req Request) (any, *AppError) {
	afterSeq, present, ap := req.optionalIntStrict("after_seq")
	if ap != nil {
		return nil, ap
	}
	if !present {
		afterSeq = 0
	}
	if afterSeq < 0 {
		return nil, errf("INVALID_VALUE", "field \"after_seq\" must be >= 0")
	}

	limit, present, ap := req.optionalIntStrict("limit")
	if ap != nil {
		return nil, ap
	}
	if !present {
		limit = 100
	}
	if limit < 1 {
		return nil, errf("INVALID_VALUE", "field \"limit\" must be >= 1")
	}

	events := make([]OutboxEvent, 0, len(a.outbox))
	for _, ev := range a.outbox {
		if ev.Seq <= afterSeq {
			continue
		}
		if int64(len(events)) >= limit {
			break
		}
		events = append(events, ev)
	}
	return map[string]any{
		"events":    events,
		"last_seq":  a.outboxSeq,
		"acked_seq": a.ackedSeq,
	}, nil
}

// opAckOutbox advances the consumer acknowledgement watermark. Only ADMIN and
// SYSTEM actors may acknowledge (enforced in the router), and seq must satisfy
// acked_seq <= seq <= last_seq.
func (a *App) opAckOutbox(req Request) (any, *AppError) {
	seq, ap := req.intStrict("seq")
	if ap != nil {
		return nil, ap
	}
	if seq < a.ackedSeq {
		return nil, errf("INVALID_VALUE",
			"field \"seq\" (%d) must be >= acked_seq (%d)", seq, a.ackedSeq)
	}
	if seq > a.outboxSeq {
		return nil, errf("INVALID_VALUE",
			"field \"seq\" (%d) must be <= last_seq (%d)", seq, a.outboxSeq)
	}
	a.ackedSeq = seq
	return map[string]any{"acked_seq": a.ackedSeq}, nil
}

// opGetSettlement derives a store's settlement summary from the outbox events
// recorded for that store: dispatched cost less RMA and discrepancy credits.
func (a *App) opGetSettlement(req Request) (any, *AppError) {
	storeID, ap := req.nonEmptyStr("store_id")
	if ap != nil {
		return nil, ap
	}
	if _, ok := a.stores[storeID]; !ok {
		return nil, errf("NOT_FOUND", "store %q is not registered", storeID)
	}

	var dispatchedCost, rmaCredits, discrepancyCredits int64
	for _, ev := range a.outbox {
		if ev.StoreID == nil || *ev.StoreID != storeID {
			continue
		}
		var target *int64
		switch ev.EventType {
		case eventPODispatched:
			target = &dispatchedCost
		case eventRMADisposed:
			target = &rmaCredits
		case eventDiscrepancyRecorded:
			target = &discrepancyCredits
		default:
			continue
		}
		total, ap := addInt64(*target, ev.Amount)
		if ap != nil {
			return nil, ap
		}
		*target = total
	}

	net, ap := addSignedInt64(dispatchedCost, -rmaCredits)
	if ap != nil {
		return nil, ap
	}
	net, ap = addSignedInt64(net, -discrepancyCredits)
	if ap != nil {
		return nil, ap
	}
	return map[string]any{
		"store_id":            storeID,
		"dispatched_cost":     dispatchedCost,
		"rma_credits":         rmaCredits,
		"discrepancy_credits": discrepancyCredits,
		"net_payable":         net,
	}, nil
}

package main

// ---------------------------------------------------------------------------
// Task 11: append-only event outbox & per-store settlement summary
// ---------------------------------------------------------------------------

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

type outboxEvent struct {
	Seq          int64   `json:"seq"`
	EventType    string  `json:"event_type"`
	EntityID     string  `json:"entity_id"`
	StoreID      *string `json:"store_id"`
	DCID         *string `json:"dc_id"`
	SKUID        *string `json:"sku_id"`
	QuantityEach int64   `json:"quantity_each"`
	Amount       int64   `json:"amount"`
}

type outboxGetResult struct {
	Events   []outboxEvent `json:"events"`
	LastSeq  int64         `json:"last_seq"`
	AckedSeq int64         `json:"acked_seq"`
}

type ackOutboxResult struct {
	AckedSeq int64 `json:"acked_seq"`
}

type settlementResult struct {
	StoreID            string `json:"store_id"`
	DispatchedCost     int64  `json:"dispatched_cost"`
	RMACredits         int64  `json:"rma_credits"`
	DiscrepancyCredits int64  `json:"discrepancy_credits"`
	NetPayable         int64  `json:"net_payable"`
}

// outboxDraft is an event queued by an operation that may still fail partway
// through; drafts are only appended once the whole transition succeeds.
type outboxDraft struct {
	eventType string
	entityID  string
	storeID   string
	dcID      string
	skuID     *string
	qty       int64
	amount    int64
}

// optStrPtr turns an entity id into a nullable JSON string pointer.
func optStrPtr(v string) *string {
	if v == "" {
		return nil
	}
	return &v
}

// singleSKUPtr returns the SKU id when every line on the PO refers to the same
// SKU, otherwise nil (a PO-wide event spanning several SKUs).
func singleSKUPtr(lines []POLine) *string {
	found := ""
	for _, line := range lines {
		if found == "" {
			found = line.SKUID
			continue
		}
		if found != line.SKUID {
			return nil
		}
	}
	if found == "" {
		return nil
	}
	return &found
}

func (s *State) appendEvent(eventType, entityID string, storeID, dcID, skuID *string, qty, amount int64) {
	s.outboxLastSeq++
	s.outboxEvents = append(s.outboxEvents, outboxEvent{
		Seq:          s.outboxLastSeq,
		EventType:    eventType,
		EntityID:     entityID,
		StoreID:      storeID,
		DCID:         dcID,
		SKUID:        skuID,
		QuantityEach: qty,
		Amount:       amount,
	})
}

func (s *State) emitDrafts(drafts []outboxDraft) {
	for _, d := range drafts {
		s.appendEvent(d.eventType, d.entityID, optStrPtr(d.storeID), optStrPtr(d.dcID), d.skuID, d.qty, d.amount)
	}
}

// ---------------------------------------------------------------------------
// get_outbox
// ---------------------------------------------------------------------------

func (s *State) opGetOutbox(r request) (any, *apiError) {
	afterSeq := int64(0)
	if v, present, aerr := r.optStrictInt("after_seq"); aerr != nil {
		return nil, aerr
	} else if present {
		afterSeq = v
	}
	if afterSeq < 0 {
		return nil, errf("VALIDATION_ERROR", "after_seq must be >= 0")
	}
	limit := int64(100)
	if v, present, aerr := r.optStrictInt("limit"); aerr != nil {
		return nil, aerr
	} else if present {
		limit = v
	}
	if limit < 1 {
		return nil, errf("VALIDATION_ERROR", "limit must be >= 1")
	}

	events := make([]outboxEvent, 0)
	for _, ev := range s.outboxEvents {
		if ev.Seq <= afterSeq {
			continue
		}
		events = append(events, ev)
		if int64(len(events)) >= limit {
			break
		}
	}

	return outboxGetResult{
		Events:   events,
		LastSeq:  s.outboxLastSeq,
		AckedSeq: s.outboxAckedSeq,
	}, nil
}

// ---------------------------------------------------------------------------
// ack_outbox
// ---------------------------------------------------------------------------

func (s *State) opAckOutbox(r request) (any, *apiError) {
	seq, aerr := r.reqInt("seq")
	if aerr != nil {
		return nil, aerr
	}
	if seq < s.outboxAckedSeq || seq > s.outboxLastSeq {
		return nil, errf("VALIDATION_ERROR",
			"seq %d must be between acked_seq %d and last_seq %d", seq, s.outboxAckedSeq, s.outboxLastSeq)
	}
	s.outboxAckedSeq = seq
	return ackOutboxResult{AckedSeq: s.outboxAckedSeq}, nil
}

// ---------------------------------------------------------------------------
// get_settlement
// ---------------------------------------------------------------------------

func (s *State) opGetSettlement(r request) (any, *apiError) {
	storeID, aerr := r.reqNonEmpty("store_id")
	if aerr != nil {
		return nil, aerr
	}
	if _, exists := s.stores[storeID]; !exists {
		return nil, errf("NOT_FOUND", "store %q is not registered", storeID)
	}

	var dispatched, rmaCredits, discrepancyCredits int64
	for _, ev := range s.outboxEvents {
		if ev.StoreID == nil || *ev.StoreID != storeID {
			continue
		}
		switch ev.EventType {
		case eventPODispatched:
			v, ok := addNonNeg(dispatched, ev.Amount)
			if !ok {
				return nil, errf("VALIDATION_ERROR", "dispatched cost overflow")
			}
			dispatched = v
		case eventRMADisposed:
			v, ok := addNonNeg(rmaCredits, ev.Amount)
			if !ok {
				return nil, errf("VALIDATION_ERROR", "rma credit overflow")
			}
			rmaCredits = v
		case eventDiscrepancyRecorded:
			v, ok := addNonNeg(discrepancyCredits, ev.Amount)
			if !ok {
				return nil, errf("VALIDATION_ERROR", "discrepancy credit overflow")
			}
			discrepancyCredits = v
		}
	}

	net := dispatched
	if v, ok := addSigned(net, -rmaCredits); ok {
		net = v
	} else {
		return nil, errf("VALIDATION_ERROR", "net payable overflow")
	}
	if v, ok := addSigned(net, -discrepancyCredits); ok {
		net = v
	} else {
		return nil, errf("VALIDATION_ERROR", "net payable overflow")
	}

	return settlementResult{
		StoreID:            storeID,
		DispatchedCost:     dispatched,
		RMACredits:         rmaCredits,
		DiscrepancyCredits: discrepancyCredits,
		NetPayable:         net,
	}, nil
}

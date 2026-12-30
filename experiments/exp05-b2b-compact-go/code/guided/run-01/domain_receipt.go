package main

// cacheReceipt stores a successful ingest_store_receipt payload under both the
// event id and the idempotency key so replays are side-effect free.
func (a *App) cacheReceipt(eventID, idemKey string, data map[string]any) {
	a.receiptByEvent[eventID] = data
	a.receiptByIdem[idemKey] = data
}

// opIngestStoreReceipt records a store delivery confirmation idempotently. It
// supports both arrival orders: after ingest_wms_dispatch (normal, moving
// IN_TRANSIT to store on-hand) and before it (out of order, deferring all
// ledger legs until the dispatch arrives so IN_TRANSIT can never go negative).
func (a *App) opIngestStoreReceipt(req Request) (any, *AppError) {
	eventID, ap := req.nonEmptyStr("event_id")
	if ap != nil {
		return nil, ap
	}
	idemKey, ap := req.nonEmptyStr("idempotency_key")
	if ap != nil {
		return nil, ap
	}
	poID, ap := req.nonEmptyStr("po_id")
	if ap != nil {
		return nil, ap
	}
	shipmentID, ap := req.nonEmptyStr("shipment_id")
	if ap != nil {
		return nil, ap
	}

	// Idempotency first: replays never touch the ledger again.
	if cached, ok := a.receiptByEvent[eventID]; ok {
		return cached, nil
	}
	if cached, ok := a.receiptByIdem[idemKey]; ok {
		return cached, nil
	}

	po, ok := a.pos[poID]
	if !ok {
		return nil, errf("NOT_FOUND", "po %q does not exist", poID)
	}
	totalReceived, ap := poTotalEach(po)
	if ap != nil {
		return nil, ap
	}

	switch po.Status {
	case "DISPATCHED":
		if po.ShipmentID != shipmentID {
			return nil, errf("SHIPMENT_MISMATCH",
				"shipment %q does not match dispatched shipment %q of po %q", shipmentID, po.ShipmentID, poID)
		}
		storeBucket := storeOnHandBucket(po.StoreID)
		for _, line := range po.Lines {
			a.appendMovement(Movement{
				MovementID:   a.freshMovementID("RECEIPT:" + eventID + ":" + line.SKUID),
				FromBucket:   bucketInTransit,
				ToBucket:     storeBucket,
				SKUID:        line.SKUID,
				QuantityEach: line.QuantityEach,
			})
		}
		po.Status = "DELIVERED"
		a.recordEvent(eventGoodsReceived, po.POID, po.StoreID, po.DCID,
			poSingleSKUID(po.Lines), totalReceived, po.TotalCost)
		data := map[string]any{
			"event_id":            eventID,
			"idempotency_key":     idemKey,
			"po_id":               poID,
			"shipment_id":         shipmentID,
			"store_id":            po.StoreID,
			"status":              "DELIVERED",
			"total_received_each": totalReceived,
			"anomaly":             nil,
		}
		a.cacheReceipt(eventID, idemKey, data)
		return data, nil

	case "RESERVED":
		// Out-of-order: the goods are not in transit yet, so nothing moves.
		a.pendingReceipts[poID] = pendingReceipt{shipmentID: shipmentID}
		po.Status = "RECEIPT_PENDING_DISPATCH"
		data := map[string]any{
			"event_id":            eventID,
			"idempotency_key":     idemKey,
			"po_id":               poID,
			"shipment_id":         shipmentID,
			"store_id":            po.StoreID,
			"status":              "RECEIPT_PENDING_DISPATCH",
			"total_received_each": totalReceived,
			"anomaly":             "OUT_OF_ORDER_RECEIPT",
		}
		a.cacheReceipt(eventID, idemKey, data)
		return data, nil
	}

	return nil, errf("INVALID_STATE", "po %q in status %q cannot receive a store receipt", poID, po.Status)
}

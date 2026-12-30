package main

// opIngestWMSDispatch handles a WMS dispatch notification idempotently: a
// replay of a previously succeeded event_id or idempotency_key returns the
// original success payload with zero additional state effects.
func (a *App) opIngestWMSDispatch(req Request) (any, *AppError) {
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

	if cached, ok := a.dispatchByEvent[eventID]; ok {
		return cached, nil
	}
	if cached, ok := a.dispatchByIdem[idemKey]; ok {
		return cached, nil
	}

	po, ok := a.pos[poID]
	if !ok {
		return nil, errf("NOT_FOUND", "po %q does not exist", poID)
	}

	switch po.Status {
	case "RESERVED":
		totalDispatched, ap := poTotalEach(po)
		if ap != nil {
			return nil, ap
		}
		reservedBucket := dcReservedBucket(po.DCID)
		for _, line := range po.Lines {
			a.appendMovement(Movement{
				MovementID:   a.freshMovementID("DISPATCH:" + poID + ":" + line.SKUID),
				FromBucket:   reservedBucket,
				ToBucket:     bucketInTransit,
				SKUID:        line.SKUID,
				QuantityEach: line.QuantityEach,
			})
		}
		po.Status = "DISPATCHED"
		po.ShipmentID = shipmentID
		a.recordEvent(eventPODispatched, po.POID, po.StoreID, po.DCID,
			poSingleSKUID(po.Lines), totalDispatched, po.TotalCost)

		data := map[string]any{
			"event_id":              eventID,
			"idempotency_key":       idemKey,
			"po_id":                 poID,
			"shipment_id":           shipmentID,
			"dc_id":                 po.DCID,
			"status":                "DISPATCHED",
			"total_dispatched_each": totalDispatched,
		}
		a.dispatchByEvent[eventID] = data
		a.dispatchByIdem[idemKey] = data
		return data, nil

	case "STAGED":
		// Cross-docked goods already sit in outbound staging; dispatch moves
		// each staged line into IN_TRANSIT the same way a reserved PO does.
		totalDispatched, ap := poTotalEach(po)
		if ap != nil {
			return nil, ap
		}
		stagingBucket := dcOutboundStagingBucket(po.DCID)
		for _, line := range po.Lines {
			a.appendMovement(Movement{
				MovementID:   a.freshMovementID("DISPATCH:" + poID + ":" + line.SKUID),
				FromBucket:   stagingBucket,
				ToBucket:     bucketInTransit,
				SKUID:        line.SKUID,
				QuantityEach: line.QuantityEach,
			})
		}
		po.Status = "DISPATCHED"
		po.ShipmentID = shipmentID
		a.recordEvent(eventPODispatched, po.POID, po.StoreID, po.DCID,
			poSingleSKUID(po.Lines), totalDispatched, po.TotalCost)

		data := map[string]any{
			"event_id":              eventID,
			"idempotency_key":       idemKey,
			"po_id":                 poID,
			"shipment_id":           shipmentID,
			"dc_id":                 po.DCID,
			"status":                "DISPATCHED",
			"total_dispatched_each": totalDispatched,
		}
		a.dispatchByEvent[eventID] = data
		a.dispatchByIdem[idemKey] = data
		return data, nil

	case "RECEIPT_PENDING_DISPATCH":
		// A store receipt already arrived out of order; the dispatch completes
		// both ledger legs so the order converges on the delivered state.
		pending, ok := a.pendingReceipts[poID]
		if !ok || pending.shipmentID != shipmentID {
			return nil, errf("SHIPMENT_MISMATCH",
				"shipment %q does not match pending receipt shipment of po %q", shipmentID, poID)
		}
		totalDispatched, ap := poTotalEach(po)
		if ap != nil {
			return nil, ap
		}
		reservedBucket := dcReservedBucket(po.DCID)
		storeBucket := storeOnHandBucket(po.StoreID)
		for _, line := range po.Lines {
			a.appendMovement(Movement{
				MovementID:   a.freshMovementID("DISPATCH:" + eventID + ":" + line.SKUID),
				FromBucket:   reservedBucket,
				ToBucket:     bucketInTransit,
				SKUID:        line.SKUID,
				QuantityEach: line.QuantityEach,
			})
			a.appendMovement(Movement{
				MovementID:   a.freshMovementID("RECEIPT:" + eventID + ":" + line.SKUID),
				FromBucket:   bucketInTransit,
				ToBucket:     storeBucket,
				SKUID:        line.SKUID,
				QuantityEach: line.QuantityEach,
			})
		}
		delete(a.pendingReceipts, poID)
		po.Status = "DELIVERED"
		po.ShipmentID = shipmentID
		a.recordEvent(eventPODispatched, po.POID, po.StoreID, po.DCID,
			poSingleSKUID(po.Lines), totalDispatched, po.TotalCost)

		data := map[string]any{
			"event_id":              eventID,
			"idempotency_key":       idemKey,
			"po_id":                 poID,
			"shipment_id":           shipmentID,
			"dc_id":                 po.DCID,
			"status":                "DELIVERED",
			"total_dispatched_each": totalDispatched,
		}
		a.dispatchByEvent[eventID] = data
		a.dispatchByIdem[idemKey] = data
		return data, nil
	}

	return nil, errf("INVALID_STATE", "po %q in status %q cannot be dispatched", poID, po.Status)
}

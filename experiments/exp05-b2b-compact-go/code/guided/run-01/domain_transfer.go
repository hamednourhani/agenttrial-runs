package main

// DCTransfer is an inter-DC stock rebalancing transfer. While status is
// IN_TRANSIT the moved quantity sits in the IN_TRANSIT_INTER_DC bucket.
type DCTransfer struct {
	TransferID   string `json:"transfer_id"`
	FromDCID     string `json:"from_dc_id"`
	ToDCID       string `json:"to_dc_id"`
	SKUID        string `json:"sku_id"`
	QuantityEach int64  `json:"quantity_each"`
	Status       string `json:"status"`
}

// opInitiateDCTransfer moves stock from a source DC's AVAILABLE bucket into the
// shared inter-DC transit bucket.
func (a *App) opInitiateDCTransfer(req Request) (any, *AppError) {
	transferID, ap := req.nonEmptyStr("transfer_id")
	if ap != nil {
		return nil, ap
	}
	fromDCID, ap := req.nonEmptyStr("from_dc_id")
	if ap != nil {
		return nil, ap
	}
	toDCID, ap := req.nonEmptyStr("to_dc_id")
	if ap != nil {
		return nil, ap
	}
	skuID, ap := req.nonEmptyStr("sku_id")
	if ap != nil {
		return nil, ap
	}
	quantity, ap := req.positiveInt("quantity")
	if ap != nil {
		return nil, ap
	}
	unit, ap := req.nonEmptyStr("unit")
	if ap != nil {
		return nil, ap
	}

	if _, exists := a.transfers[transferID]; exists {
		return nil, errf("DUPLICATE_ID", "transfer %q already exists", transferID)
	}
	if _, ok := a.dcs[fromDCID]; !ok {
		return nil, errf("NOT_FOUND", "dc %q is not registered", fromDCID)
	}
	if _, ok := a.dcs[toDCID]; !ok {
		return nil, errf("NOT_FOUND", "dc %q is not registered", toDCID)
	}
	if fromDCID == toDCID {
		return nil, errf("INVALID_VALUE", "from_dc_id and to_dc_id must be distinct")
	}
	sku, ok := a.skus[skuID]
	if !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	if !validUnit(unit) {
		return nil, errf("INVALID_UNIT", "unit %q must be one of EACH, CASE, PALLET", unit)
	}
	if a.isFrozen(fromDCID, skuID) {
		return nil, errf("LOCATION_FROZEN", "location (%s, %s) is frozen pending reconciliation", fromDCID, skuID)
	}
	if a.isFrozen(toDCID, skuID) {
		return nil, errf("LOCATION_FROZEN", "location (%s, %s) is frozen pending reconciliation", toDCID, skuID)
	}
	quantityEach, ap := convertQuantityToEach(sku, quantity, unit)
	if ap != nil {
		return nil, ap
	}
	availableBucket := dcAvailableBucket(fromDCID)
	if a.balance(availableBucket, skuID) < quantityEach {
		return nil, errf("INSUFFICIENT_AVAILABLE", "dc %q has insufficient available stock for sku %q", fromDCID, skuID)
	}

	a.appendMovement(Movement{
		MovementID:   a.freshMovementID("TRANSFER:" + transferID),
		FromBucket:   availableBucket,
		ToBucket:     bucketInTransitInterDC,
		SKUID:        skuID,
		QuantityEach: quantityEach,
	})
	transfer := &DCTransfer{
		TransferID:   transferID,
		FromDCID:     fromDCID,
		ToDCID:       toDCID,
		SKUID:        skuID,
		QuantityEach: quantityEach,
		Status:       "IN_TRANSIT",
	}
	a.transfers[transferID] = transfer
	return transfer, nil
}

// opCompleteDCTransfer lands an in-transit transfer into the destination DC's
// AVAILABLE bucket exactly once.
func (a *App) opCompleteDCTransfer(req Request) (any, *AppError) {
	transferID, ap := req.nonEmptyStr("transfer_id")
	if ap != nil {
		return nil, ap
	}
	transfer, ok := a.transfers[transferID]
	if !ok {
		return nil, errf("NOT_FOUND", "transfer %q does not exist", transferID)
	}
	if transfer.Status != "IN_TRANSIT" {
		return nil, errf("INVALID_STATE", "transfer %q in status %q cannot be completed", transferID, transfer.Status)
	}
	if a.isFrozen(transfer.ToDCID, transfer.SKUID) {
		return nil, errf("LOCATION_FROZEN", "location (%s, %s) is frozen pending reconciliation", transfer.ToDCID, transfer.SKUID)
	}
	if a.balance(bucketInTransitInterDC, transfer.SKUID) < transfer.QuantityEach {
		return nil, errf("INSUFFICIENT_STOCK", "bucket %q has insufficient stock for sku %q", bucketInTransitInterDC, transfer.SKUID)
	}

	a.appendMovement(Movement{
		MovementID:   a.freshMovementID("TRANSFER_COMPLETE:" + transferID),
		FromBucket:   bucketInTransitInterDC,
		ToBucket:     dcAvailableBucket(transfer.ToDCID),
		SKUID:        transfer.SKUID,
		QuantityEach: transfer.QuantityEach,
	})
	transfer.Status = "COMPLETED"
	return transfer, nil
}

// opGetTransfer returns a stored transfer by id.
func (a *App) opGetTransfer(req Request) (any, *AppError) {
	transferID, ap := req.nonEmptyStr("transfer_id")
	if ap != nil {
		return nil, ap
	}
	transfer, ok := a.transfers[transferID]
	if !ok {
		return nil, errf("NOT_FOUND", "transfer %q does not exist", transferID)
	}
	return transfer, nil
}

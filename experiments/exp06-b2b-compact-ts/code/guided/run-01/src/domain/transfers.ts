/**
 * Inter-DC stock rebalancing transfers.
 *
 * `initiate_dc_transfer` moves `quantity_each` out of the source DC's
 * AVAILABLE bucket into the shared `IN_TRANSIT_INTER_DC` bucket;
 * `complete_dc_transfer` lands it in the destination DC's AVAILABLE bucket.
 * Both legs are ledger movements, and transfers are tracked by id/status.
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type { AppState, DcTransferRecord } from "../state.ts";
import { readNonEmptyString, readStrictInteger, validationError } from "../validation.ts";
import { availableBucket, IN_TRANSIT_INTER_DC } from "./buckets.ts";
import { isLocationFrozen } from "./freeze.ts";
import { appendMovement, generateMovementId, getBucketBalance } from "./ledger.ts";
import { requireDc, requireSku } from "./registry.ts";
import { convertToEach, readUnit } from "./uom.ts";

function frozenError(dcId: string, skuId: string): DomainError {
  return new DomainError(
    ERROR_CODES.invalidState,
    `SKU '${skuId}' at DC '${dcId}' is frozen pending reconciliation`,
  );
}

function transferResponse(transfer: DcTransferRecord): Record<string, unknown> {
  return {
    transfer_id: transfer.transfer_id,
    from_dc_id: transfer.from_dc_id,
    to_dc_id: transfer.to_dc_id,
    sku_id: transfer.sku_id,
    quantity_each: transfer.quantity_each,
    status: transfer.status,
  };
}

/** `initiate_dc_transfer` operation: DC:<from>:AVAILABLE -> IN_TRANSIT_INTER_DC. */
export function initiateDcTransfer(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const transferId = readNonEmptyString(request, "transfer_id");
  const fromDcId = readNonEmptyString(request, "from_dc_id");
  const toDcId = readNonEmptyString(request, "to_dc_id");
  const skuId = readNonEmptyString(request, "sku_id");
  const quantity = readStrictInteger(request, "quantity", 1);
  const unit = readUnit(request);

  if (state.transfers.has(transferId)) {
    throw new DomainError(ERROR_CODES.duplicateId, `Transfer '${transferId}' already exists`);
  }
  const fromDc = requireDc(state, fromDcId);
  const toDc = requireDc(state, toDcId);
  if (fromDc.dc_id === toDc.dc_id) {
    throw validationError("'from_dc_id' and 'to_dc_id' must be distinct");
  }
  const sku = requireSku(state, skuId);
  const quantityEach = convertToEach(sku, quantity, unit);

  if (isLocationFrozen(state, fromDc.dc_id, sku.sku_id)) {
    throw frozenError(fromDc.dc_id, sku.sku_id);
  }
  if (isLocationFrozen(state, toDc.dc_id, sku.sku_id)) {
    throw frozenError(toDc.dc_id, sku.sku_id);
  }

  const fromBucket = availableBucket(fromDc.dc_id);
  const available = getBucketBalance(state, fromBucket, sku.sku_id);
  if (available < quantityEach) {
    throw new DomainError(
      ERROR_CODES.insufficientStock,
      `Bucket '${fromBucket}' holds ${available} each of SKU '${sku.sku_id}', need ${quantityEach}`,
    );
  }

  const movementId = generateMovementId(state, `DC_TRANSFER:${transferId}:DISPATCH`);
  appendMovement(state, {
    movement_id: movementId,
    from_bucket: fromBucket,
    to_bucket: IN_TRANSIT_INTER_DC,
    sku_id: sku.sku_id,
    quantity_each: quantityEach,
  });

  const transfer: DcTransferRecord = {
    transfer_id: transferId,
    from_dc_id: fromDc.dc_id,
    to_dc_id: toDc.dc_id,
    sku_id: sku.sku_id,
    quantity_each: quantityEach,
    status: "IN_TRANSIT",
  };
  state.transfers.set(transferId, transfer);
  return transferResponse(transfer);
}

/** `complete_dc_transfer` operation: IN_TRANSIT_INTER_DC -> DC:<to>:AVAILABLE. */
export function completeDcTransfer(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const transferId = readNonEmptyString(request, "transfer_id");
  const transfer = state.transfers.get(transferId);
  if (transfer === undefined) {
    throw new DomainError(ERROR_CODES.notFound, `Transfer '${transferId}' does not exist`);
  }
  if (transfer.status !== "IN_TRANSIT") {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `Transfer '${transferId}' has status '${transfer.status}' and cannot be completed`,
    );
  }
  if (isLocationFrozen(state, transfer.to_dc_id, transfer.sku_id)) {
    throw frozenError(transfer.to_dc_id, transfer.sku_id);
  }

  const held = getBucketBalance(state, IN_TRANSIT_INTER_DC, transfer.sku_id);
  if (held < transfer.quantity_each) {
    throw new DomainError(
      ERROR_CODES.insufficientStock,
      `Bucket '${IN_TRANSIT_INTER_DC}' holds ${held} each of SKU '${transfer.sku_id}', need ${transfer.quantity_each}`,
    );
  }

  const movementId = generateMovementId(state, `DC_TRANSFER:${transferId}:RECEIVE`);
  appendMovement(state, {
    movement_id: movementId,
    from_bucket: IN_TRANSIT_INTER_DC,
    to_bucket: availableBucket(transfer.to_dc_id),
    sku_id: transfer.sku_id,
    quantity_each: transfer.quantity_each,
  });
  transfer.status = "COMPLETED";
  return transferResponse(transfer);
}

/** `get_transfer` operation. */
export function getTransfer(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const transferId = readNonEmptyString(request, "transfer_id");
  const transfer = state.transfers.get(transferId);
  if (transfer === undefined) {
    throw new DomainError(ERROR_CODES.notFound, `Transfer '${transferId}' does not exist`);
  }
  return transferResponse(transfer);
}

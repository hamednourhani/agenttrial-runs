/**
 * Canonical ledger bucket names.
 */

export const EXTERNAL_VENDOR = "EXTERNAL_VENDOR";
export const OUTBOUND_CONSUMED = "OUTBOUND_CONSUMED";
export const IN_TRANSIT = "IN_TRANSIT";
export const IN_TRANSIT_INTER_DC = "IN_TRANSIT_INTER_DC";
/** Sink bucket for expired lot stock quarantined out of a DC's AVAILABLE. */
export const LOSS_EXPIRED = "LOSS:EXPIRED";
/** Sink bucket for damaged / short store-receipt stock that is unsellable. */
export const LOSS_UNSELLABLE = "LOSS:UNSELLABLE";

export function availableBucket(dcId: string): string {
  return `DC:${dcId}:AVAILABLE`;
}

export function reservedBucket(dcId: string): string {
  return `DC:${dcId}:RESERVED`;
}

export function quarantineBucket(dcId: string): string {
  return `DC:${dcId}:QUARANTINE`;
}

/** Cross-dock inbound dock: supplier goods land here, never in AVAILABLE. */
export function inboundDockBucket(dcId: string): string {
  return `DC:${dcId}:INBOUND_DOCK`;
}

/** Cross-dock outbound staging: stock staged for a store PO awaiting dispatch. */
export function outboundStagingBucket(dcId: string): string {
  return `DC:${dcId}:OUTBOUND_STAGING`;
}

export function storeOnHandBucket(storeId: string): string {
  return `STORE:${storeId}:ON_HAND`;
}

export function vendorCreditBucket(supplierId: string): string {
  return `VENDOR_CREDIT:${supplierId}`;
}

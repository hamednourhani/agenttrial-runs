/**
 * Operation routing table: maps each protocol `op` to its owning domain module.
 *
 * Every mutating operation is wrapped in the cross-cutting actor
 * authorization guard (`domain/auth.ts`), which runs before the owning
 * handler and therefore before any state, credit or ledger mutation.
 * Read-only operations are registered unguarded.
 */

import type { AppState } from "./state.ts";
import { convertUom } from "./domain/uom.ts";
import { getEntity, registerDc, registerSku, registerStore, registerSupplier } from "./domain/registry.ts";
import { registerVendorPack } from "./domain/vendor_packs.ts";
import { setSkuOrderRules } from "./domain/order_rules.ts";
import { exportLedger, getBalance, stockIn, stockOut } from "./domain/ledger.ts";
import { getPo, submitPo } from "./domain/replenishment.ts";
import {
  acknowledgeSupplierPo,
  createSupplierPo,
  receiveSupplierGoods,
} from "./domain/receiving.ts";
import { ingestWmsDispatch } from "./domain/wms.ts";
import { ingestStoreReceipt } from "./domain/store_receipts.ts";
import { recordStoreDiscrepancyReceipt } from "./domain/discrepancies.ts";
import { createRma, disposeRma } from "./domain/rma.ts";
import {
  injectBalanceDrift,
  rebuildProjection,
  reconcileSku,
} from "./domain/reconciliation.ts";
import { setStoreDcAffinity } from "./domain/affinity.ts";
import { completeDcTransfer, getTransfer, initiateDcTransfer } from "./domain/transfers.ts";
import { allocateFairShare, releaseAllocation } from "./domain/allocation.ts";
import { amendPo, cancelPo } from "./domain/po_lifecycle.ts";
import { getClock, setClock } from "./domain/clock.ts";
import { getSupplierCredit, setSupplierCredit } from "./domain/credit.ts";
import { advanceClock } from "./domain/expiry.ts";
import { quarantineExpiredLots, receiveLot, reserveFefoPo } from "./domain/lots.ts";
import { getAtp, getCrossDockAtp } from "./domain/atp.ts";
import { receiveCrossDock } from "./domain/cross_dock.ts";
import { authorizeOperation } from "./domain/auth.ts";
import { reportStoreConsumption, setVmiConfig, vmiReplenish } from "./domain/vmi.ts";
import { ackOutbox, getOutbox } from "./domain/outbox.ts";
import { getSettlement } from "./domain/settlement.ts";

export type OperationHandler = (
  state: AppState,
  request: Record<string, unknown>,
) => Record<string, unknown>;

/** Wraps a mutating handler with actor authorization. */
function guarded(op: string, handler: OperationHandler): OperationHandler {
  return (state, request) => {
    authorizeOperation(state, op, request);
    return handler(state, request);
  };
}

export function buildRouter(): Map<string, OperationHandler> {
  const routes = new Map<string, OperationHandler>();
  const registerMutation = (op: string, handler: OperationHandler): void => {
    routes.set(op, guarded(op, handler));
  };

  // Part 1: core domain setup & UOM conversion.
  registerMutation("register_supplier", registerSupplier);
  registerMutation("register_dc", registerDc);
  registerMutation("register_store", registerStore);
  registerMutation("register_sku", registerSku);
  registerMutation("register_vendor_pack", registerVendorPack);
  registerMutation("set_sku_order_rules", setSkuOrderRules);
  routes.set("convert_uom", convertUom);
  routes.set("get_entity", getEntity);

  // Part 2: append-only stock ledger.
  registerMutation("stock_in", stockIn);
  registerMutation("stock_out", stockOut);
  routes.set("get_balance", getBalance);
  routes.set("export_ledger", exportLedger);

  // Part 3: store replenishment PO submission.
  registerMutation("submit_po", submitPo);
  routes.set("get_po", getPo);

  // Part 4: inbound supplier receiving.
  registerMutation("create_supplier_po", createSupplierPo);
  registerMutation("acknowledge_supplier_po", acknowledgeSupplierPo);
  registerMutation("receive_supplier_goods", receiveSupplierGoods);

  // Part 5: WMS dispatch ingestion.
  registerMutation("ingest_wms_dispatch", ingestWmsDispatch);

  // Part 12: out-of-order store receipts, discrepancies & reverse logistics.
  registerMutation("ingest_store_receipt", ingestStoreReceipt);
  registerMutation("record_store_discrepancy_receipt", recordStoreDiscrepancyReceipt);
  registerMutation("create_rma", createRma);
  registerMutation("dispose_rma", disposeRma);

  // Part 6: ledger reconciliation & drift handling.
  registerMutation("inject_balance_drift", injectBalanceDrift);
  registerMutation("reconcile_sku", reconcileSku);
  registerMutation("rebuild_projection", rebuildProjection);

  // Part 7: multi-DC affinity routing.
  registerMutation("set_store_dc_affinity", setStoreDcAffinity);

  // Part 8: inter-DC stock transfers.
  registerMutation("initiate_dc_transfer", initiateDcTransfer);
  registerMutation("complete_dc_transfer", completeDcTransfer);
  routes.set("get_transfer", getTransfer);

  // Part 9: priority fair-share allocation.
  registerMutation("allocate_fair_share", allocateFairShare);

  // Part 10: batch & FEFO lot management with expiry tracking.
  registerMutation("receive_lot", receiveLot);
  registerMutation("reserve_fefo_po", reserveFefoPo);
  registerMutation("quarantine_expired_lots", quarantineExpiredLots);

  // Part 11: cross-echelon available-to-promise query.
  routes.set("get_atp", getAtp);

  // Part 13: dock-to-staging cross-docking.
  registerMutation("receive_cross_dock", receiveCrossDock);
  routes.set("get_cross_dock_atp", getCrossDockAtp);

  // Part 14: PO cancellation, amendment & allocation release.
  registerMutation("cancel_po", cancelPo);
  registerMutation("amend_po", amendPo);
  registerMutation("release_allocation", releaseAllocation);

  // Part 15: deterministic business clock & reservation TTL.
  registerMutation("set_clock", setClock);
  routes.set("get_clock", getClock);
  registerMutation("advance_clock", advanceClock);

  // Part 16: vendor-managed inventory (VMI).
  registerMutation("set_vmi_config", setVmiConfig);
  registerMutation("report_store_consumption", reportStoreConsumption);
  registerMutation("vmi_replenish", vmiReplenish);

  // Part 17: per-(store, supplier) store credit policy.
  registerMutation("set_supplier_credit", setSupplierCredit);
  routes.set("get_supplier_credit", getSupplierCredit);

  // Part 18: append-only event outbox & settlement accruals.
  routes.set("get_outbox", getOutbox);
  registerMutation("ack_outbox", ackOutbox);
  routes.set("get_settlement", getSettlement);

  return routes;
}

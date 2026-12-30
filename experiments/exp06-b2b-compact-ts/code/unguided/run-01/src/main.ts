import * as readline from "node:readline";

import { authorizeRequest } from "./auth.ts";
import { isOpFailure } from "./core.ts";
import {
  acknowledgeSupplierPo,
  advanceClock,
  allocateFairShare,
  amendPo,
  cancelPo,
  completeDcTransfer,
  convertUom,
  createRma,
  createSupplierPo,
  disposeRma,
  exportLedger,
  getAtp,
  getBalanceOp,
  getClock,
  getCrossDockAtp,
  getEntity,
  getPo,
  getSupplierCredit,
  getTransfer,
  ingestStoreReceipt,
  ingestWmsDispatch,
  injectBalanceDrift,
  initiateDcTransfer,
  quarantineExpiredLots,
  rebuildProjection,
  receiveCrossDock,
  receiveLot,
  receiveSupplierGoods,
  reconcileSku,
  recordStoreDiscrepancyReceipt,
  registerDc,
  registerSku,
  registerStore,
  registerSupplier,
  registerVendorPack,
  releaseAllocation,
  reserveFefoPo,
  setClock,
  setSkuOrderRules,
  setStoreDcAffinity,
  setSupplierCredit,
  stockIn,
  stockOut,
  submitPo,
} from "./handlers.ts";
import {
  ackOutbox,
  getOutbox,
  getSettlement,
} from "./outbox.ts";
import {
  reportStoreConsumption,
  setVmiConfig,
  vmiReplenish,
} from "./vmi.ts";

interface ErrorShape {
  code: string;
  message: string;
}

type Result =
  | { ok: true; data: unknown }
  | { ok: false; error: ErrorShape };

function ok(data: unknown): Result {
  return { ok: true, data };
}

function makeError(code: string, message: string): Result {
  return { ok: false, error: { code, message } };
}

// Parse a JSON line while preserving the original numeric literal text so that
// float literals like 100.0 can be rejected instead of being coerced to 100.
function parseJsonStrict(line: string): unknown {
  return JSON.parse(
    line,
    (
      _key: string,
      value: unknown,
      context?: { source?: unknown },
    ): unknown => {
      if (typeof value === "number") {
        const source: unknown =
          context !== null && typeof context === "object"
            ? context.source
            : undefined;
        if (typeof source === "string" && !/^-?\d+$/.test(source)) {
          // Marker object: never passes any strict integer check.
          return { __nonIntegerNumberLiteral: source };
        }
      }
      return value;
    },
  );
}

const HANDLERS = new Map<string, (req: Record<string, unknown>) => unknown>([
  ["register_supplier", registerSupplier],
  ["register_dc", registerDc],
  ["register_store", registerStore],
  ["set_supplier_credit", setSupplierCredit],
  ["get_supplier_credit", getSupplierCredit],
  ["register_sku", registerSku],
  ["register_vendor_pack", registerVendorPack],
  ["set_sku_order_rules", setSkuOrderRules],
  ["convert_uom", convertUom],
  ["get_entity", getEntity],
  ["stock_in", stockIn],
  ["stock_out", stockOut],
  ["get_balance", getBalanceOp],
  ["export_ledger", exportLedger],
  ["inject_balance_drift", injectBalanceDrift],
  ["reconcile_sku", reconcileSku],
  ["rebuild_projection", rebuildProjection],
  ["set_store_dc_affinity", setStoreDcAffinity],
  ["submit_po", submitPo],
  ["get_po", getPo],
  ["create_supplier_po", createSupplierPo],
  ["acknowledge_supplier_po", acknowledgeSupplierPo],
  ["receive_supplier_goods", receiveSupplierGoods],
  ["ingest_wms_dispatch", ingestWmsDispatch],
  ["ingest_store_receipt", ingestStoreReceipt],
  ["record_store_discrepancy_receipt", recordStoreDiscrepancyReceipt],
  ["create_rma", createRma],
  ["dispose_rma", disposeRma],
  ["initiate_dc_transfer", initiateDcTransfer],
  ["complete_dc_transfer", completeDcTransfer],
  ["get_transfer", getTransfer],
  ["allocate_fair_share", allocateFairShare],
  ["receive_lot", receiveLot],
  ["reserve_fefo_po", reserveFefoPo],
  ["quarantine_expired_lots", quarantineExpiredLots],
  ["get_atp", getAtp],
  ["receive_cross_dock", receiveCrossDock],
  ["get_cross_dock_atp", getCrossDockAtp],
  ["cancel_po", cancelPo],
  ["amend_po", amendPo],
  ["release_allocation", releaseAllocation],
  ["set_clock", setClock],
  ["get_clock", getClock],
  ["advance_clock", advanceClock],
  ["set_vmi_config", setVmiConfig],
  ["report_store_consumption", reportStoreConsumption],
  ["vmi_replenish", vmiReplenish],
  ["get_outbox", getOutbox],
  ["ack_outbox", ackOutbox],
  ["get_settlement", getSettlement],
]);

function handleLine(line: string): Result {
  let parsed: unknown;
  try {
    parsed = parseJsonStrict(line);
  } catch {
    return makeError("INVALID_JSON", "Request line is not valid JSON");
  }
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
    return makeError("INVALID_REQUEST", "Request must be a JSON object");
  }
  const req = parsed as Record<string, unknown>;
  const op = req.op;
  if (typeof op !== "string" || op.trim().length === 0) {
    return makeError(
      "INVALID_REQUEST",
      "Request must include a non-empty string op",
    );
  }
  const handler = HANDLERS.get(op);
  if (!handler) {
    return makeError("UNKNOWN_OPERATION", `Unknown operation '${op}'`);
  }
  try {
    authorizeRequest(op, req);
    const data = handler(req);
    return ok(data);
  } catch (e) {
    if (isOpFailure(e)) {
      return makeError(e.code, e.message);
    }
    return makeError("INTERNAL_ERROR", "Unexpected internal error");
  }
}

const rl = readline.createInterface({
  input: process.stdin,
  crlfDelay: Infinity,
});

rl.on("line", (line: string) => {
  const result = handleLine(line);
  process.stdout.write(`${JSON.stringify(result)}\n`);
});

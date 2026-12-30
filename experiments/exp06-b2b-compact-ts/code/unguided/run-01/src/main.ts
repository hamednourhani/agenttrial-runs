import { createInterface } from 'node:readline';

// ---------------------------------------------------------------------------
// Strict JSON parsing (reject float literals like 100.0 even though JS would
// coerce them to 100). Numbers written with a fraction or an exponent are
// wrapped in FloatLit so that later strict-integer validation rejects them.
// ---------------------------------------------------------------------------

class FloatLit {
  value: number;
  constructor(value: number) {
    this.value = value;
  }
}

function parseJsonLine(line: string): unknown {
  const reviver = function (_key: string, value: any, context: any): any {
    if (typeof value === 'number' && context && typeof context.source === 'string') {
      const src: string = context.source;
      if (src.includes('.') || src.includes('e') || src.includes('E')) {
        return new FloatLit(value);
      }
    }
    return value;
  };
  return JSON.parse(line, reviver as any);
}

// ---------------------------------------------------------------------------
// Errors
// ---------------------------------------------------------------------------

class AppError extends Error {
  code: string;
  constructor(code: string, message: string) {
    super(message);
    this.name = 'AppError';
    this.code = code;
  }
}

// ---------------------------------------------------------------------------
// Validation helpers
// ---------------------------------------------------------------------------

function isPlainObject(v: unknown): v is Record<string, any> {
  return typeof v === 'object' && v !== null && !Array.isArray(v) && !(v instanceof FloatLit);
}

function asObject(v: unknown, label: string): Record<string, any> {
  if (!isPlainObject(v)) {
    throw new AppError('VALIDATION_ERROR', label + ' must be a JSON object');
  }
  return v;
}

function requireNonEmptyString(obj: Record<string, any>, key: string, label?: string): string {
  const name = label === undefined ? key : label;
  const v = obj[key];
  if (typeof v !== 'string') {
    throw new AppError('VALIDATION_ERROR', name + ' must be a non-empty string');
  }
  const trimmed = v.trim();
  if (trimmed.length === 0) {
    throw new AppError('VALIDATION_ERROR', name + ' must be a non-empty string');
  }
  return trimmed;
}

function requireInt(obj: Record<string, any>, key: string, min: number, label?: string): number {
  const name = label === undefined ? key : label;
  const v = obj[key];
  if (typeof v !== 'number' || !Number.isSafeInteger(v)) {
    throw new AppError('VALIDATION_ERROR', name + ' must be a strict JSON integer');
  }
  if (v < min) {
    throw new AppError('VALIDATION_ERROR', name + ' must be >= ' + String(min));
  }
  return v;
}

const VALID_UNITS = new Set(['EACH', 'CASE', 'PALLET']);

function requireUnit(obj: Record<string, any>, key: string, label?: string): string {
  const name = label === undefined ? key : label;
  const u = requireNonEmptyString(obj, key, name);
  if (!VALID_UNITS.has(u)) {
    throw new AppError('VALIDATION_ERROR', name + ' must be one of EACH, CASE, PALLET');
  }
  return u;
}

function requireSafeResult(value: number, label: string): number {
  if (!Number.isSafeInteger(value)) {
    throw new AppError('VALIDATION_ERROR', label + ' overflows safe integer range');
  }
  return value;
}

// ---------------------------------------------------------------------------
// In-memory state
// ---------------------------------------------------------------------------

interface SupplierRec {
  supplier_id: string;
  name: string;
}
interface DcRec {
  dc_id: string;
  name: string;
  region: string;
}
interface StoreRec {
  store_id: string;
  name: string;
  tier: string;
  credit_limit: number;
}
interface SkuRec {
  sku_id: string;
  name: string;
  supplier_id: string;
  units_per_case: number;
  cases_per_pallet: number;
}
interface MovementRec {
  movement_id: string;
  from_bucket: string;
  to_bucket: string;
  sku_id: string;
  quantity_each: number;
}
interface PoLine {
  sku_id: string;
  quantity_each: number;
}
interface PoRec {
  po_id: string;
  store_id: string;
  dc_id: string;
  status: string;
  total_cost: number;
  lines: PoLine[];
}
interface SpoRec {
  spo_id: string;
  supplier_id: string;
  dc_id: string;
  sku_id: string;
  ordered_each: number;
  received_each: number;
  status: string;
}

const suppliers = new Map<string, SupplierRec>();
const dcs = new Map<string, DcRec>();
const stores = new Map<string, StoreRec>();
const storeCreditUsed = new Map<string, number>();
const skus = new Map<string, SkuRec>();

const movementIds = new Set<string>();
const movements: MovementRec[] = [];
const balances = new Map<string, number>();

const pos = new Map<string, PoRec>();
const spos = new Map<string, SpoRec>();
const grnIds = new Set<string>();

const dispatchByEvent = new Map<string, any>();
const dispatchByKey = new Map<string, any>();

let internalSeq = 0;

const BUCKET_EXTERNAL_VENDOR = 'EXTERNAL_VENDOR';
const BUCKET_OUTBOUND = 'OUTBOUND_CONSUMED';
const BUCKET_IN_TRANSIT = 'IN_TRANSIT';

function dcAvailableBucket(dc_id: string): string {
  return 'DC:' + dc_id + ':AVAILABLE';
}
function dcReservedBucket(dc_id: string): string {
  return 'DC:' + dc_id + ':RESERVED';
}

function balanceKey(bucket: string, sku_id: string): string {
  return bucket + '\u0000' + sku_id;
}

function getBalance(bucket: string, sku_id: string): number {
  const v = balances.get(balanceKey(bucket, sku_id));
  return v === undefined ? 0 : v;
}

function adjustBalance(bucket: string, sku_id: string, delta: number): void {
  const k = balanceKey(bucket, sku_id);
  const prev = balances.get(k);
  balances.set(k, (prev === undefined ? 0 : prev) + delta);
}

function generateMovementId(prefix: string): string {
  let id = '';
  do {
    internalSeq += 1;
    id = '__auto__:' + prefix + ':' + String(internalSeq);
  } while (movementIds.has(id));
  return id;
}

function recordMovement(
  movement_id: string,
  from_bucket: string,
  to_bucket: string,
  sku_id: string,
  quantity_each: number,
): MovementRec {
  if (movementIds.has(movement_id)) {
    throw new AppError('DUPLICATE_MOVEMENT', "movement_id '" + movement_id + "' already exists");
  }
  movementIds.add(movement_id);
  const mv: MovementRec = { movement_id, from_bucket, to_bucket, sku_id, quantity_each };
  movements.push(mv);
  adjustBalance(from_bucket, sku_id, -quantity_each);
  adjustBalance(to_bucket, sku_id, quantity_each);
  return mv;
}

function convertToEach(sku: SkuRec, quantity: number, unit: string): number {
  let each: number;
  if (unit === 'EACH') {
    each = quantity;
  } else if (unit === 'CASE') {
    each = quantity * sku.units_per_case;
  } else if (unit === 'PALLET') {
    each = quantity * sku.cases_per_pallet * sku.units_per_case;
  } else {
    throw new AppError('VALIDATION_ERROR', 'unit must be one of EACH, CASE, PALLET');
  }
  return requireSafeResult(each, 'quantity_each');
}

function clone<T>(value: T): T {
  return structuredClone(value) as T;
}

function getSkuOrThrow(sku_id: string): SkuRec {
  const sku = skus.get(sku_id);
  if (!sku) throw new AppError('NOT_FOUND', "sku '" + sku_id + "' is not registered");
  return sku;
}
function getDcOrThrow(dc_id: string): DcRec {
  const dc = dcs.get(dc_id);
  if (!dc) throw new AppError('NOT_FOUND', "dc '" + dc_id + "' is not registered");
  return dc;
}
function getStoreOrThrow(store_id: string): StoreRec {
  const store = stores.get(store_id);
  if (!store) throw new AppError('NOT_FOUND', "store '" + store_id + "' is not registered");
  return store;
}
function getSupplierOrThrow(supplier_id: string): SupplierRec {
  const supplier = suppliers.get(supplier_id);
  if (!supplier) throw new AppError('NOT_FOUND', "supplier '" + supplier_id + "' is not registered");
  return supplier;
}

// ---------------------------------------------------------------------------
// Part 1: Core domain setup & UOM conversion
// ---------------------------------------------------------------------------

const STORE_TIERS = new Set(['FLAGSHIP', 'STANDARD', 'OUTLET']);

function registerSupplier(req: Record<string, any>): any {
  const supplier_id = requireNonEmptyString(req, 'supplier_id');
  const name = requireNonEmptyString(req, 'name');
  if (suppliers.has(supplier_id)) {
    throw new AppError('DUPLICATE_ENTITY', "supplier '" + supplier_id + "' is already registered");
  }
  const rec: SupplierRec = { supplier_id, name };
  suppliers.set(supplier_id, rec);
  return { supplier_id, name };
}

function registerDc(req: Record<string, any>): any {
  const dc_id = requireNonEmptyString(req, 'dc_id');
  const name = requireNonEmptyString(req, 'name');
  const region = requireNonEmptyString(req, 'region');
  if (dcs.has(dc_id)) {
    throw new AppError('DUPLICATE_ENTITY', "dc '" + dc_id + "' is already registered");
  }
  const rec: DcRec = { dc_id, name, region };
  dcs.set(dc_id, rec);
  return { dc_id, name, region };
}

function registerStore(req: Record<string, any>): any {
  const store_id = requireNonEmptyString(req, 'store_id');
  const name = requireNonEmptyString(req, 'name');
  const tier = requireNonEmptyString(req, 'tier');
  const credit_limit = requireInt(req, 'credit_limit', 0);
  if (!STORE_TIERS.has(tier)) {
    throw new AppError('VALIDATION_ERROR', 'tier must be one of FLAGSHIP, STANDARD, OUTLET');
  }
  if (stores.has(store_id)) {
    throw new AppError('DUPLICATE_ENTITY', "store '" + store_id + "' is already registered");
  }
  const rec: StoreRec = { store_id, name, tier, credit_limit };
  stores.set(store_id, rec);
  storeCreditUsed.set(store_id, 0);
  return { store_id, name, tier, credit_limit };
}

function registerSku(req: Record<string, any>): any {
  const sku_id = requireNonEmptyString(req, 'sku_id');
  const name = requireNonEmptyString(req, 'name');
  const supplier_id = requireNonEmptyString(req, 'supplier_id');
  const units_per_case = requireInt(req, 'units_per_case', 1);
  const cases_per_pallet = requireInt(req, 'cases_per_pallet', 1);
  if (skus.has(sku_id)) {
    throw new AppError('DUPLICATE_ENTITY', "sku '" + sku_id + "' is already registered");
  }
  if (!suppliers.has(supplier_id)) {
    throw new AppError('NOT_FOUND', "supplier '" + supplier_id + "' is not registered");
  }
  const rec: SkuRec = { sku_id, name, supplier_id, units_per_case, cases_per_pallet };
  skus.set(sku_id, rec);
  return { sku_id, name, supplier_id, units_per_case, cases_per_pallet };
}

function convertUom(req: Record<string, any>): any {
  const sku_id = requireNonEmptyString(req, 'sku_id');
  const quantity = requireInt(req, 'quantity', 1);
  const unit = requireUnit(req, 'unit');
  const sku = getSkuOrThrow(sku_id);
  const quantity_each = convertToEach(sku, quantity, unit);
  return { sku_id, quantity_each, unit: 'EACH' };
}

function getEntity(req: Record<string, any>): any {
  const entity_type = requireNonEmptyString(req, 'entity_type');
  const id = requireNonEmptyString(req, 'id');
  if (entity_type === 'supplier') {
    return clone(getSupplierOrThrow(id));
  }
  if (entity_type === 'dc') {
    return clone(getDcOrThrow(id));
  }
  if (entity_type === 'store') {
    return clone(getStoreOrThrow(id));
  }
  if (entity_type === 'sku') {
    return clone(getSkuOrThrow(id));
  }
  throw new AppError('VALIDATION_ERROR', 'entity_type must be one of supplier, dc, store, sku');
}

// ---------------------------------------------------------------------------
// Part 2: Append-only stock ledger
// ---------------------------------------------------------------------------

function stockIn(req: Record<string, any>): any {
  const movement_id = requireNonEmptyString(req, 'movement_id');
  const dc_id = requireNonEmptyString(req, 'dc_id');
  const sku_id = requireNonEmptyString(req, 'sku_id');
  const quantity = requireInt(req, 'quantity', 1);
  const unit = requireUnit(req, 'unit');

  if (movementIds.has(movement_id)) {
    throw new AppError('DUPLICATE_MOVEMENT', "movement_id '" + movement_id + "' already exists");
  }
  getDcOrThrow(dc_id);
  const sku = getSkuOrThrow(sku_id);
  const quantity_each = convertToEach(sku, quantity, unit);

  const to_bucket = dcAvailableBucket(dc_id);
  recordMovement(movement_id, BUCKET_EXTERNAL_VENDOR, to_bucket, sku_id, quantity_each);
  return {
    movement_id,
    from_bucket: BUCKET_EXTERNAL_VENDOR,
    to_bucket,
    sku_id,
    quantity_each,
  };
}

function stockOut(req: Record<string, any>): any {
  const movement_id = requireNonEmptyString(req, 'movement_id');
  const dc_id = requireNonEmptyString(req, 'dc_id');
  const sku_id = requireNonEmptyString(req, 'sku_id');
  const quantity = requireInt(req, 'quantity', 1);
  const unit = requireUnit(req, 'unit');

  if (movementIds.has(movement_id)) {
    throw new AppError('DUPLICATE_MOVEMENT', "movement_id '" + movement_id + "' already exists");
  }
  getDcOrThrow(dc_id);
  const sku = getSkuOrThrow(sku_id);
  const quantity_each = convertToEach(sku, quantity, unit);

  const from_bucket = dcAvailableBucket(dc_id);
  const available = getBalance(from_bucket, sku_id);
  if (available < quantity_each) {
    throw new AppError(
      'INSUFFICIENT_STOCK',
      "bucket '" + from_bucket + "' has " + String(available) + " each of '" + sku_id +
        "', need " + String(quantity_each),
    );
  }

  recordMovement(movement_id, from_bucket, BUCKET_OUTBOUND, sku_id, quantity_each);
  return {
    movement_id,
    from_bucket,
    to_bucket: BUCKET_OUTBOUND,
    sku_id,
    quantity_each,
  };
}

function getBalanceOp(req: Record<string, any>): any {
  const bucket = requireNonEmptyString(req, 'bucket');
  const sku_id = requireNonEmptyString(req, 'sku_id');
  getSkuOrThrow(sku_id);
  return { bucket, sku_id, quantity_each: getBalance(bucket, sku_id) };
}

function exportLedger(_req: Record<string, any>): any {
  return { movements: clone(movements) };
}

// ---------------------------------------------------------------------------
// Part 3: Store replenishment PO submission engine
// ---------------------------------------------------------------------------

function submitPo(req: Record<string, any>): any {
  const po_id = requireNonEmptyString(req, 'po_id');
  const store_id = requireNonEmptyString(req, 'store_id');
  const dc_id = requireNonEmptyString(req, 'dc_id');
  const unit_price = requireInt(req, 'unit_price', 0);

  const rawLines = req.lines;
  if (!Array.isArray(rawLines) || rawLines.length === 0) {
    throw new AppError('VALIDATION_ERROR', 'lines must be a non-empty array');
  }

  if (pos.has(po_id)) {
    throw new AppError('DUPLICATE_ENTITY', "po '" + po_id + "' already exists");
  }
  const store = getStoreOrThrow(store_id);
  getDcOrThrow(dc_id);

  const aggregated = new Map<string, number>();
  const order: string[] = [];

  for (let i = 0; i < rawLines.length; i += 1) {
    const label = 'lines[' + String(i) + ']';
    const line = asObject(rawLines[i], label);
    const sku_id = requireNonEmptyString(line, 'sku_id', label + '.sku_id');
    const quantity = requireInt(line, 'quantity', 1, label + '.quantity');
    const unit = requireUnit(line, 'unit', label + '.unit');
    const sku = getSkuOrThrow(sku_id);
    const each = convertToEach(sku, quantity, unit);
    const prev = aggregated.get(sku_id);
    if (prev === undefined) {
      order.push(sku_id);
      aggregated.set(sku_id, each);
    } else {
      aggregated.set(sku_id, requireSafeResult(prev + each, 'lines quantity_each'));
    }
  }

  const lines: PoLine[] = [];
  let total_each = 0;
  for (const sku_id of order) {
    const qty = aggregated.get(sku_id) as number;
    total_each = requireSafeResult(total_each + qty, 'total quantity_each');
    lines.push({ sku_id, quantity_each: qty });
  }
  const total_cost = requireSafeResult(total_each * unit_price, 'total_cost');

  const credit_used = storeCreditUsed.get(store_id) ?? 0;
  if (credit_used + total_cost > store.credit_limit) {
    throw new AppError(
      'CREDIT_LIMIT_EXCEEDED',
      'credit used ' + String(credit_used) + ' + total cost ' + String(total_cost) +
        ' exceeds credit limit ' + String(store.credit_limit),
    );
  }

  const available_bucket = dcAvailableBucket(dc_id);
  const reserved_bucket = dcReservedBucket(dc_id);
  for (const line of lines) {
    const available = getBalance(available_bucket, line.sku_id);
    if (available < line.quantity_each) {
      throw new AppError(
        'INSUFFICIENT_STOCK',
        "bucket '" + available_bucket + "' has " + String(available) + " each of '" + line.sku_id +
          "', need " + String(line.quantity_each),
      );
    }
  }

  // All checks passed: apply atomically.
  for (const line of lines) {
    const mv_id = generateMovementId('PO:' + po_id);
    recordMovement(mv_id, available_bucket, reserved_bucket, line.sku_id, line.quantity_each);
  }
  storeCreditUsed.set(store_id, credit_used + total_cost);

  const po: PoRec = {
    po_id,
    store_id,
    dc_id,
    status: 'RESERVED',
    total_cost,
    lines,
  };
  pos.set(po_id, po);
  return clone(po);
}

function getPo(req: Record<string, any>): any {
  const po_id = requireNonEmptyString(req, 'po_id');
  const po = pos.get(po_id);
  if (!po) throw new AppError('NOT_FOUND', "po '" + po_id + "' does not exist");
  return clone(po);
}

// ---------------------------------------------------------------------------
// Part 4: Inbound supplier receiving
// ---------------------------------------------------------------------------

const spoIds = new Set<string>();

function createSupplierPo(req: Record<string, any>): any {
  const spo_id = requireNonEmptyString(req, 'spo_id');
  const supplier_id = requireNonEmptyString(req, 'supplier_id');
  const dc_id = requireNonEmptyString(req, 'dc_id');
  const sku_id = requireNonEmptyString(req, 'sku_id');
  const quantity = requireInt(req, 'quantity', 1);
  const unit = requireUnit(req, 'unit');

  if (spoIds.has(spo_id)) {
    throw new AppError('DUPLICATE_ENTITY', "supplier po '" + spo_id + "' already exists");
  }
  getSupplierOrThrow(supplier_id);
  getDcOrThrow(dc_id);
  const sku = getSkuOrThrow(sku_id);
  if (sku.supplier_id !== supplier_id) {
    throw new AppError(
      'SUPPLIER_MISMATCH',
      "sku '" + sku_id + "' belongs to supplier '" + sku.supplier_id + "', not '" + supplier_id + "'",
    );
  }
  const ordered_each = convertToEach(sku, quantity, unit);

  const spo: SpoRec = {
    spo_id,
    supplier_id,
    dc_id,
    sku_id,
    ordered_each,
    received_each: 0,
    status: 'CREATED',
  };
  spos.set(spo_id, spo);
  spoIds.add(spo_id);
  return clone(spo);
}

function acknowledgeSupplierPo(req: Record<string, any>): any {
  const spo_id = requireNonEmptyString(req, 'spo_id');
  const spo = spos.get(spo_id);
  if (!spo) throw new AppError('NOT_FOUND', "supplier po '" + spo_id + "' does not exist");
  if (spo.status !== 'CREATED') {
    throw new AppError('INVALID_STATE', "supplier po '" + spo_id + "' has status '" + spo.status + "'");
  }
  spo.status = 'ACKNOWLEDGED';
  return clone(spo);
}

function receiveSupplierGoods(req: Record<string, any>): any {
  const grn_id = requireNonEmptyString(req, 'grn_id');
  const spo_id = requireNonEmptyString(req, 'spo_id');
  const quantity = requireInt(req, 'quantity', 1);
  const unit = requireUnit(req, 'unit');

  if (grnIds.has(grn_id)) {
    throw new AppError('DUPLICATE_ENTITY', "grn '" + grn_id + "' already exists");
  }
  const spo = spos.get(spo_id);
  if (!spo) throw new AppError('NOT_FOUND', "supplier po '" + spo_id + "' does not exist");
  if (spo.status !== 'ACKNOWLEDGED' && spo.status !== 'PARTIALLY_RECEIVED') {
    throw new AppError('INVALID_STATE', "supplier po '" + spo_id + "' has status '" + spo.status + "'");
  }
  const sku = getSkuOrThrow(spo.sku_id);
  const quantity_each = convertToEach(sku, quantity, unit);
  const new_total = spo.received_each + quantity_each;
  if (new_total > spo.ordered_each) {
    throw new AppError(
      'OVER_RECEIPT',
      'receiving ' + String(quantity_each) + ' each would bring total ' + String(new_total) +
        ' above ordered ' + String(spo.ordered_each),
    );
  }

  // All checks passed: apply atomically.
  const mv_id = generateMovementId('GRN:' + grn_id);
  recordMovement(mv_id, BUCKET_EXTERNAL_VENDOR, dcAvailableBucket(spo.dc_id), spo.sku_id, quantity_each);
  spo.received_each = new_total;
  spo.status = new_total === spo.ordered_each ? 'RECEIVED' : 'PARTIALLY_RECEIVED';
  grnIds.add(grn_id);

  return {
    grn_id,
    spo_id: spo.spo_id,
    dc_id: spo.dc_id,
    sku_id: spo.sku_id,
    received_each: quantity_each,
    total_received_each: spo.received_each,
    status: spo.status,
  };
}

// ---------------------------------------------------------------------------
// Part 5: WMS shipment event ingestion & idempotency
// ---------------------------------------------------------------------------

function ingestWmsDispatch(req: Record<string, any>): any {
  const event_id = requireNonEmptyString(req, 'event_id');
  const idempotency_key = requireNonEmptyString(req, 'idempotency_key');
  const po_id = requireNonEmptyString(req, 'po_id');
  const shipment_id = requireNonEmptyString(req, 'shipment_id');

  const cachedByEvent = dispatchByEvent.get(event_id);
  if (cachedByEvent !== undefined) {
    return clone(cachedByEvent);
  }
  const cachedByKey = dispatchByKey.get(idempotency_key);
  if (cachedByKey !== undefined) {
    return clone(cachedByKey);
  }

  const po = pos.get(po_id);
  if (!po) throw new AppError('NOT_FOUND', "po '" + po_id + "' does not exist");
  if (po.status !== 'RESERVED') {
    throw new AppError('INVALID_STATE', "po '" + po_id + "' has status '" + po.status + "'");
  }

  const from_bucket = dcReservedBucket(po.dc_id);
  let total_dispatched_each = 0;
  for (const line of po.lines) {
    const mv_id = generateMovementId('DISPATCH:' + event_id);
    recordMovement(mv_id, from_bucket, BUCKET_IN_TRANSIT, line.sku_id, line.quantity_each);
    total_dispatched_each = requireSafeResult(
      total_dispatched_each + line.quantity_each,
      'total_dispatched_each',
    );
  }
  po.status = 'DISPATCHED';

  const response = {
    event_id,
    idempotency_key,
    po_id,
    shipment_id,
    dc_id: po.dc_id,
    status: 'DISPATCHED',
    total_dispatched_each,
  };
  dispatchByEvent.set(event_id, clone(response));
  dispatchByKey.set(idempotency_key, clone(response));
  return response;
}

// ---------------------------------------------------------------------------
// Dispatcher
// ---------------------------------------------------------------------------

function handle(raw: unknown): any {
  if (!isPlainObject(raw)) {
    throw new AppError('INVALID_REQUEST', 'request must be a JSON object');
  }
  const op = raw.op;
  if (typeof op !== 'string') {
    throw new AppError('INVALID_REQUEST', 'op must be a string');
  }
  switch (op) {
    case 'register_supplier':
      return registerSupplier(raw);
    case 'register_dc':
      return registerDc(raw);
    case 'register_store':
      return registerStore(raw);
    case 'register_sku':
      return registerSku(raw);
    case 'convert_uom':
      return convertUom(raw);
    case 'get_entity':
      return getEntity(raw);
    case 'stock_in':
      return stockIn(raw);
    case 'stock_out':
      return stockOut(raw);
    case 'get_balance':
      return getBalanceOp(raw);
    case 'export_ledger':
      return exportLedger(raw);
    case 'submit_po':
      return submitPo(raw);
    case 'get_po':
      return getPo(raw);
    case 'create_supplier_po':
      return createSupplierPo(raw);
    case 'acknowledge_supplier_po':
      return acknowledgeSupplierPo(raw);
    case 'receive_supplier_goods':
      return receiveSupplierGoods(raw);
    case 'ingest_wms_dispatch':
      return ingestWmsDispatch(raw);
    default:
      throw new AppError('UNKNOWN_OP', "unknown op '" + op + "'");
  }
}

function processLine(line: string): string {
  try {
    const request = parseJsonLine(line);
    const data = handle(request);
    return JSON.stringify({ ok: true, data });
  } catch (err) {
    if (err instanceof AppError) {
      return JSON.stringify({ ok: false, error: { code: err.code, message: err.message } });
    }
    if (err instanceof SyntaxError) {
      return JSON.stringify({
        ok: false,
        error: { code: 'INVALID_REQUEST', message: 'malformed JSON: ' + err.message },
      });
    }
    const message = err instanceof Error ? err.message : String(err);
    return JSON.stringify({ ok: false, error: { code: 'INTERNAL_ERROR', message } });
  }
}

const rl = createInterface({ input: process.stdin, crlfDelay: Infinity });

rl.on('line', (line: string) => {
  if (line.trim().length === 0) {
    return;
  }
  const response = processLine(line);
  process.stdout.write(response + '\n');
});

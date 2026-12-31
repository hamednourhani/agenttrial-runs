# Product Roadmap — B2B Retail Supply Chain System

This is the planned product roadmap for the system being built across upcoming iterations. Implement only what the current task specifies; use this roadmap solely as product context for where the system is heading.

## Product Vision
An in-memory B2B retail supply chain library where suppliers deliver goods to distribution centers (DCs), stores order from DCs on credit, and stock is received, reserved, dispatched, delivered, returned, recalled, and physically counted. Stock is tracked via an append-only ledger of movements between buckets (vendor, inbound dock, available, reserved, staging, in transit, store on hand, quarantine, loss, and adjustments).

## Planned Delivery Phases
1. **Core Foundation:** Master data (suppliers, DCs, stores, SKUs, unit conversions), append-only stock ledger, store replenishment orders, inbound supplier receiving, and idempotent WMS shipment events.
2. **Fulfillment & Inventory Mechanics:** Ledger reconciliation/drift handling, multi-DC affinity routing, order splitting and backorders, inter-DC transfers, priority fair-share allocation, FEFO lot management, cross-echelon ATP queries, out-of-order events, receipt discrepancies and returns (RMA), and vendor pack/MOQ/case rules.
3. **Order Lifecycle & Time:** Direct dock-to-staging cross-docking for backorders, order cancellation/amendment/allocation release, and a business clock with reservation expiry (TTL).
4. **Cross-Cutting Governance & Audit:** Actor-based permissions and vendor-managed inventory (VMI), per-supplier store credit limits (replacing the initial global store credit pool), gap-free event outbox and store settlement accruals, physical cycle counts, point-in-time audit and movement lineage, regional partitioning and inter-region transfers, and idempotency conflict detection with canonical error codes.
5. **Advanced Ordering & Commercial Rules:** Deterministic seeded batch execution and pluggable allocation policies, SKU discontinuation and substitution, end-to-end lot identity and lot recalls, and multi-currency price lists with locked FX rates.
6. **Warehouse Detail, Planning & Snapshots:** Storage bins/zones sub-ledger, automated replenishment planning, rich read-model queries under a scale/performance budget, and full state checkpoint/restore with deterministic state digest.

## Cross-Cutting Requirements Expected Across the Product
- **Atomicity:** Rejected requests must leave stock, credit, and state completely unchanged.
- **Whole numbers:** Quantities, counts, and money use strict integers only.
- **Permissions, credit & currency:** Actor restrictions apply across mutating operations; store credit evolves to per-supplier limits settled in USD with order-time FX locking.
- **Auditability & replay:** Every state/money transition feeds a gap-free outbox, ledger movements support point-in-time queries, repeated events are idempotent, and full state can be checkpointed and restored cleanly.

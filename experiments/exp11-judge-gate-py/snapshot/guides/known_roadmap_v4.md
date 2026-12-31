# 23-Release Product Roadmap — B2B Retail Supply Chain

This library will be built over 23 sequential releases. Each release adds new product capabilities on top of the existing codebase while keeping earlier releases working (except where a later release explicitly replaces an earlier business rule). Implement only the requirements of the current release; keep this upcoming release sequence in mind as the product grows.

## Ordered Release Sequence (Releases 1 to 23)
1. Core master data (suppliers, DCs, stores, SKUs, unit conversions), append-only stock ledger, store replenishment orders, inbound supplier receiving, and idempotent WMS shipment events
2. Ledger drift reconciliation, multi-DC affinity routing, and order splitting with backorders
3. Inter-DC stock transfers and priority fair-share allocation
4. Batch & FEFO lot management and cross-echelon available-to-promise (ATP) queries
5. Out-of-order shipment/receipt events, store receipt discrepancies, and reverse logistics (RMA)
6. Vendor-specific pack sizes, order multiples, MOQs, and supplier case rules
7. Direct dock-to-staging cross-docking for backordered store orders
8. Order cancellation, amendment, allocation release, business clock, and reservation TTL expiry
9. Cross-cutting actor permissions across all mutating operations and vendor-managed inventory (VMI)
10. **Policy reversal:** per-supplier store credit limits replacing the initial global store credit pool
11. Cross-cutting gap-free event outbox across all state/money transitions and store settlement accruals
12. Physical cycle counts adjusting available stock, active lots, and active reservations
13. Point-in-time ("as-of") audit queries and causal movement lineage on every ledger entry
14. Regional partitioning and inter-region transfers
15. Idempotency conflict detection and standardization onto canonical error codes across all rejections
16. Deterministic seeded batch execution, pluggable allocation policies, and unified order placement
17. SKU lifecycle discontinuation and automatic/configured substitution
18. End-to-end lot identity across orders/movements and lot recalls impacting live reservations
19. Multi-currency price lists and order-time locked FX rates settling against USD credit
20. Storage bins and zones sub-ledger synchronized with available stock
21. Automated replenishment planning
22. Rich query & read-model API under a scale and performance budget
23. Full-state checkpoint & restore, deterministic state digest, and order-permutation convergence

## Lightweight Structure Recommendations
- Organize code into cohesive domain modules (for example by area: master data, ledger, orders, lots, pricing/credit, queries) rather than growing a single monolithic file.
- Keep a thin entry point / routing layer that delegates to domain modules.
- Isolate cross-cutting concerns (such as validation, permissions, credit, outbox, and error handling) behind clean boundaries so later releases can evolve them without rewriting unrelated features.
- Add or split modules naturally as new product areas arrive; avoid unnecessary boilerplate or rewriting working code unless needed.

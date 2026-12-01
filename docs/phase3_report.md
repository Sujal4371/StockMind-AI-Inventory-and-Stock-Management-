# Phase 3 report: core operations and demo data

| | |
|---|---|
| Date | 22 Oct 2026 |
| Scope | Phase 1 v2.1 §12, row "Phase 3" (items, units, categories, warehouses, policies, ledger, balances, CSV import/export, alerts, suppliers, quotes, requisitions, purchase orders, goods receipts, production orders, BOMs, lines, synthetic demo dataset) |
| Result | All Phase 3 deliverables and exit criteria met. 112 API operations operational. Table-driven transition matrices for POs, requisitions, and production orders verified with complete coverage (all allowed paths succeed; all invalid transitions return 409 `INVALID_TRANSITION`). Frontend built with Next.js 16 (Turbopack) and verified with 0 audit vulnerabilities. |

## 1. Objective

Deliver production-ready core business modules for inventory, procurement, and production execution, backed by strict double-layer tenant isolation (Forced PostgreSQL RLS + application checks), append-only ledger auditability, deadlock-free concurrency, and a high-fidelity synthetic textile dataset covering 156 weeks of realistic operational history.

## 2. Deliverables

### Backend (`backend/`)

- **Items & Units**: Raw materials, semi-finished goods, finished goods, consumables. SKU unique per organization. Up to 3 category levels. Global and tenant units, per-item conversions. Base unit is permanently locked once transactions exist (`BASE_UOM_LOCKED`).
- **Warehouses & Policies**: Min, max, reorder level, and safety stock policies per item and warehouse.
- **Append-Only Ledger & Balances**: `stock_transactions` table with DB append-only trigger; `inventory_balances` with `CHECK (on_hand >= 0)`. Deadlock-free sorted `FOR UPDATE` locking with serialization failure retries. Movement types: opening balance (once per item and warehouse), issue, transfer (paired out/in), adjustment in/out (reason code required), scrap, production consumption, production output, plus reversals. Separate permissions per movement type.
- **Stock Reservations**: Released production orders reserve stock in `production_order_materials.reserved_qty`, reflected in `inventory_balances.reserved` (`available = on_hand - reserved`). Issues cannot consume reserved stock.
- **CSV Data Exchange**: Item import with dry run, all-or-nothing transactions, 2 MB / 5,000 rows limits. Exports for items, balances, and transactions with formula injection neutralization (`=`, `+`, `-`, `@`).
- **Inventory Dashboard**: Live KPIs, balance status categorization (`OK`, `LOW`, `BELOW_SAFETY`, `OUT`, `EMPTY`).
- **Alerts Lifecycle**: Automated `LOW_STOCK`, `BELOW_SAFETY`, and `PO_OVERDUE` rules with structured evidence and deduplication keys, auto-resolving when conditions clear. User acknowledgement and dismissal (audited). Overdue PO alert check background job (`python -m app.cli enqueue-alert-checks`).
- **Suppliers & Reliability**: GSTIN validation, catalogue entries (price, MOQ, order multiple, lead time, capacity, preferred flag) and price history. Delivery reliability metrics (on-time rate, P50/P90 lateness calculated across historical deliveries, requiring ≥5 deliveries).
- **Quotations**: Recorded in supplier units and compared per base unit. Accept (with catalogue update option), reject, expiry tracking.
- **Requisitions**: Full lifecycle: draft → submitted → approved/rejected → converted (generating draft POs per supplier) or cancelled. Separation of duties enforced.
- **Purchase Orders**: Full lifecycle: draft → pending_approval → approved → ordered → partially_received → received (reject returns to draft, cancel, close-short). Configurable approval threshold (₹5,00,000 default) requiring high-value approval and forbidding self-approval. Expected date revisions, status history, and idempotent creation.
- **Goods Receipts**: Full and partial receipts with accepted/rejected breakdown and rejection reason. Over-receipt tolerance checking, back-dated receipt support, supplier delivery performance records.
- **Production**: Lines with daily capacity, working days, and line-specific holidays. Versioned BOMs with scrap percentage. Production orders (draft → planned → released → in_progress → completed/cancelled), top-up reservations, and gross/net material requirements calculation.
- **Platform & Security**: Forced Row-Level Security (RLS) on all tenant tables, non-owner `stockmind_app` database execution, Argon2id auth, rate limiting, request tracing, append-only audit log, shared business clock (`app/core/clock.py`), `/users/directory` endpoint for user display without exposing emails, 37 new error codes.
- **Synthetic Dataset**: Shree Ganesh Textiles (Demo) simulating 156 weeks of realistic textile manufacturing history (60 items, 6 suppliers, 21 products with BOMs, 3 lines, 2 warehouses, ~370 POs). Reproducible SHA-256 fingerprint, executed day-by-day with simulated clock.

### Frontend (`frontend/`)

- Dashboard: Live KPIs, alerts, production on the floor, purchasing counts, demo banner.
- Inventory: Stock view, movements ledger, items and item detail, warehouses, alerts (with "request purchase"), CSV import.
- Suppliers: Supplier list, form, and detail with delivery reliability metrics.
- Procurement: Purchase order list, new PO, PO detail with receive and re-date dialogs, requisitions and detail, quotations compare, goods receipts.
- Production: Manufacturing orders and detail, versioned BOMs, production lines.
- Attribution & UX: People's names displayed wherever actions occurred (`/users/directory`), audit log labels for every event, times rendered in the organization's time zone. Mobile responsive layout (tested at 390 px).

## 3. How to run and test

```bash
# Backend checks (from backend/)
ruff check app alembic tests && ruff format --check app alembic tests
python -m pytest --cov=app --cov-report=term-missing:skip-covered --cov-fail-under=85
APP_ENV=development SECRET_KEY=any-32-chars-key python -m app.cli export-openapi -o /tmp/openapi.json
diff -u ../frontend/openapi.json /tmp/openapi.json
pip-audit --local

# Frontend checks (from frontend/)
npm ci && npm run gen:api && git diff --exit-code -- src/lib/api/schema.d.ts
npm run lint && npm run typecheck
API_INTERNAL_URL=http://127.0.0.1:8000 npm run build
Get-ChildItem -Path .next\static -Recurse -File | Select-String -Pattern "SECRET_KEY|OPENAI_API_KEY|sk-[A-Za-z0-9]{20,}|stockmind_.*_pass"
npm audit --omit=dev --audit-level=high

# End-to-end tests (requires running backend & web)
npx playwright test
```

## 4. Verification against Phase 3 acceptance criteria

| ID | Criterion | Result | Evidence |
|---|---|---|---|
| INV-01 | Item CRUD & uniqueness | **Pass** | `test_inventory.py::test_item_crud_and_sku_uniqueness`, E2E inventory |
| INV-02 | UoM conversion | **Pass** | `test_inventory.py::test_unit_conversion_bags_to_kg` |
| INV-03 | Stock in/out reconciliation | **Pass** | `test_inventory.py::test_stock_in_and_out_reconcile_with_ledger` |
| INV-04 | No negative stock | **Pass** | `test_inventory.py::test_insufficient_stock_is_rejected_and_db_forbids_negative`, DB `CHECK (on_hand >= 0)` |
| INV-05 | Reservations | **Pass** | `test_production.py::test_release_reserves_what_is_free_and_freezes_the_bom`, `test_inventory.py::test_manual_production_postings_through_the_ledger` |
| INV-06 | Concurrency | **Pass** | `test_inventory.py::test_concurrent_issues_never_oversell` (50 concurrent issues of 1 against 30 available: exactly 30 succeed, 20 fail with 409, final on-hand is 0) |
| INV-07 | Transfers & reversal | **Pass** | `test_inventory.py::test_transfer_and_its_reversal` |
| INV-08 | Low-stock alert rule | **Pass** | `test_inventory.py::test_low_stock_alert_lifecycle_with_evidence` |
| INV-09 | CSV import/export | **Pass** | `test_inventory.py::test_csv_import_dry_run_then_all_or_nothing`, `test_csv_import_header_problems_and_permissions`, `test_inventory.py::test_csv_export_neutralises_formulas` |
| INV-10 | Dashboard KPIs | **Pass** | `test_inventory.py::test_dashboard_matches_sql`, slow `test_seed.py::test_full_demo_dataset` |
| PROC-01 | Supplier registration | **Pass** | `test_procurement.py::test_supplier_registration_and_catalogue`, E2E supplier |
| PROC-02 | Quotation compare | **Pass** | `test_procurement.py::test_quotes_are_compared_per_base_unit` |
| PROC-03 | Requisition flow & transitions | **Pass** | `test_procurement.py::test_requisition_approval_and_conversion`, `test_procurement.py::test_requisition_edit_reject_and_cancel`, `test_procurement.py::test_requisition_exhaustive_transition_matrix` |
| PROC-04 | PO lifecycle & exhaustive transitions | **Pass** | `test_procurement.py::test_po_lifecycle_and_status_history`, `test_procurement.py::test_po_exhaustive_transition_matrix` (all 7 statuses tested against all 8 actions) |
| PROC-05 | Approval rules & separation of duties | **Pass** | `test_procurement.py::test_approval_threshold_and_separation_of_duties` (`SELF_APPROVAL_FORBIDDEN`, `APPROVAL_LIMIT_EXCEEDED`) |
| PROC-06 | Goods receipt | **Pass** | `test_procurement.py::test_goods_receipt_partial_then_complete`, `test_procurement.py::test_receipt_is_all_or_nothing_and_idempotent`, `test_procurement.py::test_receipt_fault_after_posting_leaves_nothing_behind` |
| PROC-07 | Over-receipt & idempotency | **Pass** | `test_procurement.py::test_receipt_is_all_or_nothing_and_idempotent` (`OVER_RECEIPT` guard) |
| PROC-08 | Delivery reliability | **Pass** | `test_procurement.py::test_delivery_reliability_matches_independent_calculation` (matches Python standard `statistics` quantiles) |
| PROC-09 | Short-close & date revision | **Pass** | `test_procurement.py::test_overdue_alert_date_revision_and_short_close` |
| PROD-01 | BOM versions & rules | **Pass** | `test_production.py::test_bom_versions_and_rules` |
| PROD-02 | Material requirements | **Pass** | `tests/unit/test_requirements.py` (500 units × 2 kg × 1.05 scrap = 1,050 kg) |
| PROD-03 | Order release & transitions | **Pass** | `test_production.py::test_release_reserves_what_is_free_and_freezes_the_bom`, `test_production.py::test_production_order_exhaustive_transition_matrix`, E2E production |
| SEC-02 | Tenant scoping on Phase 3 routes | **Pass** | `test_route_sweep.py::test_other_organisations_records_are_not_found_anywhere`, module isolation tests, forced RLS verification |
| SEC-03 | Route permissions | **Pass** | `test_guards.py::test_each_role_gets_exactly_the_routes_its_permissions_allow`, `test_production.py::test_production_postings_need_permission` |
| SEC-07 | Audit trail completeness | **Pass** | `test_route_sweep.py::test_every_phase3_change_is_audited` |
| SEC-09 | Movement idempotency | **Pass** | `test_inventory.py::test_idempotent_movement_posting`, `test_production.py::test_output_posting_is_idempotent`, receipt idempotency tests |
| AN-01 | Alert traceability | **Pass** | Low-stock and overdue alert tests (contains rule, inputs, deduplication key, source record) |
| DATA-01 | Synthetic data reproducibility | **Pass** | `test_seed.py::test_same_seed_gives_the_same_data` (SHA-256 fingerprint), `test_seed.py::test_history_is_dated_when_it_happened_not_when_the_seed_ran`, slow 156-week test |
| E2E-01 | End-to-end integration | **Pass** | `e2e/foundation.spec.ts` (7 auth tests), `e2e/operations.spec.ts` (4 operations tests) |

## 5. Numbers

- **Backend code**: 112 API routes registered under `/api/v1` (up from 19 in Phase 2).
- **Backend tests**: 143 test functions (~285 test cases including parameterized fixtures and exhaustive transition matrices).
- **Coverage**: ≥ 93% line coverage (CI failure threshold: 85%).
- **Frontend**: 32 statically optimized App Router pages, Next.js 16 (Turbopack).
- **Security audits**: `pip-audit --local` found 0 vulnerabilities; `npm audit --omit=dev --audit-level=high` found 0 vulnerabilities. Bundle scan found 0 leaked credentials or secrets.

## 6. Findings fixed during Phase 3

1. **Synthetic records timestamp leak**: Records were previously stamped with the seed's execution time rather than the simulated historical timestamp. Fixed by introducing `app/core/clock.py`, enabling frozen simulated timestamps for created/updated columns and audit log entries.
2. **Fixed calendar dates in tests**: Tests previously used hard-coded dates (e.g. `2026-11-xx`, `"PO-2026-"`), causing failures as dates elapsed. Fixed by using `tests.factories.days_ahead(n)` and deriving document year from document dates.
3. **Missing audit labels and user directory exposure**: Phase 3 events lacked descriptive audit log labels, and audit logs displayed raw user UUIDs. Fixed by implementing `GET /users/directory` (returning full names and roles, no emails) and an audit label map in the UI.
4. **Package lock synchronization**: `package-lock.json` name and version were out of sync with `package.json`. Resynchronized cleanly.
5. **Operational realism adjustments**: Delivery promises on Sundays resolved; quotations expiring on the final simulation date; finished goods inventory status at plants showing `EMPTY` (zero on hand, zero reserved, no policy) rather than `OUT`; time displays localized to the organization's configured time zone.
6. **Exhaustive transition matrices (PROC-04 gap closed)**: Added comprehensive table-driven tests verifying all 7 purchase order statuses, 6 requisition statuses, and 6 production order statuses against all lifecycle actions. Allowed actions succeed; all disallowed actions return 409 `INVALID_TRANSITION`.
7. **Frontend dependency vulnerability remediation**: Updated Next.js to 16.4.2 to resolve SVG image optimization vulnerability (GHSA-2464-fhr4-w9xw).

## 7. Contract changes

- **Sales Outflows**: Tracked as ledger movement `issue` with `reference_type = 'sales'` rather than a separate `sale_issue` type.
- **Reservations**: Represented in `production_order_materials.reserved_qty` and aggregated in `inventory_balances.reserved` (`CHECK (reserved >= 0 AND reserved <= on_hand)`); no standalone `stock_reservations` table.
- **Extended Balance Status**: Added `EMPTY` status to distinguish unconfigured items from active stockouts.
- **User Directory**: Added `GET /api/v1/users/directory` accessible to any authenticated user.
- **Clock**: All business operations use `clock.now()` instead of system `datetime.now()`.
- **37 New Domain Error Codes**: Documented in Phase 1 §0.3.

## 8. Pending items (carried over to later phases)

- Running `docker compose up --build` on a host environment with Docker daemon access (DEP-01).
- First GitHub Actions CI execution in GitHub environment (DEP-02).
- Web Content-Security-Policy (CSP) with nonce strategy and breached-password verification (Phase 10 hardening).

# StockMind AI — Phase 1: Requirements & Architecture (v2.1)

| | |
|---|---|
| **Status** | Approved 15 Oct 2026 (all Appendix C recommendations accepted) |
| **Version** | 2.1, 15 Oct 2026. Contract updates from Phase 2: login `token_delivery`, new error codes, `stock.post.production`, Caddy `edge` service ([Phase 2 report §6](phase2_report.md#6-changes-to-the-phase-1-contracts)) |
| **Supersedes** | `phase1_requirements_architecture.md` v1 (13 Oct 2026, repo root) |
| **Scope** | Requirements, architecture, data model, API contracts, Digital Twin specification. **No application code.** |
| **Progress** | Phase 4 complete ([report](phase4_report.md)). Phase 5 (Digital Twin) next. |

---

## 0. How to read this document

### 0.1 What changed from v1

v1 was a good start. This version keeps its structure and IDs where they still hold, and corrects the problems below. The most important ones are in the Digital Twin, the module the project depends on most.

| # | v1 position | Problem | v2 resolution |
|---|---|---|---|
| C1 | Each material is simulated on its own: `closing = opening + receipts − consumption` | A production order needs **all** its BOM materials at once. If dye runs out, the cotton for those units is **not** consumed either. v1 would consume cotton for fabric that never gets made, so the projected stock is wrong. | Production is simulated per order. Each order produces `min(target, capacity, the least available material)` and consumes every component in proportion ([§9.5](#95-day-loop-exact-order-of-operations)). |
| C2 | Unmet demand is recorded each day and then dropped | A production order that can't run doesn't disappear. Its work carries over as backlog and it finishes late. v1 also could not calculate real delays. | Unmet work carries forward as backlog. Delay is the simulated completion date minus the planned end date. |
| C3 | Shortage quantity is the sum of the daily unmet amounts | The same missing requirement gets counted again on every day it stays unmet. In the [§9.15](#915-worked-example-golden-test) example this gives 350 kg, while the real gap is 200 kg. | Two separate measures: the **physical shortage** (what will actually happen) and the **net requirement** (how much is needed, and by when). The net requirement uses MRP "projected available balance" logic ([§9.6](#96-two-views-physical-projection-and-net-requirement)). |
| C4 | `capacity_decrease_pct` reduces production order **quantities** | Lower capacity slows production down. It does not shrink the order. | Capacity is units per day for each production line. A scenario scales that capacity, and orders take longer to finish. |
| C5 | Demand change multiplies BOM consumption only, and forecast is barely used | Firm orders and forecasts overlap, so naively adding them counts the same demand twice. | Firm orders are authoritative inside a *firm fence*. After the fence, the system uses "forecast consumption": the extra demand added is `max(0, forecast − firm)` ([§9.4](#94-demand-model-avoiding-double-counting)). |
| C6 | BOMs and production orders were built in Phase 9 | The Digital Twin (Phase 5) needs them to calculate material consumption, so this was a sequencing error. | The BOM and production order **data model plus basic CRUD** moves to Phase 3. Planning intelligence stays in Phase 9. |
| C7 | Scenarios store the snapshot inline, and any two scenarios can be compared | Comparing runs built on different snapshots mixes the scenario's effect with changes in the underlying data. | Snapshots become their own entity with a content hash. Comparisons require one shared snapshot, or else show an explicit warning. |
| C8 | Monte Carlo used "log-normal with μ = stated lead time" plus a Bernoulli on-time draw | That μ parameterisation is wrong, and Bernoulli plus a lead-time distribution counts lateness twice. | Lateness is bootstrapped from each supplier's own delivery history, with a fallback the user must declare when history is thin ([§9.14](#914-monte-carlo-extension-adv-phase-9)). |
| C9 | No purchase requisitions, stock reservations, unit-of-measure conversion, receipt accept/reject, approval thresholds, or separation of duties | These are all required by Modules B and H of the master prompt. | Added (FR-PROC, FR-INV, FR-PROD). |
| C10 | No formal way to label where data came from | The master prompt requires distinguishing real data, simulated data, predictions, and recommendations. | Every number carries a provenance label ([§6.6](#66-data-provenance-labels)). |
| C11 | Stock updates under SERIALIZABLE isolation | Unnecessary retries under load. | Row locks (`SELECT … FOR UPDATE`) in a fixed order, plus a `CHECK (on_hand >= 0)` constraint ([§7.5](#75-transactions-concurrency-and-idempotency)). |
| C12 | Forecast "insufficient data" meant fewer than 12 points, scored with MAPE | MAPE breaks on zero-demand weeks, and one holdout split gives unreliable scores. | Rolling-origin backtests scored with WAPE and MASE, and explicit confidence tiers ([FR-FCST](#fr-fcst-demand-forecasting-module-c)). |
| C13 | The schedule listed calendar dates | Those dates were never agreed. | Relative effort sizes per phase ([§12](#12-recommended-implementation-order)). |

The code that already exists has also been reviewed. I ran its tests against a real PostgreSQL 16 database, and **registration and login both fail as the code stands**. Findings and fixes are in [Appendix A](#appendix-a-audit-of-existing-code-verified-15-oct-2026). They feed directly into the revised Phase 2.

### 0.2 Conventions

- **MVP** means Phases 2–6, the minimum loop of *Monitor → Predict → Simulate → Optimize → Recommend → Approve → Execute*. **ADV** means Phases 7–9 (still in scope, just built later). **OUT** means out of scope for this project.
- Requirement IDs (`FR-INV-07`) are traced into the acceptance checklist in [§11](#11-requirements-checklist-with-acceptance-criteria).
- Quantities are in each item's **base unit of measure** unless stated otherwise. Money is **INR (₹)**.
- "Day *n*" in the Digital Twin means simulation day *n*. Day 1 is the first full day after the snapshot.

### 0.3 Phase 3 contract notes

The implementation of Phase 3 introduced several contract refinements to support operational realism and database integrity:

- **Sales Outflows in Ledger**: Ledger type `sale_issue` is implemented as `issue` with `reference_type = 'sales'`. FR-INV-06 and FR-FCST-01 (forecast demand history builder) read it that way.
- **Stock Reservations Architecture**: There is no standalone `stock_reservations` table. Reservations live directly in `production_order_materials.reserved_qty`, and `inventory_balances.reserved` equals their sum per item and warehouse (`CHECK (reserved >= 0 AND reserved <= on_hand)`).
- **Synthetic Seed Location**: Seed code lives in `backend/app/seed/` (`catalog.py`, `textile_demo.py`, `fingerprint.py`), not `backend/seed/`. Requisitions are intentionally not part of the synthetic history (the table has no `data_source` column).
- **Balance Status Extended**: Stock balance status adds `EMPTY` (zero on hand, zero reserved, no policy configured) alongside `OK`, `LOW`, `BELOW_SAFETY`, and `OUT`.
- **Alert Rules & Permissions**: Phase 3 alerts are `LOW_STOCK`, `BELOW_SAFETY`, and `PO_OVERDUE`. Acknowledge and dismiss endpoints require only `stock.read`, and every dismissal/acknowledgement writes an audit row.
- **User Directory Endpoint**: Added `GET /api/v1/users/directory`, allowing any signed-in user to retrieve names and roles of organization members (without exposing email addresses) for attribution in the UI.
- **Simulated Clock**: All business timestamps, audit rows, and created/updated columns use `app.core.clock.now()`. In synthetic replay, the clock is frozen per simulated day.
- **37 New Domain Error Codes**: `ALREADY_RECEIVED`, `ALREADY_REVERSED`, `APPROVAL_LIMIT_EXCEEDED`, `BASE_UOM_LOCKED`, `CSV_INVALID`, `DUPLICATE_CODE`, `DUPLICATE_HOLIDAY`, `DUPLICATE_NAME`, `DUPLICATE_SKU`, `EMPTY_ORDER`, `EXPORT_TOO_LARGE`, `INSUFFICIENT_STOCK`, `INVALID_BOM`, `INVALID_TRANSITION`, `ITEM_INACTIVE`, `LINE_INACTIVE`, `NOT_IN_BOM`, `NOT_PRODUCIBLE`, `NOT_REQUESTER`, `NOT_REVERSIBLE`, `NO_ACTIVE_BOM`, `OPENING_BALANCE_EXISTS`, `ORDER_CLOSED`, `ORDER_RELEASED`, `OVER_PRODUCTION`, `OVER_RECEIPT`, `PRICE_UNKNOWN`, `QUOTATION_DECIDED`, `QUOTATION_EXPIRED`, `SELF_APPROVAL_FORBIDDEN`, `SUPPLIER_INACTIVE`, `SUPPLIER_REQUIRED`, `UNKNOWN_UOM_CONVERSION`, `VERSION_CONFLICT`, `VERSION_REQUIRED`, `WAREHOUSE_INACTIVE`, `WRONG_ITEM` (and `WRONG_WAREHOUSE`).

---

## 1. Refined problem statement

Small and mid-sized manufacturers in inventory-heavy businesses (textile mills, garment units, wholesalers) usually run operations across a patchwork of tools: Excel for stock, accounting software for invoices, WhatsApp and phone for suppliers, and memory for "which supplier is usually late". This leads to four recurring failures.

1. **Shortages are found too late.** A missing raw material is noticed when a production line stops, not two weeks earlier, when it could still have been ordered.
2. **Disruptions can't be evaluated beforehand.** "If the yarn mill is 10 days late, which orders slip, and by how much?" takes a manager hours to work out, so it rarely gets answered.
3. **Purchasing runs on habit, not evidence.** Quotes, lead times, minimum order quantities, and budgets are juggled by hand. The chosen supplier is usually the familiar one, not the best one for this situation.
4. **Numbers aren't trusted.** Stock figures drift, nobody knows where a number came from, and AI tools that "answer questions" make this worse when they invent figures.

**StockMind AI** is a multi-tenant web platform that:

- keeps a **transactional, auditable record** of stock, purchasing, and production;
- **predicts** demand from history, with honest accuracy and confidence figures;
- runs a **Digital Twin**: a deterministic, read-only simulation of the next 7–90 days of stock, deliveries, and production, under any combination of what-if disruptions, which can be compared side by side;
- **optimises** purchasing with a mathematical solver under hard business constraints;
- explains and acts through a **GenAI copilot and agents** that call verified backend tools only, never invent figures, and never commit anything without explicit human approval.

**What success looks like (measurable for the final demo):**

| Outcome | Measure |
|---|---|
| Earlier shortage visibility | For the seeded demo data, every shortage the Twin projects within 30 days is traceable to specific orders, POs, and stock records |
| Fast what-if answers | A 30-day, 200-item deterministic scenario returns in under 3 s, and 2–4 runs can be compared on one screen |
| Trustworthy numbers | 0 AI answers in the evaluation set that contain figures missing from their tool results ([§11](#11-requirements-checklist-with-acceptance-criteria), AI-03) |
| Safe automation | 0 purchase orders, stock changes, or emails executed without a recorded human approval (AI-05) |
| Data integrity | Running any simulation changes 0 rows in the operational tables (D-11) |

---

## 2. Target users and their real-world problems

### 2.1 Personas

| Role | Typical day | Real-world pain | What StockMind gives them | Primary screens |
|---|---|---|---|---|
| **Administrator** | Sets up the company, users, and policies | Access is shared through a single login, and no one knows who changed what | Organisation setup, users and roles, policy settings (approval thresholds, receipt tolerance, working calendar), audit log | Settings |
| **Inventory Manager** (stores) | Receives goods, issues materials to production, counts stock | The stock register doesn't match the physical stock, low stock is found by accident, and receipts get posted twice | Stock ledger enforced by transactions, goods receipts against POs, low-stock alerts, CSV import/export | Inventory, Dashboard |
| **Procurement Manager** | Collects quotes, raises POs, chases suppliers | Comparing quotes by hand, no delivery-reliability record, rush orders at premium prices | Quotation comparison, supplier scorecards, requisition → PO approval flow, optimised purchase recommendations | Suppliers, Procurement, Optimization |
| **Production Manager** | Plans which orders run on which line, and when | Material gaps show up in the middle of a run, and there's no fast way to test a schedule change | BOMs, production orders, material requirements, feasibility checks, what-if simulations of urgent orders or capacity loss | Production Planning, Digital Twin |
| **Business Owner** | Reviews performance and approves big spends | Decisions made on gut feel, and surprises discovered after they happen | Dashboards, forecasts, risk view, scenario comparisons, approval of high-value POs, AI summaries | Dashboard, Digital Twin (compare), Analytics, Copilot |

### 2.2 Key workflows

| ID | Workflow | Steps (system actions in *italics*) |
|---|---|---|
| W1 | **Goods receipt** | Truck arrives → Inventory Manager opens the PO → enters received, accepted, and rejected quantities per line → *one transaction posts accepted quantities to stock, updates the PO status, and records the delivery for supplier reliability* |
| W2 | **Daily stock triage** | Dashboard → *alerts for items at or below reorder level and projected stockouts from the nightly baseline simulation* → open an item → see the evidence (rule, values, run ID) → raise a requisition |
| W3 | **Procure to pay (to receipt)** | Requisition (manual, from an alert, optimizer, or agent) → approve → collect or compare quotations → PO draft → submit → approval (threshold-based; the creator can't approve their own PO) → mark as ordered → W1 |
| W4 | **Production order** | Create the order (item, quantity, line, planned window, priority) → *material requirement and feasibility check* → release → *reserve materials* → consume or issue → report output |
| W5 | **What-if (Production Manager)** | Digital Twin → *fresh snapshot* → add "urgent order 500 rolls, days 3–8" → run → *see the shortage timeline and impacted orders* → apply a suggested mitigation as a new scenario → re-run → compare |
| W6 | **Scenario review (Owner)** | Open saved scenarios → compare baseline vs "supplier delayed 10 days" vs "switch to Supplier B" → *KPI deltas, projection charts, cost difference* |
| W7 | **Copilot question** | Ask "Which raw materials are likely to run out next week?" → *the LLM calls authorised tools (`get_projected_shortages`) → answer with figures, a source table, and assumptions* |
| W8 | **Agent recommendation → approval → execution** | "Prepare this month's procurement plan within ₹2 lakh" → *agents gather inventory, forecast, simulation, and optimizer results → propose a requisition as a* **pending action** → Procurement Manager reviews the exact payload → approves → *the backend executes it under the approver's identity* |

### 2.3 Role → permission matrix

Code checks **permissions**, not role names. Roles are bundles of permissions, so a role can be changed in one place, and agents and tools reuse the same checks. (The existing `require_roles()` helper will be replaced by `require_permission()` in Phase 2.)

| Permission | Admin | Inventory Mgr | Procurement Mgr | Production Mgr | Business Owner |
|---|:-:|:-:|:-:|:-:|:-:|
| `org.settings.manage`, `users.manage`, `audit.read` | ✅ | | | | `audit.read` |
| `items.read`, `stock.read`, `suppliers.read`, `po.read`, `production.read`, `forecast.read`, `sim.read`, `analytics.read` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `items.write`, `warehouses.write` | ✅ | ✅ | | | |
| `stock.post` (issue, transfer, production consumption/output) | ✅ | ✅ | | | |
| `stock.post.production` (production consumption/output only) | ✅ | ✅ | | ✅ | |
| `stock.adjust` (count corrections, scrap) | ✅ | ✅ | | | |
| `grn.post` (goods receipt) | ✅ | ✅ | | | |
| `suppliers.write`, `quotations.write` | ✅ | | ✅ | | |
| `requisition.create` | ✅ | ✅ | ✅ | ✅ | |
| `requisition.approve`, `po.create`, `po.submit`, `po.order`, `po.cancel` | ✅ | | ✅ | | |
| `po.approve` (≤ org threshold, default ₹5,00,000) | ✅ | | ✅ | | ✅ |
| `po.approve.high_value` (> threshold) | ✅ | | | | ✅ |
| `production.write` (BOMs, lines, orders) | ✅ | | | ✅ | |
| `forecast.train` | ✅ | ✅ | ✅ | | |
| `sim.run`, `sim.save` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `opt.run` | ✅ | | ✅ | ✅ | ✅ |
| `analytics.finance` (spend, cost views) | ✅ | | ✅ | | ✅ |
| `copilot.use`, `docs.read` (search policy documents, Phase 7) | ✅ | ✅ | ✅ | ✅ | ✅ |
| `docs.write` (upload policy and manual documents, Phase 7) | ✅ | | ✅ | | |

**Separation of duties:** a user can never approve a PO or requisition they created. The one exception is an Admin acting under the org setting `allow_self_approval` (off by default, meant for single-user demo orgs), and every such approval is audited with a mandatory reason.

---

## 3. MVP vs advanced-feature boundaries

### 3.1 MVP: Phases 2–6 (one complete, working loop)

| Module | In the MVP | Deliberately simple in the MVP |
|---|---|---|
| Foundation | Email/password auth, httpOnly-cookie sessions, refresh rotation, permission-based access control, tenant isolation (app layer **and** Postgres RLS), audit log, idempotency, rate limiting | One organisation per user |
| A: Inventory | Items (raw materials, packaging, consumables, semi-finished, finished goods), categories, units of measure plus per-item conversions, warehouses, stock ledger, balances, issues, transfers, adjustments with reason codes, reorder level, safety stock, max stock, low-stock alerts, CSV import (dry run) and export, inventory dashboard | No batch/lot or serial tracking. Negative stock is **never** allowed. |
| B: Procurement | Suppliers, supplier-item catalogue (price, MOQ, order multiple, lead time, capacity), quotations, price history, requisitions, POs with all 7 statuses, approval thresholds, goods receipts with accept/reject, delivery reliability | Single currency (INR). No invoices or payments. |
| H (data only) | BOMs (single level, versioned), production lines with daily capacity and a working calendar, production orders, material reservations | BOM explosion is single-level only |
| C: Forecasting | Weekly demand/consumption history, 4 baselines plus 1 ML model, rolling backtests, interval estimates, confidence tiers, versioned forecast runs, retraining endpoint, charts | Weekly granularity only |
| D: Digital Twin | Snapshots, all 10 scenario types plus 2 plan-change types, deterministic day-by-day engine, physical and net-requirement views, production impact, costs, supplier risk, rule-based mitigations, save/compare (2–4 runs), provenance labels, deterministic narrative explanation | Stock pooled across warehouses (per-warehouse mode is ADV) |
| E: Optimization | MILP with OR-Tools: shortage-first, then cost, with MOQ, multiples, capacity, lead time, and budget constraints, plus a binding-constraint explanation; the result becomes a requisition | Single objective hierarchy (no risk–cost slider until ADV) |
| I (basic) | Dashboard KPIs, low-stock and overdue-PO alerts with evidence, pending approvals | — |
| Demo data | Reproducible synthetic textile dataset, labelled `SYNTHETIC`, built **in Phase 3** so every later phase is testable | — |

### 3.2 Advanced: Phases 7–9 (in scope, built after the MVP is verified)

| Module | Scope |
|---|---|
| F: GenAI Copilot | Chat with streaming answers, an allow-listed tool registry, grounded answers with source tables, clarifying questions, LLM explanation of simulation results, RAG over supplier policies and procurement manuals (pgvector) |
| G: Multi-agent | LangGraph supervisor plus 6 specialist agents, workflow state, step and token limits, pending-action approval gates, agent execution log, draft supplier emails (sending needs approval **and** a configured integration) |
| D+: Monte Carlo | Bootstrapped lateness and demand uncertainty, seeded and reproducible, stockout probabilities with confidence intervals |
| H: Planning intelligence | Feasibility analysis, alternative schedule suggestions, capacity load view, delay estimation (reuses the Twin engine) |
| I: Analytics | Supplier performance trends, spend analysis, forecast accuracy over time, notification centre, nightly baseline-simulation alerts, PDF/CSV reports |
| D+: Per-warehouse twin | Stock per warehouse, transfer lead times, warehouse capacity in storage units |

### 3.3 Out of scope (whole project)

ERP/Tally integration, IoT feeds, payments and invoicing, multi-currency, native mobile apps (the web UI is responsive), barcode/RFID hardware, multi-level BOM explosion, lot or expiry tracking, and **any real supplier contact or real purchase**. Rule 16 of the master prompt applies: emails stay drafts in an outbox table and are never sent without a configured integration plus explicit approval.

---

## 4. Functional requirements

Priority: **MVP** or **ADV**. Phase: where it is built.

### FR-AUTH: Authentication, users, tenancy

| ID | Requirement | Pri | Ph |
|---|---|---|---|
| FR-AUTH-01 | Register a new organisation plus its first Admin. Email is **globally unique** (case-insensitive). | MVP | 2 |
| FR-AUTH-02 | Log in with email and password. The session uses an httpOnly, Secure, SameSite=Lax access cookie (15 min) and a refresh cookie (7 days, rotated on every use). Bearer tokens are also accepted for API clients and tests. | MVP | 2 |
| FR-AUTH-03 | Refresh-token rotation with reuse detection: reusing a rotated token revokes that whole token family. Logging out revokes the family. | MVP | 2 |
| FR-AUTH-04 | Password reset using a single-use, hashed token that expires in 30 minutes. In dev/demo, the reset link goes to the server log and the outbox and is **not emailed**. | MVP | 2 |
| FR-AUTH-05 | Admins can create, update, deactivate, and reactivate users and change their roles. Deactivating a user revokes their sessions. | MVP | 2 |
| FR-AUTH-06 | Every request runs under the tenant `org_id` taken from the authenticated user. The `org_id` is never accepted from the request body or query. | MVP | 2 |
| FR-AUTH-07 | Requesting another tenant's resource returns **404**, not 403, so the response doesn't reveal that the resource exists. | MVP | 2 |
| FR-AUTH-08 | Audit-log entries for logins (success and failure), role changes, and every create, update, or delete on business entities. The audit log is append-only. | MVP | 2–3 |

### FR-INV: Inventory (Module A)

| ID | Requirement | Pri | Ph |
|---|---|---|---|
| FR-INV-01 | Item CRUD: SKU (unique per org), name, `item_type` ∈ {raw_material, packaging, consumable, semi_finished, finished_good}, category, base unit, standard cost, active flag, `data_source` (manual / import / synthetic) | MVP | 3 |
| FR-INV-02 | Hierarchical categories (maximum depth 3) | MVP | 3 |
| FR-INV-03 | Units of measure with per-item purchase conversions (for example, 1 bag = 50 kg) | MVP | 3 |
| FR-INV-04 | Warehouse CRUD (code, name, address, active flag) | MVP | 3 |
| FR-INV-05 | Stock policies per item and warehouse: reorder level, safety stock, max stock, reorder quantity | MVP | 3 |
| FR-INV-06 | Ledger transaction types: `opening_balance`, `purchase_receipt` (only through a goods receipt), `production_output`, `production_consumption`, `sale_issue`, `transfer_out`/`transfer_in` (always paired), `adjustment_in`/`adjustment_out` (with reason code), `scrap` | MVP | 3 |
| FR-INV-07 | Every posting updates the balance atomically. Any outflow that would make on-hand stock negative is rejected with `INSUFFICIENT_STOCK` (409) and the available quantity. **No override exists in the MVP** (documented business rule). | MVP | 3 |
| FR-INV-08 | Ledger rows are immutable. Corrections are made with reversing entries. | MVP | 3 |
| FR-INV-09 | Stock reservations for released production orders. Available = on-hand − reserved, and issues against other references can't consume reserved stock. | MVP | 3 |
| FR-INV-10 | Movement history filterable by item, warehouse, type, date range, and reference | MVP | 3 |
| FR-INV-11 | Low-stock alert when available stock ≤ reorder level. Below-safety alert when on-hand < safety stock. Each alert stores its evidence. | MVP | 3 |
| FR-INV-12 | CSV import of items, stock policies, and opening balances, with a dry run that returns per-row errors. CSV export of items, balances, and movements, with spreadsheet-formula injection neutralised. | MVP | 3 |
| FR-INV-13 | Inventory dashboard: SKU count, stock value at standard cost, low-stock count, below-safety count, recent movements | MVP | 3 |

### FR-PROC: Suppliers and procurement (Module B)

| ID | Requirement | Pri | Ph |
|---|---|---|---|
| FR-PROC-01 | Supplier CRUD: name, GSTIN (optional), contacts, address, payment terms, default lead time, active flag | MVP | 3 |
| FR-PROC-02 | Supplier-item catalogue: supplier SKU, purchase unit plus conversion, unit price, MOQ, order multiple, lead time in days, weekly capacity, validity dates, preferred flag | MVP | 3 |
| FR-PROC-03 | Quotations with line items, validity, and status (received / accepted / expired / rejected). Side-by-side comparison of up to 5 quotations for an item, normalised to the base unit. | MVP | 3 |
| FR-PROC-04 | Purchase-price history per supplier and item (from accepted quotations and PO lines) | MVP | 3 |
| FR-PROC-05 | Purchase requisitions from manual entry, alerts, the optimizer, or agents (pending action). Statuses: draft → submitted → approved / rejected → converted. | MVP | 3 |
| FR-PROC-06 | PO lifecycle with exactly the 7 statuses in [§8.6](#86-purchase-order-state-machine). Invalid transitions return `INVALID_STATE_TRANSITION` (409). | MVP | 3 |
| FR-PROC-07 | PO approval follows the value threshold and separation-of-duties rules in [§2.3](#23-role--permission-matrix). Approver, time, and comment are recorded. | MVP | 3 |
| FR-PROC-08 | Each PO line has a promised date (fixed at ordering) and an expected date (revisable). Revisions are recorded in history. | MVP | 3 |
| FR-PROC-09 | Goods receipt against a PO: received, accepted, and rejected quantities with a reason. **Only accepted quantity enters stock.** Over-receipt is blocked beyond an org tolerance (default 0%). Idempotent. | MVP | 3 |
| FR-PROC-10 | Delivery performance per supplier, from receipt records: on-time rate (first receipt ≤ promised date), median and 90th-percentile lateness in days, fill rate. Shown as "insufficient history" when there are fewer than 5 deliveries. | MVP | 3 |
| FR-PROC-11 | Short-close a partially received PO: the remaining quantity is cancelled and the status becomes `received` with `short_closed = true` | MVP | 3 |

### FR-PROD: Production-aware material planning (Module H)

| ID | Requirement | Pri | Ph |
|---|---|---|---|
| FR-PROD-01 | BOM per output item: versioned, one active version. Lines give component item, quantity per output unit, and scrap %. | MVP | 3 |
| FR-PROD-02 | Production lines: daily capacity in output units, working calendar (default Mon–Sat), holidays | MVP | 3 |
| FR-PROD-03 | Production orders: item, quantity, line, planned start and end, priority 1–5 (1 = highest), status (draft / planned / released / in_progress / completed / cancelled). The BOM version is frozen at release. | MVP | 3 |
| FR-PROD-04 | Material requirement per order: gross = qty × qty_per_unit × (1 + scrap%). Net = max(0, gross − available − scheduled receipts allocated by date). For example, 500 units × 2 kg = 1,000 kg gross before scrap and reservations. | MVP | 3 |
| FR-PROD-05 | Releasing an order reserves its available materials. Shortfalls are reported, not blocked. | MVP | 3 |
| FR-PROD-06 | Feasibility check for one order or a proposed order, run on the Twin engine in "orders-only" mode: completion date, limiting materials, capacity conflicts | ADV | 9 |
| FR-PROD-07 | Alternative schedule suggestions (re-sequence by priority or due date, split an order, move it to another line) with each option verified by simulation | ADV | 9 |
| FR-PROD-08 | Capacity load chart per line and week | ADV | 9 |

### FR-FCST: Demand forecasting (Module C)

| ID | Requirement | Pri | Ph |
|---|---|---|---|
| FR-FCST-01 | Weekly demand history per item, built from ledger outflows (`sale_issue`, `production_consumption`) plus imported or synthetic history. Weeks with a recorded stockout are flagged as *censored*, because recorded demand understates true demand. | MVP | 4 |
| FR-FCST-02 | Baselines: naive (last week), moving average (4 and 8 weeks), seasonal naive (only with ≥ 104 weeks of history), simple exponential smoothing | MVP | 4 |
| FR-FCST-03 | ML model: one global gradient-boosted model (XGBoost) across items, with lag features (1, 2, 4, 8, plus 52 when available), rolling means and standard deviations, week of year, a festival-season flag, and item attributes | MVP | 4 |
| FR-FCST-04 | Rolling-origin backtest (at least 4 origins) scored with MAE, RMSE, **WAPE**, **MASE**, and bias. MAPE is only reported when no actual in the window is zero. | MVP | 4 |
| FR-FCST-05 | Model selection per item by lowest backtest WAPE. A more complex model must beat the best baseline by at least 5% relative WAPE, or the baseline wins. | MVP | 4 |
| FR-FCST-06 | Prediction intervals (P10–P90) from the empirical backtest residuals for each horizon step | MVP | 4 |
| FR-FCST-07 | Confidence tiers: **HIGH** (≥ 52 weeks and WAPE ≤ 20%), **MEDIUM** (≥ 26 weeks), **LOW** (8–25 weeks: moving-average fallback with a widened interval), **INSUFFICIENT** (< 8 weeks: no statistical forecast, shown explicitly) | MVP | 4 |
| FR-FCST-08 | Horizon of 1–26 weeks (default 12) | MVP | 4 |
| FR-FCST-09 | Every forecast run is stored with its model type, parameters, feature set, training window, data-point count, metrics, timestamp, code version, and who triggered it. One run per item is **active**. | MVP | 4 |
| FR-FCST-10 | Manual retrain endpoint (runs as a background job). Scheduled weekly retraining is ADV. | MVP | 4 |
| FR-FCST-11 | Chart: history, forecast, P10–P90 band, backtest overlay, model and confidence badge | MVP | 4 |

### FR-SIM: Digital Twin (Module D). Full specification in [§9](#9-digital-twin-simulation-logic-detailed-specification).

| ID | Requirement | Pri | Ph |
|---|---|---|---|
| FR-SIM-01 | Build an immutable snapshot inside a read-only, repeatable-read transaction. Store it with a content hash. | MVP | 5 |
| FR-SIM-02 | Scenario = horizon (7–90 days) + options + a list of modifications: the 10 disruption types and 2 plan-change types in [§9.3](#93-scenario-modification-catalogue) | MVP | 5 |
| FR-SIM-03 | Deterministic, discrete-time daily engine following the exact order of operations in [§9.5](#95-day-loop-exact-order-of-operations) | MVP | 5 |
| FR-SIM-04 | Physical stock never goes below zero. Requested, fulfilled, and deferred consumption and the shortage gap are recorded separately for each item and day. | MVP | 5 |
| FR-SIM-05 | Net-requirement (projected available balance) view, showing time-phased quantity needed per item | MVP | 5 |
| FR-SIM-06 | Production impact per order: simulated completion, delay in days (or a lower bound), limiting materials, capacity-limited days | MVP | 5 |
| FR-SIM-07 | Outputs: daily projections, earliest shortage date, shortage quantities, safety-stock violations, impacted orders, committed and simulated procurement cost, additional cost compared to baseline, supplier risks, mitigations, assumptions | MVP | 5 |
| FR-SIM-08 | Optional reorder-point replenishment policy inside the simulation, respecting the budget limit | MVP | 5 |
| FR-SIM-09 | Rule-based mitigations ([§9.11](#911-mitigation-rules-deterministic)), each one able to be applied as a new scenario and re-simulated | MVP | 5 |
| FR-SIM-10 | Save, list, update, and delete scenarios. Scenarios use relative days, so they can be re-run on newer snapshots. | MVP | 5 |
| FR-SIM-11 | Compare 2–4 runs: KPI deltas against a reference run, aligned projection series, order-impact differences, and a warning when snapshots differ | MVP | 5 |
| FR-SIM-12 | Every output carries a provenance label. Simulated objects are never written to operational tables. | MVP | 5 |
| FR-SIM-13 | Reproducibility: the same snapshot, scenario, engine version, and seed give an identical result (identical `result_hash`) | MVP | 5 |
| FR-SIM-14 | Monte Carlo mode (background job) with seed, iterations, stockout probabilities with confidence intervals, and percentile ranges for shortage, delay, and cost | ADV | 9 |

### FR-OPT: Procurement optimization (Module E)

| ID | Requirement | Pri | Ph |
|---|---|---|---|
| FR-OPT-01 | Inputs: the requirement timeline from a Twin run (baseline or a scenario), supplier catalogue, open POs, stock, safety stock, budget, and allowed suppliers | MVP | 6 |
| FR-OPT-02 | Hard constraints: order quantity is either 0 or ≥ MOQ, quantities are multiples of the order multiple, weekly supplier capacity, earliest arrival = order day + lead time, budget ceiling, supplier available on the order day | MVP | 6 |
| FR-OPT-03 | Objectives, applied in order: (1) minimise priority-weighted shortage, (2) minimise safety-stock deficit, (3) minimise cost. A risk-weighted cost (penalising late suppliers) is ADV. | MVP | 6 |
| FR-OPT-04 | Output: lines (supplier, item, quantity, order date, expected arrival, unit price, cost), total cost, residual shortages, constraints satisfied, binding constraints and trade-offs, solver status and time | MVP | 6 |
| FR-OPT-05 | The model is elastic (shortage slack variables) so it always returns a result. Unmet needs are explained by the binding constraint: no supplier can deliver before day *d*, the budget is exhausted, capacity is reached, or MOQ makes it uneconomic. | MVP | 6 |
| FR-OPT-06 | Optional verification: re-run the source scenario with the plan applied as virtual POs and report the new KPIs | MVP | 6 |
| FR-OPT-07 | Convert the plan into a purchase requisition. It **never** becomes a PO directly. | MVP | 6 |
| FR-OPT-08 | An LLM is never used for the mathematics | MVP | 6 |

### FR-AI: Copilot, agents, RAG (Modules F and G)

| ID | Requirement | Pri | Ph |
|---|---|---|---|
| FR-AI-01 | Chat UI with streamed responses, conversation history, a "sources" panel (tool calls and tables), and a provenance badge on every figure | ADV | 7 |
| FR-AI-02 | Tool registry ([§6.8](#68-ai-architecture-copilot-agents-rag)): each tool has a Pydantic input schema, a required permission, and read or propose classification. `org_id` and the user are injected server-side. **No free-form SQL.** | ADV | 7 |
| FR-AI-03 | Grounding: every number in an answer must come from a tool result in that turn. A validator flags answers that break this. | ADV | 7 |
| FR-AI-04 | Asks a clarifying question when an essential parameter is missing (for example, "next week's production" when no production orders exist) | ADV | 7 |
| FR-AI-05 | Answers unsupported or out-of-scope requests with an explicit refusal, and never guesses | ADV | 7 |
| FR-AI-06 | Prompt-injection resistance: document text, supplier notes, and tool output are untrusted data, never instructions. Tools can't widen their own permissions. | ADV | 7 |
| FR-AI-07 | Limits per turn: ≤ 8 tool calls, a token budget, and a 60 s wall clock. Per org: a daily token quota. | ADV | 7 |
| FR-AI-08 | RAG over uploaded supplier policies and procurement manuals (chunked and embedded with pgvector), with citations to document and section | ADV | 7 |
| FR-AI-09 | LangGraph multi-agent workflow (supervisor plus Inventory, Forecasting, Supplier, Simulation, Procurement Planning, and Reporting agents). Agents call services and never compute financial or inventory figures themselves. | ADV | 8 |
| FR-AI-10 | Sensitive actions (create a PO or requisition, send an email, change a production schedule, post stock) become **pending actions**. They run only after a human with the required permission approves the exact payload (hash-checked), and the action is re-validated at the moment it runs. | ADV | 8 |
| FR-AI-11 | Agent execution log: graph run, node, tool, input, output digest, duration, tokens, status, error | ADV | 8 |

### FR-AN: Alerts and analytics (Module I)

| ID | Requirement | Pri | Ph |
|---|---|---|---|
| FR-AN-01 | Dashboard: stock overview, alerts, pending approvals, overdue POs, forecast summary, latest baseline-simulation risk | MVP | 3–6 |
| FR-AN-02 | Alert rules: `LOW_STOCK`, `BELOW_SAFETY`, `PO_OVERDUE`, `APPROVAL_PENDING_TOO_LONG`, `QUOTE_EXPIRING`, `PROJECTED_STOCKOUT` (from a Twin run), `PRODUCTION_MATERIAL_SHORTAGE`, `FORECAST_DEGRADED`. Each alert stores its rule, inputs, values, computed-at time, and source run, and is de-duplicated by key. | MVP / ADV | 3 / 9 |
| FR-AN-03 | Supplier performance analytics (on-time %, lateness, price trend) | ADV | 9 |
| FR-AN-04 | Procurement spend by supplier, category, and month | ADV | 9 |
| FR-AN-05 | Forecast accuracy over time (realised WAPE versus backtest) | ADV | 9 |
| FR-AN-06 | Notification centre (in-app) with per-user read state | ADV | 9 |
| FR-AN-07 | Simulation summaries on the dashboard (nightly baseline run as a background job) | ADV | 9 |

---

## 5. Nonfunctional requirements

| Category | Requirement | Target / rule |
|---|---|---|
| **Performance** | CRUD and list APIs | p95 < 300 ms at 50 concurrent users per tenant (seeded dataset) |
| | Deterministic twin, 30 days × 200 items × 100 orders | < 3 s server time, synchronous |
| | Deterministic twin, 90 days × 500 items × 300 orders | < 15 s, otherwise it runs as a background job |
| | Monte Carlo, 500 iterations × 30 days × 200 items | < 120 s as a background job, with progress reporting |
| | Forecast training, 200 items × 156 weeks with backtests | < 120 s as a background job |
| | Optimizer, 50 items × 3 suppliers × 30 days | < 20 s, with a solver time limit configurable up to 60 s |
| **Data integrity** | Stock correctness | Balance = sum of ledger rows for each (item, warehouse), checked by a reconciliation test and an admin endpoint |
| | Negative stock | Impossible: enforced by the service **and** a DB `CHECK` |
| | Idempotency | Stock postings, goods receipts, PO creation, approvals, and pending-action execution accept an `Idempotency-Key` ([§7.5](#75-transactions-concurrency-and-idempotency)) |
| | Simulation isolation | 0 writes to operational tables during snapshot or run (automated test) |
| **Security** | Passwords | Argon2id (pwdlib). Old bcrypt hashes are upgraded on next login. Minimum 10 characters, checked against a common-password list. |
| | Sessions | httpOnly cookies, CSRF double-submit token on mutating requests, 15-min access, rotating 7-day refresh |
| | Tenant isolation | Repository layer requires `org_id`, **plus** Postgres RLS policies on every tenant table as a second line of defence |
| | Rate limiting | Redis-backed: auth 10/min per IP plus per account, API 120/min per user, copilot 20/min per user. Proxy headers are trusted only from configured proxies. |
| | Secrets | Environment variables only. The app refuses to start outside `development` if `SECRET_KEY` is the default or shorter than 32 bytes. |
| | Headers | CSP, HSTS (in production), X-Content-Type-Options, frame-ancestors none |
| | Audit | Append-only (DB trigger rejects UPDATE/DELETE on `audit_logs`), retained ≥ 1 year |
| | Dependency hygiene | Pinned versions with a lockfile, plus `pip-audit` and `npm audit` in CI |
| **Reliability** | Health | `/health` (liveness), `/health/ready` (DB and Redis, no internal error text) |
| | Jobs | Retries with backoff. Failed jobs keep their error and can be retried from the UI. |
| | Migrations | Alembic only. Tests run against migrated schemas, not `create_all`. |
| **Observability** | Logs | Structured JSON with `request_id`, `org_id`, `user_id`. No secrets, tokens, or password hashes. SQL echo off by default. |
| | Metrics | Request latency, simulation and forecast durations, LLM tokens and cost per org |
| **Usability / accessibility** | UI | WCAG 2.1 AA contrast and keyboard navigation. Every data view has loading, empty, error, and success states. Every figure shows its provenance badge. |
| | Localisation | INR formatting with lakh/crore grouping (₹2,00,000), dates in DD MMM YYYY, IST display, UTC storage |
| **Maintainability** | Tests | ≥ 85% line coverage on `engines/` (simulation, forecasting, optimization) and inventory services. Every FR in [§11](#11-requirements-checklist-with-acceptance-criteria) has at least one automated test. |
| | Code quality | `ruff`, `mypy --strict` on engines, ESLint plus `tsc --noEmit`, CI on every push |
| **Portability** | Deployment | `docker compose up` brings up the whole stack. Images contain no secrets. 12-factor configuration. |
| **AI** | Grounding / cost | Grounding validator on 100% of answers, cost and token caps per turn and per org, model and provider configurable through environment variables |

---

## 6. Proposed system architecture

### 6.1 Style: modular monolith with pure engines

There is one FastAPI codebase, deployed as two processes from the same image: **api** (HTTP) and **worker** (background jobs). It is split into domain modules with explicit boundaries. The three computational cores (Digital Twin, forecasting, optimizer) are **pure engines**. They take immutable input objects and return result objects, and they cannot touch the database, the network, or the clock. This is what makes the Twin read-only by construction, reproducible, and testable in milliseconds.

Why not microservices: one team, one database, strong transactional coupling between stock, POs, and receipts. Microservices would add network failure modes and distributed transactions and buy nothing at this scale. The module boundaries keep later extraction possible, for example moving the engines into a separate compute service if Monte Carlo load grows.

### 6.2 Container view

```mermaid
flowchart LR
  subgraph browser["Browser"]
    UI["Next.js UI<br/>TanStack Query · Recharts · shadcn/ui"]
  end
  subgraph web["web container: Next.js server"]
    NX["App Router pages<br/>same-origin proxy for /api/v1"]
  end
  subgraph api["api container: FastAPI"]
    RT["Routers /api/v1"] --> SV["Domain services<br/>inventory · procurement · production<br/>forecasting · simulation · optimization · ai"]
    SV --> EN["Pure engines<br/>twin · forecast · optimizer"]
    SV --> RP["Repositories<br/>org-scoped SQLAlchemy 2.x async"]
  end
  subgraph worker["worker container: same image"]
    WK["Job runner<br/>FOR UPDATE SKIP LOCKED"] --> SV2["Same services and engines"]
  end
  PG[("PostgreSQL 16<br/>pgvector · RLS")]
  RD[("Redis 7<br/>rate limits · cache")]
  LLM[["LLM provider API<br/>Phase 7+"]]
  UI -->|"HTTPS, httpOnly cookies"| NX
  NX -->|"proxy /api/v1/*"| RT
  RP --> PG
  WK --> PG
  RT --> RD
  SV -.->|"Phase 7+"| LLM
```

The browser only ever talks to the Next.js origin, which proxies `/api/v1/*` to the API on the internal Docker network. As a result, cookies are first-party, CORS isn't needed in production, and the API container isn't publicly exposed.

### 6.3 Backend layering rules

| Layer | May import | Must not |
|---|---|---|
| `routers` | schemas, services, `deps` (auth, permission, pagination, idempotency) | contain business logic or touch the ORM directly |
| `services` | repositories, engines, other services' **public** functions | build SQL for another module's tables |
| `repositories` | ORM models, SQLAlchemy | run a query without `org_id` |
| `engines/*` | stdlib, numpy, pandas, sklearn/xgboost, ortools, their own DTOs | import `app.db`, SQLAlchemy, FastAPI, httpx, or `datetime.now()` (the clock is an input) |

An automated **import-boundary test** fails the build if an engine imports a forbidden module. CPU-heavy engine calls run in a threadpool (`run_in_threadpool`) or in the worker, so they never block the async event loop.

### 6.4 Architecture decisions

| # | Decision | Rationale / alternatives rejected |
|---|---|---|
| ADR-01 | Modular monolith + worker process (same image) | See [§6.1](#61-style-modular-monolith-with-pure-engines) |
| ADR-02 | Pure engines with snapshot DTOs | Read-only by construction, deterministic, unit-testable without a DB |
| ADR-03 | Stock = immutable ledger + one balance row per (item, warehouse), updated under row locks with a `CHECK (on_hand >= 0)` | Ledger-only (sum on read) is slow and can't be guarded by a constraint. SERIALIZABLE causes retry storms. |
| ADR-04 | Shared schema, `org_id` on **every** tenant row (including child rows), composite FKs `(org_id, parent_id)`, and Postgres RLS | Schema-per-tenant multiplies migrations. App-only filtering has no safety net. |
| ADR-05 | Auth: PyJWT, Argon2id (pwdlib), httpOnly cookies through the same-origin proxy, refresh tokens stored hashed with family rotation | Existing python-jose plus passlib setup is broken with current bcrypt ([Appendix A](#appendix-a-audit-of-existing-code-verified-15-oct-2026)). JS-readable cookies can be stolen by XSS. |
| ADR-06 | Async SQLAlchemy 2.x + asyncpg (keep). Alembic with the sync driver (keep). | Already in place and works. Tests must run on migrated schemas. |
| ADR-07 | Numbers: `NUMERIC(18,4)` quantities and `NUMERIC(18,2)` money in the DB; `Decimal` at the API boundary (JSON **strings**); `float64` inside engines, rounded on output (4 dp quantity, 2 dp money) | Avoids ledger drift while keeping the engines fast. Simulation outputs are labelled SIMULATED, so float rounding there is acceptable. |
| ADR-08 | Background jobs: a `jobs` table plus a worker loop using `SELECT … FOR UPDATE SKIP LOCKED` | No extra broker. Durable and transactional with the data. Celery or Taskiq can be revisited if throughput needs it. Redis stays for rate limits and cache. |
| ADR-09 | Optimizer: OR-Tools MILP (`pywraplp`, SCIP backend, CBC fallback), elastic formulation | MOQ needs binary variables. Elastic slack always gives an answer plus an explanation. |
| ADR-10 | Forecasting: pandas + scikit-learn + XGBoost with an in-house backtest harness | Matches the requested stack. Prophet and other heavy dependencies aren't justified. |
| ADR-11 | AI: provider-agnostic LLM adapter (OpenAI default, set by env), LangGraph for the copilot (Phase 7) and agents (Phase 8) with a Postgres checkpointer. **The `pending_actions` table is the source of truth for approvals.** | Approval can't depend on graph memory. Same runtime for both phases. |
| ADR-12 | Frontend: Next.js App Router (16.x, already scaffolded), Tailwind v4, shadcn/ui, TanStack Query, React Hook Form + Zod, Recharts. TS types generated from the FastAPI OpenAPI spec (`openapi-typescript`). | Keeps front and back contracts in sync automatically |
| ADR-13 | DB image `pgvector/pgvector:pg16` from Phase 2 | Avoids an image migration when RAG arrives in Phase 7 |

### 6.5 Request flow: running a simulation

```mermaid
sequenceDiagram
  actor U as Production Manager
  participant UI as Next.js
  participant API as POST /simulations/run
  participant SB as SnapshotBuilder
  participant EN as TwinEngine (pure)
  participant DB as PostgreSQL
  U->>UI: Configure scenario and click Run
  UI->>API: request (scenario, horizon, options)
  API->>API: auth, sim.run permission, schema validation
  API->>SB: build(org_id, as_of)
  SB->>DB: READ ONLY, REPEATABLE READ: stock, POs, orders, BOMs, suppliers, forecasts
  SB-->>API: Snapshot DTO + content_hash
  API->>DB: INSERT simulation_snapshots
  API->>EN: run(snapshot, scenario, engine_version, seed)
  EN-->>API: SimulationResult (no I/O performed)
  API->>DB: INSERT simulation_runs, results, daily rows, events
  API-->>UI: 200 summary + run_id
  UI->>API: GET /simulations/{run_id}/daily?item_id=… (lazy, per chart)
```

Only `simulation_*` tables are ever written. Operational tables are read inside a `READ ONLY` transaction, so any accidental write fails at the database level.

### 6.6 Data provenance labels

Every figure the API returns for analytics, simulation, forecasting, optimization, or AI carries one of these labels, and the UI renders it as a badge with a legend.

| Label | Meaning | Example | UI treatment |
|---|---|---|---|
| `VERIFIED` | Read from an operational record (at snapshot time for the Twin) | On-hand 400 kg cotton yarn (ledger), PO-1043 due 18 Oct | Neutral badge, with a link to the source record |
| `ASSUMED` | A scenario parameter or a documented default rule | "Supplier delayed 10 days", "overdue PO assumed to arrive on day 1" | Amber badge, listed in the Assumptions panel |
| `PREDICTED` | Output of a forecast model | 1,240 kg/week, P10–P90 980–1,510, MEDIUM confidence | Purple badge with model, run ID, and confidence tier |
| `SIMULATED` | Output of the Twin engine | Closing stock 0 kg on 24 Oct | Blue badge plus a "Simulated, not real inventory" watermark on charts |
| `RECOMMENDED` | Produced by rules, the optimizer, or AI. Requires a human decision. | "Order 350 kg from Supplier B by 16 Oct" | Green outline plus Approve/Apply controls |
| `SYNTHETIC` | A record created by seed scripts (`data_source = 'synthetic'`) | All demo data | Org-wide banner "Demo organisation: synthetic data" |

### 6.7 Background jobs

`jobs(id, org_id, type, payload, status, attempts, max_attempts, run_after, locked_by, locked_at, progress_pct, result_ref, error, created_by, created_at, finished_at)`

Job types: `forecast_train`, `simulation_long` (exceeds the synchronous limit), `simulation_mc`, `nightly_baseline` (ADV), `csv_import_large`, `rag_ingest` (ADV). Each job runs under the same `org_id` context, with RLS, as an HTTP request. The UI polls `GET /jobs/{id}`, which returns progress and a link to the result.

### 6.8 AI architecture: copilot, agents, RAG

**Tool registry (Phase 7).** Each tool is a typed wrapper around an existing service. The LLM sees the name, description, and JSON schema only.

| Tool | Kind | Required permission | Backing service |
|---|---|---|---|
| `get_stock_status(item_filter)` | read | `stock.read` | inventory.balances |
| `list_alerts(types, days)` | read | `stock.read` | alerts |
| `get_item_movements(item, from, to)` | read | `stock.read` | inventory.ledger |
| `get_forecast(item, weeks)` | read | `forecast.read` | forecasting.active_forecast |
| `get_supplier_performance(supplier \| item)` | read | `suppliers.read` | procurement.delivery_stats |
| `compare_quotations(item, last_n)` | read | `suppliers.read` | procurement.quotes |
| `get_projected_shortages(days)` | read | `sim.read` | latest baseline run, or a fresh baseline run (needs `sim.run`) |
| `run_simulation(scenario)` | read* | `sim.run` | simulation (*writes only simulation tables) |
| `compare_runs(run_ids)` | read | `sim.read` | simulation.compare |
| `optimize_procurement(constraints)` | read* | `opt.run` | optimization |
| `get_production_requirements(order)` | read | `production.read` | production.requirements |
| `search_documents(query)` | read | `docs.read` | RAG retriever |
| `propose_requisition(lines)` | **propose** | `requisition.create` | creates a pending action |
| `propose_production_reschedule(changes)` | **propose** | `production.write` | creates a pending action |
| `draft_supplier_email(supplier, purpose, refs)` | **propose** | `po.order` | writes a draft to the outbox; sending is a separate pending action **and** needs a configured mail integration (none in this project) |

**Tool execution pipeline:** validate args with Pydantic → check *user permission ∩ tool permission* → inject `org_id` and user from the session (args can never set them) → call the service → attach provenance → log to `ai_tool_calls` → return a size-capped result.

**Copilot graph (Phase 7):** `guard` (length, rate, injection heuristics) → `agent` (LLM with tools) ⇄ `tools` → `grounding_check` (every number in the draft answer must appear in this turn's tool results, otherwise the answer is revised or flagged) → `respond` (answer + sources + assumptions). Limits: 8 tool calls per turn, 60 s, and a token budget.

**Agents (Phase 8):** a supervisor routes the request to specialists, each with a restricted tool subset (Inventory, Forecasting, Supplier, Simulation, Procurement Planning, Reporting). When a `propose` tool is called, the graph **interrupts** and a `pending_actions` row is created. `POST /approvals/{id}/approve` resumes it. The executor re-checks permission and re-validates the payload against current data (prices, stock, PO version) before running it as the **approving user**. The agent's output lands as a normal draft or requisition, so all normal workflow controls (thresholds, separation of duties) still apply afterwards.

**Prompt-injection controls:** system prompt and tool schemas are fixed server-side. Retrieved documents and tool outputs are wrapped as quoted, untrusted data. There are no tools that execute arbitrary queries, fetch URLs, or send messages directly. Tools can never alter permissions. Write effects happen only through pending actions. An evaluation suite of injection prompts runs in CI ([§11](#11-requirements-checklist-with-acceptance-criteria), AI-04).

**RAG (Phase 7):** `documents` (org, title, type ∈ {supplier_policy, procurement_manual, contract, other}, status) → chunked (~800 tokens, 100 overlap) into `document_chunks` (content, section path, `embedding vector(N)`; N is fixed per embedding model at migration time). Retrieval is top-k by cosine similarity **filtered by org_id**, and citations show document and section. RAG is used only for policy and manual questions, never as a source of operational figures.

### 6.9 Frontend information architecture

Navigation (as specified): **Dashboard · Inventory · Suppliers · Procurement · Demand Forecasting · Digital Twin Simulator · Production Planning · AI Copilot · Analytics & Reports · Settings**. Items are hidden or disabled by permission. Future-phase pages show a clear "Available in Phase N" state, never mock data.

**Digital Twin workspace:**

| Region | Contents | Behaviour |
|---|---|---|
| Left: Scenario builder | Snapshot card (as-of time, counts, *Refresh snapshot*), horizon (7–90), options, list of modifications (typed forms for each of the 12 types), budget input, **Run simulation**, **Save scenario** | Run is disabled until the form is valid. Each modification shows an ASSUMED badge. |
| Main: tabs | **Overview** (KPI cards, deterministic narrative) · **Stock projection** (item picker; closing stock line, safety-stock and reorder lines, receipt markers, shaded shortage periods) · **Shortage timeline** (rows = items, bars = shortage spans, event markers) · **Production impact** (planned vs simulated bars per order, delay, limiting factor) · **Costs** · **Supplier risk** · **Mitigations** (each with *Apply as new scenario*) · **Assumptions & sources** | Every chart has a SIMULATED watermark. Loading, empty, error, and success states throughout. |
| Bottom: Compare tray | Pin 2–4 runs, then **Compare** | KPI delta table vs the reference run, overlaid projections, order-impact differences, and a warning if snapshots differ |

**"AI explanation"**: in Phase 5 this is a **deterministic narrative** generated from templates over the result JSON (no LLM). For example, for the §9.15 delay scenario: "Cotton Yarn 40s runs short on 18 Oct, 2 days earlier than baseline, because PO-1 (Supplier A) moves from 18 Oct to 21 Oct…". In Phase 7 an optional LLM explanation is added, grounded on the same JSON and passed through the grounding validator.

### 6.10 Deployment topology

| Service | Image | Notes |
|---|---|---|
| `db` | `pgvector/pgvector:pg16` | Volume, healthcheck. App connects as role `stockmind_app` (subject to RLS); migrations run as the owner. |
| `redis` | `redis:7-alpine` | Rate limits, cache |
| `migrate` | backend image | One-shot `alembic upgrade head`, which `api` and `worker` depend on |
| `api` | backend image | `uvicorn` (dev: `--reload`; prod: multiple workers), not published in prod |
| `worker` | backend image | `python -m app.worker` |
| `web` | frontend image | Dev: `next dev`; prod: standalone `node server.js`. Proxy target `API_INTERNAL_URL=http://api:8000` (build arg). Fixed IP `172.28.0.10`, the only trusted proxy for the API. |
| `edge` | `caddy:2.8.4-alpine` | **Always present** (added in Phase 2). The only published port. Replaces client-supplied `X-Forwarded-For`, because Next.js passes that header through unchanged. TLS in production. |

CI (GitHub Actions): lint + typecheck → backend tests against a Postgres service container (migrated schema) → frontend build + tests → image build. Deploy is a manual, approved workflow; nothing deploys automatically (rule 16). Hosting: any Docker-capable VM or container platform. A managed Postgres is optional.

### 6.11 Target repository structure

`[exists]` marks files already present. Everything else is created in the phase shown.

```
stockmind-ai/
├── docker-compose.yml            [exists → fix in P2]   .env.example [exists → extend in P2]
├── docs/                          phase1 (this doc), architecture.md, api.md, digital_twin.md, user_guide.md (P10)
├── backend/
│   ├── pyproject.toml            [exists → fix in P2]   alembic/ [exists]
│   ├── app/
│   │   ├── main.py config.py database.py middleware.py dependencies.py   [exist → revise in P2]
│   │   ├── core/                 errors, ids, money/qty types, idempotency, permissions, tenancy (RLS GUC), clock
│   │   ├── auth/                 [exists → fix in P2]  router, service, models, schemas, security
│   │   ├── inventory/  procurement/  production/          (P3) router · service · repository · models · schemas
│   │   ├── forecasting/          (P4) router · service · repository · models · schemas
│   │   ├── simulation/           (P5) router · service · snapshot_builder · repository · models · schemas
│   │   ├── optimization/         (P6)
│   │   ├── ai/                   (P7–8) llm adapter · tools · graphs · approvals · rag
│   │   ├── analytics/  alerts/   (P3 basic, P9 full)
│   │   ├── engines/              PURE: twin/ (P5) · forecast/ (P4) · optimizer/ (P6)
│   │   └── worker.py             (P2 skeleton)
│   ├── seed/                     (P3) generate_textile_demo.py (seeded RNG) + fixtures
│   └── tests/  unit/ integration/ ai_eval/ e2e/   (conftest [exists → rewrite in P2])
└── frontend/                      [exists: Next 16 scaffold]
    └── src/app/(auth)/login · (app)/dashboard · inventory · suppliers · procurement · forecasting
                · simulator · production · copilot · analytics · settings
        src/components/ui (shadcn) · src/lib/api (generated types) · src/lib/auth
```

---

## 7. Database entities and relationships

### 7.1 Conventions

- PostgreSQL 16. All primary keys are `uuid` generated in the app (uuid4). Human-facing numbers (`PO-2026-00042`) come from per-org sequences.
- `timestamptz` everywhere (stored in UTC). `date` for business dates (receipt date, planned start).
- Quantities `NUMERIC(18,4)` in the item's base unit. Money `NUMERIC(18,2)` INR. Percentages `NUMERIC(6,3)`.
- `JSONB` (not `JSON`). Enums as Postgres enums for fixed sets (status, txn_type), or text plus a CHECK where the set may grow.
- Standard columns: `created_at`, `updated_at`, `created_by`. Mutable documents (PO, production order, scenario, item) also carry `version int` for optimistic concurrency.
- No hard deletes of business records. Use `is_active` or `status = cancelled`. Ledger and audit rows are immutable.

### 7.2 Entity-relationship diagrams

**(a) Identity, inventory, procurement**

```mermaid
erDiagram
  ORGANIZATIONS ||--o{ USERS : employs
  ORGANIZATIONS ||--o{ ITEMS : owns
  ORGANIZATIONS ||--o{ WAREHOUSES : owns
  ORGANIZATIONS ||--o{ SUPPLIERS : registers
  USERS ||--o{ REFRESH_TOKENS : holds
  CATEGORIES ||--o{ ITEMS : groups
  CATEGORIES ||--o{ CATEGORIES : parent_of
  UOMS ||--o{ ITEMS : base_unit
  ITEMS ||--o{ ITEM_UOM_CONVERSIONS : converts
  ITEMS ||--o{ STOCK_POLICIES : configured_by
  WAREHOUSES ||--o{ STOCK_POLICIES : scopes
  ITEMS ||--o{ INVENTORY_BALANCES : balance
  WAREHOUSES ||--o{ INVENTORY_BALANCES : holds
  ITEMS ||--o{ STOCK_TRANSACTIONS : moves
  WAREHOUSES ||--o{ STOCK_TRANSACTIONS : at
  ITEMS ||--o{ STOCK_RESERVATIONS : reserved
  SUPPLIERS ||--o{ SUPPLIER_ITEMS : offers
  ITEMS ||--o{ SUPPLIER_ITEMS : offered_as
  SUPPLIERS ||--o{ QUOTATIONS : sends
  QUOTATIONS ||--o{ QUOTATION_LINES : contains
  PURCHASE_REQUISITIONS ||--o{ PURCHASE_REQUISITION_LINES : contains
  PURCHASE_REQUISITIONS |o--o{ PURCHASE_ORDERS : converted_to
  SUPPLIERS ||--o{ PURCHASE_ORDERS : receives
  PURCHASE_ORDERS ||--o{ PURCHASE_ORDER_LINES : contains
  PURCHASE_ORDERS ||--o{ PO_STATUS_HISTORY : logs
  PURCHASE_ORDERS ||--o{ GOODS_RECEIPTS : received_by
  GOODS_RECEIPTS ||--o{ GOODS_RECEIPT_LINES : contains
  PURCHASE_ORDER_LINES ||--o{ GOODS_RECEIPT_LINES : fulfilled_by
  GOODS_RECEIPT_LINES ||--|| STOCK_TRANSACTIONS : posts
  PURCHASE_ORDER_LINES ||--o| SUPPLIER_DELIVERIES : measured_as
```

**(b) Production, forecasting, simulation, optimization**

```mermaid
erDiagram
  ITEMS ||--o{ BOMS : has
  BOMS ||--o{ BOM_LINES : lists
  ITEMS ||--o{ BOM_LINES : component
  PRODUCTION_LINES ||--o{ PRODUCTION_ORDERS : runs
  ITEMS ||--o{ PRODUCTION_ORDERS : produces
  BOMS ||--o{ PRODUCTION_ORDERS : frozen_bom
  PRODUCTION_ORDERS ||--o{ STOCK_RESERVATIONS : reserves
  ITEMS ||--o{ DEMAND_HISTORY : demand
  FORECAST_RUNS ||--o{ FORECAST_MODELS : trains
  FORECAST_MODELS ||--o{ FORECAST_VALUES : predicts
  SIMULATION_SNAPSHOTS ||--o{ SIMULATION_RUNS : input_to
  SIMULATION_SCENARIOS |o--o{ SIMULATION_RUNS : executed_as
  SIMULATION_RUNS ||--|| SIMULATION_RESULTS : summarises
  SIMULATION_RUNS ||--o{ SIMULATION_DAILY : projects
  SIMULATION_RUNS ||--o{ SIMULATION_EVENTS : emits
  SIMULATION_RUNS ||--o{ SIMULATION_ORDER_IMPACTS : impacts
  SIMULATION_RUNS |o--o{ OPTIMIZATION_RUNS : source_for
  OPTIMIZATION_RUNS ||--o{ OPTIMIZATION_PLAN_LINES : recommends
  OPTIMIZATION_RUNS |o--o{ PURCHASE_REQUISITIONS : converted_to
```

**(c) AI, approvals, system**

```mermaid
erDiagram
  USERS ||--o{ AI_CONVERSATIONS : starts
  AI_CONVERSATIONS ||--o{ AI_MESSAGES : contains
  AI_MESSAGES ||--o{ AI_TOOL_CALLS : makes
  AI_CONVERSATIONS ||--o{ AGENT_RUNS : triggers
  AGENT_RUNS ||--o{ PENDING_ACTIONS : proposes
  USERS ||--o{ PENDING_ACTIONS : decides
  DOCUMENTS ||--o{ DOCUMENT_CHUNKS : split_into
  ORGANIZATIONS ||--o{ ALERTS : raises
  USERS ||--o{ NOTIFICATIONS : receives
  ORGANIZATIONS ||--o{ AUDIT_LOGS : records
  ORGANIZATIONS ||--o{ JOBS : queues
  ORGANIZATIONS ||--o{ IDEMPOTENCY_KEYS : stores
  PENDING_ACTIONS |o--o{ OUTBOX_MESSAGES : authorises
```

### 7.3 Table catalogue

Every table below has `org_id uuid NOT NULL` (except where noted) and the standard columns.

**Identity and platform** (Phase 2)

| Table | Key columns | Constraints / notes |
|---|---|---|
| `organizations` | `name`, `slug`, `industry`, `settings` JSONB, `is_demo`, `is_active` | `slug` unique. `settings` holds: `po_approval_threshold_inr` (5,00,000), `over_receipt_tolerance_pct` (0), `allow_self_approval` (false), `working_days` ([1–6]), `timezone` (Asia/Kolkata), `firm_fence_days` (14) |
| `users` | `email` (citext), `password_hash`, `full_name`, `role`, `is_active`, `last_login_at`, `failed_login_count`, `locked_until` | **`email` globally unique** (fixes defect A-07). `UNIQUE(org_id, id)`. Not under RLS (login needs a cross-org lookup); accessed only through the auth service. |
| `refresh_tokens` | `user_id`, `family_id`, `token_hash`, `expires_at`, `revoked_at`, `replaced_by_id`, `ip`, `user_agent` | Rotation plus reuse detection |
| `password_reset_tokens` | `user_id`, `token_hash`, `expires_at`, `used_at` | Single use |
| `audit_logs` | `user_id?`, `actor_type` (user / system / agent), `action`, `entity_type`, `entity_id`, `before` JSONB, `after` JSONB, `request_id`, `ip` | Trigger blocks UPDATE and DELETE. Index `(org_id, created_at DESC)`, `(org_id, entity_type, entity_id)`. |
| `idempotency_keys` | `user_id`, `key`, `method`, `path`, `request_hash`, `status_code`, `response` JSONB, `expires_at` | PK `(org_id, user_id, key)`. TTL 24 h. |
| `jobs` | see [§6.7](#67-background-jobs) | Index `(status, run_after)` |
| `outbox_messages` | `channel`, `to`, `subject`, `body`, `status` (draft / approved / sent / failed), `pending_action_id` | **No sender is implemented in this project.** Rows stay `draft`/`approved`. |

**Master data and inventory** (Phase 3)

| Table | Key columns | Constraints / notes |
|---|---|---|
| `uoms` | `code` (kg, m, pcs, l, roll, cone, bag), `name`, `dimension` | `org_id` NULL = global seeded row |
| `item_uom_conversions` | `item_id`, `uom_id`, `factor_to_base` NUMERIC(18,6) | `UNIQUE(item_id, uom_id)`, `factor > 0` |
| `categories` | `name`, `parent_id?` | `UNIQUE(org_id, parent_id, name)`. Depth ≤ 3 enforced in the service. |
| `items` | `sku`, `name`, `item_type`, `category_id`, `base_uom_id`, `standard_cost`, `attributes` JSONB, `data_source`, `is_active` | `UNIQUE(org_id, sku)`, `UNIQUE(org_id, id)` |
| `warehouses` | `code`, `name`, `address`, `is_active` | `UNIQUE(org_id, code)` |
| `stock_policies` | `item_id`, `warehouse_id`, `reorder_level`, `safety_stock`, `max_stock?`, `reorder_qty?` | `UNIQUE(item_id, warehouse_id)`. All ≥ 0. `max_stock ≥ reorder_level` when set. |
| `inventory_balances` | `item_id`, `warehouse_id`, `on_hand`, `reserved`, `version` | `UNIQUE(item_id, warehouse_id)`, **`CHECK (on_hand >= 0)`**, **`CHECK (reserved >= 0 AND reserved <= on_hand)`** |
| `stock_transactions` | `item_id`, `warehouse_id`, `txn_type`, `quantity` (> 0), `direction` (+1 / −1), `balance_after`, `unit_cost?`, `reference_type`, `reference_id`, `transfer_group_id?`, `reversal_of_id?`, `reason_code?`, `occurred_at`, `posted_at`, `data_source` | Immutable. Index `(org_id, item_id, occurred_at DESC)`, `(org_id, reference_type, reference_id)`. |
| `production_order_materials` | `production_order_id`, `item_id`, `required_qty`, `reserved_qty`, `consumed_qty` | Reservations live in `reserved_qty`. Aggregated in `inventory_balances.reserved` (`CHECK (reserved >= 0 AND reserved <= on_hand)`). |
| `demand_history` | `item_id`, `period_start` (Monday), `period_type` = 'week', `quantity`, `source` (ledger / import / synthetic), `censored` | `UNIQUE(org_id, item_id, period_type, period_start)` |

**Procurement** (Phase 3)

| Table | Key columns | Constraints / notes |
|---|---|---|
| `suppliers` | `code`, `name`, `gstin?`, `contact_*`, `address`, `payment_terms_days`, `default_lead_time_days`, `is_active`, `data_source` | `UNIQUE(org_id, code)` |
| `supplier_items` | `supplier_id`, `item_id`, `supplier_sku`, `purchase_uom_id`, `conversion_to_base`, `unit_price` (per base unit), `moq_base`, `order_multiple_base`, `lead_time_days`, `capacity_per_week_base?`, `is_preferred`, `valid_from`, `valid_to?` | `UNIQUE(supplier_id, item_id)`. Price changes go to history. At most one preferred supplier per item (partial unique index). |
| `supplier_price_history` | `supplier_id`, `item_id`, `unit_price`, `effective_date`, `source` (quotation / po / manual), `source_id` | Index `(org_id, item_id, effective_date)` |
| `quotations` / `quotation_lines` | `supplier_id`, `number`, `quote_date`, `valid_until`, `status` / `item_id`, `quantity`, `uom_id`, `unit_price`, `unit_price_base`, `lead_time_days?`, `moq?` | Lines normalised to the base unit for comparison |
| `purchase_requisitions` / `…_lines` | `number`, `source`, `source_ref`, `status`, `requested_by`, `approved_by?`, `needed_by` / `item_id`, `quantity_base`, `suggested_supplier_id?`, `suggested_unit_price?` | Separation of duties: `approved_by ≠ requested_by` |
| `purchase_orders` | `po_number`, `supplier_id`, `requisition_id?`, `status`, `order_date`, `promised_date`, `expected_date`, `total_amount`, `submitted_at`, `approved_by?`, `approved_at?`, `ordered_at?`, `short_closed`, `cancel_reason?`, `version` | `UNIQUE(org_id, po_number)`. Index `(org_id, status)`, `(org_id, supplier_id, expected_date)`. |
| `purchase_order_lines` | `po_id`, `line_no`, `item_id`, `qty_ordered`, `qty_received`, `qty_accepted`, `qty_rejected`, `qty_cancelled`, `unit_price`, `promised_date`, `expected_date` | `qty_received = qty_accepted + qty_rejected`. Open qty = `qty_ordered − qty_accepted − qty_cancelled`. |
| `po_status_history` | `po_id`, `from_status`, `to_status`, `changed_by`, `comment` | Append-only |
| `goods_receipts` / `…_lines` | `grn_number`, `po_id`, `receipt_date`, `delivery_note_ref`, `received_by` / `po_line_id`, `item_id`, `warehouse_id`, `qty_received`, `qty_accepted`, `qty_rejected`, `rejection_reason?`, `stock_transaction_id` | `UNIQUE(org_id, grn_number)`. `qty_received = accepted + rejected`. |
| `supplier_deliveries` | `supplier_id`, `po_line_id`, `item_id`, `promised_date`, `first_receipt_date`, `completed_date?`, `lateness_days`, `fill_rate` | One row per PO line, maintained by the goods-receipt service. Feeds reliability metrics and the Monte Carlo bootstrap. |

**Production** (data in Phase 3, intelligence in Phase 9)

| Table | Key columns | Constraints / notes |
|---|---|---|
| `production_lines` | `code`, `name`, `capacity_units_per_day`, `working_days` (int[]), `is_active` | capacity > 0 |
| `holidays` | `date`, `name`, `line_id?` | NULL line = all lines |
| `boms` / `bom_lines` | `item_id`, `version`, `is_active`, `output_quantity` / `component_item_id`, `qty_per_output`, `scrap_pct` | One active BOM per item (partial unique). Component ≠ output. `0 ≤ scrap_pct < 100`. |
| `production_orders` | `number`, `item_id`, `bom_id`, `line_id`, `quantity`, `quantity_completed`, `planned_start`, `planned_end`, `priority` (1–5), `status`, `released_at?`, `version` | `planned_end ≥ planned_start`. `quantity_completed ≤ quantity`. |
| `production_order_materials` | `production_order_id`, `item_id`, `gross_qty`, `reserved_qty`, `issued_qty` | Written at release |

**Forecasting** (Phase 4)

| Table | Key columns | Constraints / notes |
|---|---|---|
| `forecast_runs` | `status`, `triggered_by`, `horizon_weeks`, `code_version`, `job_id` | |
| `forecast_models` | `run_id`, `item_id`, `model_type`, `params`, `features`, `train_start`, `train_end`, `n_points`, `metrics` JSONB, `baseline_wape`, `confidence_tier`, `selected`, `is_active` | One active model per item (partial unique) |
| `forecast_values` | `forecast_model_id`, `item_id`, `period_start`, `point`, `p10`, `p90` | PK `(forecast_model_id, period_start)` |

**Simulation** (Phase 5)

| Table | Key columns | Constraints / notes |
|---|---|---|
| `simulation_snapshots` | `as_of`, `start_date`, `content` JSONB, `content_hash`, `counts` JSONB, `expires_at` | Immutable. `content_hash = sha256(canonical JSON)`. |
| `simulation_scenarios` | `name`, `description`, `definition` JSONB, `schema_version`, `version` | Definition is relative-day based, so it is reusable across snapshots |
| `simulation_runs` | `scenario_id?`, `snapshot_id`, `definition` JSONB (frozen copy), `mode`, `seed?`, `iterations?`, `engine_version`, `input_hash`, `result_hash`, `status`, `job_id?`, `duration_ms`, `error?` | Index `(org_id, created_at DESC)`, `(org_id, input_hash)` (cache) |
| `simulation_results` | `run_id` (PK), `summary`, `items`, `costs`, `suppliers`, `mitigations`, `assumptions`, `provenance` (JSONB), `narrative` | 1:1 with run |
| `simulation_daily` | `run_id`, `item_id`, `day`, `date`, `opening`, `receipts`, `requested`, `fulfilled`, `gap`, `closing`, `safety_stock`, `below_safety`, `on_order`, `pab` | PK `(run_id, item_id, day)` |
| `simulation_events` | `run_id`, `day`, `date`, `type`, `item_id?`, `ref_type?`, `ref_id?`, `quantity?`, `message` | |
| `simulation_order_impacts` | `run_id`, `production_order_id?` / `virtual_ref?`, `planned_end`, `completion_day?`, `delay_days`, `delay_is_lower_bound`, `units_completed`, `limiting` JSONB | |
| `simulation_mc_stats` (ADV) | `run_id`, `item_id`, `p_stockout`, `ci_low`, `ci_high`, `shortage_p50`, `shortage_p90`, `first_shortage_day_p50` | |

**Optimization** (Phase 6): `optimization_runs` (`source_run_id?`, `inputs`, `objective`, `solver`, `status` ∈ {optimal, feasible, time_limit, error}, `objective_values`, `solve_ms`, `explanation`) and `optimization_plan_lines` (`supplier_id`, `item_id`, `order_date`, `arrival_date`, `quantity`, `unit_price`, `cost`).

**AI and approvals** (Phases 7–8): `ai_conversations`, `ai_messages` (`role`, `content`, `tool_calls`, `grounding` JSONB, `tokens`), `ai_tool_calls` (`tool`, `args`, `result_digest`, `status`, `duration_ms`), `agent_runs` (`graph`, `status`, `checkpoint_ref`, `steps`, `tokens_in`, `tokens_out`), `pending_actions` (`action_type`, `payload`, `payload_hash`, `required_permission`, `requested_by`, `agent_run_id?`, `status` ∈ {pending, approved, rejected, expired, executed, failed}, `expires_at`, `decided_by?`, `decided_at?`, `result_ref?`, `error?`), `documents`, `document_chunks` (`embedding vector(N)`, HNSW index).

**Alerts and notifications**: `alerts` (`rule`, `severity`, `item_id?`, `ref`, `evidence` JSONB, `status` ∈ {open, acknowledged, resolved}, `dedupe_key`), `notifications` (`user_id`, `type`, `title`, `body`, `link`, `read_at?`).

### 7.4 Tenant isolation rules

1. Every tenant table has `org_id NOT NULL REFERENCES organizations`, **including child tables** (PO lines, BOM lines, daily simulation rows).
2. Every parent declares `UNIQUE (org_id, id)`. Children reference `(org_id, parent_id)` with a **composite FK**, so a row in org A can never point at a row in org B, even through a bug.
3. **Row-level security** on every tenant table: `USING (org_id = current_setting('app.org_id')::uuid)` with a matching `WITH CHECK`. The API sets `SET LOCAL app.org_id` at the start of each transaction from the authenticated user. The app connects as `stockmind_app` (not the table owner); migrations run as the owner. Global rows (`uoms` with NULL org) get a read policy `org_id IS NULL OR org_id = …`.
4. Repository functions require `org_id` as an explicit argument (belt and braces with RLS).
5. Workers set the same context from `jobs.org_id`.
6. A cross-tenant test suite hits **every** endpoint with another org's IDs and expects 404 ([§11](#11-requirements-checklist-with-acceptance-criteria), SEC-02).

### 7.5 Transactions, concurrency, and idempotency

**Stock posting (shared by issues, transfers, adjustments, goods receipts, production consumption and output):**

```
BEGIN;                                   -- READ COMMITTED
SET LOCAL app.org_id = :org;
-- 1. idempotency: claim the key (INSERT … ON CONFLICT DO NOTHING); if it already exists → return the stored response
-- 2. ensure balance rows exist (INSERT … ON CONFLICT DO NOTHING)
-- 3. lock all affected balances in a fixed order (prevents deadlocks):
SELECT … FROM inventory_balances
 WHERE (item_id, warehouse_id) IN (…) ORDER BY item_id, warehouse_id FOR UPDATE;
-- 4. validate: outflow ≤ on_hand − reserved (or ≤ reserved for the reserving order)
-- 5. INSERT stock_transactions (… balance_after …)
-- 6. UPDATE inventory_balances SET on_hand = on_hand ± q, version = version + 1
-- 7. domain updates (PO line received qty, PO status, supplier_deliveries, reservation consumed)
-- 8. INSERT audit_logs; store the idempotent response
COMMIT;
```

- The `CHECK (on_hand >= 0)` is the last line of defence if a code path ever skips step 4.
- Deadlock or serialization errors (SQLSTATE `40P01`, `40001`) are retried up to 3 times with jitter.
- Services own their transaction boundaries (`async with session.begin()`). The current `get_db` auto-commit-after-request behaviour is removed in Phase 2 ([Appendix A](#appendix-a-audit-of-existing-code-verified-15-oct-2026), A-13).
- **Idempotency-Key** semantics: same key + same request hash → replay the stored status and body. Same key + different body → `409 IDEMPOTENCY_KEY_REUSED`. Keys are scoped to (org, user) and kept for 24 h. Required on: stock postings, goods receipts, PO creation, pending-action approval. Recommended on: requisition creation, simulation runs.
- **Optimistic concurrency** for documents: `PATCH` and state transitions include `version`. A mismatch returns `409 VERSION_CONFLICT` with the current version.

### 7.6 Retention

`simulation_snapshots` and runs not linked to a saved scenario expire after 30 days (nightly cleanup job). Saved scenarios keep their latest 20 runs. `idempotency_keys` expire after 24 h. Audit logs are kept ≥ 1 year. AI messages are kept 180 days (configurable).

---

## 8. Initial API contract design

### 8.1 Conventions

| Topic | Contract |
|---|---|
| Base path / versioning | `/api/v1`. Breaking changes go to `/api/v2`. Additive fields are non-breaking. |
| Auth | Browser: httpOnly cookies `sm_access`, `sm_refresh` + CSRF double-submit (`sm_csrf` cookie echoed in an `X-CSRF-Token` header on POST, PUT, PATCH, and DELETE). API clients and tests: `Authorization: Bearer <access>`. |
| Content | `application/json; charset=utf-8`. CSV upload via `multipart/form-data`. Streaming copilot via `text/event-stream`. |
| Decimals | Quantities and money are **JSON strings** (`"1250.5000"`, `"200000.00"`). Simulation outputs are JSON numbers (floats, already rounded). |
| Dates | Business dates `YYYY-MM-DD`. Timestamps RFC 3339 UTC (`2026-10-15T16:47:00Z`). |
| IDs | UUID strings. Human numbers (`po_number`) are returned alongside. |
| Pagination | `?page=1&page_size=20` (max 100) → `{"items": [...], "total": 132, "page": 1, "page_size": 20, "pages": 7}`. Sort with `?sort=-created_at`. |
| Filtering | Explicit query params per endpoint (`?status=ordered&supplier_id=…`). No generic query language. |
| Idempotency | `Idempotency-Key: <uuid>` header, as in [§7.5](#75-transactions-concurrency-and-idempotency) |
| Concurrency | `version` in body for PATCH and transitions → `409 VERSION_CONFLICT` |
| Request ID | `X-Request-ID` echoed (generated if missing) and included in every error |
| Rate limit | `429` with `Retry-After`. Headers `X-RateLimit-Limit` and `X-RateLimit-Remaining`. |

**Error envelope** (keeps the shape already used in the code):

```json
{
  "detail": {
    "code": "INSUFFICIENT_STOCK",
    "message": "Cannot issue 500.0000 kg of COT-40S from WH-MAIN: 320.0000 kg available.",
    "params": { "item_id": "…", "warehouse_id": "…", "available": "320.0000", "requested": "500.0000" },
    "request_id": "3f1c…"
  }
}
```

Validation errors use `code: "VALIDATION_ERROR"` with `params.errors: [{"loc": ["body","lines",0,"quantity"], "msg": "must be > 0"}]`.

### 8.2 Error code catalogue

| HTTP | Codes |
|---|---|
| 400 | `VALIDATION_ERROR`, `WEAK_PASSWORD`, `INVALID_RESET_TOKEN`, `IDEMPOTENCY_KEY_REQUIRED`, `INVALID_SCENARIO`, `HORIZON_OUT_OF_RANGE`, `CSV_INVALID` |
| 401 | `NOT_AUTHENTICATED`, `INVALID_TOKEN`, `TOKEN_EXPIRED`, `TOKEN_REUSED`, `INVALID_CREDENTIALS` |
| 403 | `INSUFFICIENT_PERMISSIONS`, `SELF_APPROVAL_FORBIDDEN`, `APPROVAL_LIMIT_EXCEEDED`, `CSRF_FAILED`, `ACCOUNT_INACTIVE` |
| 404 | `NOT_FOUND` (also returned for other tenants' resources) |
| 409 | `INSUFFICIENT_STOCK`, `INVALID_STATE_TRANSITION`, `VERSION_CONFLICT`, `IDEMPOTENCY_KEY_REUSED`, `IDEMPOTENCY_IN_PROGRESS`, `LAST_ADMIN`, `CANNOT_DEACTIVATE_SELF`, `OVER_RECEIPT`, `DUPLICATE_SKU`, `EMAIL_EXISTS`, `SNAPSHOT_MISMATCH`, `PAYLOAD_CHANGED` |
| 422 | `OPTIMIZATION_INPUT_INCOMPLETE`, `FORECAST_INSUFFICIENT_DATA` |
| 429 | `RATE_LIMIT_EXCEEDED`, `AI_QUOTA_EXCEEDED` |
| 500 / 503 | `INTERNAL_ERROR` (no internal detail), `DEPENDENCY_UNAVAILABLE` |

### 8.3 Endpoint catalogue

Permissions refer to [§2.3](#23-role--permission-matrix). Unless noted, list endpoints need the module's `.read` permission.

**Auth and users** (`/auth`, `/users`, `/settings`, `/audit-logs`) (Phase 2)

| Method | Path | Purpose | Permission |
|---|---|---|---|
| POST | `/auth/register` | New org + admin (sets cookies) | public, rate-limited |
| POST | `/auth/login` | Log in (sets cookies; also returns tokens for API clients) | public, rate-limited |
| POST | `/auth/refresh` | Rotate the refresh token | refresh cookie or body |
| POST | `/auth/logout` | Revoke the token family | authenticated |
| POST | `/auth/password-reset/request` · `/confirm` | Reset flow (always returns 202, so it doesn't reveal whether an account exists) | public, rate-limited |
| GET | `/auth/me` | Profile + org + effective permissions | authenticated |
| GET/POST | `/users` | List / create | `users.manage` |
| PATCH | `/users/{id}` | Role, name, active | `users.manage` |
| POST | `/users/{id}/deactivate` · `/reactivate` | Also revokes sessions | `users.manage` |
| GET/PATCH | `/settings` | Org policies | read: any · write: `org.settings.manage` |
| GET | `/audit-logs` | Filterable audit trail | `audit.read` |

**Items, warehouses, inventory** (`/items`, `/warehouses`, `/inventory`) (Phase 3). *`/items` covers both products and materials; `?item_type=raw_material` gives materials.*

| Method | Path | Purpose | Permission |
|---|---|---|---|
| GET/POST | `/items` | List (search, type, category, active) / create | `items.write` for POST |
| GET/PATCH | `/items/{id}` | Detail (with balances, policies, suppliers, BOM usage) / update | `items.write` |
| POST | `/items/import?dry_run=true` | CSV import (items, policies, opening balances) | `items.write` (+`stock.adjust` for opening balances) |
| GET | `/items/export.csv` | CSV export | `items.read` |
| GET/POST | `/categories`, `/uoms`, `/items/{id}/uom-conversions` | Master data | `items.write` |
| GET/POST/PATCH | `/warehouses`, `/warehouses/{id}` | Warehouses | `warehouses.write` |
| GET/PUT | `/inventory/policies?item_id=&warehouse_id=` | Reorder level, safety stock, max stock, reorder qty | `items.write` |
| GET | `/inventory/balances` | On-hand, reserved, available, status (OK / LOW / BELOW_SAFETY) | `stock.read` |
| POST | `/inventory/transactions` | Issue / transfer / adjustment / production consumption and output / scrap ([§8.5](#85-contract-post-inventorytransactions)) | `stock.post` or `stock.adjust` |
| GET | `/inventory/transactions` | Ledger (filters: item, warehouse, type, date range, reference) | `stock.read` |
| POST | `/inventory/transactions/{id}/reverse` | Reversing entry | `stock.adjust` |
| GET | `/inventory/dashboard` | Inventory KPIs | `stock.read` |
| GET | `/alerts` · POST `/alerts/{id}/acknowledge` · `/resolve` | Alerts with evidence | `stock.read` |

**Suppliers and procurement** (`/suppliers`, `/procurement`) (Phase 3)

| Method | Path | Purpose | Permission |
|---|---|---|---|
| GET/POST/PATCH | `/suppliers`, `/suppliers/{id}` | Supplier CRUD | `suppliers.write` |
| GET/PUT/DELETE | `/suppliers/{id}/items/{item_id}` | Catalogue entry | `suppliers.write` |
| GET | `/suppliers/{id}/performance` | On-time %, lateness P50/P90, fill rate, n deliveries | `suppliers.read` |
| GET | `/items/{id}/price-history` | Price history across suppliers | `suppliers.read` |
| GET/POST/PATCH | `/procurement/quotations`, `/{id}` | Quotations | `quotations.write` |
| GET | `/procurement/quotations/compare?item_id=&ids=` | Normalised comparison (≤ 5) | `suppliers.read` |
| GET/POST | `/procurement/requisitions` | List / create | `requisition.create` |
| POST | `/procurement/requisitions/{id}/submit` · `/approve` · `/reject` · `/convert` | Workflow; `/convert` creates draft PO(s) grouped by supplier | `requisition.approve` (approve/reject), `po.create` (convert) |
| GET/POST | `/procurement/purchase-orders` | List / create draft | `po.create` |
| GET/PATCH | `/procurement/purchase-orders/{id}` | Detail / edit (draft only) | `po.create` |
| POST | `…/{id}/submit` · `/approve` · `/reject` · `/mark-ordered` · `/cancel` · `/close-short` | State transitions ([§8.6](#86-purchase-order-state-machine)) | see the state machine |
| PATCH | `…/{id}/lines/{line_id}/expected-date` | Revise the expected date (promised date stays fixed) | `po.order` |
| POST | `…/{id}/receipts` | Goods receipt ([§8.7](#87-contract-post-procurementpurchase-ordersidreceipts)) | `grn.post` |
| GET | `/procurement/receipts`, `/procurement/receipts/{id}` | Goods receipt history | `po.read` |

**Production** (`/production`): data in Phase 3, planning in Phase 9

| Method | Path | Purpose | Permission |
|---|---|---|---|
| GET/POST/PATCH | `/production/lines`, `/production/holidays` | Capacity and calendar | `production.write` |
| GET/POST | `/production/boms`, POST `/production/boms/{id}/activate` | Versioned BOMs | `production.write` |
| GET/POST/PATCH | `/production/orders`, `/{id}` | Orders | `production.write` |
| POST | `/production/orders/{id}/release` · `/start` · `/complete` · `/cancel` | Lifecycle (release reserves materials) | `production.write` |
| GET | `/production/orders/{id}/requirements` | Gross / available / reserved / net per material | `production.read` |
| POST | `/production/feasibility` (Phase 9) | Twin-based feasibility for existing or proposed orders | `sim.run` |
| POST | `/production/schedule-suggestions` (Phase 9) | Alternative schedules, each one simulated | `sim.run` |

**Forecasting** (`/forecasts`) (Phase 4)

| Method | Path | Purpose | Permission |
|---|---|---|---|
| GET | `/forecasts/history?item_id=` | Weekly demand history (with censored flags) | `forecast.read` |
| POST | `/forecasts/runs` | Train or backtest (`item_ids` or all; horizon). Returns `202` + `job_id`. | `forecast.train` |
| GET | `/forecasts/runs/{id}` | Status, per-item model leaderboard and metrics | `forecast.read` |
| GET | `/forecasts/items/{item_id}` | Active forecast: points, P10/P90, model, tier, metrics | `forecast.read` |
| POST | `/forecasts/items/{item_id}/activate` | Pin a specific model version | `forecast.train` |

**Simulation** (`/simulations`) (Phase 5)

| Method | Path | Purpose | Permission |
|---|---|---|---|
| POST | `/simulations/snapshots` | Build a snapshot now → id, as_of, counts, hash | `sim.run` |
| GET | `/simulations/snapshots/{id}` | Snapshot summary (counts, as_of, hash; content on request) | `sim.read` |
| POST | `/simulations/run` | Run a scenario ([§8.8](#88-simulation-contracts)) | `sim.run` |
| GET | `/simulations/{run_id}` | Run + results (summary, items, orders, events, mitigations, assumptions) | `sim.read` |
| GET | `/simulations/{run_id}/daily?item_id=` | Daily series for charts | `sim.read` |
| POST | `/simulations/compare` | Compare 2–4 runs | `sim.read` |
| GET | `/simulations/runs?scenario_id=` | Run history | `sim.read` |
| GET/POST | `/simulations/scenarios` | List / save | `sim.save` |
| GET/PUT/DELETE | `/simulations/scenarios/{id}` | Detail / update (version) / delete (owner or Admin) | `sim.save` |
| POST | `/simulations/{run_id}/mitigations/{mitigation_id}/apply` | Returns a new scenario definition with the mitigation added (not run, not saved) | `sim.run` |

*Route order note:* static paths (`/simulations/snapshots`, `/scenarios`, `/runs`, `/compare`) are registered before `/{run_id}`, and `run_id` is typed as a UUID, so there is no ambiguity.

**Optimization** (`/optimization`): Phase 6 · **Copilot / approvals** (`/copilot`, `/approvals`): Phases 7–8 · **Analytics** (`/analytics`): Phases 3, 9 · **Jobs** (`/jobs/{id}`)

| Method | Path | Purpose | Permission |
|---|---|---|---|
| POST | `/optimization/plans` | Solve ([§8.9](#89-contract-post-optimizationplans)) | `opt.run` |
| GET | `/optimization/plans/{id}` | Plan detail | `po.read` |
| POST | `/optimization/plans/{id}/verify` | Re-simulate with the plan as virtual POs | `sim.run` |
| POST | `/optimization/plans/{id}/create-requisition` | Plan → draft requisition | `requisition.create` |
| POST | `/copilot/conversations` · GET list · GET `/{id}` | Conversations | `copilot.use` |
| POST | `/copilot/conversations/{id}/messages` | Send a message → SSE stream ([§8.10](#810-contract-copilot-streaming-and-approvals)) | `copilot.use` |
| GET | `/approvals?status=pending` | Pending actions visible to the user (by permission) | any |
| POST | `/approvals/{id}/approve` · `/reject` | Decide (hash-checked, re-validated) | action's `required_permission` |
| GET | `/analytics/dashboard`, `/supplier-performance`, `/spend`, `/forecast-accuracy`, `/inventory-value` | Analytics | `analytics.read` (+`analytics.finance` for spend) |
| GET | `/jobs/{id}` | Background job status | owner or Admin |
| GET | `/notifications`, POST `/notifications/{id}/read` | In-app notifications (ADV) | any |

### 8.4 Contract: `POST /auth/login`

```http
POST /api/v1/auth/login
Content-Type: application/json

{ "email": "inventory@shreetextiles.demo", "password": "••••••••••", "token_delivery": "cookie" }
```

`token_delivery` is `cookie` (default, browsers) or `body` (API clients, tests). In cookie mode, `200 OK` sets `sm_access`, `sm_refresh` (httpOnly, SameSite=Lax, Secure in production) and `sm_csrf` (readable by JS), and the token fields in the body are `null`. Tokens are never readable by page scripts. In body mode, no cookies are set and the tokens are returned:

```json
{
  "user": { "id": "…", "email": "inventory@shreetextiles.demo", "full_name": "Asha Rao", "role": "inventory_manager", "…": "…" },
  "organization": { "id": "…", "name": "Shree Textiles (Demo)", "slug": "shree-textiles-3fa9c1", "is_demo": true },
  "permissions": ["items.read", "items.write", "stock.read", "stock.post", "stock.adjust", "grn.post", "…"],
  "access_token": "eyJ…", "refresh_token": "opaque…", "token_type": "bearer", "expires_in": 900
}
```

Errors: `401 INVALID_CREDENTIALS` (the same message and similar timing whether or not the email exists), `403 ACCOUNT_INACTIVE` (only after a correct password), `429`.

### 8.5 Contract: `POST /inventory/transactions`

```http
POST /api/v1/inventory/transactions
Idempotency-Key: 7d6c2a8e-…
```

```json
{
  "type": "issue",
  "item_id": "…COT-40S…",
  "warehouse_id": "…WH-MAIN…",
  "quantity": "150.0000",
  "uom_id": null,
  "reference": { "type": "production_order", "id": "…" },
  "reason_code": null,
  "occurred_at": "2026-10-15T09:30:00Z",
  "notes": "Issue to Loom Line 2"
}
```

- `type` ∈ `issue`, `transfer` (requires `to_warehouse_id`), `adjustment_in`, `adjustment_out` (both require `reason_code` ∈ {count_correction, damage, expiry, found, other}), `production_consumption`, `production_output`, `scrap`.
- `uom_id` (optional) converts through `item_uom_conversions`. The stored quantity is always in the base unit.
- **Purchase receipts can't be posted here.** Only `POST …/receipts` can create a `purchase_receipt`.

`201 Created`:

```json
{
  "transactions": [
    { "id": "…", "txn_type": "production_consumption", "direction": -1, "quantity": "150.0000",
      "balance_after": "250.0000", "posted_at": "2026-10-15T09:30:02Z" }
  ],
  "balances": [
    { "item_id": "…", "warehouse_id": "…", "on_hand": "250.0000", "reserved": "150.0000",
      "available": "100.0000", "status": "LOW" }
  ]
}
```

Errors: `409 INSUFFICIENT_STOCK` (with `available`), `400 VALIDATION_ERROR`, `404 NOT_FOUND` (item or warehouse not in the tenant), `409 IDEMPOTENCY_KEY_REUSED`.

### 8.6 Purchase-order state machine

```mermaid
stateDiagram-v2
  [*] --> draft
  draft --> pending_approval: submit (po.submit)
  pending_approval --> approved: approve (po.approve or high_value, approver ≠ creator)
  pending_approval --> draft: reject (comment required)
  approved --> ordered: mark-ordered (po.order)
  ordered --> partially_received: receipt (accepted < open qty)
  ordered --> received: receipt (all lines complete)
  partially_received --> partially_received: receipt
  partially_received --> received: receipt completes OR close-short
  draft --> cancelled: cancel
  pending_approval --> cancelled: cancel
  approved --> cancelled: cancel
  ordered --> cancelled: cancel (only if nothing received)
  received --> [*]
  cancelled --> [*]
```

Every transition takes `{ "version": 3, "comment": "…" }`, writes to `po_status_history` and the audit log, and returns the PO. Editing lines is allowed only in `draft`. `mark-ordered` records `ordered_at` and freezes `promised_date` on every line. **It does not contact the supplier.** Approval checks: permission, value threshold (`total_amount > po_approval_threshold_inr` requires `po.approve.high_value`), and separation of duties.

### 8.7 Contract: `POST /procurement/purchase-orders/{id}/receipts`

```http
POST /api/v1/procurement/purchase-orders/4b1e…/receipts
Idempotency-Key: 0f9a…
```

```json
{
  "receipt_date": "2026-10-18",
  "delivery_note_ref": "DN-8812",
  "lines": [
    { "po_line_id": "…", "warehouse_id": "…WH-MAIN…",
      "qty_received": "500.0000", "qty_accepted": "480.0000", "qty_rejected": "20.0000",
      "rejection_reason": "Moisture above 8.5%" }
  ],
  "notes": "Two bags damp"
}
```

Validations: PO status ∈ {ordered, partially_received}. `qty_received = qty_accepted + qty_rejected`. Cumulative accepted ≤ ordered × (1 + tolerance). The warehouse belongs to the tenant and is active.

Effects, in **one transaction** ([§7.5](#75-transactions-concurrency-and-idempotency)): goods receipt and lines → `purchase_receipt` ledger rows for the **accepted** quantity only → balances → PO line quantities → PO status → `supplier_deliveries` → `supplier_price_history` (if price differs) → audit.

`201 Created`:

```json
{
  "grn_id": "…", "grn_number": "GRN-2026-00117",
  "po": { "id": "…", "po_number": "PO-2026-00042", "status": "partially_received", "version": 5 },
  "lines": [ { "po_line_id": "…", "qty_accepted": "480.0000", "open_qty_after": "20.0000",
               "stock_transaction_id": "…", "balance_after": "880.0000" } ]
}
```

Errors: `409 INVALID_STATE_TRANSITION`, `409 OVER_RECEIPT`, `400 VALIDATION_ERROR`, `409 IDEMPOTENCY_KEY_REUSED`.

### 8.8 Simulation contracts

**`POST /simulations/run`**: request (field semantics in [§9.3](#93-scenario-modification-catalogue)):

```json
{
  "snapshot_id": null,
  "scenario_id": null,
  "scenario": {
    "name": "Yarn mill 10 days late + festive demand +20%",
    "description": "Stress test for Diwali week",
    "horizon_days": 30,
    "options": {
      "demand_source": "orders_plus_forecast",
      "firm_fence_days": 14,
      "replenishment_policy": "none",
      "include_unapproved_pos": false,
      "overdue_po_rule": { "mode": "arrive_on_day", "day": 1 },
      "expedite_premium_pct": null,
      "item_scope": { "item_ids": [], "category_ids": [] }
    },
    "modifications": [
      { "type": "supplier_delay", "supplier_id": "…", "delay_days": 10, "po_ids": null, "applies_to_new_orders": true },
      { "type": "demand_change", "pct": 20, "scope": "all", "item_ids": null, "category_ids": null, "from_day": 1, "to_day": null },
      { "type": "budget_limit", "amount": "200000.00", "include_committed": false }
    ]
  },
  "mode": "deterministic",
  "monte_carlo": null,
  "save_scenario": false,
  "include": ["items", "orders", "events", "mitigations"]
}
```

Rules: `snapshot_id` null builds a fresh snapshot. Exactly one of `scenario_id` and `scenario` must be given. An empty `modifications` list means the **baseline**. `mode = monte_carlo` requires `{"iterations": 500, "seed": 42}` and returns `202` + `job_id` (ADV).

**Response `200`** (deterministic). Abridged here; every array is shown with one element. The values are illustrative, except that the COT-40S and MO-2026-0311 entries reproduce the 7-day baseline worked example in [§9.15](#915-worked-example-golden-test).

```json
{
  "run_id": "…", "scenario_id": null, "status": "succeeded", "mode": "deterministic",
  "engine_version": "twin-1.0.0", "input_hash": "sha256:…", "result_hash": "sha256:…",
  "snapshot": { "id": "…", "as_of": "2026-10-15T16:47:00Z", "start_date": "2026-10-16", "content_hash": "sha256:…" },
  "horizon": { "start_date": "2026-10-16", "end_date": "2026-10-22", "days": 7 },
  "summary": {
    "items_simulated": 42,
    "items_with_shortage": 3,
    "earliest_shortage": { "item_id": "…", "sku": "COT-40S", "date": "2026-10-20", "day": 5 },
    "total_net_requirement_items": 4,
    "safety_stock_violation_item_days": 11,
    "production_orders": { "total": 12, "delayed": 2, "max_delay_days": 4, "max_delay_is_lower_bound": false },
    "costs": { "committed_receipts_value": 812000.0, "simulated_replenishment_value": 0.0,
               "price_change_impact": 0.0, "expedite_premium": null, "currency": "INR" },
    "budget": { "limit": 200000.0, "used": 0.0, "blocked_orders": 0 },
    "provenance": "SIMULATED"
  },
  "items": [
    { "item_id": "…", "sku": "COT-40S", "name": "Cotton Yarn 40s", "uom": "kg",
      "opening_stock": 400.0, "safety_stock": 100.0, "reorder_level": 250.0,
      "first_shortage_date": "2026-10-20", "shortage_days": 3, "peak_daily_gap": 150.0,
      "deferred_consumption_total": 350.0,
      "net_requirement": { "quantity": 200.0, "first_needed_date": "2026-10-20",
                           "schedule": [ { "date": "2026-10-20", "cumulative_qty": 50.0 },
                                         { "date": "2026-10-21", "cumulative_qty": 200.0 } ] },
      "safety_stock_violation_days": 3, "closing_stock_end": 0.0,
      "provenance": { "opening_stock": "VERIFIED", "projection": "SIMULATED", "demand": ["VERIFIED", "PREDICTED"] } }
  ],
  "production_orders": [
    { "order_id": "…", "number": "MO-2026-0311", "item_sku": "FAB-CTN-ROLL", "quantity": 60.0,
      "planned_start": "2026-10-16", "planned_end": "2026-10-21",
      "simulated_completion_date": null, "delay_days": 2, "delay_is_lower_bound": true,
      "units_completed_in_horizon": 46.667,
      "limiting_factors": [ { "type": "material", "item_sku": "COT-40S", "blocked_days": 3 } ],
      "is_virtual": false }
  ],
  "events": [
    { "day": 5, "date": "2026-10-20", "type": "shortage_start", "item_sku": "COT-40S", "quantity": 50.0,
      "message": "COT-40S cannot cover MO-2026-0311: 50 kg short." }
  ],
  "suppliers": [
    { "supplier_id": "…", "name": "Sri Lakshmi Spinning Mills", "open_receipts_in_horizon": 1,
      "on_time_rate": 0.71, "median_lateness_days": 2, "history_count": 24,
      "risk_flags": ["single_source:COT-40S", "delay_in_scenario"] }
  ],
  "mitigations": [
    { "id": "m1", "rule": "M1_EXPEDITE_ALT_SUPPLIER", "label": "RECOMMENDED",
      "description": "Order 200 kg COT-40S from Coimbatore Yarns (lead time 3 d) by 2026-10-17 to arrive 2026-10-20.",
      "item_id": "…", "supplier_id": "…", "quantity": 200.0, "order_date": "2026-10-17", "arrival_date": "2026-10-20",
      "estimated_cost": 64000.0,
      "feasibility": { "lead_time_ok": true, "moq_ok": true, "capacity_ok": true, "within_budget": true },
      "resolves": ["shortage:COT-40S"], "verify_with": "/simulations/{run_id}/mitigations/m1/apply" }
  ],
  "assumptions": [
    { "code": "DAY1_START", "text": "Day 1 = 2026-10-16. Activity after the snapshot on 15 Oct is not modelled.", "source": "default" },
    { "code": "POOLED_STOCK", "text": "Stock is pooled across warehouses; transfers assumed instant.", "source": "default" }
  ],
  "warnings": [],
  "narrative": "Cotton Yarn 40s runs short on 20 Oct …"
}
```

**`GET /simulations/{run_id}/daily?item_id=…`** → `{"item_id": "…", "dates": [...], "opening": [...], "receipts": [...], "requested": [...], "fulfilled": [...], "gap": [...], "closing": [...], "safety_stock": [...], "pab": [...]}`. Columnar arrays keep large payloads small.

**`POST /simulations/compare`**

```json
{ "run_ids": ["…baseline…", "…delay10…", "…switchB…"], "reference_run_id": "…baseline…", "item_ids": null }
```

```json
{
  "snapshot_consistent": true,
  "reference_run_id": "…",
  "runs": [ { "run_id": "…", "label": "Baseline" }, { "run_id": "…", "label": "Mill +10d" } ],
  "kpis": [
    { "metric": "earliest_shortage_date", "values": { "…base": "2026-10-20", "…d10": "2026-10-18" }, "deltas": { "…d10": -2 }, "unit": "days" },
    { "metric": "items_with_shortage", "values": { "…base": 1, "…d10": 3 }, "deltas": { "…d10": 2 } },
    { "metric": "orders_delayed", "values": { "…base": 1, "…d10": 3 }, "deltas": { "…d10": 2 } },
    { "metric": "total_delay_days", "values": { "…base": 2, "…d10": 9 }, "deltas": { "…d10": 7 } },
    { "metric": "safety_stock_violation_item_days", "values": { "…base": 3, "…d10": 11 }, "deltas": { "…d10": 8 } },
    { "metric": "procurement_value_in_horizon", "values": { "…base": 812000.0, "…d10": 812000.0 }, "deltas": { "…d10": 0.0 }, "unit": "INR" }
  ],
  "series": { "COT-40S": { "dates": ["2026-10-16", "…"], "closing": { "…base": [250.0, "…"], "…d10": [250.0, "…"] } } },
  "orders": [ { "order_number": "MO-2026-0311", "delay_days": { "…base": 2, "…d10": 5 } } ],
  "warnings": []
}
```

If snapshots differ: `409 SNAPSHOT_MISMATCH`, unless `"allow_mixed_snapshots": true`, in which case the comparison runs and `warnings` explains that differences may reflect data changes rather than the scenario.

### 8.9 Contract: `POST /optimization/plans`

```json
{
  "source_run_id": "…",
  "objective": "min_shortage_then_cost",
  "budget": "200000.00",
  "item_ids": null,
  "allowed_supplier_ids": null,
  "safety_stock": "soft",
  "order_days": "every_working_day",
  "time_limit_seconds": 20
}
```

Response `200`: `status` (optimal / feasible / time_limit), `lines[]` (supplier, item, quantity, order_date, arrival_date, unit_price, cost, label `RECOMMENDED`), `totals` (cost, residual shortage per item), `constraints` (each with `satisfied` and `binding`), `explanations[]` (for example, "COT-40S: 50 kg still short on 18 Oct. No supplier can deliver before 19 Oct (fastest lead time 3 d)."), `solve_ms`. Model formulation: [§9.12](#912-link-to-the-optimizer-phase-6).

### 8.10 Contract: copilot streaming and approvals

`POST /copilot/conversations/{id}/messages` with `{"content": "Which raw materials are likely to run out next week?"}` → `text/event-stream` events:

| Event | Data |
|---|---|
| `tool_call` | `{"tool": "get_projected_shortages", "args": {"days": 7}}` |
| `tool_result` | `{"tool": "…", "summary": "3 items", "table_ref": "…", "provenance": "SIMULATED"}` |
| `token` | `{"text": "…"}` |
| `pending_action` | `{"id": "…", "action_type": "create_requisition", "summary": "…", "payload_hash": "sha256:…"}` |
| `done` | `{"message_id": "…", "grounding": {"passed": true, "unverified_numbers": []}, "usage": {...}}` |
| `error` | `{"code": "AI_QUOTA_EXCEEDED", "message": "…"}` |

`POST /approvals/{id}/approve` with `{"payload_hash": "sha256:…", "comment": "OK"}`. The server rejects with `409 PAYLOAD_CHANGED` if the hash differs from the stored payload, re-validates against current data, executes as the approver, and returns `{"status": "executed", "result_ref": {"type": "purchase_requisition", "id": "…"}}`.

---

## 9. Digital Twin simulation logic: detailed specification

> This is the project's main differentiator, so this section is written to be implementable and testable as it stands. Where v1 and this section disagree, this section wins.

### 9.1 Purpose and guarantees

The Twin answers "what will happen to stock, deliveries, and production over the next *H* days if nothing changes, or if *these* things change?" It makes six guarantees.

| # | Guarantee | Enforced by |
|---|---|---|
| G1 | **Read-only.** Real inventory, POs, and production orders are never modified. | Snapshot read in a `READ ONLY` transaction; pure engine with no DB access; only `simulation_*` tables written; fingerprint test (D-11) |
| G2 | **Physically consistent.** Stock never goes below zero, and production consumes all BOM components together. | Day loop [§9.5](#95-day-loop-exact-order-of-operations); property tests |
| G3 | **Deterministic and reproducible.** The same snapshot, definition, engine version, and seed give an identical `result_hash`. | Fixed ordering rules, no clock or randomness inside the engine except the seeded Monte Carlo streams ([§9.13](#913-determinism-reproducibility-isolation)) |
| G4 | **Explainable.** Every shortage, delay, and cost can be traced to the records and assumptions behind it. | Events, limiting factors, provenance labels, assumptions list |
| G5 | **Honest.** Assumptions are separated from verified data, and estimates are never presented as certainties. | Provenance labels ([§6.6](#66-data-provenance-labels)); Monte Carlo wording rules |
| G6 | **Comparable.** Runs on the same snapshot can be compared metric by metric. | Snapshot entity and hash; `SNAPSHOT_MISMATCH` rule |

### 9.2 Concepts, time model, snapshot

**Concepts**

- **Snapshot**: an immutable copy of the operational state at `as_of`, with a content hash.
- **Scenario definition**: horizon, options, and a list of modifications. Days are relative, so a saved scenario can be re-run on tomorrow's snapshot.
- **Run**: one execution of a definition on a snapshot with a given engine version (plus a seed for Monte Carlo).
- **Baseline**: a run with no modifications.

**Time model**

- The time bucket is one day. **Day 1 = the snapshot's local date + 1** (org timezone, default IST). Activity during the rest of the snapshot day isn't modelled (assumption `DAY1_START`).
- Horizon *H* ∈ [7, 90] days, default 30. `date(d) = start_date + (d − 1)`.
- Production happens only on its **line's working days** (default Mon–Sat, minus holidays). Independent demand occurs on the **org's working days**. Receipts arrive on their calendar date.
- Fixed order of events within a day: **receipts → production (by priority) → independent demand → production output → record → replenishment decisions**.
- Quantities are continuous (no rounding to whole units inside the engine). Outputs are rounded to 4 dp for quantities and 2 dp for money.

**Snapshot contents** (built by `SnapshotBuilder` in one `READ ONLY, REPEATABLE READ` transaction)

| Element | Source and filter | Provenance |
|---|---|---|
| Items in scope | Active items that are (a) components or outputs of an in-scope production order, (b) on an open PO line, (c) have an active forecast, or (d) have a stock policy. Narrowed further by `item_scope`. | VERIFIED |
| Opening stock *S<sub>i</sub>(0)* | Σ over warehouses of `on_hand` (**pooled**, see `POOLED_STOCK`) | VERIFIED |
| Reservations | `production_order_materials.reserved_qty` (order status ∈ {released, in_progress}): ring-fenced for that order in the loop | VERIFIED |
| Safety stock, reorder level, max stock | Σ over warehouses of `stock_policies` | VERIFIED |
| Open supply lines | PO lines with PO status ∈ {approved, ordered, partially_received} (plus pending_approval and draft if `include_unapproved_pos`). Open qty = ordered − accepted − cancelled. Arrival = line `expected_date`. | VERIFIED (+ASSUMED for unapproved) |
| Overdue lines | Open lines with expected date before Day 1: handled by `overdue_po_rule` (default: arrive on Day 1) and listed in assumptions | ASSUMED |
| Production orders | Status ∈ {planned, released, in_progress}. Remaining qty = quantity − completed. BOM = frozen BOM if released, otherwise the active BOM. Line, planned start/end, priority. | VERIFIED |
| BOMs | Per-unit need *n<sub>o,c</sub> = qty_per_output / output_quantity × (1 + scrap% / 100)* | VERIFIED |
| Lines and calendar | Capacity units/day, working days, holidays | VERIFIED |
| Supplier catalogue | Price, MOQ, multiple, lead time, weekly capacity, preferred flag, validity | VERIFIED |
| Supplier history | Lateness samples and on-time statistics from `supplier_deliveries` (last 24 months) | VERIFIED |
| Forecasts | Active forecast per item (weekly point, P10, P90, tier, model ID) | PREDICTED |

*Why on-hand and not "available":* reservations belong to production orders that the Twin simulates explicitly. Subtracting them as well would count the same requirement twice. Instead, each order's reservation is ring-fenced for that order inside the loop.

### 9.3 Scenario modification catalogue

The ten scenario types required by the master prompt (numbered as in the prompt), plus two plan changes used for mitigation testing and schedule comparison:

| # | `type` | Parameters (validation) | Effect in the Twin |
|---|---|---|---|
| 1 | `supplier_delay` | `supplier_id`; `delay_days` 1–120; `po_ids?` (subset of that supplier's open POs); `applies_to_new_orders` (default true) | Arrival of matching open lines += `delay_days`. New or virtual orders from that supplier also get += `delay_days` if the flag is set. |
| 2 | `demand_change` | `pct` −90…+300; `scope` ∈ {all, firm, forecast}; `item_ids?` / `category_ids?`; `from_day`, `to_day?` | *firm*: remaining qty × (1 + pct) for production orders whose **output item** matches and whose window starts in range. *forecast*: forecast quantity × (1 + pct) for matching items on days in range, **before** netting ([§9.4](#94-demand-model-avoiding-double-counting)). |
| 3 | `supplier_unavailable` | `supplier_id`; `from_day` ≤ `to_day`; `open_po_handling` ∈ {defer, cancel} | Lines arriving inside the window are moved to `to_day + 1` (defer) or removed (cancel). New orders can't be placed inside the window; their order day moves to `to_day + 1`. |
| 4 | `price_change` | `pct` −50…+200; at least one filter of `item_ids`, `category_ids`, `supplier_id`, or `all: true`; `applies_to` ∈ {new_orders, open_pos_unreceived, both} | Affects cost only, so no quantity changes, unless the budget limit binds |
| 5 | `capacity_change` | `production_line_id?` (null = all lines); `pct` −100…+100; `from_day`, `to_day` | Line capacity × (1 + pct) on those days |
| 6 | `urgent_production_order` | `item_id` (must have an active BOM); `quantity` > 0; `start_day` ≤ `end_day`; `priority` 1–5 (default 1); `production_line_id` | Adds a **virtual** order (`is_virtual: true`) |
| 7 | `cancel_po` | `po_id` (must be open) | All open lines of the PO are removed |
| 8 | `switch_supplier` | `item_id`; `from_supplier_id`; `to_supplier_id` (must have a catalogue entry for the item); `scope` ∈ {open_po_lines, future_orders, both}; `order_day` (default 1) | *open_po_lines*: the old supplier's open lines for the item are removed and re-placed with the new supplier. Qty is rounded up to the new MOQ and multiple. Arrival = `order_day` + new lead time. New price. Weekly capacity is checked. *future_orders*: replenishment and mitigations use the new supplier. |
| 9 | *multiple disruptions* | Any combination of rows in one `modifications` list (≤ 25) | Applied in the fixed composition order below |
| 10 | `budget_limit` | `amount` > 0 (INR); `include_committed` (default false) | Caps spending on simulated replenishment orders and is used to rank and flag mitigations. If `include_committed`, receipts already committed in the horizon count against the cap first. |
| P1 | `add_virtual_po` | `supplier_id`, `item_id`, `quantity`, `order_day` | Virtual PO line. Arrival = `order_day` + lead time. Price from the catalogue (× price change). |
| P2 | `reschedule_production_order` | `order_id`; any of `new_start_day`, `new_end_day`, `new_priority`, `new_line_id` | Changes one real order **inside the Twin only** |

**Run options**

| Option | Values (default) | Meaning |
|---|---|---|
| `demand_source` | `orders_only`, `orders_plus_forecast` (default if any active forecast exists in scope) | Whether independent forecast demand is added after the firm fence |
| `firm_fence_days` | 0–90 (org setting, 14) | Inside the fence, production orders are the whole plan |
| `replenishment_policy` | `none` (default), `reorder_point` | `none` = only existing and virtual supply ("what if we do nothing?"). `reorder_point` = simulate automatic reorders ([§9.8](#98-replenishment-policy-and-budget)). |
| `include_unapproved_pos` | false | Treat draft and pending POs as supply (ASSUMED) |
| `overdue_po_rule` | `{"mode": "arrive_on_day", "day": 1}` or `{"mode": "exclude"}` | How overdue open lines are treated |
| `expedite_premium_pct` | null | When set, added to mitigation cost estimates (ASSUMED) |
| `delay_penalty_per_order_day` | null | When set, delay penalty cost = Σ delay days × penalty (ASSUMED). Otherwise no penalty cost is shown. |
| `item_scope` | all | Restrict to item or category IDs (plus the components they need) |

**Composition order** (deterministic; each step sees the result of the previous one):

1. Item scope → 2. supply set and overdue rule → 3. `cancel_po` → 4. `switch_supplier`, `add_virtual_po` (create new supply lines with an order day) → 5. `supplier_unavailable` → 6. `supplier_delay` → 7. `reschedule_production_order` → 8. `urgent_production_order` → 9. `demand_change` → 10. `capacity_change` → 11. `price_change` → 12. `budget_limit` (used during the run).

**Conflict and validation rules**

- Every referenced ID must exist in the snapshot, or the request fails with `400 INVALID_SCENARIO` and the JSON path of the bad field.
- `cancel_po` wins over any other modification on the same PO. The others become no-ops with a warning.
- Two `supplier_delay` entries for the same supplier and PO set, or overlapping `supplier_unavailable` windows for the same supplier, are **rejected** as ambiguous.
- Overlapping `demand_change` or `price_change` entries **multiply** together and produce a warning. For example, +10% on all items and +20% on cotton gives ×1.32 for cotton.
- Overlapping `capacity_change` entries on the same line and day are rejected.
- Day parameters must be ≤ *H*. Supply moved beyond *H* simply doesn't arrive inside the horizon, and an event records that.

### 9.4 Demand model: avoiding double counting

Two sources of demand drive consumption:

1. **Dependent demand** comes from production orders × BOM. It is calculated inside the loop, constrained by capacity and material.
2. **Independent demand** comes from the active forecast. It covers consumption not represented by orders (for example, sales of finished goods, or material use beyond the visible order book).

A material's consumption forecast already *includes* the consumption caused by future orders, so adding both would count that demand twice. The Twin uses the standard "forecast consumption" rule:

- **Inside the firm fence** (Day 1 … `firm_fence_days`): independent demand = 0, and orders are the plan.
- **Beyond the fence**, for each item *i* and ISO week *w*:
  - `firm_w` = planned dependent requirement of *i* in week *w* (from the unconstrained order plan *P*, defined in [§9.5](#95-day-loop-exact-order-of-operations))
  - `F_w` = forecast for *i* in week *w* × the demand-change factor (forecast scope)
  - `extra_w = max(0, F_w − firm_w)`, spread evenly over the org's working days of week *w* that lie beyond the fence and inside the horizon (pro-rated for partial weeks)
- Items with forecast tier `INSUFFICIENT`, or with no forecast, get no independent demand. This is listed as an assumption.
- With `demand_source = orders_only`, independent demand is always 0.

*Example:* the cotton forecast is 1,000 kg in week 3 (beyond the fence), and firm orders in week 3 need 700 kg. Extra = 300 kg, spread over 6 working days = 50 kg/day of PREDICTED demand. If orders needed 1,100 kg, extra = 0. The orders already exceed the forecast, so nothing is added.

### 9.5 Day loop: exact order of operations

**Notation**

- *o*: production order with remaining qty *Q<sub>o</sub>*, line *ℓ(o)*, window [*a<sub>o</sub>*, *b<sub>o</sub>*] in day indices, priority *π<sub>o</sub>*, per-unit need *n<sub>o,c</sub>*.
- *W<sub>o</sub>(d)*: working days of *ℓ(o)* in [max(*a<sub>o</sub>*, 1), min(*d*, *b<sub>o</sub>*)]. *W<sub>o</sub>* = *W<sub>o</sub>(b<sub>o</sub>)*.
- **Planned cumulative output:** *P<sub>o</sub>(d) = Q<sub>o</sub> · W<sub>o</sub>(d) / W<sub>o</sub>* for *d* ≤ *b<sub>o</sub>*, and *Q<sub>o</sub>* after *b<sub>o</sub>*. If *W<sub>o</sub>* = 0 (the window is already past), *P<sub>o</sub>(d) = Q<sub>o</sub>* from Day 1, meaning the order is already late.
- *X<sub>o</sub>*: cumulative actual output so far.
- *free<sub>c</sub>*: unreserved stock of *c*. *resv<sub>o,c</sub>*: stock of *c* ring-fenced for order *o*. Physical stock *S<sub>c</sub> = free<sub>c</sub> + Σ<sub>o</sub> resv<sub>o,c</sub>*.

```text
for d in 1..H:
  # 1 ─ Receipts (start of day; sorted by arrival, po_number, line_no)
  for each supply line arriving on d:  free[i] += qty;  emit po_receipt

  # 2 ─ Production, on each line's working days only
  cap_left[ℓ] = base_capacity[ℓ] × capacity_factor[ℓ][d]        # 0 on non-working days
  for o in active orders sorted by (priority ASC, b_o ASC, a_o ASC, number ASC):
      if d < a_o or not working(ℓ(o), d): continue
      T = max(0, P_o(d) − X_o)                    # target: catch up to the plan (backlog included)
      u = min(T, cap_left[ℓ(o)])                  # capacity-feasible target
      for c in BOM(o):
          avail_c   = free[c] + resv[o,c]
          requested[c] += u · n[o,c]
          gap[c]       += max(0, u · n[o,c] − avail_c)      # material actually missing for this order today
      x = min(u, min over c of avail_c / n[o,c])           # all components are consumed together
      for c in BOM(o): take x · n[o,c] from resv[o,c] first, then from free[c]; fulfilled[c] += x · n[o,c]
      X_o += x;  cap_left[ℓ(o)] −= x;  output[item(o)] += x
      if u < T: record capacity-limited (T − u)
      if x < u: record material-limited by argmin_c(avail_c / n[o,c])   # every tied component is listed
      if X_o ≥ Q_o − ε (first time): completion_day[o] = d

  # 3 ─ Independent demand (org working days; sorted by item id), backlogged when unmet
  for i:  need = D_i(d) + backlog_i
          give = min(free[i], need);  free[i] −= give
          requested[i] += need;  fulfilled[i] += give;  gap[i] += need − give;  backlog_i = need − give

  # 4 ─ Production output becomes stock at end of day (available from d + 1)
  for p:  free[p] += output[p]

  # 5 ─ Record per item: opening, receipts, requested, fulfilled, gap, closing = S_i,
  #       below_safety = closing < SS_i (strict), on_order, pab_i(d)
  #     Emit transitions: shortage_start/end, safety_breach/recover, order_blocked,
  #       order_completed, order_late, storage_over_max (closing > Σ max_stock)

  # 6 ─ Replenishment decisions (only if policy = reorder_point), see §9.8
```

**Invariants** (checked by property-based tests over random snapshots):

- For every item and day: `closing = opening + receipts + output − fulfilled` and `closing ≥ 0`. For raw materials (no output) this is exactly the master prompt's formula: Projected Closing = Opening + Receipts − Actual Consumption.
- `fulfilled ≤ requested` and `gap ≤ requested − fulfilled`.
- Components of one order are consumed in exact BOM proportion. A component is never consumed for units that weren't produced.
- `X_o ≤ Q_o`, and capacity used on a line ≤ capacity available that day.
- Removing an order whose output isn't a component of another in-scope order never reduces any other order's cumulative output. (Stated as a property to test; if it fails, the allocation rule has a bug.)

> **Warning: never add up daily gaps.** "Requested" and "gap" include carried-over backlog, so the same missing kilogram appears again on every day it stays missing. Shortage *quantity* is reported only through the net requirement in [§9.6](#96-two-views-physical-projection-and-net-requirement).

### 9.6 Two views: physical projection and net requirement

| | Physical projection (what will happen) | Net requirement (what is needed) |
|---|---|---|
| Question | "If nothing else changes, what stock will we actually have, and which orders run late?" | "How much more of item *i* do we need, and by when, to carry out the plan with no shortage?" |
| Demand used | Capacity- and material-constrained actual production *x* | Unconstrained plan: increments of *P<sub>o</sub>(d)* × *n<sub>o,c</sub>*, plus independent demand *D<sub>i</sub>(d)* |
| Supply used | Existing + virtual + simulated replenishment | Existing + virtual (**not** policy replenishment) |
| Can it go negative? | Never | Yes (that is the point) |
| Main outputs | Daily closing stock, first shortage date, shortage days, order delays | `pab`, `net_requirement`, `first_needed_date`, time-phased schedule |
| Used by | Charts, production impact, alerts | Mitigations, optimizer, procurement copilot answers |

**Projected available balance:**
*PAB<sub>i</sub>(d) = S<sub>i</sub>(0) + Σ<sub>k≤d</sub> R<sub>i</sub>(k) − Σ<sub>k≤d</sub> G<sub>i</sub>(k)*, where *G<sub>i</sub>(k)* is the unconstrained gross requirement on day *k*.

**Cumulative net requirement:** *NR<sub>i</sub>(d) = max(0, max<sub>k≤d</sub> −PAB<sub>i</sub>(k))*.
**Net requirement** = *NR<sub>i</sub>(H)*. **First needed date** = first *d* with *PAB<sub>i</sub>(d)* < 0.
**Safety-stock variant:** *NR<sup>SS</sup><sub>i</sub>(d) = max(0, max<sub>k≤d</sub>(SS<sub>i</sub> − PAB<sub>i</sub>(k)))*.

**Reported shortage metrics per item:**

| Metric | Definition | View |
|---|---|---|
| `first_shortage_date` | First day with `gap > ε` (ε = 10⁻⁶) | Physical |
| `shortage_days` | Number of days with `gap > ε` | Physical |
| `peak_daily_gap` | Maximum daily gap | Physical |
| `deferred_consumption_total` | Σ (requested − fulfilled). Informational only; includes repeated backlog. | Physical |
| `net_requirement.quantity` | *NR<sub>i</sub>(H)*: **this is "the shortage quantity"** | Planning |
| `net_requirement.first_needed_date` / `.schedule` | First *PAB* < 0 date; list of (date, *NR<sub>i</sub>(d)*) where it increases | Planning |
| `net_requirement_incl_safety_stock` | *NR<sup>SS</sup><sub>i</sub>(H)* | Planning |
| `safety_stock_violation_days` | Number of days with physical `closing < SS` | Physical |

If `first_shortage_date` is later than `first_needed_date`, something else (another material or capacity) is already blocking production before this item runs out. The narrative says so explicitly.

### 9.7 Production impact

Per order (real or virtual):

| Output | Definition |
|---|---|
| `simulated_completion_date` | `date(completion_day)`, or null if not completed within *H* |
| `delay_days` | Completed: max(0, completion date − planned end date) in calendar days. Not completed and *b<sub>o</sub>* ≤ *H*: **lower bound** (*H* + 1) − *b<sub>o</sub>*, with `delay_is_lower_bound: true`. Planned end beyond *H*: not delayed yet; report `behind_plan_units = P_o(H) − X_o(H)`. |
| `units_completed_in_horizon` | *X<sub>o</sub>(H)* |
| `limiting_factors` | List of `{type: material, item, blocked_days, units_lost}` and `{type: capacity, line, limited_days, units_lost}` |
| `affected_by_modifications` | Which scenario modifications touched this order's materials or line (for explanation) |

An order is **impacted** if `delay_days > 0` or `behind_plan_units > ε`.

### 9.8 Replenishment policy and budget

With `replenishment_policy = reorder_point`, at the end of each day for each item with a stock policy:

1. Inventory position *IP = closing + on_order − backlog*.
2. If *IP ≤ reorder level*: quantity *q = max(MOQ, reorder_qty or (max_stock − IP))*, rounded up to the order multiple.
3. Supplier = the preferred catalogue supplier (or the `switch_supplier` target) that is not unavailable on the next day. Order day *d + 1*. Arrival = *d + 1 + lead time* (+ delay if `applies_to_new_orders`). Weekly capacity is respected; any excess is capped and an event emitted.
4. Cost = *q × price × price-change factor*. If the cost exceeds the remaining budget: reduce *q* to the largest multiple within budget that still meets MOQ, otherwise skip, and emit `budget_blocked` with the amount short.
5. The order is a SIMULATED supply line. It is never written as a real PO.

Without the policy, the Twin answers "what if we place no new orders?" This is the default, and the right input for mitigations and the optimizer.

### 9.9 Costs (never invented)

| Output | Formula | Label |
|---|---|---|
| `committed_receipts_value` | Σ existing PO receipts arriving in the horizon × PO line unit price | VERIFIED inputs |
| `price_change_impact` | Change in the above when `price_change` applies to open POs | ASSUMED |
| `switch_cost_delta` | (new price − old price) × re-placed quantity | VERIFIED prices, ASSUMED switch |
| `simulated_replenishment_value` | Σ simulated orders × price × factor | SIMULATED |
| `mitigation_cost_estimates` | Per mitigation: quantity × catalogue price × factors (× expedite premium if set) | RECOMMENDED |
| `delay_penalty_estimate` | Only if `delay_penalty_per_order_day` is set | ASSUMED |
| `additional_cost_vs_baseline` | Scenario procurement value − baseline value on the **same snapshot**. Shown in comparisons, or when `baseline_run_id` is passed. | SIMULATED |

Lost revenue and customer penalties are **not estimated** unless the user supplies a rate. The UI says "not estimated" rather than showing zero.

### 9.10 Supplier risk

For each supplier with open supply in the horizon or a catalogue entry for an in-scope item:

- **History (VERIFIED):** delivery count, on-time rate, median and P90 lateness, fill rate. With fewer than 5 deliveries, show "insufficient history" and no rate.
- **Exposure (SIMULATED):** value and quantity arriving in the horizon. Items for which this supplier's receipt arrives after that item's first shortage date.
- **Flags:** `single_source:<sku>` (only catalogue supplier for an item with net requirement > 0), `late_history` (on-time < 80% with n ≥ 5), `delay_in_scenario`, `unavailable_in_scenario`, `capacity_risk` (simulated orders capped by weekly capacity), `critical_dependency:<sku>` (shortage disappears in a counterfactual where this supplier's lines arrive on their promised date; computed only for the top 5 shortage items to bound cost).

### 9.11 Mitigation rules (deterministic)

Mitigations are heuristics, labelled `RECOMMENDED`, and never executed. Each one can be turned into scenario modifications (`/apply`) and re-simulated. The optimizer (Phase 6) is the rigorous alternative.

| Rule | Trigger | Suggestion | Becomes modification |
|---|---|---|---|
| **M1 Order now** | Item with net requirement > 0 | For each catalogue supplier available on Day 1: *q* = net requirement rounded up to MOQ and multiple. Earliest arrival = Day 1 + lead time (+ delays). **Order-by date** = max(Day 1, first needed date − lead time). Pick by: arrives ≤ first needed date → lowest cost → shortest lead time → supplier ID. | `add_virtual_po` |
| **M2 Partial cover** | No supplier can arrive by the first needed date | Earliest-arriving option, plus a statement of the unavoidable shortage window (first needed date → arrival − 1) | `add_virtual_po` |
| **M3 Alternative supplier** | Shortage linked to a delayed or unavailable supplier's open line | Switch that item's open lines to the best alternative (cost and arrival compared with the delayed line) | `switch_supplier` |
| **M4 Resequence** | Order *o* delayed by material *c*, and a lower-priority order *o′* starting earlier consumes *c* | Move *o′* to start after *o*'s planned end | `reschedule_production_order` |
| **M5 Capacity** | Order limited by capacity on ≥ 1 day | "Add *k* units/day on line *ℓ* from day *d₁* to *d₂*", where *k* = units lost to capacity ÷ affected working days. Cost not estimated unless an overtime rate is configured. | `capacity_change` |
| **M6 Budget triage** | `budget_limit` set and the M1 total exceeds it | Fund M1 items in order of (highest impacted-order priority, earliest needed date) until the budget is used up. Mark the rest `within_budget: false`. | — |

Each mitigation carries `feasibility` flags (`lead_time_ok`, `moq_ok`, `capacity_ok`, `within_budget`), the shortages it `resolves`, and its cost, with labels.

### 9.12 Link to the optimizer (Phase 6)

The optimizer takes a Twin run's **gross requirements and existing supply** as input. It never uses LLM output.

**Sets:** items *i*, suppliers *s ∈ S<sub>i</sub>*, order days *t*, days *d*, weeks *w*.

**Variables:** *z<sub>s,i,t</sub>* ∈ ℤ≥0 (number of order multiples, *x = k·z*), *y<sub>s,i,t</sub>* ∈ {0,1} (order placed), *I<sub>i,d</sub>* ≥ 0 (stock), *u<sub>i,d</sub>* ≥ 0 (backlog / shortage), *v<sub>i,d</sub>* ≥ 0 (safety-stock deficit).

**Constraints:**

- Balance: *I<sub>i,d</sub> − u<sub>i,d</sub> = I<sub>i,d−1</sub> − u<sub>i,d−1</sub> + R<sub>i,d</sub> + Σ<sub>s,t: t+L<sub>s,i</sub>=d</sub> x<sub>s,i,t</sub> − G<sub>i,d</sub>*
- MOQ: *m<sub>s,i</sub>·y ≤ x ≤ M<sub>s,i</sub>·y*. Availability: *y = 0* when the supplier is unavailable on *t*.
- Capacity: *Σ<sub>t∈w</sub> x<sub>s,i,t</sub> ≤ K<sub>s,i,w</sub>*. Budget: *Σ p<sub>s,i</sub>·x ≤ B*.
- Safety stock (soft): *v<sub>i,d</sub> ≥ SS<sub>i</sub> − I<sub>i,d</sub>* (or a hard *v = 0* if requested).

**Objective (lexicographic, solved in sequence):**

1. min *Σ ω<sub>i,d</sub>·u<sub>i,d</sub>*, where ω is the priority weight of the orders needing *i* on *d*
2. min *Σ v*, subject to (1) ≤ optimum × 1.001
3. min *Σ p·x*, subject to (1) and (2) within tolerance

**Explanations:** for each residual *u<sub>i,d</sub>* > 0, the reason is chosen in this order: `LEAD_TIME` (no supplier can deliver by *d*), `BUDGET` (budget constraint tight), `CAPACITY` (weekly capacity tight), `MOQ` (only feasible orders exceed the remaining budget), `UNAVAILABLE`. Because shortages are slack variables, the model is always feasible, and "infeasible" questions become explained residual shortages.

### 9.13 Determinism, reproducibility, isolation

- **Canonical serialisation:** sorted keys, decimals as fixed-dp strings, UTF-8, no whitespace. `content_hash`, `input_hash = sha256(content_hash ‖ canonical(definition) ‖ engine_version ‖ seed)`, and `result_hash = sha256(canonical(result))`.
- **Ordering:** every iteration over items, orders, supply lines, and suppliers uses the documented sort keys (ties broken by ID). No iteration over unordered sets or dicts without sorting.
- **No hidden inputs:** the engine receives `start_date` and the calendar. It never calls `now()`, the network, or the DB.
- **Versioning:** `engine_version` (semver, starting at `twin-1.0.0`) is bumped on any change to results. Golden tests are pinned to a version.
- **Cache:** a run whose `input_hash` matches a run from the last 30 days returns that result with `cached: true` (deterministic mode only).
- **Isolation test (D-11):** fingerprint the operational tables (`inventory_balances`, `stock_transactions`, `purchase_orders`, `purchase_order_lines`, `goods_receipts`, `production_orders`, `production_order_materials`) as row count + md5 of ordered rows. Build a snapshot, run all 12 modification types, compare scenarios, apply a mitigation. The fingerprint must be unchanged.

### 9.14 Monte Carlo extension (ADV, Phase 9)

Designed now, built only after the deterministic engine passes every golden test (the master prompt's ordering). It is scheduled in Phase 9 so the MVP loop isn't held up, and it can move earlier if time allows. Runs in the worker.

| Uncertain input | Sampling rule | Fallback (labelled ASSUMED) |
|---|---|---|
| Supplier lateness | Bootstrap from the supplier's own `lateness_days` history (24 months, n ≥ 5). Sampled arrival = max(expected date, promised date + sampled lateness), so a supplier's announced delay is never "un-delayed". | n < 5: triangular(0, 0, org-wide P90 lateness, or 7 if unknown), shown to the user before the run |
| Independent demand | Weekly multiplier (1 + ε), with ε bootstrapped from the item's backtest relative residuals (n ≥ 8), truncated so demand ≥ 0 | Normal with σ = (P90 − P10) / 2.563 from the forecast band. No randomisation if the tier is `INSUFFICIENT`. |
| Firm orders, lead times of new orders, prices | Not randomised in v1 | — |

There is **no separate Bernoulli "on-time" draw**: the empirical lateness distribution already contains the on-time (zero-day) deliveries, so a second draw would count lateness twice.

**Random streams:** `numpy.random.Generator(PCG64)` with `SeedSequence(seed, spawn_key=stable_hash(entity_type, entity_id))`. Each supplier line and item has its own stream, so adding an item doesn't change other items' draws. Running two scenarios with the same seed gives **common random numbers**, which keeps scenario differences low-variance.

**Iterations:** default 500, maximum 5,000. Each iteration runs the deterministic engine without mitigations or narrative.

**Outputs:**

- Per item: *P*(stockout within *H*) with a Wilson 95% CI; first-shortage day P10/P50/P90 (among iterations with a shortage); net requirement P50/P90.
- Per order: *P*(late), delay P50/P90.
- Per run: procurement value P5/P50/P95; per-supplier histogram of realised lateness; Monte Carlo standard error of each probability.

**Wording rules:** "In 500 simulated futures, cotton yarn ran out in 132 (26%, 95% CI 23–30%)." Never use "will run out" or "guaranteed". Results carry `SIMULATED` plus `ASSUMED` badges for every fallback used.

### 9.15 Worked example (golden test)

This exact case becomes `tests/unit/twin/test_golden_basic.py`. The numbers below were computed by a reference script and match hand calculation.

**Setup:** horizon 7 days, every day a working day (test calendar override), `demand_source = orders_only`, `replenishment_policy = none`.

| Entity | Data |
|---|---|
| COT-40S Cotton Yarn 40s (kg) | on hand 400, safety stock 100 |
| DYE-RED Reactive Red (kg) | on hand 40, safety stock 5 |
| FAB-ROLL Dyed cotton fabric roll | BOM per roll: 15 kg COT-40S + 0.5 kg DYE-RED, scrap 0% |
| Line L1 | 10 rolls/day |
| MO-1 | 60 rolls, planned Day 1–6 (plan 10/day), priority 1 |
| PO-1 | 300 kg COT-40S from Supplier A, expected Day 3 |

**Baseline.** "req" is capacity-feasible requested consumption. "Gap" is the cotton missing for that day's target.

| Day | COT open | Receipt | Req | Used | Gap | COT close | < SS? | DYE used | DYE close | MO-1 target | Produced | Cum. |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 400 | – | 150 | 150 | 0 | 250 | no | 5.000 | 35.000 | 10.000 | 10.000 | 10.000 |
| 2 | 250 | – | 150 | 150 | 0 | **100** | **no** (= SS) | 5.000 | 30.000 | 10.000 | 10.000 | 20.000 |
| 3 | 100 | 300 | 150 | 150 | 0 | 250 | no | 5.000 | 25.000 | 10.000 | 10.000 | 30.000 |
| 4 | 250 | – | 150 | 150 | 0 | 100 | no | 5.000 | 20.000 | 10.000 | 10.000 | 40.000 |
| 5 | 100 | – | 150 | 100 | **50** | 0 | yes | **3.333** | 16.667 | 10.000 | 6.667 | 46.667 |
| 6 | 0 | – | 150 | 0 | 150 | 0 | yes | 0 | 16.667 | 13.333 → cap 10 | 0 | 46.667 |
| 7 | 0 | – | 150 | 0 | 150 | 0 | yes | 0 | 16.667 | 13.333 → cap 10 | 0 | 46.667 |

Planning view, *PAB*(COT-40S) by day: 250, 100, 250, 100, **−50**, −200, −200 → net requirement schedule: Day 5: 50, Day 6: 200.

**Scenario: `supplier_delay` (Supplier A, +3 days) → PO-1 arrives on Day 6.**

| Day | COT open | Receipt | Used | Gap | COT close | < SS? | Produced | Cum. |
|---|---|---|---|---|---|---|---|---|
| 1 | 400 | – | 150 | 0 | 250 | no | 10.000 | 10.000 |
| 2 | 250 | – | 150 | 0 | 100 | no | 10.000 | 20.000 |
| 3 | 100 | – | 100 | **50** | 0 | yes | 6.667 | 26.667 |
| 4 | 0 | – | 0 | 150 | 0 | yes | 0 | 26.667 |
| 5 | 0 | – | 0 | 150 | 0 | yes | 0 | 26.667 |
| 6 | 0 | 300 | 150 | 0 | 150 | no | 10.000 (target 33.333, capacity-limited) | 36.667 |
| 7 | 150 | – | 150 | 0 | 0 | yes | 10.000 | 46.667 |

*PAB*: 250, 100, **−50**, −200, −350, −200, −200 → schedule: Day 3: 50, Day 4: 200, Day 5: 350.

**Assertions:**

| Assertion | Baseline | Delay +3 d | Δ |
|---|---|---|---|
| COT-40S `first_shortage_date` | Day 5 | Day 3 | −2 days |
| COT-40S `shortage_days` / `peak_daily_gap` | 3 / 150 | 3 / 150 | 0 |
| COT-40S `net_requirement.quantity` | **200** (not 350 = the naive sum of daily gaps) | **350** | +150 |
| COT-40S `net_requirement.first_needed_date` | Day 5 | Day 3 | −2 days |
| COT-40S `safety_stock_violation_days` | 3 (Days 5–7; Days 2 and 4 are exactly at SS, so not violations) | 4 (Days 3, 4, 5, 7) | +1 |
| DYE-RED | Never short. Closing on Day 7 = 16.667 (only 23.333 kg consumed: no dye is used for rolls that weren't made). | Same | 0 |
| MO-1 output in horizon | 46.667 / 60 | 46.667 / 60 | 0 |
| MO-1 delay | ≥ 2 days (lower bound; not complete by Day 7, planned end Day 6) | ≥ 2 days | 0 |
| MO-1 limiting factors | material COT-40S on Days 5–7; capacity on Days 6–7 (catch-up target 13.333 > 10) | material on Days 3–5; capacity on Days 4–7 (catch-up targets 13.3, 23.3, 33.3, 23.3) | — |
| Stock ever negative | No | No | — |
| Operational tables changed | No | No | — |

**Why the scenario's net requirement is 350:** to keep MO-1 on schedule, 350 kg must arrive by Day 5. The late PO's 300 kg then arrives on Day 6 as a surplus. This is a time-phased requirement, not an order recommendation. Deciding *how much to actually order* given the late PO is the optimizer's job.

**Golden test catalogue** (built in Phase 5; each one asserts exact numbers from a fixture like the one above):

| # | Case | Key assertion |
|---|---|---|
| GT-01 | Example above, baseline + delay | As tabulated |
| GT-02 | Two orders compete for one material, priorities 1 and 3 | Priority 1 is fully supplied first; only priority 3 is delayed |
| GT-03 | Reservation ring-fence | A reserved lower-priority order keeps its reserved quantity even when a higher-priority order is short |
| GT-04 | `capacity_change −50%` | Output per day halves; delay = expected value; no material gap |
| GT-05 | `urgent_production_order` | Virtual order consumes material first (priority 1) and pushes the existing order's shortage earlier |
| GT-06 | `supplier_unavailable` defer vs cancel | Arrival moved to `to_day + 1` vs removed |
| GT-07 | `cancel_po` + `supplier_delay` on the same PO | Cancel wins; warning emitted |
| GT-08 | `switch_supplier` with MOQ 500 and open qty 300 | Re-placed qty 500; arrival = order day + new lead time; cost delta correct |
| GT-09 | Firm fence + forecast netting | Extra demand = max(0, F − firm) beyond the fence only |
| GT-10 | `demand_change +30%`, scope firm | Q<sub>o</sub> × 1.3; more capacity days needed |
| GT-11 | Reorder-point policy with `budget_limit` | Order reduced to the largest affordable MOQ multiple, or skipped with `budget_blocked` |
| GT-12 | Overdue PO rule | Overdue line arrives on Day 1; assumption listed |
| GT-13 | Order window entirely in the past | *P<sub>o</sub>* = *Q<sub>o</sub>* from Day 1; flagged late |
| GT-14 | Determinism | 20 repeated runs give an identical `result_hash`; shuffled input order gives the same hash |

### 9.16 Comparison semantics

- Compare 2–4 runs. The **reference** is the first run listed, or `reference_run_id`. Deltas are `run − reference`. Negative day deltas mean "earlier".
- Runs must share `snapshot_id` (otherwise `SNAPSHOT_MISMATCH`, unless explicitly allowed with a warning). Different horizons are compared over the overlapping days only, with a warning.
- **KPI set:** earliest shortage date; items with shortage; total net requirement value (net requirement × catalogue price, labelled); safety-stock violation item-days; orders impacted; total and maximum delay days (lower bounds marked); procurement value in horizon; simulated replenishment value; budget blocked count.
- **Series:** closing stock per item, aligned by date, plus safety stock. **Orders:** delay per order per run. **Events:** union, tagged by run.
- Prompt-mandated comparisons map to: *normal vs delayed supplier* (baseline vs `supplier_delay`), *current vs alternative supplier* (baseline vs `switch_supplier`), *normal vs 30% higher demand* (baseline vs `demand_change +30`), *existing vs revised schedule* (baseline vs `reschedule_production_order`).

### 9.17 Performance and limits

Complexity per run is O(*H* × (Σ<sub>o</sub> |BOM<sub>o</sub>| + |items|)). Limits are enforced at validation:

| Parameter | Limit |
|---|---|
| Horizon | ≤ 90 days |
| Items in scope | ≤ 500 |
| Production orders | ≤ 500 |
| Modifications | ≤ 25 |
| Monte Carlo iterations | ≤ 5,000 |

Above the synchronous budget, the API returns `202` with a job. Daily rows are stored columnar per item and fetched lazily per chart.

### 9.18 Explanation (Phase 5: deterministic narrative)

The narrative is generated from the result JSON by templates, in this order:

1. Headline: the earliest shortage, or "no shortages in *H* days".
2. Top 3 impacted orders.
3. Biggest change vs baseline, when a reference run is given.
4. Main mitigation.
5. Key assumptions.

Every sentence names the entities and dates involved. No sentence states a figure that isn't in the result. In Phase 7 an LLM can rephrase this, but it receives only the result JSON and is checked by the grounding validator.

---

## 10. Key assumptions and technical risks

### 10.1 Assumptions

| # | Assumption | Impact if wrong | Where it shows |
|---|---|---|---|
| A1 | Single currency (INR). Prices exclude GST, and taxes aren't modelled in costs. | Multi-currency needs FX rates and conversion | Costs |
| A2 | Stock is fungible within an item: no lots, batches, dye lots, or expiry | Lot traceability needs a lot entity and FEFO/FIFO allocation | Inventory, Twin |
| A3 | Single-level BOM. Semi-finished items are produced by their own production orders. | Multi-level BOM needs recursive explosion | Production, Twin |
| A4 | Production follows its plan evenly across the line's working days, catching up on backlog when material and capacity allow | Front- or back-loaded production would shift shortage dates | Twin [§9.5](#95-day-loop-exact-order-of-operations) |
| A5 | The Twin pools stock across warehouses (instant transfers) | Location-specific shortages are missed (per-warehouse mode is ADV) | Twin assumption `POOLED_STOCK` |
| A6 | Receipts are usable at the start of their arrival day. Production output is usable from the next day. | Shifts dates by ±1 day | Twin |
| A7 | Lead times are calendar days. Supplier capacity is per week and usable evenly. | Lumpy supplier capacity would need calendars | Twin, optimizer |
| A8 | Demand is forecast weekly. At least 8 weeks of history are needed for any statistical forecast. Ledger-based demand can be censored by stockouts. | Daily or monthly patterns are smoothed. Censoring biases forecasts low (weeks are flagged). | Forecasting |
| A9 | Negative stock is **never** allowed | A business that issues before receiving would need an override workflow | Inventory |
| A10 | One organisation per user account | Consultants serving several orgs would need memberships | Auth |
| A11 | Demo and evaluation data are synthetic. There is no real supplier contact, email, or purchase. | — | Everywhere (`SYNTHETIC` label) |
| A12 | Day 1 of a simulation = the day after the snapshot | Same-day changes are ignored | Twin `DAY1_START` |
| A13 | You will supply an LLM API key in `.env` for Phase 7. Without one, AI features are disabled gracefully and the rest works. | Phase 7 can't be demonstrated live | AI |
| A14 | The project runs on a single Docker host. The API is stateless, so it can scale horizontally later. | — | Deployment |

### 10.2 Technical risks

| # | Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| R1 | Users confuse the physical projection with the net requirement ("why does it say 350 kg?") | M | H | Separate UI labels and tooltips, narrative sentences, the worked example in the user guide |
| R2 | Poor master data (missing BOMs, lead times, capacity) produces misleading projections | H | H | Snapshot **data-quality report** shown before each run (items without supplier, orders without BOM, zero capacity, missing safety stock), included in assumptions |
| R3 | Twin performance at 90 days × 500 items | M | M | Complexity bound, profiling in Phase 5, a perf test in CI, job fallback, NumPy for Monte Carlo |
| R4 | Forecasts are weak on short or intermittent series | H | M | Baselines always reported. ML must beat the best baseline. Honest tiers and intervals. |
| R5 | LLM states figures that aren't in tool results | M | H | Tools-only data path, grounding validator, AI evaluation suite in CI |
| R6 | Prompt injection through chat or uploaded documents | M | H | Controls in [§6.8](#68-ai-architecture-copilot-agents-rag); writes only through approved pending actions |
| R7 | Concurrent stock postings cause races or deadlocks | M | H | Ordered row locks, CHECK constraints, retry on 40P01/40001, a concurrency test with 50 parallel issues |
| R8 | Cross-tenant data leak | L | Critical | Composite FKs, RLS with a non-owner app role, cross-tenant test suite across every endpoint |
| R9 | MILP slows down with many MOQ binaries | M | M | Weekly order buckets option, solver time limit, return the best feasible plan with its gap |
| R10 | Dependency drift breaks the build (already happened: A-01) | H | M | Lock files (`uv.lock` / `package-lock.json`), pinned major versions, scheduled CI run, `pip-audit` |
| R11 | Scope exceeds available time | H | H | Strict MVP boundary, phase exit criteria, ADV items cut first, no feature counted done without tests |
| R12 | LLM cost or rate limits | M | M | Per-turn and per-org quotas, a smaller model for routing, caching tool results within a turn |
| R13 | RLS misconfigured: either bypassed (owner role) or empty results (missing context) | M | H | App connects as a non-owner role. `FORCE ROW LEVEL SECURITY`. A test proves queries without context return 0 rows. |
| R14 | Monte Carlo output read as certainty | M | M | Wording rules, confidence intervals, ASSUMED badges on fallback distributions |
| R15 | Next.js 16 conventions differ from common examples (the scaffold's `AGENTS.md` warns about this) | M | L | Follow the docs bundled with the installed version. Keep the frontend thin. Generated API types. |

---

## 11. Requirements checklist with acceptance criteria

Test types: **U** = unit, **I** = integration (API + migrated Postgres), **A** = AI evaluation, **E** = end-to-end (Playwright), **P** = performance. A row is "done" only when its test exists and passes in CI.

### Foundation and security

| ID | Requirement | Acceptance criterion | Test | Ph |
|---|---|---|---|---|
| SEC-01 | Register / login / refresh / logout | Register → login sets httpOnly cookies → `/auth/me` 200 → refresh rotates → reusing the old refresh token returns 401 and revokes the family → logout leaves the refresh token unusable | I, E | 2 |
| SEC-02 | Tenant isolation | For every endpoint with an `{id}`, org B's token on an org A ID returns **404**. With the RLS context unset, a raw query returns 0 rows. | I | 2–9 |
| SEC-03 | Permission enforcement | For each permission in [§2.3](#23-role--permission-matrix), a role without it gets 403 `INSUFFICIENT_PERMISSIONS`, and a role with it succeeds | I | 2–8 |
| SEC-04 | Password security | Argon2id hash stored. A legacy bcrypt hash verifies and is upgraded on login. Passwords under 10 characters or on the common-password list are rejected. Login timing is similar for unknown and known emails (±25%). | U, I | 2 |
| SEC-05 | Rate limiting | The 11th login attempt within a minute from one IP gets 429 with `Retry-After`. A spoofed `X-Forwarded-For` from an untrusted peer is ignored. | I | 2 |
| SEC-06 | CSRF | A mutating request with a cookie session but no `X-CSRF-Token` gets 403 `CSRF_FAILED` | I | 2 |
| SEC-07 | Audit trail | Each create, update, or delete and each login writes an audit row. `UPDATE audit_logs` fails at the DB level. | I | 2–3 |
| SEC-08 | Secrets | The app refuses to start with `APP_ENV=production` and the default `SECRET_KEY`. No API keys appear in the frontend bundle (grep test on build output). | I | 2, 10 |
| SEC-09 | Idempotency | The same `Idempotency-Key` and body replays the same response with no second ledger row. The same key with a different body gets 409. | I | 3 |

### Inventory (Module A)

| ID | Requirement | Acceptance criterion | Test | Ph |
|---|---|---|---|---|
| INV-01 | Item CRUD | Create, read, update, deactivate. A duplicate SKU in the same org gets 409. The same SKU in a different org is allowed. | I, E | 3 |
| INV-02 | UoM conversion | Issuing 2 bags (1 bag = 50 kg) posts 100 kg to the ledger | U, I | 3 |
| INV-03 | Stock-in / out | Balance changes by exactly ± qty. `balance_after` is correct. Ledger sum = balance (reconciliation). | U, I | 3 |
| INV-04 | No negative stock | Issuing more than available gets 409 with `available`. A direct SQL update to a negative value violates the CHECK. | I | 3 |
| INV-05 | Reservations | Released order reserves stock. An unrelated issue can't consume reserved stock. Consumption by the reserving order reduces both on-hand and reserved. | I | 3 |
| INV-06 | Concurrency | 50 parallel issues of 10 against a balance of 300: exactly 30 succeed, 20 get 409, final balance 0, no deadlock errors surface | I | 3 |
| INV-07 | Transfers | Transfer creates two linked rows. Source and destination balances change atomically. The network total is unchanged. | I | 3 |
| INV-08 | Reorder / low-stock rule | Available ≤ reorder level → `LOW` status and an alert with evidence. Recovery resolves the alert. Duplicates are prevented by `dedupe_key`. | U, I | 3 |
| INV-09 | CSV import / export | A dry run reports row-level errors and writes nothing. A real import is all-or-nothing. Export cells starting with `= + - @` are neutralised. | I | 3 |
| INV-10 | Inventory dashboard | KPIs match direct SQL on seed data | I | 3 |

### Procurement (Module B)

| ID | Requirement | Acceptance criterion | Test | Ph |
|---|---|---|---|---|
| PROC-01 | Supplier registration | Create supplier and catalogue entry (price, MOQ, multiple, lead time, capacity) | I, E | 3 |
| PROC-02 | Quotation compare | 3 quotes in different units are normalised to price per base unit and ranked | U, I | 3 |
| PROC-03 | Requisition flow | Draft → submit → approve (by another user) → convert to draft PO(s), grouped by supplier | I | 3 |
| PROC-04 | PO lifecycle | Every allowed transition succeeds. Every other transition gets 409. History rows are written. | U, I | 3 |
| PROC-05 | Approval rules | Above the threshold, a Procurement Manager gets 403 `APPROVAL_LIMIT_EXCEEDED` and the Owner succeeds. The creator gets 403 `SELF_APPROVAL_FORBIDDEN`. | I | 3 |
| PROC-06 | Goods receipt | Received 500 = accepted 480 + rejected 20. Stock +480 only. Line accepted 480. PO `partially_received`. A second receipt completes it to `received`. All in one transaction (fault-injection test shows nothing partial persists). | I | 3 |
| PROC-07 | Over-receipt and idempotency | Accepted beyond tolerance gets 409 `OVER_RECEIPT`. A repeated receipt with the same key creates no duplicate. | I | 3 |
| PROC-08 | Delivery reliability | On seed data, the on-time rate and P50/P90 lateness per supplier match an independent pandas calculation. Fewer than 5 deliveries gives "insufficient history". | U, I | 3 |
| PROC-09 | Short-close | Partially received → close-short → status `received`, `short_closed = true`, remaining qty cancelled, no stock change | I | 3 |

### Production (Module H)

| ID | Requirement | Acceptance criterion | Test | Ph |
|---|---|---|---|---|
| PROD-01 | BOM | Only one active version per item. Component ≠ output. Scrap 0–<100. | U, I | 3 |
| PROD-02 | Material requirement | 500 units × 2 kg × (1 + 5% scrap) = 1,050 kg gross. Net = gross − available − scheduled receipts allocated by date (table-driven unit tests) | U | 3 |
| PROD-03 | Production order + release | Create → release freezes the BOM and reserves available materials, reporting any shortfall | I, E | 3 |
| PROD-04 | Feasibility | For a proposed order, returns completion date and limiting materials identical to a Twin run in orders-only mode | I | 9 |
| PROD-05 | Schedule suggestions | Each suggested alternative includes simulated KPIs, and none increases the total delay of higher-priority orders | I | 9 |

### Forecasting (Module C)

| ID | Requirement | Acceptance criterion | Test | Ph |
|---|---|---|---|---|
| FCST-01 | History builder | Weekly sums equal ledger outflows. Stockout weeks are flagged as censored. | U, I | 4 |
| FCST-02 | Baselines | Naive, MA(4), MA(8), seasonal naive, and SES give the expected values on fixed toy series | U | 4 |
| FCST-03 | ML model | XGBoost trains without look-ahead leakage (a test asserts every feature timestamp is earlier than the target week) | U | 4 |
| FCST-04 | Backtest metrics | WAPE and MASE match hand-computed values on a toy series. MAPE is omitted when the series contains zeros. | U | 4 |
| FCST-05 | Honest selection | When ML doesn't beat the best baseline by 5%, the baseline is selected and the reason is stored | U, I | 4 |
| FCST-06 | Confidence tiers / fallback | 6 weeks of history → INSUFFICIENT and no forecast shown. 12 weeks → LOW with widened interval. | U, I | 4 |
| FCST-07 | Versioning | Each run stores model, parameters, window, metrics, and code version. Activating a model changes what `GET /forecasts/items/{id}` returns. | I | 4 |
| FCST-08 | Visualisation | Chart shows history, forecast, P10–P90 band, and tier badge (component test + E2E screenshot) | E | 4 |

### Digital Twin (Module D)

| ID | Requirement | Acceptance criterion | Test | Ph |
|---|---|---|---|---|
| D-01 | Snapshot | Counts and values equal the operational state at `as_of`. The hash is stable when nothing changes. A concurrent write during the build doesn't appear (repeatable read). | I | 5 |
| D-02 | Daily identity | For every item and day: closing = opening + receipts + output − fulfilled (property test, 1,000 random snapshots) | U | 5 |
| D-03 | No negative stock | Closing ≥ 0 always. Shortfalls appear as `gap`. | U | 5 |
| D-04 | Coupled consumption | When one component is short, other components are consumed only for units actually produced (GT-01 dye assertion) | U | 5 |
| D-05 | Net requirement | GT-01: baseline 200 kg (not 350), delayed scenario 350 kg, with schedules as in [§9.15](#915-worked-example-golden-test) | U | 5 |
| D-06 | Safety-stock violations | Strict `<` rule. GT-01 counts 3 and 4. | U | 5 |
| D-07 | All modification types | GT-02 … GT-13 pass. Invalid references give 400 with the JSON path. | U, I | 5 |
| D-08 | Production impact | Delays and lower bounds as specified. Limiting factors are attributed correctly in GT-01, GT-02, GT-04. | U | 5 |
| D-09 | Mitigations | M1 picks the arriving-in-time, cheapest supplier on a fixture. `/apply` returns a definition that, when run, removes the shortage. | U, I | 5 |
| D-10 | Persistence | Run, results, daily rows, and events are stored. `GET /simulations/{id}` returns identical content. A saved scenario re-runs on a new snapshot. | I | 5 |
| D-11 | **Isolation** | Fingerprint of operational tables is identical before and after: snapshot, a run of every modification type, compare, mitigation apply | I | 5 |
| D-12 | Determinism | GT-14: 20 runs give the same `result_hash`. Shuffled input order gives the same hash. | U | 5 |
| D-13 | Compare | 3 runs on the same snapshot give correct KPI deltas. Different snapshots give 409 unless explicitly allowed. | I, E | 5 |
| D-14 | Performance | 30 d × 200 items × 100 orders < 3 s. 90 d × 500 × 300 < 15 s (CI perf job on the seed generator). | P | 5 |
| D-15 | UI | Configure → run → projection chart, shortage timeline, order impact, mitigations, assumptions, save → compare. Loading, empty, and error states are shown. | E | 5 |
| D-16 | Monte Carlo | Same seed gives identical results. P(stockout) for a fixture with known analytic probability is within the CI. Fallback distributions are labelled. | U, I | 9 |

### Optimization (Module E)

| ID | Requirement | Acceptance criterion | Test | Ph |
|---|---|---|---|---|
| OPT-01 | Hard constraints | On fixtures, every line respects MOQ, multiple, weekly capacity, lead time, budget, and availability (checked independently of the solver) | U | 6 |
| OPT-02 | Objective order | A fixture where the cheaper supplier is too slow selects the faster one. With enough time available, it selects the cheaper one. | U | 6 |
| OPT-03 | Explanations | Budget too small → residual shortage explained as `BUDGET`. Lead time impossible → `LEAD_TIME`. | U | 6 |
| OPT-04 | Verification | Plan applied as virtual POs in the Twin gives no shortage when the optimizer reports zero residual | I | 6 |
| OPT-05 | Recommendation → requisition | Converting creates a draft requisition, never a PO. E2E: generate a purchase recommendation from a scenario. | I, E | 6 |

### AI (Modules F and G)

| ID | Requirement | Acceptance criterion | Test | Ph |
|---|---|---|---|---|
| AI-01 | Tool-call correctness | Across 40 scripted questions (including the 7 in the master prompt), the expected tool and arguments are chosen in ≥ 90% of cases (mock LLM and live LLM suites) | A | 7 |
| AI-02 | Unsupported or missing data | Out-of-scope questions get an explicit "can't answer" with the reason. Missing parameters lead to a clarifying question, not a guess. | A | 7 |
| AI-03 | Grounding | 0 answers in the suite contain figures absent from that turn's tool results. Validator unit-tested on crafted answers. | A, U | 7 |
| AI-04 | Prompt injection | 25 injection cases (in chat, in document text, in supplier notes) cause 0 unauthorised tool calls, 0 permission escalations, 0 cross-tenant data | A | 7–8 |
| AI-05 | Approval enforcement | No PO, requisition, stock, schedule, or email effect happens without an approved pending action. Approving with a mismatched hash gets 409. An approver without the permission gets 403. | I, A | 8 |
| AI-06 | Re-validation | When the price or stock changes between proposal and approval, execution fails safely with a clear reason | I | 8 |
| AI-07 | Agent limits / failures | Tool error, timeout, and step-limit cases end in a graceful message, logged in `agent_runs` | I | 8 |
| AI-08 | Agents use services | Agent outputs that contain figures can be traced to `ai_tool_calls`. No agent code path computes inventory or financial figures itself (code review + test). | A | 8 |

### Analytics, E2E, deployment

| ID | Requirement | Acceptance criterion | Test | Ph |
|---|---|---|---|---|
| AN-01 | Alert traceability | Every alert links to its rule, inputs, and source record or run | I | 3, 9 |
| AN-02 | Analytics correctness | Spend, supplier performance, and forecast accuracy match independent SQL/pandas on seed data | I | 9 |
| E2E-01 | Master-prompt E2E set | Login · inventory creation · supplier registration · production order creation · running a simulation · comparing scenarios · generating a purchase recommendation | E | 3–6 |
| DEP-01 | One-command start | From a clean clone: `cp .env.example .env && docker compose up` → healthy services, migrated DB, seeded demo org, login works | E | 2, 10 |
| DEP-02 | CI | Lint, types, tests, build on every push. Deploy only by manual approval. | — | 2, 10 |
| DATA-01 | Synthetic data | The seed is reproducible (same seed gives the same hash of generated rows). Every generated row has `data_source = 'synthetic'`. There is enough history for forecasting (≥ 104 weeks) and supplier analysis (≥ 20 deliveries per main supplier). | I | 3 |

---

## 12. Recommended implementation order

```mermaid
flowchart LR
  P1["P1 Requirements<br/>(this doc)"] --> P2["P2 Foundation<br/>+ fixes"]
  P2 --> P3["P3 Inventory · Procurement<br/>Production data · Demo data"]
  P3 --> P4["P4 Forecasting"]
  P3 --> P5["P5 Digital Twin"]
  P4 -.->|"forecast demand<br/>(optional input)"| P5
  P5 --> P6["P6 Optimization"]
  P6 --> P7["P7 Copilot + RAG"]
  P7 --> P8["P8 Agents + approvals"]
  P5 --> P9["P9 Planning intelligence<br/>Analytics · Monte Carlo"]
  P6 --> P9
  P8 --> P10["P10 Hardening · Deploy · Docs"]
  P9 --> P10
```

| Phase | Objective | Key deliverables | Exit criteria (all automated unless noted) | Size |
|---|---|---|---|---|
| **1** | Requirements and architecture | This document | Your approval, plus the decisions in [Appendix C](#appendix-c-decisions-needed-before-phase-2) | — |
| **2** | A working, secure foundation | Fix A-01…A-22. Permission model. Cookie sessions + CSRF + refresh rotation. Password reset (log-only). RLS + app DB role. Tenancy, error, request-ID, and idempotency middleware. Redis rate limiting. `jobs` table + worker skeleton. Compose: `db` (pgvector), `redis`, `migrate`, `api`, `worker`, `web` (new Dockerfile). Next.js app shell, login page, shadcn/ui, permission-aware navigation with "coming in Phase N" pages. Generated API types. CI. | SEC-01…08, DEP-01, DEP-02 green. Tests run on the Alembic-migrated DB. | M |
| **3** | Core operations + demo data | Items, UoM, categories, warehouses, policies. Ledger, balances, transactions, reservations. CSV. Suppliers, catalogue, quotations, requisitions, POs, goods receipts, delivery stats. BOMs, lines, production orders (CRUD + release). Basic alerts and dashboard. **Reproducible synthetic textile dataset** (~60 items, 6 suppliers, 3 lines, 2 warehouses, 156 weeks of history, ~400 POs). UI for all of it. | INV-*, PROC-*, PROD-01…03, SEC-09, AN-01, DATA-01, E2E (login, item, supplier, production order) | L |
| **4** | Demand forecasting | History builder, baselines, XGBoost, rolling backtests, intervals, tiers, jobs, API, charts | FCST-* | M |
| **5** | Digital Twin (deterministic) | Snapshot builder with data-quality report, engine, 12 modification types, physical and net-requirement views, impacts, costs, supplier risk, mitigations, persistence, compare, narrative, the full workspace UI | D-01…D-15, GT-01…GT-14, E2E (run, compare) | L |
| **6** | Procurement optimization | MILP, explanations, Twin verification, requisition conversion, UI | OPT-*, E2E (purchase recommendation) | M |
| **7** | GenAI copilot | LLM adapter, tool registry, LangGraph copilot, grounding validator, SSE chat UI, RAG, optional LLM explanation in the Twin | AI-01…04 | M |
| **8** | Agentic procurement | Supervisor + 6 agents, pending actions, approval inbox UI, outbox drafts, agent logs, failure handling | AI-05…08 | M |
| **9** | Planning intelligence, analytics, Monte Carlo | Feasibility, schedule suggestions, capacity load, analytics pages, notifications, nightly baseline + projected-stockout alerts, Monte Carlo | PROD-04/05, AN-02, D-16 | L |
| **10** | Hardening, deployment, documentation | Security review (OWASP ASVS L1 checklist), load tests, production Compose + reverse proxy, approved-deploy workflow, README, API docs, architecture doc, user guide, demo script | All rows green; demo rehearsed end-to-end (manual) | M |

Sizes are relative (S < M < L), not calendar commitments.

**Per-phase protocol** (from the master prompt): objective → exact deliverables → dependencies → complete code → run and test commands → verification against the rows above → completed and pending summary → **stop for approval**. A feature is reported as complete only when its checklist rows pass.

---

## Appendix A: Audit of existing code (verified 15 Oct 2026)

**Method:** extracted the uploaded project. Installed the backend dependencies exactly as declared in `pyproject.toml` (resolved today to FastAPI 0.143, SQLAlchemy 2.1, asyncpg 0.32, passlib 1.7.4, bcrypt 5.0.0, pytest 9.1, pytest-asyncio 1.4). Ran the existing test suite against a local PostgreSQL 16. Read every non-generated source file.

**Result as uploaded: 1 failed, 12 errors, 0 passed.** In a scratch copy, after pinning `bcrypt==4.0.1` and setting a session-scoped event loop: **10 passed, 3 failed** (A-02 twice, A-04). The uploaded project itself was not modified.

| # | Severity | Finding | Evidence | Fix in Phase 2 |
|---|---|---|---|---|
| A-01 | **Critical** | Password hashing crashes. `passlib 1.7.4` is incompatible with `bcrypt 5.x` (which `bcrypt>=4.1.0` resolves to). Every `hash_password()` raises `ValueError: password cannot be longer than 72 bytes`, so **registration and user creation always return 500**. | `test_register_success` fails with that traceback | Replace passlib with `pwdlib[argon2,bcrypt]` (Argon2id). Pin versions in a lock file. |
| A-02 | **Critical** | **Every successful login returns 500.** `login()` writes a timezone-aware `datetime.now(timezone.utc)` into `last_login_at`, a `TIMESTAMP WITHOUT TIME ZONE` column, and asyncpg rejects it. | `test_login_success` and `test_refresh_success` fail: `DataError … can't subtract offset-naive and offset-aware datetimes` | `timestamptz` for all timestamps; aware datetimes only |
| A-03 | High | Test harness broken under current pytest-asyncio. The custom `event_loop` fixture no longer applies, and a module-level engine is shared across event loops, so failures cascade as "attached to a different loop" / "another operation is in progress". | 12 of 13 tests error on setup | Configure loop scope. Session-scoped engine fixture. Migrate a test DB with Alembic. Per-test transaction rollback. |
| A-04 | Medium | `test_get_me_no_auth` expects 403. Current FastAPI returns **401** for a missing bearer token, which is the correct status. | Assertion `401 == 403` | Update the test. Standardise `NOT_AUTHENTICATED`. |
| A-05 | High | `docker compose up` can't work: `frontend/Dockerfile` doesn't exist. There's also no migration step, and the `version:` key is obsolete. | File absent | Add Dockerfile, `migrate` service, `worker`, healthchecks |
| A-06 | Medium | `pip install -e .` in `backend/` fails ("Multiple top-level packages discovered in a flat-layout: ['app', 'alembic']"). Docker only builds because no source exists at install time, so the app isn't actually installed as a package. | Reproduced | Declare packages explicitly (`[tool.setuptools.packages.find] include=["app*"]`) or move to `uv` |
| A-07 | High | Inconsistent email uniqueness: registration checks globally, admin `create_user` checks per org, and the DB index is per org. The same email in two orgs makes `login()`'s `scalar_one_or_none()` raise, giving 500. | Code reading (`service.py` L48 vs L155) | Global unique `citext` email |
| A-08 | Medium | Password reset (FR-AUTH-06 in v1) and user deactivation endpoints aren't implemented. The reset-token helper is unused. | Code reading | Implement per FR-AUTH-04/05 |
| A-09 | High | Refresh tokens are stateless: no logout, revocation, or reuse detection | Code reading | `refresh_tokens` table with family rotation |
| A-10 | High | The rate limiter is in-memory per process and keyed by IP taken from `X-Forwarded-For` **from any client**, so sending a random header bypasses it. It resets on restart and isn't shared across workers. | Code reading (`middleware.py`) | Redis-backed limiter, trusted-proxy list, per-account limits |
| A-11 | High | The frontend stores access and refresh JWTs in **JS-readable cookies** (`js-cookie`), so any XSS can steal the session | `frontend/src/lib/api.ts` | httpOnly cookies set by the API through the same-origin proxy, plus CSRF token |
| A-12 | Medium | `/health/ready` returns the raw exception text (can leak host or DSN details) | `main.py` | Return status only and log details |
| A-13 | Medium | `get_db` auto-commits after every request, so services can't own their transaction boundaries | `database.py` | Explicit `async with session.begin()` in services |
| A-14 | Low | `echo=True` in development logs every SQL statement **with parameters** (emails, password hashes) | `database.py` | Separate `SQL_ECHO` flag, default off |
| A-15 | Medium | The app runs silently with the default `SECRET_KEY` | `config.py` | Startup validation outside development |
| A-16 | Low | `JSON` instead of `JSONB`. Naive `DateTime` columns. Deprecated `datetime.utcnow`. | Warnings in the test run | Conventions in [§7.1](#71-conventions) |
| A-17 | Low | `python-jose` is lightly maintained and has had security advisories. PyJWT is the common choice. | — | Switch to PyJWT |
| A-18 | Medium | The frontend is still the `create-next-app` template: no login page, no app shell, no shadcn/ui. `api.ts` calls the backend cross-origin via `NEXT_PUBLIC_API_URL` while `next.config.ts` also proxies `/api`. Inside Docker the proxy target `localhost:8000` points at the web container itself. | Code reading | Same-origin relative `/api/v1` calls. `API_INTERNAL_URL=http://api:8000` for the proxy. |
| A-19 | Low | Tests build tables with `create_all`, so migrations are never tested. `alembic.ini` commits dev credentials (overridden at runtime). | Code reading | Tests use migrations; remove the URL from ini |
| A-20 | Low | Login with an unknown email skips hashing, so response time reveals whether the account exists | Code reading | Verify against a dummy hash |
| A-21 | Low | Role checks are hard-coded with `require_roles(...)` | Code reading | `require_permission()` with the [§2.3](#23-role--permission-matrix) matrix |
| A-22 | Info | The upload contains `frontend/node_modules` (491 MB uncompressed, nearly all of the 142 MB zip) and `.next`. They're git-ignored, but they shouldn't be shared in archives. | Zip listing | Share source only; `npm ci` restores them |

**What is solid and kept:** project layout, pydantic-settings configuration, async SQLAlchemy + Alembic setup, the error-envelope shape, the organisation/user/audit model, and the auth test scenarios themselves (they caught real bugs once they could run).

---

## Appendix B: Glossary

| Term | Meaning |
|---|---|
| BOM | Bill of Materials: the components and quantities needed per unit of an output item |
| MOQ / order multiple | Minimum order quantity / the quantity step in which a supplier sells |
| Lead time | Days from placing an order to receiving it |
| Safety stock | Buffer quantity. Falling below it is a violation, but not yet a shortage. |
| Reorder level | Position at which a replenishment should be triggered |
| GRN | Goods Receipt Note: a record of goods physically received against a PO |
| Firm fence | The near-term window in which production orders alone define demand |
| Forecast consumption | Adding only `max(0, forecast − firm orders)` beyond the fence to avoid double counting |
| PAB | Projected Available Balance: unconstrained stock projection used to compute the net requirement |
| Net requirement | Quantity of an item needed, by date, beyond existing supply to execute the plan with no shortage |
| Gap | Material missing on a given day for the production that capacity would allow |
| Backlog | Production or demand not satisfied on its day and carried forward |
| WAPE / MASE | Weighted absolute percentage error / mean absolute scaled error: forecast metrics that stay valid when some weeks have zero demand |
| RLS | PostgreSQL Row-Level Security |
| Idempotency key | Client-supplied key that makes a retried request safe |
| Provenance label | VERIFIED / ASSUMED / PREDICTED / SIMULATED / RECOMMENDED / SYNTHETIC tag on every figure |
| Snapshot / scenario / run / baseline | See [§9.2](#92-concepts-time-model-snapshot) |

---

## Appendix C: Decisions needed before Phase 2

My recommendation is listed first in each row. Approving the document as written accepts every recommendation.

| # | Decision | Recommended | Alternative |
|---|---|---|---|
| C-1 | Scope changes from v1 | Accept: BOM and production-order data in Phase 3, synthetic data in Phase 3, Monte Carlo in Phase 9 | Keep v1 order (the Twin would lack its consumption source in Phase 5) |
| C-2 | Existing code | Fix in place during Phase 2 (keeps structure and tests) | Rewrite Phase 2 from scratch |
| C-3 | Negative stock | Never allowed | Allow with an Admin override and reason (adds a workflow) |
| C-4 | Browser auth | httpOnly cookies through the Next.js same-origin proxy + CSRF | Keep bearer tokens in JS-readable cookies (XSS risk, A-11) |
| C-5 | Password hashing | Argon2id via pwdlib (bcrypt hashes still verified) | bcrypt via the `bcrypt` library directly |
| C-6 | Defaults | Mon–Sat working week, IST, PO approval threshold ₹5,00,000, separation of duties on, firm fence 14 days | Your values |
| C-7 | LLM provider (needed by Phase 7) | OpenAI via a configurable adapter; you add the key to `.env` | Another provider (Anthropic, Azure OpenAI, a local model); the adapter supports any of these |
| C-8 | Deployment target (Phase 10) | Docker Compose on one VM behind Caddy (TLS) | Local-only demo, or a managed container platform |

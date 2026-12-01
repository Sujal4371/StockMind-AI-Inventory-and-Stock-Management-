# StockMind AI

Inventory, procurement and Digital Twin planning for textile and other inventory-heavy manufacturers.
**Monitor → Predict → Simulate → Optimize → Recommend → Approve → Execute.**

| | |
|---|---|
| Status | **Phase 4 complete** (Demand forecasting & multi-model evaluation). |
| Requirements & architecture | [`docs/phase1_requirements_architecture.md`](docs/phase1_requirements_architecture.md) |
| Phase 2 report | [`docs/phase2_report.md`](docs/phase2_report.md) |
| Phase 3 report | [`docs/phase3_report.md`](docs/phase3_report.md) |
| Phase 4 report | [`docs/phase4_report.md`](docs/phase4_report.md) |

## What works today

- **Demand Forecasting (Module C)**: Weekly Monday-anchored demand history aggregated directly from ledger outflows (`sales` issues & `production_consumption`), with stockout periods detected and flagged as censored.
- **Pure ML & Baseline Engines**: Global recursive multi-step XGBoost pipeline with leak-free temporal features (lags, rolling means/stds, festival season indicators, item attributes) alongside classical baselines (Naive, MA4, MA8, Seasonal Naive, Simple Exponential Smoothing).
- **Honest Model Selection & Backtesting**: Multi-origin rolling backtests (≥4 origins). XGBoost is selected only if it beats the best baseline by ≥5% relative WAPE; otherwise, the winning baseline is pinned.
- **Confidence Tiers & Uncertainty Quantification**: Automated confidence assignment (`HIGH`, `MEDIUM`, `LOW`, `INSUFFICIENT`) based on history length and backtest accuracy, producing empirical P10–P90 prediction intervals.
- **Background Training & Model Activation**: Transactional background training worker (`forecast_train`), versioned model metadata, and model activation API (`POST /forecasts/items/{id}/activate`) with comprehensive audit trail.
- **Interactive UI**: High-fidelity Next.js 16 interface with Recharts time series visualization, shaded P10–P90 uncertainty envelopes, stockout alert markers, and model evaluation leaderboard.
- **Items & Units**: Raw materials, semi-finished goods, finished goods, consumables. SKU unique per organization. Up to 3 category levels. Global and tenant units, per-item conversions. Base unit is permanently locked once transactions exist.
- **Warehouses & Policies**: Min, max, reorder level, and safety stock policies per item and warehouse.
- **Append-Only Ledger & Balances**: `stock_transactions` table with DB append-only trigger; `inventory_balances` with `CHECK (on_hand >= 0)`. Deadlock-free sorted `FOR UPDATE` locking with serialization retries. Movement types: opening balance, issue (including sales reference), transfer (paired out/in), adjustment in/out, scrap, production consumption, production output, and reversals.
- **Reservations**: Released production orders reserve available inventory (`available = on_hand - reserved`). Other issues cannot consume reserved stock.
- **CSV Data Exchange**: Safe CSV import with dry run, all-or-nothing transactions, 2 MB / 5,000 rows limits. Exports for items, balances, and movements with formula injection neutralization (`=`, `+`, `-`, `@`).
- **Inventory Dashboard**: Live KPIs, balance status categorization (`OK`, `LOW`, `BELOW_SAFETY`, `OUT`, `EMPTY`).
- **Alerts Lifecycle**: Automated `LOW_STOCK`, `BELOW_SAFETY`, and `PO_OVERDUE` alerts with evidence and deduplication keys, auto-resolving when conditions clear. User acknowledgement and dismissal (audited).
- **Suppliers & Reliability**: GSTIN validation, catalogue entries (price, MOQ, multiple, lead time), price history. Delivery reliability metrics (on-time rate, P50/P90 lateness calculated across historical deliveries).
- **Quotations**: Recorded in supplier units and compared per base unit. Accept (with catalogue update option), reject, expiry tracking.
- **Requisitions**: Full lifecycle: draft → submitted → approved/rejected → converted (generating draft POs per supplier) or cancelled. Separation of duties enforced.
- **Purchase Orders**: Full lifecycle: draft → pending_approval → approved → ordered → partially_received → received. Configurable approval threshold (₹5,00,000 default) requiring high-value approval and forbidding self-approval. Expected date revisions and close-short capability.
- **Goods Receipts**: Full and partial receipts with accepted/rejected breakdown and rejection reason. Over-receipt tolerance checking, back-dated receipt support, supplier delivery performance records.
- **Production**: Lines with daily capacity, working days, and line-specific holidays. Versioned BOMs with scrap percentage. Production orders (draft → planned → released → in_progress → completed/cancelled), top-up reservations, and gross/net material requirements calculation.
- **Platform & Security**: Forced Row-Level Security (RLS) on all tenant tables, non-owner `stockmind_app` database execution, Argon2id auth, rate limiting, request tracing, append-only audit log, shared business clock (`app/core/clock.py`), `/users/directory` endpoint for user display without exposing emails.

## Demo data

StockMind includes a synthetic dataset generator simulating 156 weeks of realistic textile manufacturing history for *Shree Ganesh Textiles (Demo)* (60 items, 6 suppliers, 21 products with BOMs, 3 lines, 2 warehouses, ~370 POs).

### Demo users

All demo accounts belong to the domain `@stockmind-demo.example.com`:

| Email | Role | Function |
|---|---|---|
| `admin@stockmind-demo.example.com` | `admin` | Organization administrator |
| `owner@stockmind-demo.example.com` | `business_owner` | High-value PO approvals and executive overview |
| `buyer@stockmind-demo.example.com` | `procurement_manager` | Requisitions, quotes, and purchase orders |
| `purchase.head@stockmind-demo.example.com` | `procurement_manager` | PO approval and supplier management |
| `stores@stockmind-demo.example.com` | `inventory_manager` | Stock movements, warehouse balances, goods receipts |
| `production@stockmind-demo.example.com` | `production_manager` | Lines, BOMs, and manufacturing orders |

Set `DEMO_USER_PASSWORD=<your-password>` in `.env` to assign a known password; otherwise, a secure random password will be generated and printed to stdout. Set `SEED_DEMO_ON_INIT=true` in `.env` to have Docker Compose seed the demo organization automatically during first initialization.

### Seeding & Resetting

To generate or re-seed the demo dataset:

```bash
# Note: The API must be stopped before dropping/re-creating the database.
# End date must be before today:
python -m app.cli seed-demo --seed 42 --weeks 156 --end-date 2026-10-21
```

To reset the database cleanly from scratch:

```bash
# Drop and recreate stockmind database, run migrations, and re-seed:
python -m app.cli db-init
DEMO_USER_PASSWORD="YourPassword123!" python -m app.cli seed-demo
```

### Background Cron Jobs

Beside the maintenance cleanup job (`cleanup-expired-tokens`), run the alert check daily via cron:

```bash
# Daily cron for overdue purchase order alert generation:
0 6 * * * python -m app.cli enqueue-alert-checks
```

## Quick start (Docker)

Requires Docker with Compose v2.

```bash
cp .env.example .env
# Edit .env and replace the three CHANGE_ME values, e.g. with:
#   python -c "import secrets; print(secrets.token_urlsafe(48))"
# Use URL-safe characters only (letters, digits, - and _): the passwords go into database URLs.
docker compose up --build
```

Open <http://localhost:3000> and choose **Create an organisation** or log in with demo credentials. API docs: <http://localhost:3000/api/docs>.

What starts:

| Service | Purpose |
|---|---|
| `edge` | Caddy. The only published port. Replaces any client-sent `X-Forwarded-For` so client IPs can't be spoofed. |
| `web` | Next.js (standalone). Serves the UI and proxies `/api/*` to the API. |
| `api` | FastAPI on the non-owner `stockmind_app` role. |
| `worker` | Background jobs. |
| `migrate` | One-shot: creates or refreshes the app role, runs Alembic migrations, seeds demo if configured. |
| `db` | PostgreSQL 16 with pgvector (used from Phase 7). |
| `redis` | Rate limits and cache. |

Reset everything (deletes data): `docker compose down -v`.

Hot reload: `docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build` (also publishes db 5432, redis 6379, api 8000).

## Running natively (without Docker)

Needs Python 3.12+, Node 22, PostgreSQL 16 and Redis 7. The database owner role needs `CREATEROLE`, so it can create the app role.

```bash
# Backend
cd backend
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp ../.env.example .env    # then set DATABASE_URL, DATABASE_MIGRATION_URL, REDIS_URL
python -m app.cli db-init                                # app role + migrations
python -m app.cli seed-demo                              # optional: seed demo tenant
uvicorn app.main:app --reload --port 8000 --no-proxy-headers --timeout-keep-alive 75
python -m app.worker                                     # in a second terminal

# Frontend
cd frontend
npm ci
npm run dev                                              # http://localhost:3000, proxies /api to :8000
```

## Tests

```bash
# Backend: creates and migrates its own database (stockmind_test) and uses Redis DB 15.
cd backend && python -m pytest --cov=app --cov-report=term-missing:skip-covered --cov-fail-under=85
#   TEST_PG_OWNER_URL=postgresql://<owner>:<password>@localhost:5432   (default: stockmind/stockmind_dev_pass)

# Frontend
cd frontend && npm run lint && npm run typecheck && npm run build

# End-to-end (needs the stack running on :3000)
cd frontend && npx playwright install chromium && npm run test:e2e
```

Each E2E test signs up a new organisation, and all of them come from one IP. Start the API with `RATE_LIMIT_AUTH_PER_MINUTE=120 RATE_LIMIT_REFRESH_PER_MINUTE=240` for E2E runs.

CI (`.github/workflows/ci.yml`) runs all of the above, plus checks that the generated API types match the backend and audits dependencies.

## Keeping the API contract in sync

```bash
cd backend && python -m app.cli export-openapi -o ../frontend/openapi.json
cd ../frontend && npm run gen:api       # regenerates src/lib/api/schema.d.ts
```

## Repository layout

```
backend/            FastAPI app, Alembic migrations, tests
  app/core/         config-independent infrastructure: errors, security, permissions, rate limits, clock, idempotency
  app/auth/         organisations, users (/users/directory), sessions, settings
  app/platform/     audit log, background jobs, outbox, document sequences
  app/inventory/    items, units, categories, warehouses, policies, ledger, balances, CSV import/export
  app/alerts/       LOW_STOCK, BELOW_SAFETY, PO_OVERDUE rules, evidence, overdue job
  app/procurement/  suppliers, catalogue, price history, reliability, quotations, requisitions, POs, goods receipts
  app/production/   lines, holidays, BOMs, production orders, reservations, requirements
  app/seed/         synthetic textile dataset (catalog, textile_demo, fingerprint)
  app/engines/      (Phase 4+) pure computation: forecasting, Digital Twin, optimizer
frontend/           Next.js 16 app (App Router), Tailwind v4, Radix primitives, TanStack Query
  e2e/              Playwright tests (foundation.spec.ts, operations.spec.ts)
deploy/Caddyfile    edge proxy
docs/               Phase 1 specification, phase reports
```


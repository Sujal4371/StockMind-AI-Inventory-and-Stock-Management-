# Phase 2 report: secure foundation

| | |
|---|---|
| Date | 15 Oct 2026 (built) · 16 Oct 2026 (re-verified on a fresh machine) |
| Scope | Phase 1 v2.1 §12, row "Phase 2", plus every finding in Phase 1 Appendix A |
| Result | All Phase 2 exit criteria met **except** `docker compose up` itself, which couldn't be run in the build environment (container registries are blocked there). Every service was run natively with the same commands and settings, and the full test suite passed through it. Please run `docker compose up --build` once on your machine. |

## 1. Objective

Turn the partially working scaffold into a foundation every later phase can build on safely: working authentication, tenant isolation enforced by the database, permissions, auditing, operational plumbing, a real UI shell, containers, and CI.

## 2. Deliverables

**Backend** (`backend/`)

- Rewritten auth: Argon2id (pwdlib; legacy bcrypt verified and upgraded on login), PyJWT access tokens (15 min), opaque refresh tokens stored hashed with family rotation and reuse detection, logout, password reset (single-use, 30 min, log-only delivery), timing-safe login.
- Session modes: browser = httpOnly cookies + CSRF double-submit; API clients = `token_delivery: "body"` with bearer tokens.
- Permission model: 37 permissions, role matrix from Phase 1 §2.3, `require_permission()` dependency.
- Users API: list/search, create (supports `Idempotency-Key`), update role or name (optimistic `version`), deactivate/reactivate (revokes sessions), last-admin and self-deactivation guards.
- Organisation settings API (`/settings`) with validation and optimistic concurrency.
- Audit log API (`/audit-logs`). The table is append-only (trigger, plus no UPDATE/DELETE grant for the app role).
- Tenant isolation: `org_id` everywhere, composite FKs, **Row-Level Security** (`FORCE`d) via `app_current_org()`, API connecting as non-owner `stockmind_app` (checked: not superuser, no BYPASSRLS).
- Redis rate limiting (per IP, per account, per user), trusted-proxy IP resolution, request IDs, JSON logs, security headers, consistent error envelope, readiness without error leakage, production config guard.
- Idempotency-key infrastructure (claimed in the same transaction as the work).
- Background jobs on Postgres (`SKIP LOCKED`, retries with backoff, stale-lock reclaim), worker process, maintenance cleanup jobs.
- New baseline migration `0001_foundation`, `python -m app.cli db-init`, OpenAPI export.

**Frontend** (`frontend/`)

- App shell with permission-aware navigation (10 sections; later-phase sections show what's coming, never sample data), responsive drawer on mobile, user menu.
- Sign in, create organisation, forgot/reset password.
- Settings: organisation policies, users (add, role, deactivate), audit log with before/after diff.
- Same-origin API client: CSRF header, single-flight token refresh, typed errors. Types generated from OpenAPI.
- Route guard (`src/proxy.ts`, Next 16's renamed middleware).
- Visual identity: indigo-dye primary, greige neutrals, madder and turmeric accents, IBM Plex Sans (self-hosted), selvedge-stripe signature.

**Infrastructure**

- `backend/Dockerfile` (runtime + dev targets, non-root), `frontend/Dockerfile` (standalone, non-root), `deploy/Caddyfile`.
- `docker-compose.yml`: db, redis, migrate, api, worker, web, edge. Only `edge` is published. `docker-compose.dev.yml` adds hot reload and host ports.
- `.github/workflows/ci.yml`: lint, tests with ≥ 85% coverage gate, OpenAPI drift check, type-generation drift check, build, bundle secret scan, `pip-audit` and `npm audit`, Playwright E2E.
- `README.md`, `.env.example`, `.dockerignore` files.

## 3. How to run and test

See `README.md`. Short version:

```bash
cp .env.example .env            # set SECRET_KEY, POSTGRES_PASSWORD, APP_DB_PASSWORD
docker compose up --build       # http://localhost:3000
cd backend && python -m pytest --cov=app
cd frontend && npm run lint && npm run typecheck && npm run build && npm run test:e2e
```

## 4. Verification against Phase 2 exit criteria

Environment: PostgreSQL 16.15, Redis 7, Python 3.13 and 3.12 (the Docker image's version), Node 22, Chromium.

| ID | Criterion | Result | Evidence |
|---|---|---|---|
| SEC-01 | Register → login → me → refresh rotates → reused refresh revokes family → logout | **Pass** | `test_auth.py` (15 tests), E2E: register/sign out/sign in, httpOnly cookie assertions, transparent refresh after the access cookie is removed |
| SEC-02 | Other tenants' IDs return 404; RLS returns 0 rows without context | **Pass** | `test_access_control.py`: API 404s, forged org claim rejected, RLS read/write isolation as the app role |
| SEC-03 | Each permission enforced per role | **Pass** (Phase 2 endpoints) | 4 roles × 4 protected endpoints; `/auth/me` permissions equal the matrix |
| SEC-04 | Argon2id, bcrypt upgrade, password policy, login timing ±25% | **Pass** | `test_security.py`, `test_auth.py::test_login_timing…` (median unknown/known ratio within 0.75–1.33) |
| SEC-05 | 11th login per IP → 429 + Retry-After; spoofed XFF ignored | **Pass** | `test_platform.py` (per IP, per account, per user, spoofing, trusted proxy, fail-open). Edge chain verified with Caddy 2.8.4: a spoofed `X-Forwarded-For: 9.9.9.9` reached the API as the real client IP |
| SEC-06 | Cookie mutation without CSRF → 403 | **Pass** | `test_platform.py` CSRF tests (settings, refresh, logout) |
| SEC-07 | Audit rows for logins and changes; UPDATE blocked by DB | **Pass** | Audit API test, app-role privilege test, owner trigger test |
| SEC-08 | Refuses production start with default secret; no secrets in bundle | **Pass** | Config unit tests; grep of `.next/static` found nothing |
| DEP-01 | One-command start from a clean clone | **Partly verified** | Compose files validate (`docker compose config`). Every service's exact command was run natively (db-init, API with `--no-proxy-headers`, worker, standalone web, Caddy edge) and E2E passed through it. Images weren't built: Docker Hub and other registries are blocked in the build environment. |
| DEP-02 | CI on every push | **Written, run locally** | Each CI command was run locally. The workflow itself hasn't run on GitHub yet. |

**Numbers (16 Oct re-verification):** backend 86 tests on Python 3.12 and 3.13, 93.4% line coverage (CI gate 85%). E2E 7/7 directly on the web server and 7/7 through the Caddy edge. The new two-tab test passed 20 of 20 repeated runs. `pip-audit`: no known vulnerabilities. `npm audit --omit=dev`: 0 vulnerabilities. Ruff, ESLint and `tsc` are clean. The Alembic migration downgrades and re-upgrades cleanly, and the ORM models match the migrations (autogenerate diff is empty).

## 5. Phase 1 audit findings (Appendix A)

| # | Status | Fix |
|---|---|---|
| A-01 passlib + bcrypt 5 crash | Fixed | pwdlib Argon2id, pinned lock files |
| A-02 login 500 (naive timestamps) | Fixed | `timestamptz` everywhere |
| A-03 broken test harness | Fixed | Session loop scope, migrated test DB, per-test truncate |
| A-04 401 vs 403 | Fixed | 401 `NOT_AUTHENTICATED` |
| A-05 compose couldn't start | Fixed | Frontend Dockerfile, migrate/worker/edge services (see DEP-01) |
| A-06 editable install failed | Fixed | `packages.find include = ["app*"]` |
| A-07 duplicate emails across orgs | Fixed | Globally unique, lowercase-checked email |
| A-08 missing reset/deactivate | Fixed | Both implemented and tested |
| A-09 stateless refresh tokens | Fixed | Rotating hashed tokens, reuse detection, logout |
| A-10 spoofable in-memory rate limiter | Fixed | Redis, trusted proxies, per-account limits, Caddy edge |
| A-11 JS-readable tokens | Fixed | httpOnly cookies + CSRF. Cookie mode never returns tokens in the body. |
| A-12 readiness leaks errors | Fixed | Status-only body |
| A-13 implicit auto-commit | Fixed | Services commit explicitly |
| A-14 SQL echo with parameters | Fixed | `SQL_ECHO` flag, off by default |
| A-15 default secret accepted | Fixed | Production refuses to start |
| A-16 JSON / naive datetimes | Fixed | JSONB, timestamptz |
| A-17 python-jose | Fixed | PyJWT |
| A-18 template frontend | Fixed | New shell and pages, same-origin API |
| A-19 migrations untested | Fixed | Tests run on migrations; downgrade/upgrade and model-drift tests |
| A-20 login timing leak | Fixed | Dummy-hash check |
| A-21 hard-coded role checks | Fixed | `require_permission()` |
| A-22 node_modules in the zip | Advice | Share source only (`.gitignore` already excludes it) |

**New findings during Phase 2 (all fixed):**

- `package-lock.json` was out of sync with `package.json`, so `npm ci` failed (Docker and CI use it). Regenerated.
- Tailwind wasn't wired up: `next.config.ts` had been overwritten without the `@tailwindcss/turbopack` loader. Restored.
- Next.js rewrites forward a client-supplied `X-Forwarded-For` unchanged. Trusting the web container would let clients spoof their IP. Fixed by adding the Caddy edge, which overwrites the header, and trusting only the web container's fixed IP.
- PostgreSQL roles are cluster-wide, so the test suite now uses its own role (`stockmind_app_test`) and never changes the dev role's password.
- `next/font/google` downloads fonts at build time, which breaks offline and CI builds. Fonts are now self-hosted via `@fontsource`.

### Found and fixed during the 16 Oct re-verification

Everything was re-run from scratch on a fresh machine rather than trusting the 15 Oct results. That surfaced two real bugs and three smaller issues.

| # | Problem | How it was found | Fix | Evidence |
|---|---|---|---|---|
| V-1 | **Two open tabs signed the user out.** When the 15-minute access token expired, both tabs refreshed at once with the same cookie. The server read the second refresh as a stolen token, revoked the session, and the failed refresh cleared everyone's cookies. | New E2E test with two tabs: failed 2 of 3 runs, and the API logged `TOKEN_REUSED` | Tabs now take turns refreshing (Web Locks API). A tab whose request was sent before another tab's successful refresh just retries with the new cookies (`frontend/src/lib/api/client.ts`). The server's theft detection is unchanged. | 20/20 runs pass, 0 `TOKEN_REUSED` |
| V-2 | **Random 500s through the Next.js proxy.** uvicorn and Node both drop idle keep-alive connections after 5 s. A request sent on a connection at the moment uvicorn closed it failed with `ECONNRESET`, which the user sees as a 500 (in production too). | Playwright trace: the failing refresh got a 500 from Next.js and never reached the API. Reproduced with an idle-gap sweep: 1 failure in 41 trials (gap 4.997 s). | uvicorn `--timeout-keep-alive 75` (outlives the proxy's 5 s idle sockets). Same principle for the edge: Next.js `KEEP_ALIVE_TIMEOUT=75000`, Caddy upstream `keepalive 30s`. Applied in both Dockerfiles, CI and README. | Same sweep: 0 failures in 82 trials |
| V-3 | Completing a password reset left the user's other reset links valid | Code review | All outstanding links are invalidated on success | New test fails without the fix, passes with it |
| V-4 | Committed `frontend/openapi.json` was stale (a default changed after export), so CI's contract-drift check would have failed | Re-ran the CI drift check | Regenerated spec and TS types | Drift checks pass |
| V-5 | The web container's fixed address (`172.28.0.0/16`) can collide with existing Docker networks ("Pool overlaps") | Compose review | `FRONTEND_SUBNET` and `WEB_IP` are configurable in `.env` (same defaults). The API's trusted proxy address follows `WEB_IP`. | `docker compose config` validated with default and custom subnets |

Also: E2E runs now set higher per-IP sign-in and refresh limits (CI and README). Every test signs up from one IP, so repeated runs tripped the real 10/min and 30/min limits. Those limits are still tested in the backend suite.

**Note for your deployment:** the per-IP sign-in limit (10 per minute) also applies to a whole office behind one internet connection. If many staff sign in at the same minute, raise `RATE_LIMIT_AUTH_PER_MINUTE`. The per-account limit still protects each login.

## 6. Changes to the Phase 1 contracts

Folded into the Phase 1 document (now v2.1):

- `POST /auth/login|register` take `token_delivery` (`cookie` default | `body`). Cookie mode returns **no** tokens in the body, so a script on the page can never read one.
- New error codes: `WEAK_PASSWORD`, `TOKEN_REUSED`, `INVALID_RESET_TOKEN`, `LAST_ADMIN`, `CANNOT_DEACTIVATE_SELF`, `IDEMPOTENCY_IN_PROGRESS`, `IDEMPOTENCY_KEY_REQUIRED`.
- New permission `stock.post.production`, the Production Manager's "consumption/output only" posting right.
- Deployment adds the `edge` service (Caddy). API docs are at `/api/docs` so they're reachable through the proxy.
- `jobs.org_id` may be NULL for system jobs.

## 7. Pending or deliberately deferred

| Item | Where |
|---|---|
| Run `docker compose up --build` once on a machine with registry access | You, now (expected to work; see DEP-01). If it reports "Pool overlaps", set `FRONTEND_SUBNET`/`WEB_IP` in `.env`. |
| First GitHub Actions run | When the repo is pushed |
| Content-Security-Policy for the web app (needs a nonce strategy for Next.js inline scripts). The API already sends a strict CSP. | Phase 10 |
| Breached-password check (currently length + curated deny-list + pattern rules) | Phase 10 |
| Email delivery | Intentionally absent (rule 16). The outbox records `suppressed`. |
| Audit log shows a short user ID for people other than you when the viewer can't list users (Business Owner) | Phase 3 (user directory endpoint) |
| Seed data, items, warehouses, ledger, suppliers, POs, GRNs, BOMs, production orders | Phase 3 |

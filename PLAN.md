# Build plan: secure database platform (2 doors)

One PostgreSQL database, reached through two doors. RBAC is enforced **inside the
database**, so both doors get exactly the same rules even if application code has a bug.

```
 DOOR 1: Web UI (React) ──▶ REST API (FastAPI) ─┐
                                                 ├─▶ Shared core ──▶ PostgreSQL
 DOOR 2: Claude ──▶ MCP server (HTTP + OAuth) ──┘   (validation,      ├ roles and grants   (table RBAC)
                                                     limits, preview,  ├ masked views       (column RBAC)
                                                     confirm, audit)   ├ row-level security (row RBAC)
                                                                       └ audit triggers
 Keycloak: users → groups → roles (login for both doors). Everything runs in Docker Compose.
```

Both doors connect as one service login, `svc_gateway`, which can only switch into the
role of the logged-in user, per transaction:

```sql
BEGIN;
SET LOCAL ROLE app_editor;                         -- from the user's Keycloak group
SELECT set_config('app.user', 'rahul@…', true);    -- who, for row-level security and audit
-- the user's query
COMMIT;                                            -- role and user are gone; nothing leaks to the next request
```

## Roles

| Role | Tables | Columns | Rows | Demo user |
|---|---|---|---|---|
| viewer | read all | email/phone masked, no password_hash | all | priya |
| editor | read all; insert/update orders, order_items, products | masked | all | rahul |
| regional_manager | read all; update orders | masked | own region only | arjun (South) |
| admin | everything | unmasked, still no password_hash | all | meera |

## Phases

- [x] **0. Setup:** Compose skeleton with Postgres 16, `.env`, Makefile, venv, smoke tests
- [x] **1. Postgres and data:** schema migrations, migration runner, seed with regions
- [x] **2. Database RBAC** ⭐: roles, grants, masked views, RLS, audit triggers, `policy.yaml` → SQL grants
- [x] **3. Shared core:** `DatabaseService(user)`, Postgres adapter with pool and per-transaction role, function allowlist, pending writes stored in the DB
- [x] **4. Login:** Keycloak in Compose, realm, groups, 4 demo users, JWT verifier, group → role mapping
- [x] **5. Door 2, MCP:** Streamable HTTP with OAuth, role per request, user recorded in the audit log
- [x] **6. Door 1, API:** FastAPI endpoints for tables, query, writes (preview and confirm), audit
- [x] **7. Door 1, UI:** React login, table browser, query page, order editing with a preview dialog, admin audit page (needs Node.js)
- [x] **8. Hardening:** per-user rate limits (429), dev-only password login behind `ALLOW_DEV_PASSWORD_LOGIN`, "same attack through both doors" test matrix, `make ci`. Deferred: HTTPS (everything is on localhost) and GitHub Actions (no GitHub repo yet)
- [x] **9. Docs and demo:** README with architecture, `docs/HOW-IT-WORKS.md`, `docs/DEMO.md` (rehearsed against the live system), `make demo-reset`, `make doctor`, `make start/stop`

## Door-matrix test (must match on both doors)

| Attempt | UI / API | MCP |
|---|---|---|
| priya reads emails | masked | masked |
| anyone reads password_hash | denied | denied |
| rahul deletes an order | denied | denied |
| arjun reads North customers | 0 rows | 0 rows |
| `SELECT set_config('app.user','meera',true)` | rejected | rejected |
| meera updates 51 rows | rejected (limit 10) | rejected (limit 10) |

## Risks to check early

- Claude's OAuth flow against Keycloak (dynamic client registration): prototype at the start of Phase 5.
- `current_user` inside views under RLS: Phase 2 tests must prove masking and row rules work through views.
- Role must be set with `SET LOCAL` inside a transaction so pooled connections never carry one user's role to the next.
- Function allowlist: `set_config` is callable from a `SELECT`, so the validator must block it.

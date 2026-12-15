# Secure Database Platform

People and AI assistants reach one PostgreSQL database through two doors: a **web UI**
and an **MCP server for Claude**. Both doors sign users in through Keycloak, and the
**database itself enforces** what each person may see and change: which tables, which
columns (masked or hidden) and which rows. A bug in either door cannot leak data the
user's role does not allow.

```
 DOOR 1  Browser (React UI) ──▶ REST API (FastAPI) ─┐
                                                     ├─▶ shared core ──▶ PostgreSQL
 DOOR 2  Claude ──▶ MCP server (HTTP + OAuth) ──────┘   validate SQL      ├ roles and grants     tables
                                                         rate limits       ├ masked views         columns
          Keycloak: login, groups → roles                preview/confirm   ├ row-level security   rows
          (both doors)                                   audit every call  └ audit triggers       every change
```

| Where | What it enforces |
|---|---|
| **Keycloak** | Who you are. Your group (`db-viewers`, `db-editors`, `db-regional`, `db-admins`) becomes your role. No group = no access. |
| **Shared core** ([backend/core](backend/core)) | Only one validated `SELECT` per query, no dangerous functions (e.g. `set_config` impersonation, `pg_sleep`), row and time limits, two-step writes, per-user rate limits, an audit record for every call. |
| **PostgreSQL** ([db/migrations](db/migrations)) | Each request runs as the user's database role. Views mask email/phone and never expose `password_hash`; row-level security limits regional managers to their region; triggers record every change in an append-only audit log. |

All permissions come from one file, [policy/policy.yaml](policy/policy.yaml); the database
grants are generated from it (`make grants`).

## Demo users

| User | Role | Can do |
|---|---|---|
| `priya` | viewer | Read everything; email and phone masked |
| `rahul` | editor | Also insert and update orders, order items and products |
| `arjun` | regional manager | Read and update orders, **South region only** |
| `meera` | admin | Everything, unmasked, plus the audit log |
| `guest` | none | Nothing: not in any database group |

All use the password in `DEMO_USER_PASSWORD` in your `.env`.

## Quick start

Needs Docker Desktop (running), Python 3.12 and Node.js 20+.

```bash
cp .env.example .env          # replace every "change-me"; set ALLOW_DEV_PASSWORD_LOGIN=true for tests
make setup ui-install         # Python and Node packages
make demo-reset               # starts Postgres + Keycloak, configures login, loads the shop data
make start                    # API :8000, MCP server :8001, web UI :5173 (logs in .run/)
make doctor                   # checks every part; prints a fix for anything wrong
```

- **Web UI:** open http://localhost:5173 and sign in as one of the demo users.
- **Claude Code:** `.mcp.json` registers `shop-db` (http://localhost:8001/mcp). Run `/mcp`, pick
  **shop-db → Authenticate**, and sign in in the browser.
- **API docs:** http://localhost:8000/docs

To switch user, click **Sign out** in the UI (this ends the Keycloak session for Claude too),
then sign in again.

## Commands

| Command | Does |
|---|---|
| `make start` / `stop` / `status` | Run API, MCP server and UI in the background |
| `make api` · `make mcp` · `make ui` | Run one of them in the foreground |
| `make demo-reset` | Clean slate: rebuild data, empty audit log, reset v1 data |
| `make doctor` | Health check of every component |
| `make rbac-demo` | Show RBAC inside PostgreSQL alone (no app code): each role tries reads, writes, masked and hidden data |
| `make ci` | Grants in sync with the policy, all tests, UI type-check and build |
| `make up` / `down` | Start / stop Postgres and Keycloak (data kept) |
| `make keycloak` | Re-apply Keycloak configuration (safe to repeat) |
| `make grants && make migrate` | Apply a change to `policy/policy.yaml` |
| `make psql` | SQL shell as the database owner |
| `make oauth-check USER_NAME=arjun` | Run Claude's OAuth login flow end to end from a script |
| `make help` | Everything else |

## Tests

`make ci` runs ~480 tests against real PostgreSQL and Keycloak (each test gets its own
throwaway copy of the database):

- **Database RBAC**: every role × table × operation matches `policy.yaml`; masking matches v1;
  `password_hash` is unreachable; row-level security; audit is append-only.
- **Validator**: injection, stacked statements, impersonation via `set_config`, system catalogs, locks.
- **Login**: forged, expired and wrong-audience tokens, `alg: none`, HMAC key confusion, no or several groups.
- **Door matrix**: 17 cases (16 attacks and one allowed read) through the API and through MCP must give identical results.
- The v1 test suite still runs unchanged.

## Project layout

| Path | Contents |
|---|---|
| `policy/policy.yaml` | Roles, groups, table rights, masked and protected columns, limits |
| `db/migrations/` | Schemas, tables, roles, masked views, row-level security, audit, generated grants |
| `backend/core/` | Shared core both doors call: `DatabaseService`, validator, writes, audit, rate limit |
| `backend/auth/` | Keycloak token verification and group → role mapping |
| `backend/api/` | Door 1: REST API |
| `backend/mcp_server/` | Door 2: MCP server |
| `frontend/` | Door 1: React UI |
| `keycloak/` | Realm definition (groups, demo users, clients) |
| `scripts/` | Migrate, seed, Keycloak setup, doctor, demo reset |
| `tests/` | `core/` (no services needed), `pg/` (Postgres and Keycloak) |
| [docs/HOW-IT-WORKS.md](docs/HOW-IT-WORKS.md) | Design explained, with common questions |
| [docs/DEMO.md](docs/DEMO.md) | Presentation script |

## Limits and next steps

- Everything runs on localhost over HTTP; a real deployment needs HTTPS (e.g. Caddy in front) and
  secrets in a secret manager.
- `shop-dev-cli` (password login for tests) must stay disabled outside development
  (`ALLOW_DEV_PASSWORD_LOGIN=false`).
- Write conditions are equality only (`=` / `IS NULL`, joined with AND).
- Rate limits are per process; several API/MCP replicas would need a shared store (e.g. Redis).

## v1: the original SQLite MCP server

The first version (git tag `v1-sqlite`) is still in the project root and works unchanged:
a stdio MCP server over `shop.db` with the role chosen by `DB_ROLE`, registered in
`.mcp.json` as `db-viewer`, `db-editor` and `db-admin`.

```bash
.venv/bin/python seed_db.py       # reset shop.db
.venv/bin/python demo_client.py   # scripted demo of all three roles
```

Its main limitation, a self-declared role instead of a login, is what v2 removes.

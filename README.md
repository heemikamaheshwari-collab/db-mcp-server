# Secure Database MCP Server

> **v2 in progress.** This project is being extended to PostgreSQL with RBAC enforced in the
> database and two doors (web UI and MCP). See [PLAN.md](PLAN.md). Phase 0 is done:
> `make up` starts Postgres 16 in Docker, `make check` tests the connection, `make help` lists commands.
> Everything below describes the current SQLite version (v1, git tag `v1-sqlite`), which still works unchanged.

An MCP (Model Context Protocol) server that lets AI assistants such as Claude query
and update a relational database in natural language — safely. It adds
role-based access control, column masking, validated read-only querying,
two-step confirmed writes and a full audit log between the AI and the data.

```
User ──natural language──▶ MCP client (Claude) ──MCP / JSON-RPC over stdio──▶ this server ──SQL──▶ SQLite
```

## Features

| Tool | What it does | Roles |
|---|---|---|
| `list_tables` | Tables with row counts | all |
| `describe_table` | Columns, types, keys, indexes, masked flags | all |
| `run_query` | One validated, read-only `SELECT` (auto `LIMIT`) | all |
| `explain_query` | SQLite query plan: index search vs full scan | all |
| `get_my_permissions` | Role, permissions, masked columns, limits | all |
| `insert_row` / `update_rows` | Prepare a write → preview + confirm token | editor, admin |
| `delete_rows` | Prepare a delete → preview + confirm token | admin |
| `confirm_write` / `cancel_write` | Apply or discard a prepared write | — |
| `view_audit_log` | Recent tool calls, allowed and blocked | admin |

Resources: `schema://database` (readable schema), `audit://recent` (admin only).

## Security layers (defence in depth)

1. **Read-only connection** for every read (`mode=ro` + `PRAGMA query_only`).
2. **SQL parsing** with sqlglot: exactly one `SELECT`; any write/admin node anywhere in the tree is rejected.
3. **Row limit** (100) and **query timeout** (5 s).
4. **RBAC** — role → table → operations (`config.py`), checked for reads and writes.
5. **Column masking** — tables with sensitive columns are rewritten into masked subqueries, so aliases, functions, subqueries, CTEs and UNIONs cannot reveal real values.
6. **Protected columns** (`password_hash`) are invisible to every role.
7. **Structured writes** — the AI never sends write SQL; the server builds parameterized statements.
8. **Identifier whitelist** — table/column names must exist in the schema.
9. **Write guardrails** — WHERE required, primary keys immutable, max 10 affected rows.
10. **Two-step confirmation** — preview + token (expires in 5 min, single use).
11. **Transactional writes** — rolled back if affected rows differ from the preview; DB constraints and foreign keys enforced.
12. **Tool annotations** — `confirm_write` is marked destructive so clients ask the human.
13. **Audit log** — every call recorded in a separate `audit.db`.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python seed_db.py          # creates shop.db (run again any time to reset)
```

## Run

```bash
.venv/bin/python -m pytest -q        # run the test suite
.venv/bin/python demo_client.py      # scripted demo over stdio, all three roles
DB_ROLE=editor .venv/bin/python server.py   # start the server manually (stdio)
```

### Connect from Claude Code
`.mcp.json` in this folder registers three servers: `db-viewer`, `db-editor`, `db-admin`.
Open this folder in Claude Code and approve them (or check with `/mcp`).

### Connect from Claude Desktop
Copy the `mcpServers` block from `claude_desktop_config.example.json` into
`~/Library/Application Support/Claude/claude_desktop_config.json` and restart Claude Desktop.

## Configuration

Environment variables: `DB_ROLE` (viewer | editor | admin), `DB_PATH`, `AUDIT_DB_PATH`,
`MAX_ROWS`, `MAX_AFFECTED_ROWS`, `QUERY_TIMEOUT_SEC`, `TOKEN_TTL_SEC`.
The security policy (permissions, sensitive and protected columns) is in `config.py`.

## Project structure

| File | Responsibility |
|---|---|
| `server.py` | MCP server: tools, resources, audit wrapper |
| `config.py` | Settings and security policy |
| `db.py` | Database adapter (all SQLite-specific code) |
| `validator.py` | SQL parsing and SELECT-only validation |
| `access.py` | RBAC checks |
| `masking.py` | Column masking via query rewriting |
| `writes.py` | Structured, two-step write operations |
| `audit.py` | Audit log |
| `seed_db.py` | Sample e-commerce database |
| `demo_client.py` | Scripted stdio demo |
| `tests/` | Unit and end-to-end tests |

## Limitations

- With stdio, the role comes from the client's config, so it is self-declared, not authenticated. Production use would need the HTTP transport with OAuth.
- Write conditions support equality (`=` / `IS NULL`) joined with AND only.
- SQLite only; other databases need a new adapter in `db.py`.
- Masking is per column, not per row (no row-level security).

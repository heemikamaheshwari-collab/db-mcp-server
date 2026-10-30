#!/usr/bin/env bash
# Put everything back to a clean demo state:
#   - Docker containers up (Postgres, Keycloak)
#   - Keycloak realm configured
#   - Postgres: schemas dropped and rebuilt, shop data reloaded, audit log empty
#   - v1 SQLite shop.db reloaded (the backup demo)
# Users stay logged in; running API/MCP/UI processes keep working.
set -euo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python

echo "1/4 containers";   docker compose up -d --wait >/dev/null 2>&1 && echo "  ✓ Postgres and Keycloak healthy"
echo "2/4 Keycloak";     $PY scripts/keycloak_setup.py | sed 's/^/  /'
echo "3/4 PostgreSQL";   $PY scripts/migrate.py --reset >/dev/null && $PY scripts/seed_pg.py | sed 's/^/  /'
echo "4/4 v1 backup";    $PY seed_db.py | tail -1 | sed 's/^/  ✓ /'
echo "✓ Demo state reset. Check everything with: make doctor"

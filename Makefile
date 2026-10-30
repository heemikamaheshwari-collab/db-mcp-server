PY := .venv/bin/python
DC := docker compose

.PHONY: ci ui ui-install ui-build api mcp keycloak token oauth-check help setup up down logs psql check test reset migrate seed db-reset db-status grants

help:            ## Show commands
	@grep -E '^[a-z]+:.*##' Makefile | awk -F':.*## ' '{printf "  make %-8s %s\n", $$1, $$2}'

setup:           ## Create the Python virtualenv and install dependencies
	python3.12 -m venv .venv
	$(PY) -m pip install -q -r requirements.txt

up:              ## Start the stack and wait until Postgres is healthy
	$(DC) up -d --wait

down:            ## Stop the stack (data is kept)
	$(DC) down

logs:            ## Follow container logs
	$(DC) logs -f

psql:            ## Open a psql shell inside the Postgres container
	$(DC) exec postgres sh -c 'psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'

check:           ## Check the database connection
	$(PY) scripts/check_db.py

test:            ## Run the test suite
	$(PY) -m pytest -q

reset:           ## Stop the stack and DELETE all database data
	$(DC) down -v

migrate:         ## Apply pending database migrations
	$(PY) scripts/migrate.py

db-status:       ## Show which migrations are applied
	$(PY) scripts/migrate.py --status

seed:            ## Load the shop data into Postgres (replaces existing data)
	$(PY) scripts/seed_pg.py

db-reset:        ## DROP all schemas, re-run migrations and reload data
	$(PY) scripts/migrate.py --reset
	$(PY) scripts/seed_pg.py

grants:          ## Regenerate db/migrations/R__grants.sql from policy/policy.yaml
	$(PY) db/generate_grants.py

keycloak:        ## Start Keycloak and finish configuring the shop realm (safe to re-run)
	$(DC) up -d --wait keycloak
	$(PY) scripts/keycloak_setup.py

oauth-check:     ## Run the MCP-style OAuth login flow end to end (USER=rahul)
	$(PY) scripts/oauth_check.py $(or $(USER_NAME),rahul)

token:           ## Print an access token for a demo user, DEV ONLY (make token USER_NAME=rahul)
	@$(PY) scripts/demo_token.py $(or $(USER_NAME),rahul)

mcp:             ## Run door 2, the MCP server for Claude, on http://localhost:8001/mcp
	$(PY) -m backend.mcp_server

api:             ## Run door 1's REST API on http://localhost:8000 (docs: /docs)
	$(PY) -m backend.api

ui-install:      ## Install the web UI's packages (needs Node.js)
	cd frontend && npm install --no-fund --no-audit

ui:              ## Run door 1's web UI on http://localhost:5173 (needs `make api` running)
	cd frontend && npm run dev

ui-build:        ## Type-check and build the web UI for production
	cd frontend && npm run build

ci:              ## Every check: policy/grants in sync, all tests, UI type-check and build
	$(PY) db/generate_grants.py --check
	$(PY) -m pytest -q
	cd frontend && npm run build

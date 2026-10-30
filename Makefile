PY := .venv/bin/python
DC := docker compose

.PHONY: help setup up down logs psql check test reset migrate seed db-reset db-status grants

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

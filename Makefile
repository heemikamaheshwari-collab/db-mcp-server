PY := .venv/bin/python
DC := docker compose

.PHONY: help setup up down logs psql check test reset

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

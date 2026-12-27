.DEFAULT_GOAL := help
.PHONY: help setup up down migrate worker lint types test test-services test-chaos ci demo report

help: ## List the targets
	@awk -F ':.*## ' '/^[a-z-]+:.*## / {printf "  %-14s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

setup: ## Install the locked dependencies into .venv
	uv sync --locked

up: ## Start Postgres and Temporal and wait until they are healthy
	docker compose up -d --wait

down: ## Stop all services and keep the volumes
	docker compose --profile observability down

migrate: ## Apply the database migrations
	.venv/bin/python -m bap.db.migrate

worker: ## Run the Temporal worker
	.venv/bin/python -m bap.workflow.worker

lint: ## Check lint rules and formatting
	.venv/bin/ruff check
	.venv/bin/ruff format --check

types: ## Type check src/
	.venv/bin/pyright

test: ## Run the tests that need no services and kill no processes
	.venv/bin/pytest

# pytest exits with 5 when a marker selects no tests, which is not a failure here.
test-services: ## Run the tests that need the compose services (make up first)
	.venv/bin/pytest -m "services and not chaos" || test $$? -eq 5

test-chaos: ## Run the tests that kill processes
	.venv/bin/pytest -m chaos || test $$? -eq 5

ci: lint types test ## Lint, types and tests; needs no key and no Docker

demo: ## Run the demo (not built yet)
	@echo "not built yet"; exit 1

report: ## Generate the reports (not built yet)
	@echo "not built yet"; exit 1

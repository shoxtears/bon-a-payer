.DEFAULT_GOAL := help
.PHONY: help setup up down migrate worker lint types test test-services test-chaos chaos ci demo demo-down report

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

test-services: ## Run the tests that need the compose services (make up first)
	.venv/bin/pytest -n 4 -m "services and not chaos"

test-chaos: ## Run the tests that kill processes
	.venv/bin/pytest -m chaos

chaos: ## Run the whole fault matrix and write reports/fault_matrix.json (make up first)
	.venv/bin/python -m chaos run --out reports/fault_matrix.json

ci: lint types test ## Lint, types and tests; needs no key and no Docker

DEMO := docker compose --profile demo

demo: ## Run the demo: needs Docker only, no API key
	$(DEMO) up --build --wait --wait-timeout 300
	$(DEMO) exec -T api python -m bap.demo.seed
	@echo "API: http://127.0.0.1:8200/api/docs"

demo-certificate: ## Certify the demo's thresholds for the code as it is now (no key, no calls)
	.venv/bin/python -m bap.demo.certify

demo-down: ## Stop and remove the containers of the demo
	$(DEMO) rm --stop --force worker gateway erp api

report: ## Generate the reports (not built yet)
	@echo "not built yet"; exit 1

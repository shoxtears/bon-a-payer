.DEFAULT_GOAL := help
.PHONY: help setup up down migrate worker lint types test test-services test-chaos upgrade-demo chaos capacity containment ci gate demo demo-down report ui ui-test walkthrough deploy-check deploy-local deploy-local-down gif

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
	.venv/bin/pytest -n 3 -m "services and not chaos"

test-chaos: ## Run the tests that kill processes
	.venv/bin/pytest -m chaos

upgrade-demo: ## Upgrade and roll back the worker with invoices in flight (make up first)
	.venv/bin/pytest -p no:xdist -m "" tests/workflow/test_upgrade.py -s

chaos: ## Run the whole fault matrix and write reports/fault_matrix.json (make up first)
	.venv/bin/python -m chaos run --out reports/fault_matrix.json

capacity: ## Measure 100 dev invoices at 1, 4 and 8 in parallel (make up first, about 40 minutes)
	.venv/bin/python -m ops.capacity.capacity

containment: ## Count what the order agent did not do, and try it on purpose (no key, no services)
	.venv/bin/python -m ops.capacity.containment

gate: ## Check the generated pages and compute the numbers again from the committed rows
	.venv/bin/python -m bap.eval.report --check
	.venv/bin/python -m bap.eval.gate

ci: lint types test gate ## Lint, types, tests and the gate; needs no key and no Docker

DEMO := docker compose --profile demo

demo: ## Run the demo: needs Docker only, no API key
	$(DEMO) up --build --wait --wait-timeout 300
	$(DEMO) exec -T api python -m bap.demo.seed
	@echo "API: http://127.0.0.1:8200/api/docs"
	@echo "Interface: http://127.0.0.1:3200"

gif: ## Record the demo's path into docs/media as GIF and MP4 (make demo first; needs ffmpeg)
	cd ui && pnpm install --frozen-lockfile && node scripts/record.ts

walkthrough: ## One lost answer under three programs (make up or make demo first); RECORD=1 keeps it
	.venv/bin/python -m bap.demo.walkthrough $(if $(RECORD),--record)

demo-certificate: ## Certify the demo's thresholds for the code as it is now (no key, no calls)
	.venv/bin/python -m bap.demo.certify

demo-down: ## Stop and remove the containers of the demo
	$(DEMO) rm --stop --force ui worker gateway erp api net

report: ## Write docs/EVALUATION.md, the generated blocks, the figures and reports/cv.md
	.venv/bin/python -m bap.eval.report

ui: ## Run the interface on port 3200 against the API on port 8200
	cd ui && pnpm install --frozen-lockfile && pnpm dev

ui-test: ## Lint, types and browser tests of the interface against its stub API
	cd ui && pnpm install --frozen-lockfile && pnpm lint && pnpm typecheck && pnpm test

KIND_DIR := $(CURDIR)/var/kind
TERRAFORM := terraform -chdir=deploy/terraform/local
CHART := deploy/helm/bon-a-payer
KUBECONFORM := kubeconform -strict -summary -kubernetes-version 1.37.0
# Name of a Secret with the API key in the namespace bap (docs/DEPLOY.md). Empty: replay only.
KEY_SECRET ?=
# http://<IPv4 address>:4317 of a collector. Empty: no telemetry.
OTEL_ENDPOINT ?=

# Whatever a tool would read or write by default is inside var/, not in ~/.kube.
deploy-local deploy-local-down: export KUBECONFIG := $(KIND_DIR)/kubeconfig
deploy-local deploy-local-down: export KUBECACHEDIR := $(KIND_DIR)/cache

deploy-check: ## Check the chart and the Terraform without a cluster
	helm lint --strict $(CHART)
	helm template bap $(CHART) --namespace bap | $(KUBECONFORM)
	helm template bap $(CHART) --namespace bap --set ui.enabled=false | $(KUBECONFORM)
	helm template bap $(CHART) --namespace bap --set gateway.keySecret=k --set telemetry.endpoint=http://192.0.2.10:4317 | $(KUBECONFORM)
	$(TERRAFORM) fmt -check -diff
	$(TERRAFORM) init -backend=false -input=false -lockfile=readonly
	$(TERRAFORM) validate

deploy-local: ## Build the images, make the kind cluster bap, install the chart, run the smoke test
	docker build --provenance=false --tag bap-demo .
	docker build --provenance=false --tag bap-ui ui
	tag=$$(docker image inspect --format '{{.Id}}' bap-demo bap-ui | shasum -a 256 | cut -c1-12) && \
		docker tag bap-demo "bap-demo:$$tag" && \
		docker tag bap-ui "bap-ui:$$tag" && \
		$(TERRAFORM) init -input=false -lockfile=readonly && \
		$(TERRAFORM) apply -input=false -auto-approve -var image_tag="$$tag" \
			-var gateway_key_secret="$(KEY_SECRET)" -var otel_endpoint="$(OTEL_ENDPOINT)"
	.venv/bin/python -m deploy.smoke --kubeconfig $(KIND_DIR)/kubeconfig

deploy-local-down: ## Delete the chart and the cluster bap
	$(TERRAFORM) init -input=false -lockfile=readonly
	$(TERRAFORM) destroy -input=false -auto-approve -var image_tag=none

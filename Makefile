.DEFAULT_GOAL := help
.PHONY: help install fmt lint typecheck test test-unit test-integration check e2e smoke up down logs screenshots tamper-demo tamper-restore

COMPOSE      ?= docker compose
COMPOSE_E2E  := $(COMPOSE) -f docker-compose.yml -f docker-compose.e2e.yml
BASE_URL     ?= http://localhost:8000
COV_FLAGS    := --cov=pressline --cov-report=term-missing:skip-covered --cov-report=xml

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-18s %s\n", $$1, $$2}'

install: ## Install dependencies and git hooks
	uv sync --frozen
	uv run pre-commit install

fmt: ## Format code
	uv run ruff format .
	uv run ruff check --fix .

lint: ## Lint and check formatting
	uv run ruff check .
	uv run ruff format --check .

typecheck: ## Static type check
	uv run mypy

test-unit: ## Unit and property tests (no Docker)
	uv run pytest tests/unit tests/property

test-integration: ## Integration tests (needs Docker for testcontainers)
	uv run pytest tests/integration

test: ## Unit, property and integration tests with coverage gates
	uv run pytest tests/unit tests/property tests/integration $(COV_FLAGS) --cov-fail-under=80
	uv run coverage report --include='*/pressline/domain/*,*/pressline/audit/*' --fail-under=90

check: lint typecheck test ## Everything CI runs except E2E

up: ## Start the stack (dashboard on http://localhost:8000)
	$(COMPOSE) up --build -d

down: ## Stop the stack and delete its volumes
	$(COMPOSE) down -v --remove-orphans

logs: ## Follow the stack logs
	$(COMPOSE) logs -f --tail 100

e2e: ## Playwright end-to-end suite against a fresh compose stack
	$(COMPOSE_E2E) up --build -d --wait
	uv run playwright install chromium
	uv run pytest tests/e2e --base-url $(BASE_URL) --tracing retain-on-failure --output test-results; \
	  status=$$?; \
	  if [ $$status -ne 0 ]; then $(COMPOSE_E2E) logs --no-color > test-results/compose.log 2>&1; fi; \
	  $(COMPOSE_E2E) down -v --remove-orphans; \
	  exit $$status

smoke: ## Read-mostly smoke suite against BASE_URL (safe for production)
	uv run pytest tests/smoke --base-url $(BASE_URL)

screenshots: ## Regenerate docs/img screenshots from the running stack
	uv run python scripts/take_screenshots.py --base-url $(BASE_URL)

LOCAL_DB_URL ?= postgresql+asyncpg://pressline:pressline@localhost:55432/pressline

tamper-demo: ## Tamper with an audit row in the local stack and show the detection
	uv run python scripts/tamper_audit_demo.py --database-url $(LOCAL_DB_URL)

tamper-restore: ## Undo the change made by tamper-demo
	uv run python scripts/tamper_audit_demo.py --database-url $(LOCAL_DB_URL) --restore

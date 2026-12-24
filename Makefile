UV ?= uv
RUN = $(UV) run --env-file .env

.PHONY: setup lint format typecheck db test audit check record up down

setup:
	$(UV) sync
	@test -f .env || cp .env.example .env

lint:
	$(UV) run ruff check .
	$(UV) run ruff format --check .

format:
	$(UV) run ruff format .
	$(UV) run ruff check --fix .

typecheck:
	$(UV) run pyright

db:
	docker compose up -d --wait db

test: db
	$(RUN) alembic upgrade head
	$(RUN) pytest

# pip-audit does not read uv.lock, so audit a hashed export of it.
audit:
	@requirements=$$(mktemp) && \
	$(UV) export --frozen --all-groups --no-emit-project --quiet -o "$$requirements" && \
	$(UV) run pip-audit --require-hashes --disable-pip -r "$$requirements"; \
	status=$$?; rm -f "$$requirements"; exit $$status

check: lint typecheck test audit

# Calls the live API and costs money: started by hand, needs ANTHROPIC_API_KEY.
record:
	$(RUN) env PYTHONPATH=tests python scripts/record_cassettes.py

up:
	docker compose up --build

down:
	docker compose down

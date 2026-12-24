UV ?= uv
RUN = $(UV) run --env-file .env

.PHONY: setup lint format typecheck db test eval eval-live audit check record record-samples seed mcp-role purge-uploads up down

# For eval-live. It sends nothing unless YES=1; RECORD=1 stores the responses.
REPS ?= 1
MAX_COST_USD ?= 0.60

setup:
	$(UV) sync
	$(UV) run playwright install chromium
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

# Tests empty tables and roll migrations back, so they get a database of their own:
# TEST_DATABASE_URL, or ai_desk_test beside the development one.
test: db
	@docker compose exec -T db psql -U ai_desk -d ai_desk -tAc \
		"SELECT 1 FROM pg_database WHERE datname = 'ai_desk_test'" | grep -q 1 \
		|| docker compose exec -T db createdb -U ai_desk ai_desk_test
	$(RUN) sh -c 'export DATABASE_URL="$${TEST_DATABASE_URL:-$${DATABASE_URL%/*}/ai_desk_test}"; \
		alembic upgrade head && \
		if [ -n "$$MCP_DB_READONLY_URL" ]; then python -m ai_desk.tenants ensure-login-role; fi && \
		pytest'

# pip-audit does not read uv.lock, so audit a hashed export of it.
audit:
	@requirements=$$(mktemp) && \
	$(UV) export --frozen --all-groups --no-emit-project --quiet -o "$$requirements" && \
	$(UV) run pip-audit --require-hashes --disable-pip -r "$$requirements"; \
	status=$$?; rm -f "$$requirements"; exit $$status

check: lint typecheck test eval audit

# The regression gates: no model and no key.
# injection-check makes a database of its own on the server of DATABASE_URL, and drops it.
eval: db
	$(UV) run python -m ai_desk.evals check
	$(RUN) python -m ai_desk.evals injection-check

# Calls the live API and costs money: started by hand, needs ANTHROPIC_API_KEY.
eval-live:
	$(RUN) python -m ai_desk.evals live --reps $(REPS) --max-cost-usd $(MAX_COST_USD) \
		--out reports/$$(date -u +%F).json $(if $(RECORD),--record) $(if $(YES),--yes)

# Calls the live API and costs money: started by hand, needs ANTHROPIC_API_KEY.
record:
	$(RUN) env PYTHONPATH=tests python scripts/record_cassettes.py

# Calls the live API and costs money: the stored runs that the pages replay. Sends nothing
# unless YES=1.
record-samples:
	$(RUN) python scripts/record_samples.py $(if $(YES),--yes)

# Puts the example items into the approval queue of the development database, and the two
# fictional companies into its tables.
seed: db
	$(RUN) sh -c 'alembic upgrade head && python -m ai_desk.approvals seed && \
		python -m ai_desk.tenants seed'

# The login of the MCP server, from MCP_DB_READONLY_URL.
mcp-role: db
	$(RUN) sh -c 'alembic upgrade head && python -m ai_desk.tenants ensure-login-role'

# Deletes uploaded documents older than 12 hours, and files without a run. Meant to run every hour.
# Inside the app container, which is what sees the volume the uploads are on.
purge-uploads:
	docker compose exec app python -m ai_desk.documents purge

up:
	docker compose up --build

down:
	docker compose down

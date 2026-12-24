#!/bin/sh
# Local development: bring the schema up to date, add the examples, then serve.
set -eu
alembic upgrade head
python -m ai_desk.approvals seed
python -m ai_desk.tenants seed
if [ -n "${MCP_DB_READONLY_URL:-}" ]; then
    python -m ai_desk.tenants ensure-login-role
fi
exec uvicorn ai_desk.main:create_app --factory --host 0.0.0.0 --port 8000 --no-access-log

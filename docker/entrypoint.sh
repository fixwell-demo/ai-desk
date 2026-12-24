#!/bin/sh
# Local development: bring the schema up to date, add the examples, then serve.
set -eu
alembic upgrade head
python -m ai_desk.approvals seed
python -m ai_desk.tenants seed
if [ -n "${MCP_DB_READONLY_URL:-}" ]; then
    # Only the MCP server needs this role: the rest of the app starts without it.
    python -m ai_desk.tenants ensure-login-role ||
        echo "MCP login role could not be prepared; the MCP server will answer with errors" >&2
fi
exec uvicorn ai_desk.main:create_app --factory --host 0.0.0.0 --port 8000 --no-access-log

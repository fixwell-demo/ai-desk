#!/bin/sh
# Local development: bring the schema up to date, add the examples, then serve.
set -eu
alembic upgrade head
python -m ai_desk.approvals seed
python -m ai_desk.tenants seed
if [ -n "${MCP_DB_READONLY_URL:-}" ]; then
    # Only the MCP server needs this role: the rest of the app starts without it.
    python -m ai_desk.tenants ensure-login-role || {
        # A login that was refused is not one to connect with: without the URL there is no
        # MCP server.
        unset MCP_DB_READONLY_URL
        echo "MCP login role could not be prepared; the MCP server is switched off" >&2
    }
fi
exec uvicorn ai_desk.main:create_app --factory --host 0.0.0.0 --port 8000 --no-access-log

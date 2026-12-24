#!/bin/sh
# Local development: bring the schema up to date, add the examples, then serve.
set -eu
# Read into this shell, so that it can switch the MCP server off.
. "$(dirname "$0")/migrate.sh"
exec uvicorn ai_desk.main:create_app --factory --host 0.0.0.0 --port 8000 --no-access-log

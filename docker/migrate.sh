#!/bin/sh
# Prepares the database: the schema, the examples and the logins.
#
# In production it is all that the `migrate` service runs, with ADMIN_DATABASE_URL: every
# step runs as the admin and any that fails, fails the deploy. Local development has no
# admin URL, and entrypoint.sh reads this file into its own shell before it serves.
set -eu

admin_url="${ADMIN_DATABASE_URL:-}"

missing() {
    echo "$1 is not set" >&2
    exit 1
}

if [ -n "$admin_url" ]; then
    # An empty password would otherwise show only as a failed login, deep in a traceback.
    case "$admin_url" in *:@*) missing POSTGRES_PASSWORD ;; esac
    case "${DATABASE_URL:-}" in *:@*) missing APP_DB_PASSWORD ;; esac
    case "${MCP_DB_READONLY_URL:-}" in *:@*) missing MCP_DB_PASSWORD ;; esac
    # The app's secret, which these steps do not get: only whether it has a value.
    [ -n "${IP_HASH_SECRET_SET:-}" ] || missing IP_HASH_SECRET
fi

as_admin() {
    if [ -n "$admin_url" ]; then
        DATABASE_URL="$admin_url" "$@"
    else
        "$@"
    fi
}

# Leaves a database that is ahead as it is, so that a rolled-back version still starts.
as_admin python -m ai_desk.maintenance migrate
as_admin python -m ai_desk.approvals seed
as_admin python -m ai_desk.tenants seed
if [ -n "${MCP_DB_READONLY_URL:-}" ]; then
    # Only the MCP server needs this role: locally the rest of the app starts without it.
    as_admin python -m ai_desk.tenants ensure-login-role || {
        [ -z "$admin_url" ] || exit 1
        # A login that was refused is not one to connect with: without the URL there is no
        # MCP server.
        unset MCP_DB_READONLY_URL
        echo "MCP login role could not be prepared; the MCP server is switched off" >&2
    }
fi
if [ -n "$admin_url" ]; then
    python -m ai_desk.dbroles ensure-app-role
fi

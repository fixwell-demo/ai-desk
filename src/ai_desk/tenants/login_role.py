"""Makes the login the MCP server connects with. A migration must not hold a password."""

import re
from typing import Any, cast

import psycopg
from psycopg import sql
from sqlalchemy import Engine, make_url, text
from sqlalchemy.exc import ArgumentError

# Made by the migrations, with every privilege the login is to have.
GROUP_ROLE = "ai_desk_mcp_ro"
ROLE_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")
CONNECTION_LIMIT = 5
STATEMENT_TIMEOUT = "5s"

# A role this must not take over: one with rights of its own, or the one doing the work.
HAS_OTHER_RIGHTS = text("""
    SELECT r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication OR r.rolbypassrls
        OR r.rolname = current_user
        OR EXISTS (
            SELECT FROM pg_auth_members AS m JOIN pg_roles AS g ON g.oid = m.roleid
            WHERE m.member = r.oid AND g.rolname <> :group_role
        )
    FROM pg_roles AS r
    WHERE r.rolname = :name
""")


def _credentials(url: str) -> tuple[str, str]:
    """Name and password of the URL. No message repeats the URL, which holds the password."""
    try:
        parsed = make_url(url)
    except (ArgumentError, ValueError):
        raise ValueError("MCP_DB_READONLY_URL is not a database URL") from None
    name, password = parsed.username, parsed.password
    if not name or not password:
        raise ValueError("MCP_DB_READONLY_URL must name a role and its password")
    if not ROLE_NAME.fullmatch(name) or name.startswith("pg_") or name == GROUP_ROLE:
        raise ValueError(f"the role name in MCP_DB_READONLY_URL is not allowed: {name!r}")
    return name, str(password)


def ensure_login_role(engine: Engine, url: str) -> str:
    """Creates the login role of `url`, or brings it back to what it should be.

    `engine` connects as a user that may manage roles, to a migrated database. Returns the
    role's name.
    """
    name, password = _credentials(url)
    role = sql.Identifier(name)
    with engine.begin() as connection:
        other_rights = connection.scalar(HAS_OTHER_RIGHTS, {"name": name, "group_role": GROUP_ROLE})
        if other_rights:
            raise ValueError(f"the role {name!r} already has other rights and is not changed")

        driver = cast("psycopg.Connection[Any]", connection.connection.driver_connection)
        # Hashed here, so that the password itself reaches neither the server nor its log.
        verifier = driver.pgconn.encrypt_password(
            password.encode(), name.encode(), b"scram-sha-256"
        ).decode()
        statements = [
            sql.SQL("ALTER ROLE {} LOGIN INHERIT CONNECTION LIMIT {} PASSWORD {}").format(
                role, sql.Literal(CONNECTION_LIMIT), sql.Literal(verifier)
            ),
            # The role may set defaults for itself: drop whatever is there.
            sql.SQL("ALTER ROLE {} RESET ALL").format(role),
            sql.SQL("ALTER ROLE {} SET statement_timeout = {}").format(
                role, sql.Literal(STATEMENT_TIMEOUT)
            ),
            sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(role),
            # Its privileges and nothing else: the login has no use for SET ROLE.
            sql.SQL("GRANT {} TO {} WITH INHERIT TRUE, SET FALSE").format(
                sql.Identifier(GROUP_ROLE), role
            ),
        ]
        if other_rights is None:
            statements.insert(0, sql.SQL("CREATE ROLE {}").format(role))
        with driver.cursor() as cursor:
            for statement in statements:
                cursor.execute(statement)
    return name

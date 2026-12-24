"""Makes the login the MCP server connects with. A migration must not hold a password."""

import re
from typing import Any, cast

import psycopg
from psycopg import sql
from sqlalchemy import Connection, Engine, make_url, text
from sqlalchemy.exc import ArgumentError

# Made by the migrations, with every privilege the login is to have.
GROUP_ROLE = "ai_desk_mcp_ro"
ROLE_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")
CONNECTION_LIMIT = 5
STATEMENT_TIMEOUT = "5s"
# The login's own settings, as PostgreSQL stores them. It is to have no others.
DEFAULTS = {f"statement_timeout={STATEMENT_TIMEOUT}", "default_transaction_read_only=on"}

# Runs take turns: each decides from what it finds, and two that alter one role at once fail.
# The lock is per database, like the deployments that share one.
LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended('ai_desk.ensure_login_role', 0))")

# The migrations check the same when they find the role already there.
GROUP_IS_SOUND = text("""
    SELECT NOT (
        r.rolcanlogin OR r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication
        OR r.rolbypassrls OR EXISTS (SELECT FROM pg_auth_members AS m WHERE m.member = r.oid)
    )
    FROM pg_roles AS r
    WHERE r.rolname = :group_role
""")

CALLER = text("""
    SELECT current_user AS name,
        rolsuper OR rolcreaterole AS creates_roles,
        pg_has_role(current_user, :group_role, 'MEMBER WITH ADMIN OPTION') AS grants_group
    FROM pg_roles
    WHERE rolname = current_user
""")

# pg_shdepend covers every database of the cluster: what the role owns or was granted anywhere.
EXISTING = text("""
    SELECT r.rolname = current_user AS is_caller,
        r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication OR r.rolbypassrls
            AS special,
        EXISTS (
            SELECT FROM pg_auth_members AS m JOIN pg_roles AS g ON g.oid = m.roleid
            WHERE m.member = r.oid AND g.rolname = :group_role
        ) AS in_group,
        EXISTS (
            SELECT FROM pg_auth_members AS m JOIN pg_roles AS g ON g.oid = m.roleid
            WHERE m.member = r.oid AND g.rolname <> :group_role
        ) AS in_others,
        pg_has_role(current_user, r.oid, 'MEMBER WITH ADMIN OPTION') AS administered,
        ARRAY(
            SELECT DISTINCT d.deptype::text FROM pg_shdepend AS d
            WHERE d.refclassid = 'pg_authid'::regclass AND d.refobjid = r.oid
        ) AS dependencies
    FROM pg_roles AS r
    WHERE r.rolname = :name
""")

DATABASES_WITH_SETTINGS = text("""
    SELECT d.datname
    FROM pg_db_role_setting AS s
    JOIN pg_database AS d ON d.oid = s.setdatabase
    JOIN pg_roles AS r ON r.oid = s.setrole
    WHERE r.rolname = :name
""")

SETTINGS = text("""
    SELECT s.setdatabase, s.setconfig
    FROM pg_db_role_setting AS s JOIN pg_roles AS r ON r.oid = s.setrole
    WHERE r.rolname = :name
""")

# Memberships are kept per grantor: the GRANT below changes only its own.
GRANTORS_OF_MORE = text("""
    SELECT q.rolname
    FROM pg_auth_members AS m
    JOIN pg_roles AS r ON r.oid = m.member
    JOIN pg_roles AS g ON g.oid = m.roleid
    JOIN pg_roles AS q ON q.oid = m.grantor
    WHERE r.rolname = :name AND g.rolname = :group_role AND (m.admin_option OR m.set_option)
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
    # An unencoded @ ends the password there, and the rest of it is read as part of the host.
    if "@" in (parsed.host or ""):
        raise ValueError("MCP_DB_READONLY_URL: the password must be URL-safe or percent-encoded")
    if not ROLE_NAME.fullmatch(name) or name.startswith("pg_") or name == GROUP_ROLE:
        raise ValueError(f"the role name in MCP_DB_READONLY_URL is not allowed: {name!r}")
    return name, str(password)


def _exists_already(connection: Connection, name: str) -> bool:
    """Whether the login is there, having raised if it may not be made or changed."""
    values = {"name": name, "group_role": GROUP_ROLE}
    sound = connection.scalar(GROUP_IS_SOUND, values)
    if sound is None:
        raise ValueError(f"role {GROUP_ROLE} does not exist: run the migrations first")
    if not sound:
        raise ValueError(
            f"role {GROUP_ROLE} can log in, has special attributes or is a member of another "
            "role: remove that first"
        )

    caller = connection.execute(CALLER, values).one()
    if not caller.grants_group:
        raise ValueError(
            f"{caller.name} may not grant membership in {GROUP_ROLE}: grant it that role WITH "
            "ADMIN OPTION, or run this command as a role that has it"
        )
    if not caller.creates_roles:
        raise ValueError(f"{caller.name} may not create roles: run this as a role with CREATEROLE")

    role = connection.execute(EXISTING, values).one_or_none()
    if role is None:
        return False
    refusals = (
        (role.is_caller, "is the user running this command"),
        (role.special, "has special attributes"),
        (not role.in_group, f"is not a member of {GROUP_ROLE}"),
        (role.in_others, "is a member of another role"),
        ("o" in role.dependencies, "owns objects"),
        ("a" in role.dependencies, "has privileges granted to it"),
        (bool(role.dependencies), "is named by other objects of the cluster"),
    )
    for found, what in refusals:
        if found:
            raise ValueError(f"the role {name!r} is not changed: it {what}")
    if not role.administered:
        raise ValueError(
            f"{caller.name} may not change the role {name!r}: grant it that role WITH ADMIN "
            "OPTION, or run this command as a role that has it"
        )
    return True


def _make(connection: Connection, name: str, password: str, *, exists: bool) -> None:
    values = {"name": name, "group_role": GROUP_ROLE}
    role, group = sql.Identifier(name), sql.Identifier(GROUP_ROLE)
    driver = cast("psycopg.Connection[Any]", connection.connection.driver_connection)
    # Hashed here, so that the password itself reaches neither the server nor its log.
    verifier = driver.pgconn.encrypt_password(
        password.encode(), name.encode(), b"scram-sha-256"
    ).decode()

    statements = [] if exists else [sql.SQL("CREATE ROLE {}").format(role)]
    # The role may set defaults for itself, and others may for it, also per database.
    statements += [
        sql.SQL("ALTER ROLE {} IN DATABASE {} RESET ALL").format(role, sql.Identifier(database))
        for database in connection.scalars(DATABASES_WITH_SETTINGS, values)
    ]
    statements += [
        sql.SQL("ALTER ROLE {} LOGIN INHERIT CONNECTION LIMIT {} PASSWORD {}").format(
            role, sql.Literal(CONNECTION_LIMIT), sql.Literal(verifier)
        ),
        sql.SQL("ALTER ROLE {} RESET ALL").format(role),
        sql.SQL("ALTER ROLE {} SET statement_timeout = {}").format(
            role, sql.Literal(STATEMENT_TIMEOUT)
        ),
        sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(role),
        # Its privileges and nothing else: the login has no use for SET ROLE.
        sql.SQL("GRANT {} TO {} WITH ADMIN FALSE, INHERIT TRUE, SET FALSE").format(group, role),
    ]
    with driver.cursor() as cursor:
        for statement in statements:
            cursor.execute(statement)
        for grantor in connection.scalars(GRANTORS_OF_MORE, values).all():
            cursor.execute(
                sql.SQL("REVOKE {} FROM {} GRANTED BY {}").format(
                    group, role, sql.Identifier(grantor)
                )
            )


def ensure_login_role(engine: Engine, url: str) -> str:
    """Creates the login role of `url`, or brings it back to what it should be.

    `engine` connects to a migrated database as a user that may create roles and grant the
    group role. A role that is there already is changed only if it could be one this made.
    Returns the role's name.
    """
    name, password = _credentials(url)
    with engine.begin() as connection:
        connection.execute(LOCK)
        exists = _exists_already(connection, name)
        try:
            _make(connection, name, password, exists=exists)
        except psycopg.errors.InsufficientPrivilege as error:
            raise ValueError(
                f"the role {name!r} could not be prepared: {error.diag.message_primary}"
            ) from None
        # A RESET leaves in place, without a word, what the user may not set.
        settings = connection.execute(SETTINGS, {"name": name}).all()
        if [(row.setdatabase, set(row.setconfig)) for row in settings] != [(0, DEFAULTS)]:
            raise ValueError(
                f"the role {name!r} has settings this user may not remove: run as a superuser"
            )
    return name

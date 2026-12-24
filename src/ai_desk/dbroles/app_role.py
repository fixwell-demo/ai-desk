"""The login the running application connects with: rows of its tables, and nothing else.

It may read and change rows in every table of `public` but the migrations' own. It owns
nothing, makes nothing and has nothing on the views of the MCP server.
"""

from typing import Any, cast

import psycopg
from psycopg import sql
from sqlalchemy import Connection, Engine, make_url, text
from sqlalchemy.exc import ArgumentError

from ai_desk.tenants.login_role import GROUP_ROLE, ROLE_NAME

CONNECTION_LIMIT = 20
SCHEMA = "public"
MIGRATIONS_TABLE = "alembic_version"
TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE")

# Runs take turns, as in `ensure_login_role`: each decides from what it finds.
LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended('ai_desk.ensure_app_role', 0))")

CALLER = text("""
    SELECT current_user AS name, rolsuper OR rolcreaterole AS creates_roles
    FROM pg_roles
    WHERE rolname = current_user
""")

EXISTING = text("""
    SELECT r.rolname = current_user AS is_caller,
        r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication OR r.rolbypassrls
            AS special,
        EXISTS (SELECT FROM pg_auth_members AS m WHERE m.member = r.oid) AS member,
        pg_has_role(current_user, r.oid, 'MEMBER WITH ADMIN OPTION') AS administered
    FROM pg_roles AS r
    WHERE r.rolname = :name
""")

TABLES = text("""
    SELECT c.relname
    FROM pg_class AS c
    WHERE c.relnamespace = to_regnamespace(:schema) AND c.relkind IN ('r', 'p')
        AND c.relname <> :migrations
    ORDER BY c.relname
""")

# pg_shdepend covers every database of the cluster: what the role owns or was granted anywhere.
OWNS = text("""
    SELECT EXISTS (
        SELECT FROM pg_shdepend AS d JOIN pg_roles AS r ON r.oid = d.refobjid
        WHERE d.refclassid = 'pg_authid'::regclass AND r.rolname = :name AND d.deptype = 'o'
    )
""")

# Anything that names the role beyond what this command gives: CONNECT on this database, USAGE
# on the schema, and privileges on its tables, which are set anew further down.
BEYOND = text("""
    WITH role AS (SELECT oid FROM pg_roles WHERE rolname = :name),
    here AS (SELECT oid, datacl FROM pg_database WHERE datname = current_database())
    SELECT EXISTS (
        SELECT FROM pg_shdepend AS d, role, here
        WHERE d.refclassid = 'pg_authid'::regclass AND d.refobjid = role.oid
            AND NOT coalesce(
                d.deptype = 'a' AND (
                    (d.classid = 'pg_database'::regclass AND d.objid = here.oid)
                    OR (d.dbid = here.oid AND d.classid = 'pg_namespace'::regclass
                        AND d.objid = to_regnamespace(:schema))
                    OR (d.dbid = here.oid AND d.classid = 'pg_class'::regclass AND d.objid IN (
                        SELECT c.oid FROM pg_class AS c
                        WHERE c.relnamespace = to_regnamespace(:schema)
                            AND c.relkind IN ('r', 'p') AND c.relname <> :migrations
                    ))
                ),
                false
            )
    ) OR EXISTS (
        SELECT FROM here, role, aclexplode(here.datacl) AS a
        WHERE a.grantee = role.oid AND (a.privilege_type <> 'CONNECT' OR a.is_grantable)
    ) OR EXISTS (
        SELECT FROM pg_namespace AS n, role, aclexplode(n.nspacl) AS a
        WHERE n.oid = to_regnamespace(:schema) AND a.grantee = role.oid
            AND (a.privilege_type <> 'USAGE' OR a.is_grantable)
    )
""")

DATABASES_WITH_SETTINGS = text("""
    SELECT d.datname
    FROM pg_db_role_setting AS s
    JOIN pg_database AS d ON d.oid = s.setdatabase
    JOIN pg_roles AS r ON r.oid = s.setrole
    WHERE r.rolname = :name
""")

# What the role was granted on the tables of the schema, columns included.
GRANTED = text("""
    WITH role AS (SELECT oid FROM pg_roles WHERE rolname = :name),
    tables AS (
        SELECT oid, relname, relacl FROM pg_class
        WHERE relnamespace = to_regnamespace(:schema) AND relkind IN ('r', 'p')
    )
    SELECT t.relname, a.privilege_type, a.is_grantable
    FROM tables AS t, role, aclexplode(t.relacl) AS a
    WHERE a.grantee = role.oid
    UNION ALL
    SELECT t.relname || '.' || col.attname, a.privilege_type, a.is_grantable
    FROM tables AS t
    JOIN pg_attribute AS col ON col.attrelid = t.oid, role, aclexplode(col.attacl) AS a
    WHERE a.grantee = role.oid
""")


def _credentials(url: str) -> tuple[str, str]:
    """Name and password of the URL. No message repeats the URL, which holds the password."""
    try:
        parsed = make_url(url)
    except (ArgumentError, ValueError):
        raise ValueError("DATABASE_URL is not a database URL") from None
    name, password = parsed.username, parsed.password
    if not name or not password:
        raise ValueError("DATABASE_URL must name a role and its password")
    # An unencoded @ ends the password there, and the rest of it is read as part of the host.
    if "@" in (parsed.host or ""):
        raise ValueError("DATABASE_URL: the password must be URL-safe or percent-encoded")
    if not ROLE_NAME.fullmatch(name) or name.startswith("pg_") or name == GROUP_ROLE:
        raise ValueError(f"the role name in DATABASE_URL is not allowed: {name!r}")
    return name, str(password)


def _exists_already(connection: Connection, name: str) -> bool:
    """Whether the login is there, having raised if it may not be made or changed."""
    values = {"name": name, "schema": SCHEMA, "migrations": MIGRATIONS_TABLE}
    caller = connection.execute(CALLER).one()
    if not caller.creates_roles:
        raise ValueError(f"{caller.name} may not create roles: run this as a role with CREATEROLE")

    role = connection.execute(EXISTING, values).one_or_none()
    if role is None:
        return False
    refusals = (
        (role.is_caller, "is the user running this command"),
        (role.special, "has special attributes"),
        (role.member, "is a member of another role"),
        (connection.scalar(OWNS, values), "owns objects"),
        (connection.scalar(BEYOND, values), "has other privileges than this command gives"),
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


def _make(
    connection: Connection, name: str, password: str, tables: list[str], *, exists: bool
) -> None:
    role = sql.Identifier(name)
    driver = cast("psycopg.Connection[Any]", connection.connection.driver_connection)
    # Hashed here, so that the password itself reaches neither the server nor its log.
    verifier = driver.pgconn.encrypt_password(
        password.encode(), name.encode(), b"scram-sha-256"
    ).decode()
    database = sql.Identifier(connection.scalar(text("SELECT current_database()")) or "")
    schema = sql.Identifier(SCHEMA)

    statements = [] if exists else [sql.SQL("CREATE ROLE {}").format(role)]
    statements += [
        sql.SQL("ALTER ROLE {} IN DATABASE {} RESET ALL").format(role, sql.Identifier(other))
        for other in connection.scalars(DATABASES_WITH_SETTINGS, {"name": name})
    ]
    statements += [
        sql.SQL("ALTER ROLE {} LOGIN CONNECTION LIMIT {} PASSWORD {}").format(
            role, sql.Literal(CONNECTION_LIMIT), sql.Literal(verifier)
        ),
        sql.SQL("ALTER ROLE {} RESET ALL").format(role),
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, role),
        sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(schema, role),
        sql.SQL("REVOKE ALL ON TABLE {} FROM {} CASCADE").format(
            sql.Identifier(SCHEMA, MIGRATIONS_TABLE), role
        ),
    ]
    for table in tables:
        qualified = sql.Identifier(SCHEMA, table)
        privileges = sql.SQL(", ").join(map(sql.SQL, TABLE_PRIVILEGES))
        statements += [
            # Takes column privileges and grant options with it.
            sql.SQL("REVOKE ALL ON TABLE {} FROM {} CASCADE").format(qualified, role),
            sql.SQL("GRANT {} ON TABLE {} TO {}").format(privileges, qualified, role),
        ]
    with driver.cursor() as cursor:
        for statement in statements:
            cursor.execute(statement)


def ensure_app_role(engine: Engine, url: str) -> str:
    """Creates the login role of `url`, or brings it back to what it should be.

    `engine` connects to a migrated database as the owner of its tables, who may create
    roles. A role that is there already is changed only if it could be one this made.
    Returns the role's name.
    """
    name, password = _credentials(url)
    values = {"name": name, "schema": SCHEMA, "migrations": MIGRATIONS_TABLE}
    with engine.begin() as connection:
        connection.execute(LOCK)
        exists = _exists_already(connection, name)
        tables = list(connection.scalars(TABLES, values))
        if not tables:
            raise ValueError("there are no tables yet: run the migrations first")
        try:
            _make(connection, name, password, tables, exists=exists)
        except psycopg.errors.InsufficientPrivilege as error:
            raise ValueError(
                f"the role {name!r} could not be prepared: {error.diag.message_primary}"
            ) from None
        # GRANT and REVOKE by one who may not only warn, so what is there is looked at.
        granted = {tuple(row) for row in connection.execute(GRANTED, values)}
        if granted != {(table, p, False) for table in tables for p in TABLE_PRIVILEGES}:
            raise ValueError(
                f"the privileges of the role {name!r} could not be set: run this as the owner "
                "of the tables"
            )
    return name

"""Create the database roles and database (needs a superuser/admin connection).

Used by scripts/dev_db.py and the test suite. In AWS this is done once by infra
(Terraform / RDS master user); migrations then run as the owner role.
"""

from __future__ import annotations

import re

import asyncpg

from app.db.roles import APP_ROLE, OWNER_ROLE, PLATFORM_ROLE

_DB_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def _plain_pg_url(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


async def bootstrap_database(
    admin_url: str,
    db_name: str,
    *,
    owner_password: str,
    app_password: str,
    platform_password: str,
) -> None:
    if not _DB_NAME.match(db_name):
        raise ValueError(f"invalid database name: {db_name!r}")

    conn = await asyncpg.connect(_plain_pg_url(admin_url))
    try:
        owner_pw = await conn.fetchval("SELECT quote_literal($1)", owner_password)
        app_pw = await conn.fetchval("SELECT quote_literal($1)", app_password)
        platform_pw = await conn.fetchval("SELECT quote_literal($1)", platform_password)
        for role, attrs, pw in (
            (OWNER_ROLE, "LOGIN BYPASSRLS", owner_pw),
            (APP_ROLE, "LOGIN NOBYPASSRLS", app_pw),
            (PLATFORM_ROLE, "LOGIN NOBYPASSRLS", platform_pw),
        ):
            exists = await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role)
            verb = "ALTER" if exists else "CREATE"
            await conn.execute(f"{verb} ROLE {role} WITH {attrs} PASSWORD {pw}")
        if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", db_name):
            await conn.execute(f'CREATE DATABASE "{db_name}" OWNER {OWNER_ROLE}')
    finally:
        await conn.close()

    base, _, _ = _plain_pg_url(admin_url).rpartition("/")
    conn = await asyncpg.connect(f"{base}/{db_name}")
    try:
        await conn.execute(f'REVOKE ALL ON DATABASE "{db_name}" FROM PUBLIC')
        await conn.execute(
            f'GRANT CONNECT ON DATABASE "{db_name}" TO {OWNER_ROLE}, {APP_ROLE}, {PLATFORM_ROLE}'
        )
        await conn.execute(f"ALTER SCHEMA public OWNER TO {OWNER_ROLE}")
        await conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        await conn.execute(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}, {PLATFORM_ROLE}")
    finally:
        await conn.close()


async def drop_database(admin_url: str, db_name: str) -> None:
    if not _DB_NAME.match(db_name):
        raise ValueError(f"invalid database name: {db_name!r}")
    conn = await asyncpg.connect(_plain_pg_url(admin_url))
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
    finally:
        await conn.close()

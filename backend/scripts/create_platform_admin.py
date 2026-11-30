"""Create (or reset the password of) a Persyst platform admin.

Usage (from backend/):
    uv run python scripts/create_platform_admin.py --email you@persyst.io --name "Your Name"
You'll be prompted for the password (or pass PERSYST_PLATFORM_ADMIN_PASSWORD).
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select

from app.core.config import get_settings
from app.core.security import ensure_password_policy, hash_password
from app.db.session import Database
from app.platform.models import PlatformAdmin


async def run(email: str, name: str, password: str) -> None:
    settings = get_settings()
    if not settings.platform_database_url:
        raise SystemExit("Set PERSYST_PLATFORM_DATABASE_URL first (scripts/dev_db.py does this).")
    db = Database(settings.platform_database_url)
    try:
        async with db.sessionmaker() as session:
            admin = await session.scalar(select(PlatformAdmin).where(PlatformAdmin.email == email))
            if admin is None:
                session.add(
                    PlatformAdmin(
                        email=email, full_name=name, password_hash=hash_password(password)
                    )
                )
                action = "Created"
            else:
                admin.password_hash = hash_password(password)
                admin.status = "active"
                action = "Updated"
            await session.commit()
        print(f"{action} platform admin {email}")
    finally:
        await db.dispose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--email", required=True)
    parser.add_argument("--name", required=True)
    args = parser.parse_args()
    password = os.environ.get("PERSYST_PLATFORM_ADMIN_PASSWORD") or getpass.getpass("Password: ")
    try:
        ensure_password_policy(password)
    except Exception as exc:
        raise SystemExit(f"Password rejected: {exc}") from None
    asyncio.run(run(args.email.strip().lower(), args.name.strip(), password))


if __name__ == "__main__":
    main()

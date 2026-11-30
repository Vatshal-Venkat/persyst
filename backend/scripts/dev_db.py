"""Start a local PostgreSQL (embedded via pgserver), create roles + database, write .env.

Usage (from backend/):
    uv run python scripts/dev_db.py           # start / reuse, then print URLs
    uv run python scripts/dev_db.py --stop    # stop the server

The data directory lives outside OneDrive/the repo: %LOCALAPPDATA%/persyst/devdb.
If you have Docker or a local Postgres instead, skip this and set the URLs in .env yourself.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.bootstrap import bootstrap_database

BACKEND = Path(__file__).resolve().parents[1]
ENV_FILE = BACKEND / ".env"
DATA_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "persyst" / "devdb"
DB_NAME = "persyst"
OWNER_PW = "persyst_owner_dev"
APP_PW = "persyst_app_dev"


def _read_env() -> dict[str, str]:
    if not ENV_FILE.exists():
        return {}
    out: dict[str, str] = {}
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            out[key.strip()] = value.strip()
    return out


def _write_env(values: dict[str, str]) -> None:
    ENV_FILE.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")


def main() -> None:
    import pgserver  # type: ignore[import-untyped]

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    server = pgserver.get_server(DATA_DIR, cleanup_mode=None)
    if "--stop" in sys.argv:
        server.cleanup()
        print("Stopped dev Postgres.")
        return

    admin_uri = server.get_uri()
    asyncio.run(
        bootstrap_database(admin_uri, DB_NAME, owner_password=OWNER_PW, app_password=APP_PW)
    )
    parts = urlsplit(admin_uri)
    hostport = f"{parts.hostname}:{parts.port}"

    env = _read_env()
    env.setdefault("PERSYST_ENV", "dev")
    env["PERSYST_DATABASE_URL"] = f"postgresql+asyncpg://persyst_app:{APP_PW}@{hostport}/{DB_NAME}"
    env["PERSYST_DATABASE_MIGRATION_URL"] = (
        f"postgresql+asyncpg://persyst_owner:{OWNER_PW}@{hostport}/{DB_NAME}"
    )
    env.setdefault("PERSYST_JWT_SECRET", secrets.token_urlsafe(48))
    env.setdefault("PERSYST_COOKIE_SECURE", "false")
    env.setdefault("PERSYST_EMAIL_BACKEND", "console")
    env.setdefault("PERSYST_PUBLIC_APP_URL", "http://localhost:5173")
    _write_env(env)

    print(f"Dev Postgres running at {hostport} (data: {DATA_DIR})")
    print(f"Wrote {ENV_FILE}")
    print(
        "Next: uv run alembic upgrade head && uv run uvicorn app.main:create_app --factory --reload"
    )


if __name__ == "__main__":
    main()

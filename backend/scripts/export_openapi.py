"""Write the API's OpenAPI schema to frontend/openapi.json (then: cd frontend && npm run gen:api).

Usage (from backend/):  uv run python scripts/export_openapi.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.main import create_app

OUT = Path(__file__).resolve().parents[2] / "frontend" / "openapi.json"


def main() -> None:
    schema = create_app().openapi()
    OUT.write_text(json.dumps(schema, indent=2), encoding="utf-8")
    print(f"Wrote {OUT} ({len(schema['paths'])} paths)")


if __name__ == "__main__":
    main()

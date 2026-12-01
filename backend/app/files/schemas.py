from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel


class FileColumnOut(BaseModel):
    name: str
    type: str


class FileOut(BaseModel):
    """One uploaded table (a CSV, or one sheet of a workbook)."""

    id: uuid.UUID
    filename: str
    table_name: str
    path: str  # what the exposure/schema APIs call it, e.g. "main.sales"
    sheet: str | None
    content_type: str | None
    size_bytes: int
    created_at: datetime
    # Only filled right after an upload.
    rows: int | None = None
    columns: list[FileColumnOut] | None = None

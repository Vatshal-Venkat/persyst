"""Per-tenant secret encryption (envelope encryption over the tenant_keys table)."""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import (
    DekCache,
    KeyProvider,
    blob_key_version,
    new_dek,
    open_sealed,
    seal,
)
from app.sources.models import TenantKey


def source_aad(tenant_id: uuid.UUID, source_id: uuid.UUID) -> bytes:
    return f"persyst:source-secret:{tenant_id}:{source_id}".encode()


class SecretBox:
    def __init__(self, provider: KeyProvider, cache: DekCache | None = None) -> None:
        self.provider = provider
        self.cache = cache or DekCache()

    async def _unwrap(self, tenant_id: uuid.UUID, row: TenantKey) -> bytes:
        cached = self.cache.get(str(tenant_id), row.version)
        if cached is not None:
            return cached
        dek = self.provider.unwrap(row.wrapped_dek)
        self.cache.put(str(tenant_id), row.version, dek)
        return dek

    async def _active_key(self, db: AsyncSession, tenant_id: uuid.UUID) -> tuple[int, bytes]:
        row = await db.scalar(
            select(TenantKey)
            .where(TenantKey.active.is_(True))
            .order_by(TenantKey.version.desc())
            .limit(1)
        )
        if row is not None:
            return row.version, await self._unwrap(tenant_id, row)

        dek = new_dek()
        row = TenantKey(
            tenant_id=tenant_id,
            version=1,
            wrapped_dek=self.provider.wrap(dek),
            key_provider=self.provider.name,
            key_id=self.provider.key_id,
        )
        try:
            async with db.begin_nested():
                db.add(row)
                await db.flush()
        except IntegrityError:
            # Another request created the first key concurrently; use theirs.
            existing = await db.scalar(select(TenantKey).where(TenantKey.version == 1))
            if existing is None:
                raise
            return existing.version, await self._unwrap(tenant_id, existing)
        self.cache.put(str(tenant_id), 1, dek)
        return 1, dek

    async def encrypt(
        self, db: AsyncSession, tenant_id: uuid.UUID, aad: bytes, data: dict[str, Any]
    ) -> bytes:
        version, dek = await self._active_key(db, tenant_id)
        plaintext = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        return seal(dek, version, plaintext, aad)

    async def decrypt(
        self, db: AsyncSession, tenant_id: uuid.UUID, aad: bytes, blob: bytes
    ) -> dict[str, Any]:
        version = blob_key_version(blob)
        row = await db.scalar(select(TenantKey).where(TenantKey.version == version))
        if row is None:
            raise LookupError("encryption key version not found for this tenant")
        dek = await self._unwrap(tenant_id, row)
        data = json.loads(open_sealed(dek, blob, aad))
        if not isinstance(data, dict):
            raise ValueError("unexpected secret payload")
        return data

"""Data sources: create, test, discover, expose, grant access.

Network calls to customer systems never run inside an open DB transaction: we load and
decrypt, commit, call the engine, then write results in a new transaction.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import Request
from pydantic import BaseModel, SecretStr, ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import service as audit
from app.connectors import catalog
from app.connectors.engines import get_engine
from app.connectors.engines.files.store import store_for
from app.connectors.sdk import (
    ConnectorError,
    Engine,
    Preset,
    SchemaSnapshot,
    SourceContext,
    TestReport,
    secret_plaintext,
)
from app.core import metrics
from app.core.errors import AppError, not_found
from app.db.base import utcnow
from app.identity.models import User
from app.identity.principal import Principal
from app.identity.service import Services
from app.sources import schemas as s
from app.sources.keyring import source_aad
from app.sources.models import DataSource, ExposureObject, SchemaSnapshotRow, SourceAccess

KEEP_SNAPSHOTS = 5

PII_PATTERN = re.compile(
    r"(ssn|social_?sec|passw|pwd|secret|token|api_?key|e_?mail|phone|mobile|dob|birth|"
    r"address|street|zip|postal|salary|iban|account_?n|card|cvv|tax_?id|passport|"
    r"national_?id|aadhaar|pan_?n|license)",
    re.IGNORECASE,
)


# ---------------------------------------------------------------- helpers


def _field_errors(exc: ValidationError, prefix: str) -> list[dict[str, Any]]:
    return [
        {"loc": ["body", prefix, *[str(p) for p in err["loc"]]], "message": err["msg"]}
        for err in exc.errors()
    ]


# Config fields that decide where credentials are sent (host, account, URLs).
DESTINATION_FIELDS = (
    "host",
    "port",
    "base_url",
    "url",
    "openapi_url",
    "account",
    "scheme",
    "project_id",
)


def _resolve_preset(preset_id: str) -> tuple[Preset, Engine]:
    preset = catalog.presets().get(preset_id)
    if preset is None or preset.status == "hidden":
        raise AppError(404, "unknown_connector", "That connector doesn't exist.")
    if preset.status == "coming_soon":
        raise AppError(
            409,
            "connector_coming_soon",
            f"{preset.name} isn't available yet. Request it and we'll let you know.",
        )
    engine = get_engine(preset.engine)
    if engine is None:
        raise AppError(409, "connector_coming_soon", f"{preset.name} isn't available yet.")
    return preset, engine


def _validate_config(engine: Engine, preset: Preset, raw: dict[str, Any]) -> BaseModel:
    # Hidden fields are fixed by the preset (e.g. GitHub's API base URL): the client can't set
    # them, and they take the preset's default if it has one.
    user = {k: v for k, v in raw.items() if k not in preset.hidden_fields}
    merged = {**preset.defaults, **user}
    try:
        return engine.config_model.model_validate(merged)
    except ValidationError as exc:
        raise AppError(
            422, "validation_error", "Some fields are invalid.", fields=_field_errors(exc, "config")
        ) from None


def _check_required(preset: Preset, config: BaseModel, secret: BaseModel | None) -> None:
    missing: list[dict[str, Any]] = []
    for name in preset.required_fields:
        for prefix, model in (("config", config), ("secret", secret)):
            if model is None or name not in type(model).model_fields:
                continue
            value = getattr(model, name)
            if isinstance(value, SecretStr):
                value = value.get_secret_value()
            if value in (None, "", [], {}):
                missing.append({"loc": ["body", prefix, name], "message": "Field required"})
    if missing:
        raise AppError(422, "validation_error", "Some fields are invalid.", fields=missing)


def _validate_secret(engine: Engine, raw: dict[str, Any]) -> BaseModel:
    raw = {k: v for k, v in raw.items() if v not in (None, "")}
    try:
        return engine.secret_model.model_validate(raw)
    except ValidationError as exc:
        # Pydantic messages don't include input values; still, keep it generic.
        raise AppError(
            422, "validation_error", "Some fields are invalid.", fields=_field_errors(exc, "secret")
        ) from None


async def _get(db: AsyncSession, source_id: uuid.UUID) -> DataSource:
    # populate_existing: always re-read, never trust an object cached before a commit.
    source = await db.get(DataSource, source_id, populate_existing=True)
    if source is None:
        raise not_found("Source")
    return source


async def _exposed_count(db: AsyncSession, source_id: uuid.UUID) -> int:
    count = await db.scalar(
        select(func.count())
        .select_from(ExposureObject)
        .where(ExposureObject.source_id == source_id)
    )
    return int(count or 0)


async def to_out(db: AsyncSession, source: DataSource) -> s.SourceOut:
    engine = get_engine(source.engine)
    secret_fields = list(engine.secret_model.model_fields) if engine else []
    return s.SourceOut(
        id=source.id,
        name=source.name,
        description=source.description,
        preset_id=source.preset_id,
        engine=source.engine,
        status=source.status,
        profile=source.profile,
        config=source.config,
        secret_fields=secret_fields if source.secret_enc else [],
        access_scope=source.access_scope,
        last_tested_at=source.last_tested_at,
        last_test=TestReport.model_validate(source.last_test) if source.last_test else None,
        last_error=source.last_error,
        schema_synced_at=source.schema_synced_at,
        exposed_count=await _exposed_count(db, source.id),
        created_at=source.created_at,
        updated_at=source.updated_at,
    )


async def _context(
    db: AsyncSession, source: DataSource, svc: Services
) -> tuple[Engine, SourceContext]:
    engine = get_engine(source.engine)
    if engine is None:
        raise AppError(409, "engine_unavailable", "This connector type is no longer available.")
    if source.secret_enc is None:
        raise AppError(409, "missing_credentials", "Add credentials before testing.")
    secret_raw = await svc.box.decrypt(
        db, source.tenant_id, source_aad(source.tenant_id, source.id), source.secret_enc
    )
    ctx = SourceContext(
        tenant_id=source.tenant_id,
        source_id=source.id,
        config=engine.config_model.model_validate(source.config),
        secret=engine.secret_model.model_validate(secret_raw),
        settings=svc.settings,
        profile=source.profile,
        preset=catalog.presets().get(source.preset_id),
    )
    return engine, ctx


def diff_snapshots(old: SchemaSnapshot | None, new: SchemaSnapshot) -> dict[str, Any]:
    if old is None:
        return {}
    before, after = old.by_path(), new.by_path()
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    changed: dict[str, dict[str, list[str]]] = {}
    for path in sorted(set(before) & set(after)):
        old_cols = {c.name for c in before[path].columns}
        new_cols = {c.name for c in after[path].columns}
        if old_cols != new_cols:
            changed[path] = {
                "added_columns": sorted(new_cols - old_cols),
                "removed_columns": sorted(old_cols - new_cols),
            }
    if not (added or removed or changed):
        return {}
    return {"added": added, "removed": removed, "changed": changed}


async def _latest_snapshot(db: AsyncSession, source_id: uuid.UUID) -> SchemaSnapshotRow | None:
    return await db.scalar(
        select(SchemaSnapshotRow)
        .where(SchemaSnapshotRow.source_id == source_id)
        .order_by(SchemaSnapshotRow.version.desc())
        .limit(1)
    )


async def _store_snapshot(db: AsyncSession, source: DataSource, snapshot: SchemaSnapshot) -> None:
    latest = await _latest_snapshot(db, source.id)
    previous = SchemaSnapshot.model_validate(latest.snapshot) if latest else None
    diff = diff_snapshots(previous, snapshot)
    source.schema_synced_at = utcnow()
    if latest is not None and not diff and previous == snapshot:
        return
    version = (latest.version + 1) if latest else 1
    db.add(
        SchemaSnapshotRow(
            tenant_id=source.tenant_id,
            source_id=source.id,
            version=version,
            snapshot=snapshot.model_dump(mode="json"),
            diff=diff,
        )
    )
    await db.execute(
        delete(SchemaSnapshotRow).where(
            SchemaSnapshotRow.source_id == source.id,
            SchemaSnapshotRow.version <= version - KEEP_SNAPSHOTS,
        )
    )


# ---------------------------------------------------------------- CRUD


async def list_sources(db: AsyncSession, principal: Principal) -> list[DataSource]:
    stmt = select(DataSource).order_by(DataSource.name)
    if not principal.is_admin:
        granted = select(SourceAccess.source_id).where(SourceAccess.user_id == principal.user.id)
        stmt = stmt.where(
            DataSource.status == "connected",
            (DataSource.access_scope == "all") | DataSource.id.in_(granted),
        )
    return list(await db.scalars(stmt))


async def get_source(db: AsyncSession, source_id: uuid.UUID) -> DataSource:
    return await _get(db, source_id)


async def create_source(
    db: AsyncSession,
    principal: Principal,
    data: s.SourceCreateIn,
    *,
    request: Request,
    svc: Services,
) -> DataSource:
    preset, engine = _resolve_preset(data.preset_id)
    profile = preset.profile
    if preset.profile_choices:
        if data.profile not in preset.profile_choices:
            raise AppError(
                422,
                "validation_error",
                "Choose a database type.",
                fields=[
                    {"loc": ["body", "profile"], "message": f"one of {preset.profile_choices}"}
                ],
            )
        profile = data.profile
    config = _validate_config(engine, preset, data.config)
    secret = _validate_secret(engine, data.secret)
    _check_required(preset, config, secret)

    source_id = uuid.uuid4()
    source = DataSource(
        id=source_id,
        tenant_id=principal.tenant_id,
        name=data.name.strip(),
        description=data.description,
        engine=engine.key,
        preset_id=preset.id,
        profile=profile,
        config=config.model_dump(mode="json"),
        secret_enc=await svc.box.encrypt(
            db,
            principal.tenant_id,
            source_aad(principal.tenant_id, source_id),
            secret_plaintext(secret),
        ),
        created_by=principal.user.id,
    )
    try:
        async with db.begin_nested():
            db.add(source)
            await db.flush()
    except IntegrityError:
        raise AppError(409, "name_taken", "A source with that name already exists.") from None
    audit.record(
        db,
        tenant_id=principal.tenant_id,
        action="source.created",
        actor_id=principal.user.id,
        target_type="source",
        target_id=source_id,
        details={"name": source.name, "preset": preset.id},
        request=request,
    )
    await db.commit()
    return source


async def update_source(
    db: AsyncSession,
    principal: Principal,
    source_id: uuid.UUID,
    data: s.SourceUpdateIn,
    *,
    request: Request,
) -> DataSource:
    source = await _get(db, source_id)
    changes: list[str] = []
    if data.name is not None and data.name.strip() != source.name:
        source.name = data.name.strip()
        changes.append("name")
    if data.description is not None and data.description != source.description:
        source.description = data.description
        changes.append("description")
    if data.config is not None:
        preset, engine = _resolve_preset(source.preset_id)
        config = _validate_config(engine, preset, {**source.config, **data.config})
        dumped = config.model_dump(mode="json")
        if dumped != source.config:
            # Credentials are bound to where they were meant to go: if the destination
            # changes, drop them so nobody can redirect a stored token to their own server.
            moved = any(dumped.get(key) != source.config.get(key) for key in DESTINATION_FIELDS)
            if moved and source.secret_enc is not None:
                source.secret_enc = None
                changes.append("credentials_cleared")
            source.config = dumped
            source.config_version += 1
            if source.status != "disabled":
                source.status = "draft"  # connection details changed: test again
            changes.append("config")
    if changes:
        try:
            async with db.begin_nested():
                await db.flush()
        except IntegrityError:
            raise AppError(409, "name_taken", "A source with that name already exists.") from None
        audit.record(
            db,
            tenant_id=principal.tenant_id,
            action="source.updated",
            actor_id=principal.user.id,
            target_type="source",
            target_id=source.id,
            details={"fields": changes},
            request=request,
        )
    await db.commit()
    return source


async def replace_secret(
    db: AsyncSession,
    principal: Principal,
    source_id: uuid.UUID,
    data: s.SecretUpdateIn,
    *,
    request: Request,
    svc: Services,
) -> DataSource:
    source = await _get(db, source_id)
    preset, engine = _resolve_preset(source.preset_id)
    secret = _validate_secret(engine, data.secret)
    _check_required(preset, engine.config_model.model_validate(source.config), secret)
    source.secret_enc = await svc.box.encrypt(
        db, source.tenant_id, source_aad(source.tenant_id, source.id), secret_plaintext(secret)
    )
    source.config_version += 1
    if source.status != "disabled":
        source.status = "draft"
    audit.record(
        db,
        tenant_id=principal.tenant_id,
        action="source.credentials_replaced",
        actor_id=principal.user.id,
        target_type="source",
        target_id=source.id,
        request=request,
    )
    await db.commit()
    return source


async def set_enabled(
    db: AsyncSession, principal: Principal, source_id: uuid.UUID, enabled: bool, *, request: Request
) -> DataSource:
    source = await _get(db, source_id)
    if enabled and source.status == "disabled":
        last_ok = bool(source.last_test) and TestReport.model_validate(source.last_test).ok
        source.status = "connected" if last_ok else "draft"
    elif not enabled:
        source.status = "disabled"
    audit.record(
        db,
        tenant_id=principal.tenant_id,
        action="source.enabled" if enabled else "source.disabled",
        actor_id=principal.user.id,
        target_type="source",
        target_id=source.id,
        request=request,
    )
    await db.commit()
    return source


async def delete_source(
    db: AsyncSession,
    principal: Principal,
    source_id: uuid.UUID,
    *,
    request: Request,
    svc: Services | None = None,
) -> None:
    source = await _get(db, source_id)
    name = source.name
    tenant_id, engine_key = source.tenant_id, source.engine
    await db.delete(source)
    audit.record(
        db,
        tenant_id=principal.tenant_id,
        action="source.deleted",
        actor_id=principal.user.id,
        target_type="source",
        target_id=source_id,
        details={"name": name},
        request=request,
    )
    await db.commit()
    if engine_key == "files" and svc is not None:
        # Uploaded files are customer data: remove them with the source.
        store_for(svc.settings).delete_source(tenant_id, source_id)


# ---------------------------------------------------------------- test & discovery


async def test_source(
    db: AsyncSession, principal: Principal, source_id: uuid.UUID, *, request: Request, svc: Services
) -> tuple[DataSource, TestReport]:
    source = await _get(db, source_id)
    engine, ctx = await _context(db, source, svc)
    tested_version = source.config_version
    await db.commit()  # release the DB connection during the network round trip

    report = await engine.test_connection(ctx)
    metrics.connector_test(engine.key, report.ok)
    snapshot: SchemaSnapshot | None = None
    discovery_error: str | None = None
    if report.ok:
        try:
            snapshot = await engine.discover(ctx)
        except ConnectorError as exc:
            discovery_error = str(exc)

    source = await _get(db, source_id)
    if source.config_version != tested_version:
        raise AppError(409, "source_changed", "The source changed during the test. Try again.")
    source.last_tested_at = utcnow()
    source.last_test = report.model_dump(mode="json")
    if report.ok:
        if source.status != "disabled":
            source.status = "connected"
        source.last_error = discovery_error
        if snapshot is not None:
            await _store_snapshot(db, source, snapshot)
    else:
        failure = report.first_failure
        if source.status != "disabled":
            source.status = "error"
        source.last_error = failure.detail if failure else "Connection test failed."
    audit.record(
        db,
        tenant_id=principal.tenant_id,
        action="source.tested",
        actor_id=principal.user.id,
        target_type="source",
        target_id=source.id,
        details={"ok": report.ok},
        request=request,
    )
    await db.commit()
    return source, report


async def refresh_schema(
    db: AsyncSession, principal: Principal, source_id: uuid.UUID, *, request: Request, svc: Services
) -> DataSource:
    source = await _get(db, source_id)
    if source.status != "connected":
        raise AppError(409, "not_connected", "Test the connection successfully first.")
    engine, ctx = await _context(db, source, svc)
    await db.commit()
    try:
        snapshot = await engine.discover(ctx)
    except ConnectorError as exc:
        source = await _get(db, source_id)
        source.last_error = str(exc)
        await db.commit()
        raise AppError(502, "discovery_failed", str(exc)) from None
    source = await _get(db, source_id)
    await _store_snapshot(db, source, snapshot)
    source.last_error = None
    audit.record(
        db,
        tenant_id=principal.tenant_id,
        action="source.schema_refreshed",
        actor_id=principal.user.id,
        target_type="source",
        target_id=source.id,
        request=request,
    )
    await db.commit()
    return source


# ---------------------------------------------------------------- schema & exposure


async def get_schema(db: AsyncSession, source_id: uuid.UUID) -> s.SchemaOut:
    source = await _get(db, source_id)
    latest = await _latest_snapshot(db, source_id)
    exposures = {
        e.path: e
        for e in await db.scalars(
            select(ExposureObject).where(ExposureObject.source_id == source_id)
        )
    }
    if latest is None:
        return s.SchemaOut(
            synced_at=source.schema_synced_at,
            version=None,
            truncated=False,
            diff={},
            stale_exposures=sorted(exposures),
            objects=[],
        )
    snapshot = SchemaSnapshot.model_validate(latest.snapshot)
    objects: list[s.SchemaObjectOut] = []
    for obj in snapshot.objects:
        exp = exposures.get(obj.path)
        col_settings = {c["name"]: c for c in (exp.columns if exp else [])}
        objects.append(
            s.SchemaObjectOut(
                path=obj.path,
                kind=obj.kind,
                name=obj.name,
                namespace=obj.namespace,
                row_estimate=obj.row_estimate,
                exposed=exp is not None and exp.enabled,
                description=exp.description if exp else None,
                synonyms=exp.synonyms if exp else [],
                source_description=obj.description,
                details=obj.meta,
                requires_confirmation=obj.requires_confirmation,
                confirmed=bool(
                    exp is not None
                    and exp.confirmed_at is not None
                    and exp.fingerprint == obj.fingerprint()
                ),
                needs_review=bool(
                    exp is not None and obj.drift_gated and exp.fingerprint != obj.fingerprint()
                ),
                fingerprint=obj.fingerprint(),
                columns=[
                    s.ColumnOut(
                        name=c.name,
                        type=c.type,
                        nullable=c.nullable,
                        hidden=bool(col_settings.get(c.name, {}).get("hidden", False)),
                        description=col_settings.get(c.name, {}).get("description"),
                        pii_suspect=bool(PII_PATTERN.search(c.name)),
                    )
                    for c in obj.columns
                ],
            )
        )
    present = {o.path for o in snapshot.objects}
    return s.SchemaOut(
        synced_at=source.schema_synced_at,
        version=latest.version,
        truncated=snapshot.truncated,
        diff=latest.diff,
        stale_exposures=sorted(p for p in exposures if p not in present),
        objects=objects,
    )


async def set_exposure(
    db: AsyncSession,
    principal: Principal,
    source_id: uuid.UUID,
    data: s.ExposureIn,
    *,
    request: Request,
) -> s.SchemaOut:
    await _get(db, source_id)
    latest = await _latest_snapshot(db, source_id)
    if latest is None:
        raise AppError(409, "no_schema", "Test the connection to discover tables first.")
    objects = SchemaSnapshot.model_validate(latest.snapshot).by_path()

    errors: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, item in enumerate(data.objects):
        obj = objects.get(item.path)
        if obj is None:
            errors.append({"loc": ["body", "objects", str(i), "path"], "message": "not found"})
            continue
        if item.path in seen:
            errors.append({"loc": ["body", "objects", str(i), "path"], "message": "duplicate"})
        seen.add(item.path)
        known = {c.name for c in obj.columns}
        for j, col in enumerate(item.columns):
            if col.name not in known:
                errors.append(
                    {
                        "loc": ["body", "objects", str(i), "columns", str(j), "name"],
                        "message": "unknown column",
                    }
                )
    if errors:
        raise AppError(
            422, "validation_error", "Some objects or columns don't exist.", fields=errors
        )

    previous = {
        e.path: e
        for e in await db.scalars(
            select(ExposureObject).where(ExposureObject.source_id == source_id)
        )
    }
    confirmations: dict[str, tuple[datetime | None, uuid.UUID | None]] = {}
    unconfirmed: list[dict[str, Any]] = []
    newly_confirmed: list[str] = []
    stale: list[dict[str, Any]] = []
    for i, item in enumerate(data.objects):
        obj = objects[item.path]
        if item.fingerprint and item.fingerprint != obj.fingerprint():
            stale.append({"loc": ["body", "objects", str(i), "fingerprint"], "message": "changed"})
            continue
        prev_exp = previous.get(item.path)
        if (
            obj.drift_gated
            and prev_exp is not None
            and prev_exp.fingerprint is not None
            and prev_exp.fingerprint != obj.fingerprint()
            and not item.confirm
        ):
            # A tool/operation that changed since it was approved isn't silently re-approved
            # by saving something else: the admin must review and confirm it.
            unconfirmed.append(
                {
                    "loc": ["body", "objects", str(i), "confirm"],
                    "message": "this changed since it was approved; review and confirm it",
                }
            )
            continue
        if not obj.requires_confirmation:
            confirmations[item.path] = (None, None)
            continue
        prev = previous.get(item.path)
        if (
            prev is not None
            and prev.confirmed_at is not None
            and prev.fingerprint == obj.fingerprint()
        ):
            confirmations[item.path] = (prev.confirmed_at, prev.confirmed_by)
        elif item.confirm:
            confirmations[item.path] = (datetime.now(UTC), principal.user.id)
            newly_confirmed.append(item.path)
        else:
            unconfirmed.append(
                {
                    "loc": ["body", "objects", str(i), "confirm"],
                    "message": "this may change data; confirm it is a read-only operation",
                }
            )
    if stale:
        raise AppError(
            409,
            "schema_changed",
            "Some items changed since you loaded this page. Reload and review them.",
            fields=stale,
        )
    if unconfirmed:
        raise AppError(
            422,
            "confirmation_required",
            "Some tools aren't marked read-only. Confirm each one doesn't modify data.",
            fields=unconfirmed,
        )

    await db.execute(delete(ExposureObject).where(ExposureObject.source_id == source_id))
    for item in data.objects:
        obj = objects[item.path]
        confirmed_at, confirmed_by = confirmations[item.path]
        db.add(
            ExposureObject(
                tenant_id=principal.tenant_id,
                source_id=source_id,
                kind=obj.kind,
                path=item.path,
                enabled=True,
                description=item.description,
                synonyms=[x.strip() for x in item.synonyms if x.strip()],
                columns=[c.model_dump() for c in item.columns if c.hidden or c.description],
                fingerprint=obj.fingerprint(),
                confirmed_at=confirmed_at,
                confirmed_by=confirmed_by,
            )
        )
    for path in newly_confirmed:
        audit.record(
            db,
            tenant_id=principal.tenant_id,
            action="source.tool_confirmed_read_only",
            actor_id=principal.user.id,
            target_type="source",
            target_id=source_id,
            details={"path": path[:200]},
            request=request,
        )
    audit.record(
        db,
        tenant_id=principal.tenant_id,
        action="source.exposure_updated",
        actor_id=principal.user.id,
        target_type="source",
        target_id=source_id,
        details={
            "objects": len(data.objects),
            "hidden_columns": sum(1 for o in data.objects for c in o.columns if c.hidden),
        },
        request=request,
    )
    await db.commit()
    return await get_schema(db, source_id)


# ---------------------------------------------------------------- access


async def get_access(db: AsyncSession, source_id: uuid.UUID) -> s.AccessOut:
    source = await _get(db, source_id)
    user_ids = list(
        await db.scalars(select(SourceAccess.user_id).where(SourceAccess.source_id == source_id))
    )
    return s.AccessOut(scope=source.access_scope, user_ids=user_ids)


async def set_access(
    db: AsyncSession,
    principal: Principal,
    source_id: uuid.UUID,
    data: s.AccessIn,
    *,
    request: Request,
) -> s.AccessOut:
    source = await _get(db, source_id)
    user_ids = list(dict.fromkeys(data.user_ids))
    if data.scope == "users" and user_ids:
        found = set(await db.scalars(select(User.id).where(User.id.in_(user_ids))))
        missing = [str(u) for u in user_ids if u not in found]
        if missing:
            raise AppError(422, "unknown_users", f"Unknown users: {', '.join(missing)}")
    source.access_scope = data.scope
    await db.execute(delete(SourceAccess).where(SourceAccess.source_id == source_id))
    if data.scope == "users":
        for user_id in user_ids:
            db.add(
                SourceAccess(tenant_id=principal.tenant_id, source_id=source_id, user_id=user_id)
            )
    audit.record(
        db,
        tenant_id=principal.tenant_id,
        action="source.access_updated",
        actor_id=principal.user.id,
        target_type="source",
        target_id=source_id,
        details={"scope": data.scope, "users": len(user_ids) if data.scope == "users" else None},
        request=request,
    )
    await db.commit()
    return await get_access(db, source_id)

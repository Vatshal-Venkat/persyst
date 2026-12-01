"""Document engine (MongoDB): staged connection test, collection discovery by sampling, and
read-only aggregation tools for the LLM.

Every pipeline goes through `validator.validate_pipeline` (stage allowlist, exposed
collections only, hidden fields stripped) before it is sent; execution adds maxTimeMS, no disk
use, a secondary-preferred read preference and a row cap.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any, ClassVar

from app.connectors.engines.document.client import (
    MongoTargets,
    classify_error,
    make_client,
    query_error_message,
    resolve_targets,
    write_privileges,
)
from app.connectors.engines.document.models import MongoConfig, MongoSecret
from app.connectors.engines.document.schema import documents_to_result, infer_columns
from app.connectors.engines.document.validator import (
    FieldPolicy,
    MongoPolicy,
    display_query,
    is_hidden,
    strip_hidden,
    validate_pipeline,
)
from app.connectors.results import QueryResult, ResultColumn
from app.connectors.sdk import (
    ConnectorError,
    ExposedColumn,
    ExposedItem,
    ObjectInfo,
    SchemaSnapshot,
    SourceContext,
    StageRecorder,
    TestReport,
    ToolEngine,
    ToolRejected,
    ToolRun,
    ToolSpec,
)

MAX_COLLECTIONS = 500
SAMPLED_COLLECTIONS = 200  # only the first N collections are sampled for fields
SAMPLE_SIZE = 100

STAGES = [
    ("network", "Host reachable"),
    ("tls", "Encrypted connection"),
    ("auth", "Signed in"),
    ("privileges", "Read-only access"),
    ("metadata", "Collections visible"),
]
_ORDER = [key for key, _ in STAGES]
UNENCRYPTED = "This connection is not encrypted (allowed in development only)."
_SYSTEM_FILTER = {"name": {"$not": {"$regex": r"^system\."}}}


def _config(ctx: SourceContext) -> MongoConfig:
    cfg = ctx.config
    assert isinstance(cfg, MongoConfig)  # noqa: S101
    return cfg


async def _close(client: Any) -> None:
    with contextlib.suppress(Exception):  # closing a possibly broken client
        await client.close()


def _hidden_fields(item: ExposedItem) -> frozenset[str]:
    """Discovered fields the admin hid (exposed columns already exclude them)."""
    visible = {c.name for c in item.columns}
    fields = item.meta.get("fields") or []
    return frozenset(f for f in fields if isinstance(f, str) and f not in visible)


def _field_policy(item: ExposedItem) -> FieldPolicy:
    hidden = _hidden_fields(item)
    visible = frozenset(c.name for c in item.columns if not is_hidden(c.name, hidden))
    return FieldPolicy(visible=visible, hidden=hidden)


def _visible_columns(item: ExposedItem) -> list[ExposedColumn]:
    """Visible columns minus those inside a hidden parent (they're stripped anyway)."""
    hidden = _hidden_fields(item)
    return [c for c in item.columns if not is_hidden(c.name, hidden)]


def _collections(exposed: list[ExposedItem]) -> dict[str, ExposedItem]:
    return {item.path: item for item in exposed if item.kind == "collection"}


class DocumentEngine(ToolEngine):
    key = "document"
    config_model = MongoConfig
    secret_model = MongoSecret
    profiles: ClassVar[frozenset[str]] = frozenset({"mongodb"})

    # ------------------------------------------------------------ connection

    async def _connect(self, ctx: SourceContext) -> tuple[Any, MongoTargets]:
        targets = await resolve_targets(ctx)  # SSRF check (ConnectorError on failure)
        client = make_client(ctx, targets)  # TLS policy (ConnectorError on failure)
        try:
            # Checking out a connection authenticates, so this covers network, TLS and auth.
            await asyncio.wait_for(
                client.admin.command("ping"), timeout=ctx.settings.connector_timeout_seconds + 2
            )
        except Exception as exc:
            await _close(client)
            stage, message = classify_error(exc)
            raise ConnectorError(ctx.scrub(message), stage=stage) from None
        return client, targets

    async def test_connection(self, ctx: SourceContext) -> TestReport:
        cfg = _config(ctx)
        rec = StageRecorder(STAGES)
        try:
            client, targets = await self._connect(ctx)
        except ConnectorError as exc:
            failed = exc.stage or "network"
            for key in _ORDER[: _ORDER.index(failed)]:
                if key == "tls" and cfg.tls == "disable":
                    rec.warn("tls", UNENCRYPTED)
                else:
                    rec.passed(key)
            rec.fail(failed, str(exc))
            return rec.report()

        rec.passed("network", targets.describe()[:300])
        if cfg.tls == "disable":
            rec.warn("tls", UNENCRYPTED)
        else:
            rec.passed("tls", "Certificate verified")
        rec.passed("auth", f"as {cfg.username}")

        current = "privileges"
        try:
            db = client.get_database(cfg.database)
            status = await db.command({"connectionStatus": 1, "showPrivileges": True})
            findings = write_privileges(status)
            if findings:
                rec.warn(
                    "privileges",
                    "This user can change data ("
                    + "; ".join(findings[:3])
                    + "). Persyst only reads, but a user with only the 'read' role is "
                    "strongly recommended.",
                )
            else:
                rec.passed("privileges", "Read-only")

            current = "metadata"
            names = await self._collection_infos(db)
            if names:
                truncated = len(names) > MAX_COLLECTIONS
                count = min(len(names), MAX_COLLECTIONS)
                rec.passed("metadata", f"{count}{'+' if truncated else ''} collections")
            else:
                rec.warn("metadata", "No collections are visible to this user.")
        except Exception as exc:
            rec.fail(current, ctx.scrub(f"Couldn't read metadata ({type(exc).__name__})."))
        finally:
            await _close(client)
        return rec.report()

    async def _collection_infos(self, db: Any) -> list[dict[str, Any]]:
        cursor = await db.list_collections(
            filter=_SYSTEM_FILTER, nameOnly=True, authorizedCollections=True
        )
        infos = await cursor.to_list(MAX_COLLECTIONS + 1)
        return sorted(infos, key=lambda info: str(info.get("name", "")))

    async def discover(self, ctx: SourceContext) -> SchemaSnapshot:
        cfg = _config(ctx)
        client, _ = await self._connect(ctx)
        timeout_ms = int(ctx.settings.connector_timeout_seconds * 1000)
        try:
            db = client.get_database(cfg.database)
            infos = await self._collection_infos(db)
            objects = []
            for index, info in enumerate(infos[:MAX_COLLECTIONS]):
                name = str(info.get("name", ""))
                kind = str(info.get("type", "collection"))
                if not name:
                    continue
                coll = db.get_collection(name)
                estimate = None
                columns = []
                if kind == "collection":
                    with contextlib.suppress(Exception):
                        estimate = int(await coll.estimated_document_count(maxTimeMS=timeout_ms))
                if index < SAMPLED_COLLECTIONS:
                    with contextlib.suppress(Exception):
                        cursor = await coll.aggregate(
                            [{"$sample": {"size": SAMPLE_SIZE}}], maxTimeMS=timeout_ms
                        )
                        columns = infer_columns(await cursor.to_list(SAMPLE_SIZE))
                objects.append(
                    ObjectInfo(
                        path=name,
                        kind="collection",
                        name=name,
                        namespace=cfg.database,
                        columns=columns,
                        row_estimate=estimate,
                        description="View" if kind == "view" else None,
                        meta={"type": kind, "fields": [c.name for c in columns]},
                    )
                )
            return SchemaSnapshot(objects=objects, truncated=len(infos) > MAX_COLLECTIONS)
        except Exception as exc:
            raise ConnectorError(
                ctx.scrub(f"Schema discovery failed ({type(exc).__name__}).")
            ) from None
        finally:
            await _close(client)

    # ------------------------------------------------------------ tools

    def build_tools(self, ctx: SourceContext, exposed: list[ExposedItem]) -> list[ToolSpec]:
        names = sorted(_collections(exposed))
        if not names:
            return []
        max_rows = ctx.settings.query_max_rows
        collection = {"type": "string", "enum": names}
        return [
            ToolSpec(
                action="list_collections",
                description="List the MongoDB collections you may query, with descriptions.",
                parameters={"type": "object", "properties": {}, "additionalProperties": False},
            ),
            ToolSpec(
                action="describe_collection",
                description="Fields (dotted paths for nested documents) and types of one "
                "collection.",
                parameters={
                    "type": "object",
                    "properties": {"name": collection},
                    "required": ["name"],
                    "additionalProperties": False,
                },
            ),
            ToolSpec(
                action="run_mongo",
                description=(
                    "Run ONE read-only MongoDB aggregation pipeline on a collection. Allowed "
                    "stages: $match, $project, $group, $sort, $limit, $skip, $unwind, $count, "
                    "$addFields/$set, $unset, $sortByCount, $bucket, $bucketAuto, $facet, "
                    "$lookup/$graphLookup/$unionWith (listed collections only), $replaceRoot, "
                    "$replaceWith, $sample, $setWindowFields, $densify, $fill. Only the listed "
                    'fields exist. For ObjectIds and dates use {"$oid": "..."} and '
                    '{"$date": "2024-01-31T00:00:00Z"}. Prefer $group aggregates; results '
                    f"over {max_rows} documents are cut off."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "collection": collection,
                        "pipeline": {
                            "type": "array",
                            "items": {"type": "object"},
                            "maxItems": 30,
                        },
                    },
                    "required": ["collection", "pipeline"],
                    "additionalProperties": False,
                },
            ),
        ]

    async def call_tool(
        self,
        ctx: SourceContext,
        action: str,
        args: dict[str, Any],
        exposed: list[ExposedItem],
        *,
        max_rows: int,
    ) -> ToolRun:
        collections = _collections(exposed)
        if action == "list_collections":
            return self._list(collections)
        if action == "describe_collection":
            return self._describe(collections, args.get("name"))
        if action == "run_mongo":
            return await self._run(ctx, collections, args, max_rows)
        raise ToolRejected("unknown_tool", f"Unknown tool {action!r}.")

    def _list(self, collections: dict[str, ExposedItem]) -> ToolRun:
        rows: list[list[Any]] = [
            [
                item.path,
                item.description,
                ", ".join(item.synonyms) or None,
                item.row_estimate,
                len(_visible_columns(item)),
            ]
            for item in collections.values()
        ]
        result = QueryResult(
            columns=[
                ResultColumn(name="collection", type="string"),
                ResultColumn(name="description", type="string"),
                ResultColumn(name="also_called", type="string"),
                ResultColumn(name="approx_documents", type="int"),
                ResultColumn(name="fields", type="int"),
            ],
            rows=rows,
            truncated=False,
            duration_ms=0,
        )
        return ToolRun(result=result, display_query="list collections")

    def _describe(self, collections: dict[str, ExposedItem], name: Any) -> ToolRun:
        item = collections.get(name) if isinstance(name, str) else None
        if item is None:
            available = ", ".join(sorted(collections)) or "none"
            raise ToolRejected("unknown_collection", f"Unknown collection. Available: {available}.")
        result = QueryResult(
            columns=[
                ResultColumn(name="field", type="string"),
                ResultColumn(name="type", type="string"),
                ResultColumn(name="description", type="string"),
            ],
            rows=[[c.name, c.type, c.description] for c in _visible_columns(item)],
            truncated=False,
            duration_ms=0,
        )
        return ToolRun(result=result, display_query=f"describe {item.path}")

    async def _run(
        self,
        ctx: SourceContext,
        collections: dict[str, ExposedItem],
        args: dict[str, Any],
        max_rows: int,
    ) -> ToolRun:
        policy = MongoPolicy(
            collections={path: _field_policy(item) for path, item in collections.items()},
            max_rows=max_rows,
        )
        checked = validate_pipeline(args.get("collection"), args.get("pipeline"), policy)
        shown = display_query(checked.collection, checked.display)

        cfg = _config(ctx)
        client, _ = await self._connect(ctx)
        started = time.perf_counter()
        timeout = ctx.settings.query_timeout_seconds
        try:
            coll = client.get_database(cfg.database).get_collection(checked.collection)

            async def run() -> list[Any]:
                cursor = await coll.aggregate(
                    checked.pipeline,
                    maxTimeMS=int(timeout * 1000),
                    allowDiskUse=False,
                    batchSize=min(max_rows + 1, 1000),
                )
                return list(await cursor.to_list(max_rows + 1))

            docs = await asyncio.wait_for(run(), timeout=timeout + 5)
        except Exception as exc:
            raise ConnectorError(ctx.scrub(query_error_message(exc)), stage="query") from None
        finally:
            await _close(client)
        duration = int((time.perf_counter() - started) * 1000)
        # Safety net: the allowlist projection already dropped everything not visible; also
        # drop known-hidden paths of the queried collection from the output. (Output keys
        # can't be limited to source fields: $group/$count produce new ones.)
        hidden = _hidden_fields(collections[checked.collection])
        docs = [strip_hidden(doc, hidden) for doc in docs]
        return ToolRun(result=documents_to_result(docs, max_rows, duration), display_query=shown)

    def digest(self, ctx: SourceContext, exposed: list[ExposedItem]) -> str:
        lines = []
        for item in _collections(exposed).values():
            head = f"- {item.path} (collection"
            if item.row_estimate is not None:
                head += f", ~{item.row_estimate} documents"
            head += ")"
            if item.description:
                head += f": {item.description[:300]}"
            if item.synonyms:
                head += f" [also called: {', '.join(item.synonyms)}]"
            lines.append(head)
            fields = ", ".join(f"{c.name} {c.type}" for c in _visible_columns(item)[:80])
            if fields:
                lines.append(f"  fields: {fields}")
        return "\n".join(lines)

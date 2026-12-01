"""Document engine (MongoDB) without a server: client construction, SSRF checks (incl. SRV),
staged test, discovery/field inference, tools with a fake pymongo client, result conversion.

No MongoDB server is available on this machine, so pymongo is replaced by a fake client
injected through `ctx.extras["mongo_client_factory"]`.
"""

from __future__ import annotations

import datetime as dt
import uuid
from pathlib import Path
from typing import Any

import pytest
from bson import Decimal128, ObjectId
from pydantic import ValidationError
from pymongo.errors import ExecutionTimeout, OperationFailure, ServerSelectionTimeoutError

from app.connectors import catalog
from app.connectors.engines import ENGINES
from app.connectors.engines.document import client as mongo_client
from app.connectors.engines.document.client import (
    classify_error,
    query_error_message,
    write_privileges,
)
from app.connectors.engines.document.engine import DocumentEngine
from app.connectors.engines.document.models import MongoConfig, MongoSecret
from app.connectors.engines.document.schema import documents_to_result, infer_columns
from app.connectors.guards import args as args_guard
from app.connectors.guards.network import resolve_target as real_resolve_target
from app.connectors.sdk import (
    ConnectorError,
    ExposedColumn,
    ExposedItem,
    SourceContext,
    StageStatus,
    ToolRejected,
)
from app.core.config import Settings
from tests.conftest import TEST_MASTER_KEY

PASSWORD = "s3cret-Pa55word!"
PUBLIC_IP = "203.0.113.7"  # TEST-NET-3: treated as public by the guard, never contacted


def make_settings(**kw: Any) -> Settings:
    base: dict[str, Any] = {
        "connector_allow_private_hosts": False,
        "connector_require_tls": True,
    }
    base.update(kw)
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        env="test",
        database_url="postgresql+asyncpg://unused/unused",
        jwt_secret="test-secret-" + "x" * 40,  # type: ignore[arg-type]
        master_key=TEST_MASTER_KEY,  # type: ignore[arg-type]
        **base,
    )


# ---------------------------------------------------------------- fake pymongo


class FakeCursor:
    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self.docs = docs

    async def to_list(self, length: int | None = None) -> list[dict[str, Any]]:
        return self.docs[:length] if length is not None else list(self.docs)


class FakeServer:
    """Collections and canned answers; records what the engine sent."""

    def __init__(self) -> None:
        self.collections: dict[str, list[dict[str, Any]]] = {}
        self.views: set[str] = set()
        self.status: dict[str, Any] = {"authInfo": {"authenticatedUserPrivileges": []}}
        self.ping_error: BaseException | None = None
        self.aggregate_error: BaseException | None = None
        self.aggregates: list[tuple[str, list[Any], dict[str, Any]]] = []
        self.clients: list[FakeClient] = []


class FakeCollection:
    def __init__(self, server: FakeServer, name: str) -> None:
        self.server, self.name = server, name

    async def aggregate(self, pipeline: list[Any], **kwargs: Any) -> FakeCursor:
        self.server.aggregates.append((self.name, pipeline, kwargs))
        if self.server.aggregate_error is not None:
            raise self.server.aggregate_error
        docs = self.server.collections.get(self.name, [])
        first = pipeline[0] if pipeline else {}
        if "$project" in first:  # emulate MongoDB's inclusion projection
            docs = [_project(doc, first["$project"]) for doc in docs]
        return FakeCursor(docs)

    async def estimated_document_count(self, **kwargs: Any) -> int:
        return len(self.server.collections.get(self.name, []))


def _pick(value: Any, parts: list[str]) -> Any:
    """Value at a dotted path, mapping over arrays like MongoDB; _MISSING if absent."""
    if not parts:
        return value
    if isinstance(value, list):
        picked = [_pick(v, parts) for v in value if isinstance(v, dict)]
        return [v for v in picked if v is not _MISSING]
    if isinstance(value, dict) and parts[0] in value:
        return _pick(value[parts[0]], parts[1:])
    return _MISSING


def _project(doc: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for path, flag in spec.items():
        if flag != 1:
            continue
        parts = path.split(".")
        value = _pick(doc, parts)
        if value is _MISSING:
            continue
        if len(parts) == 1:
            out[path] = value
        else:  # rebuild the nested shape (good enough for these fixtures)
            nested = _pick(doc, parts[:1])
            if isinstance(nested, list):
                out[parts[0]] = [_project(d, {".".join(parts[1:]): 1}) for d in nested]
            else:
                inner = _project(
                    nested if isinstance(nested, dict) else {}, {".".join(parts[1:]): 1}
                )
                out.setdefault(parts[0], {}).update(inner)
    return out


_MISSING = object()


class FakeDatabase:
    def __init__(self, server: FakeServer) -> None:
        self.server = server

    async def command(self, cmd: Any) -> dict[str, Any]:
        if cmd == "ping":
            if self.server.ping_error is not None:
                raise self.server.ping_error
            return {"ok": 1}
        return self.server.status

    async def list_collections(self, **kwargs: Any) -> FakeCursor:
        infos = [
            {"name": name, "type": "view" if name in self.server.views else "collection"}
            for name in self.server.collections
        ]
        return FakeCursor(infos)

    def get_collection(self, name: str) -> FakeCollection:
        return FakeCollection(self.server, name)


class FakeClient:
    def __init__(self, server: FakeServer, kwargs: dict[str, Any]) -> None:
        self.server, self.kwargs = server, kwargs
        self.admin = FakeDatabase(server)
        self.closed = False
        server.clients.append(self)

    def get_database(self, name: str) -> FakeDatabase:
        return FakeDatabase(self.server)

    async def close(self) -> None:
        self.closed = True


@pytest.fixture
def server() -> FakeServer:
    srv = FakeServer()
    srv.collections = {
        "orders": [
            {
                "_id": ObjectId("65a1b2c3d4e5f60718293a4b"),
                "status": "paid",
                "total": Decimal128("12.50"),
                "created_at": dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.UTC),
                "customer": {"name": "Ada", "email": "ada@example.com"},
            },
            {
                "_id": ObjectId("65a1b2c3d4e5f60718293a4c"),
                "status": "open",
                "items": [{"sku": "A"}],
            },
        ],
        "users": [{"_id": 1, "name": "Ada", "password_hash": "x"}],
    }
    return srv


def make_ctx(server: FakeServer, settings: Settings | None = None, **config: Any) -> SourceContext:
    cfg = {"host": PUBLIC_IP, "database": "shop", "username": "reader", **config}
    return SourceContext(
        tenant_id=uuid.uuid4(),
        source_id=uuid.uuid4(),
        config=MongoConfig.model_validate(cfg),
        secret=MongoSecret.model_validate({"password": PASSWORD}),
        settings=settings or make_settings(),
        profile="mongodb",
        extras={"mongo_client_factory": lambda **kw: FakeClient(server, kw)},
    )


ORDERS = ExposedItem(
    path="orders",
    kind="collection",
    name="orders",
    description="Customer orders",
    synonyms=("sales",),
    columns=(
        ExposedColumn("_id", "objectId"),
        ExposedColumn("status", "string", "paid/open"),
        ExposedColumn("total", "decimal"),
        ExposedColumn("customer.name", "string"),
    ),
    row_estimate=2,
    meta={
        "type": "collection",
        "fields": ["_id", "status", "total", "customer.name", "customer.email"],
    },
)
USERS = ExposedItem(
    path="users",
    kind="collection",
    name="users",
    description=None,
    synonyms=(),
    columns=(ExposedColumn("_id", "int"), ExposedColumn("name", "string")),
    row_estimate=1,
    meta={"type": "collection", "fields": ["_id", "name", "password_hash"]},
)
EXPOSED = [ORDERS, USERS]


# ---------------------------------------------------------------- config


@pytest.mark.parametrize(
    "host",
    [
        "mongodb://evil.example.com",
        "mongodb+srv://cluster0.example.com",
        "user:pw@db.example.com",
        "db.example.com/admin",
        "a.example.com,b.example.com",
        "db.example.com?authSource=x",
        "2130706433",
        "not a host",
    ],
)
def test_config_rejects_uris_and_tricks(host: str) -> None:
    with pytest.raises(ValidationError):
        MongoConfig(host=host, database="shop", username="u")


def test_config_has_no_connection_string_field() -> None:
    assert "uri" not in MongoConfig.model_fields
    assert "connection_string" not in MongoConfig.model_fields
    with pytest.raises(ValidationError):
        MongoConfig.model_validate(
            {"host": "db.example.com", "database": "shop", "username": "u", "uri": "mongodb://x"}
        )


@pytest.mark.parametrize("name", ["sh op", "a/b", "a.b", "$x", ""])
def test_config_rejects_bad_database_names(name: str) -> None:
    with pytest.raises(ValidationError):
        MongoConfig(host="db.example.com", database=name, username="u")


# ---------------------------------------------------------------- client construction


async def test_client_kwargs_are_built_from_parts(server: FakeServer) -> None:
    ctx = make_ctx(server)
    targets = await mongo_client.resolve_targets(ctx)
    kwargs = mongo_client.client_kwargs(ctx, targets)
    assert kwargs["host"] == [f"{PUBLIC_IP}:27017"]
    assert kwargs["username"] == "reader"
    assert kwargs["password"] == PASSWORD
    assert kwargs["authSource"] == "admin"
    assert kwargs["tls"] is True
    assert kwargs["directConnection"] is True
    assert kwargs["readPreference"] == "secondaryPreferred"
    assert kwargs["retryWrites"] is False
    assert kwargs["maxPoolSize"] <= 2
    assert kwargs["serverSelectionTimeoutMS"] == 10_000
    assert not any("mongodb://" in str(v) for v in kwargs.values())


async def test_tls_disable_is_refused_when_tls_is_required(server: FakeServer) -> None:
    ctx = make_ctx(server, tls="disable")
    report = await DocumentEngine().test_connection(ctx)
    assert report.first_failure is not None
    assert report.first_failure.key == "tls"
    assert server.clients == []  # nothing was connected


async def test_tls_disable_pins_the_ip_in_dev(server: FakeServer, monkeypatch: Any) -> None:
    async def fake_resolve(host: str, port: int, **kw: Any) -> Any:
        return await real_resolve_target(PUBLIC_IP, port, **kw)

    monkeypatch.setattr(mongo_client, "resolve_target", fake_resolve)
    ctx = make_ctx(
        server,
        settings=make_settings(connector_require_tls=False),
        host="db.example.com",
        tls="disable",
    )
    targets = await mongo_client.resolve_targets(ctx)
    kwargs = mongo_client.client_kwargs(ctx, targets)
    assert kwargs["host"] == [f"{PUBLIC_IP}:27017"]
    assert kwargs["tls"] is False


async def test_tls_keeps_the_hostname_for_certificate_checks(
    server: FakeServer, monkeypatch: Any
) -> None:
    async def fake_resolve(host: str, port: int, **kw: Any) -> Any:
        target = await real_resolve_target(PUBLIC_IP, port, **kw)
        return type(target)(host=host, port=port, addresses=target.addresses)

    monkeypatch.setattr(mongo_client, "resolve_target", fake_resolve)
    ctx = make_ctx(server, host="db.example.com")
    targets = await mongo_client.resolve_targets(ctx)
    assert mongo_client.client_kwargs(ctx, targets)["host"] == ["db.example.com:27017"]


# ---------------------------------------------------------------- SSRF


@pytest.mark.parametrize(
    "host", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1", "localhost"]
)
async def test_private_and_metadata_hosts_are_blocked(server: FakeServer, host: str) -> None:
    ctx = make_ctx(server, host=host)
    report = await DocumentEngine().test_connection(ctx)
    failure = report.first_failure
    assert failure is not None and failure.key == "network"
    assert "Blocked" in (failure.detail or "")
    assert server.clients == []


async def test_metadata_ip_is_blocked_even_when_private_hosts_are_allowed(
    server: FakeServer,
) -> None:
    settings = make_settings(connector_allow_private_hosts=True)
    ctx = make_ctx(server, settings=settings, host="169.254.169.254")
    with pytest.raises(ConnectorError) as info:
        await DocumentEngine().discover(ctx)
    assert info.value.stage == "network"
    assert server.clients == []


def _fake_dns(monkeypatch: Any, srv: list[tuple[str, int]], a: dict[str, str]) -> list[str]:
    looked_up: list[str] = []

    async def lookup_srv(name: str, lifetime: float) -> list[tuple[str, int]]:
        looked_up.append(name)
        return srv

    async def resolve(host: str, port: int, **kw: Any) -> Any:
        target = await real_resolve_target(a[host], port, **kw)  # checks the IP for real
        return type(target)(host=host, port=port, addresses=target.addresses)

    monkeypatch.setattr(mongo_client, "lookup_srv", lookup_srv)
    monkeypatch.setattr(mongo_client, "resolve_target", resolve)
    return looked_up


async def test_srv_targets_are_checked_and_used_as_seeds(
    server: FakeServer, monkeypatch: Any
) -> None:
    looked_up = _fake_dns(
        monkeypatch,
        srv=[("shard-00.abcde.mongodb.net", 27017), ("shard-01.abcde.mongodb.net", 27017)],
        a={
            "shard-00.abcde.mongodb.net": "203.0.113.8",
            "shard-01.abcde.mongodb.net": "203.0.113.9",
        },
    )
    ctx = make_ctx(server, host="cluster0.abcde.mongodb.net", scheme="mongodb+srv")
    report = await DocumentEngine().test_connection(ctx)
    assert report.ok
    assert looked_up == ["cluster0.abcde.mongodb.net"]
    kwargs = server.clients[0].kwargs
    assert kwargs["host"] == [
        "shard-00.abcde.mongodb.net:27017",
        "shard-01.abcde.mongodb.net:27017",
    ]
    assert kwargs["directConnection"] is False  # replica set
    assert kwargs["tls"] is True


async def test_srv_target_pointing_at_metadata_is_blocked(
    server: FakeServer, monkeypatch: Any
) -> None:
    _fake_dns(
        monkeypatch,
        srv=[("shard-00.abcde.mongodb.net", 27017), ("evil.abcde.mongodb.net", 80)],
        a={
            "shard-00.abcde.mongodb.net": "203.0.113.8",
            "evil.abcde.mongodb.net": "169.254.169.254",
        },
    )
    ctx = make_ctx(server, host="cluster0.abcde.mongodb.net", scheme="mongodb+srv")
    report = await DocumentEngine().test_connection(ctx)
    assert report.first_failure is not None and report.first_failure.key == "network"
    assert server.clients == []


async def test_srv_target_outside_cluster_domain_is_blocked(
    server: FakeServer, monkeypatch: Any
) -> None:
    _fake_dns(
        monkeypatch,
        srv=[("internal.attacker.example", 27017)],
        a={"internal.attacker.example": "203.0.113.8"},
    )
    ctx = make_ctx(server, host="cluster0.abcde.mongodb.net", scheme="mongodb+srv")
    with pytest.raises(ConnectorError) as info:
        await DocumentEngine().discover(ctx)
    assert "outside the cluster" in str(info.value)
    assert server.clients == []


@pytest.mark.parametrize(
    "host",
    ["cluster0.internal.example.com", "mongodb.net", "evil-mongodb.net", "x.mongodb.net.evil.com"],
)
def test_srv_is_only_allowed_for_atlas_hosts(host: str) -> None:
    with pytest.raises(ValidationError) as info:
        MongoConfig(host=host, database="shop", username="u", scheme="mongodb+srv")
    assert "Atlas" in str(info.value)
    # The same hosts are fine without SRV (directConnection to just that host).
    MongoConfig(host=host, database="shop", username="u")


async def test_srv_atlas_check_also_runs_in_the_client(
    server: FakeServer, monkeypatch: Any
) -> None:
    looked_up = _fake_dns(monkeypatch, srv=[("a.example.com", 27017)], a={})
    ctx = make_ctx(server)
    cfg = MongoConfig.model_construct(  # bypasses validation, like a stale stored config
        **{**ctx.config.model_dump(), "host": "db.example.com", "scheme": "mongodb+srv"}
    )
    bad = SourceContext(
        tenant_id=ctx.tenant_id,
        source_id=ctx.source_id,
        config=cfg,
        secret=ctx.secret,
        settings=ctx.settings,
        profile="mongodb",
        extras=ctx.extras,
    )
    report = await DocumentEngine().test_connection(bad)
    assert report.first_failure is not None and report.first_failure.key == "network"
    assert "Atlas" in (report.first_failure.detail or "")
    assert looked_up == [] and server.clients == []


async def test_srv_without_records_fails_cleanly(server: FakeServer, monkeypatch: Any) -> None:
    _fake_dns(monkeypatch, srv=[], a={})
    ctx = make_ctx(server, host="cluster0.abcde.mongodb.net", scheme="mongodb+srv")
    report = await DocumentEngine().test_connection(ctx)
    failure = report.first_failure
    assert failure is not None and failure.key == "network"
    assert "SRV records" in (failure.detail or "")


# ---------------------------------------------------------------- staged test


async def test_connection_report_passes_for_a_read_only_user(server: FakeServer) -> None:
    server.status = {
        "authInfo": {
            "authenticatedUserPrivileges": [
                {
                    "resource": {"db": "shop", "collection": ""},
                    "actions": ["find", "listCollections"],
                }
            ]
        }
    }
    report = await DocumentEngine().test_connection(make_ctx(server))
    assert [s.status for s in report.stages] == [StageStatus.PASSED] * 5
    assert report.stages[-1].detail == "2 collections"
    assert server.clients[0].closed


async def test_connection_report_warns_about_write_privileges(server: FakeServer) -> None:
    server.status = {
        "authInfo": {
            "authenticatedUserPrivileges": [
                {
                    "resource": {"db": "shop", "collection": ""},
                    "actions": ["find", "insert", "remove"],
                }
            ]
        }
    }
    report = await DocumentEngine().test_connection(make_ctx(server))
    privileges = report.stages[3]
    assert privileges.status == StageStatus.WARNING
    assert "insert, remove on shop.*" in (privileges.detail or "")
    assert report.ok


async def test_bad_password_fails_auth_without_leaking_it(server: FakeServer) -> None:
    server.ping_error = OperationFailure(f"Authentication failed for {PASSWORD}", code=18)
    report = await DocumentEngine().test_connection(make_ctx(server))
    failure = report.first_failure
    assert failure is not None and failure.key == "auth"
    assert PASSWORD not in report.model_dump_json()
    assert [s.status for s in report.stages[:2]] == [StageStatus.PASSED] * 2


async def test_unreachable_server_fails_network(server: FakeServer) -> None:
    server.ping_error = ServerSelectionTimeoutError("203.0.113.7:27017: timed out")
    report = await DocumentEngine().test_connection(make_ctx(server))
    assert report.first_failure is not None and report.first_failure.key == "network"


def test_error_classification() -> None:
    assert classify_error(OperationFailure("bad auth", code=8000))[0] == "auth"
    assert classify_error(OperationFailure("not authorized", code=13))[0] == "auth"
    assert classify_error(ServerSelectionTimeoutError("SSL handshake failed"))[0] == "tls"
    assert classify_error(ServerSelectionTimeoutError("connection refused"))[0] == "network"
    assert classify_error(TimeoutError())[0] == "network"


def test_query_error_messages() -> None:
    assert "too long" in query_error_message(ExecutionTimeout("x", code=50))
    failure = OperationFailure("x", code=40324, details={"errmsg": "Unrecognized pipeline stage"})
    assert query_error_message(failure) == "Database error: Unrecognized pipeline stage"


def test_write_privileges_parser() -> None:
    status = {
        "authInfo": {
            "authenticatedUserPrivileges": [
                {"resource": {"db": "shop", "collection": "orders"}, "actions": ["find"]},
                {"resource": {"db": "shop", "collection": "orders"}, "actions": ["update"]},
                {"resource": {"cluster": True}, "actions": ["shutdown", "serverStatus"]},
                {"resource": {"anyResource": True}, "actions": ["dropDatabase"]},
            ]
        }
    }
    assert write_privileges(status) == [
        "update on shop.orders",
        "shutdown on the cluster",
        "dropDatabase on any resource",
    ]
    assert write_privileges({}) == []


# ---------------------------------------------------------------- discovery


async def test_discover_samples_collections(server: FakeServer) -> None:
    server.views.add("users")
    snapshot = await DocumentEngine().discover(make_ctx(server))
    by_path = snapshot.by_path()
    orders = by_path["orders"]
    assert orders.kind == "collection"
    assert orders.namespace == "shop"
    assert orders.row_estimate == 2
    names = [c.name for c in orders.columns]
    assert names[0] == "_id"
    assert {"customer.name", "customer.email", "items", "items.sku"} <= set(names)
    assert orders.meta["fields"] == names
    users = by_path["users"]
    assert users.description == "View" and users.row_estimate is None
    assert server.aggregates[0][1] == [{"$sample": {"size": 100}}]
    assert all(c.closed for c in server.clients)


def test_field_inference() -> None:
    docs = [
        {"_id": 1, "name": "a", "address": {"city": "X", "geo": {"lat": 1.5}}, "tags": ["a"]},
        {
            "_id": 2,
            "name": None,
            "address": {"city": "Y"},
            "lines": [{"sku": "A", "sub": [{"x": 1}]}],
        },
        {"_id": 3, "name": 7, "$weird": 1, "dotted.key": 2},
    ]
    cols = {c.name: c for c in infer_columns(docs)}
    assert cols["_id"].type == "int" and not cols["_id"].nullable
    assert cols["name"].type == "int|string" and cols["name"].nullable
    assert cols["address"].type == "object"
    assert cols["address.geo.lat"].type == "double"
    assert cols["tags"].type == "array"
    assert cols["lines.sku"].type == "string"
    assert cols["lines.sub"].type == "array"
    assert "lines.sub.x" not in cols  # only one level of arrays
    assert "$weird" not in cols and "dotted.key" not in cols


def test_field_inference_is_capped() -> None:
    doc = {f"f{i}": i for i in range(1000)}
    assert len(infer_columns([doc])) == 300


# ---------------------------------------------------------------- tools


def test_build_tools_offers_three_valid_tools(server: FakeServer) -> None:
    specs = DocumentEngine().build_tools(make_ctx(server), EXPOSED)
    assert [s.action for s in specs] == ["list_collections", "describe_collection", "run_mongo"]
    for spec in specs:
        args_guard.check_schema(spec.parameters)
    run = specs[2].parameters
    assert run["properties"]["collection"]["enum"] == ["orders", "users"]
    assert DocumentEngine().build_tools(make_ctx(server), []) == []


async def test_list_and_describe(server: FakeServer) -> None:
    engine = DocumentEngine()
    ctx = make_ctx(server)
    listed = await engine.call_tool(ctx, "list_collections", {}, EXPOSED, max_rows=10)
    assert listed.result.rows[0] == ["orders", "Customer orders", "sales", 2, 4]
    described = await engine.call_tool(
        ctx, "describe_collection", {"name": "orders"}, EXPOSED, max_rows=10
    )
    fields = [row[0] for row in described.result.rows]
    assert fields == ["_id", "status", "total", "customer.name"]
    assert "customer.email" not in described.result.model_dump_json()
    with pytest.raises(ToolRejected):
        await engine.call_tool(ctx, "describe_collection", {"name": "secrets"}, EXPOSED, max_rows=1)
    assert server.clients == []  # metadata tools never touch the database


async def test_run_mongo_executes_the_validated_pipeline(server: FakeServer) -> None:
    engine = DocumentEngine()
    args = {"collection": "orders", "pipeline": [{"$match": {"status": "paid"}}]}
    run = await engine.call_tool(make_ctx(server), "run_mongo", args, EXPOSED, max_rows=1)

    name, pipeline, kwargs = server.aggregates[0]
    assert name == "orders"
    assert pipeline == [
        {"$project": {"_id": 1, "customer.name": 1, "status": 1, "total": 1}},
        {"$match": {"status": "paid"}},
        {"$limit": 2},
    ]
    assert kwargs["maxTimeMS"] == 15_000
    assert kwargs["allowDiskUse"] is False
    assert run.display_query == (
        'db.orders.aggregate([{"$match": {"status": "paid"}}, {"$limit": 2}])'
    )
    # The fake ignores the pipeline and returns both docs: 2 > max_rows=1 -> truncated.
    result = run.result
    assert result.truncated is True
    assert len(result.rows) == 1
    # created_at isn't a visible field and customer.email is hidden: neither comes back.
    assert [c.name for c in result.columns] == ["_id", "customer", "status", "total"]
    assert result.rows[0][0] == "65a1b2c3d4e5f60718293a4b"
    assert result.rows[0][1] == {"name": "Ada"}
    assert result.rows[0][3] == "12.50"
    assert server.clients[0].closed


async def test_fields_missing_from_discovery_never_come_back(server: FakeServer) -> None:
    server.collections["orders"] = [
        {
            "_id": 1,
            "status": "paid",
            "ssn": "123-45-6789",
            "a.b": "dotted",
            "$odd": 1,
            "customer": {"name": "Ada", "email": "ada@x", "secret_note": "n"},
        },
    ]
    for pipeline in ([], [{"$match": {}}], [{"$project": {"ssn": 1, "password": 1}}]):
        args = {"collection": "orders", "pipeline": pipeline}
        run = await DocumentEngine().call_tool(
            make_ctx(server), "run_mongo", args, EXPOSED, max_rows=10
        )
        text = run.result.model_dump_json()
        for leaked in ("123-45-6789", "dotted", "ada@x", "secret_note", "$odd"):
            assert leaked not in text


async def test_lookup_returns_only_the_joined_collections_visible_fields(
    server: FakeServer,
) -> None:
    lookup = {"$lookup": {"from": "users", "localField": "_id", "foreignField": "_id", "as": "u"}}
    args = {"collection": "orders", "pipeline": [lookup]}
    await DocumentEngine().call_tool(make_ctx(server), "run_mongo", args, EXPOSED, max_rows=10)
    sent = server.aggregates[-1][1]
    joined = sent[1]["$lookup"]["pipeline"]
    assert joined == [{"$project": {"_id": 1, "name": 1}}]
    # What MongoDB would put in "u": the users docs after that projection.
    users = [_project(d, joined[0]["$project"]) for d in server.collections["users"]]
    assert users == [{"_id": 1, "name": "Ada"}]


@pytest.mark.parametrize(
    "args",
    [
        {"collection": "orders", "pipeline": [{"$out": "copy"}]},
        {"collection": "orders", "pipeline": [{"$merge": {"into": "orders"}}]},
        {"collection": "orders", "pipeline": [{"$match": {"$where": "1"}}]},
        {"collection": "secrets", "pipeline": []},
        {"collection": "orders", "pipeline": [{"$unionWith": "secrets"}]},
        {"collection": "orders", "pipeline": [{"$match": {"customer.email": "x"}}]},
        {"collection": "users", "pipeline": [{"$project": {"p": "$password_hash"}}]},
    ],
)
async def test_run_mongo_rejections_send_nothing(server: FakeServer, args: dict[str, Any]) -> None:
    with pytest.raises(ToolRejected):
        await DocumentEngine().call_tool(make_ctx(server), "run_mongo", args, EXPOSED, max_rows=5)
    assert server.clients == [] and server.aggregates == []


async def test_run_mongo_errors_are_scrubbed(server: FakeServer) -> None:
    server.aggregate_error = OperationFailure(
        "boom", code=2, details={"errmsg": f"bad value near {PASSWORD}"}
    )
    args = {"collection": "orders", "pipeline": []}
    with pytest.raises(ConnectorError) as info:
        await DocumentEngine().call_tool(make_ctx(server), "run_mongo", args, EXPOSED, max_rows=5)
    assert PASSWORD not in str(info.value)
    assert info.value.stage == "query"
    assert server.clients[0].closed


async def test_unknown_action_is_rejected(server: FakeServer) -> None:
    with pytest.raises(ToolRejected):
        await DocumentEngine().call_tool(make_ctx(server), "drop", {}, EXPOSED, max_rows=5)


def test_digest_lists_visible_fields_only(server: FakeServer) -> None:
    text = DocumentEngine().digest(make_ctx(server), EXPOSED)
    assert "- orders (collection, ~2 documents): Customer orders [also called: sales]" in text
    assert "customer.name string" in text
    assert "email" not in text and "password_hash" not in text


def test_hidden_parent_hides_visible_children(server: FakeServer) -> None:
    item = ExposedItem(
        path="orders",
        kind="collection",
        name="orders",
        description=None,
        synonyms=(),
        columns=(ExposedColumn("_id", "int"), ExposedColumn("customer.name", "string")),
        row_estimate=None,
        meta={"fields": ["_id", "customer", "customer.name"]},
    )
    assert "customer.name" not in DocumentEngine().digest(make_ctx(server), [item])


def test_result_conversion_unions_keys_in_order() -> None:
    docs = [
        {"a": 1},
        {"b": None, "a": 2},
        {"b": "x", "c": {"d": ObjectId("65a1b2c3d4e5f60718293a4b")}},
    ]
    result = documents_to_result(docs, max_rows=10, duration_ms=3)
    assert [c.name for c in result.columns] == ["a", "b", "c"]
    assert [c.type for c in result.columns] == ["int", "string", "object"]
    assert result.rows == [
        [1, None, None],
        [2, None, None],
        [None, "x", {"d": "65a1b2c3d4e5f60718293a4b"}],
    ]
    assert result.truncated is False


# ---------------------------------------------------------------- preset


def _mongo_presets(tmp_path: Path) -> dict[str, Any]:
    """Load only our preset file (other presets may be mid-edit by parallel work)."""
    (tmp_path / "mongodb.yaml").write_text(
        (catalog.PRESETS_DIR / "mongodb.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    return catalog.load_presets(tmp_path)


def test_presets_are_registered(tmp_path: Path) -> None:
    presets = _mongo_presets(tmp_path)
    assert presets["mongodb"].status == "available"
    assert presets["mongodb-atlas"].defaults["scheme"] == "mongodb+srv"
    assert isinstance(ENGINES["document"], DocumentEngine)
    entry = catalog.entry_for(presets["mongodb-atlas"])
    assert entry.config_schema is not None
    assert "scheme" not in entry.config_schema["properties"]
    assert "uri" not in entry.config_schema["properties"]
    coming = (catalog.PRESETS_DIR / "coming_soon.yaml").read_text(encoding="utf-8")
    assert "id: mongodb," not in coming
    assert "id: elasticsearch," in coming and "id: dynamodb," in coming


async def test_preset_fixture_end_to_end(
    server: FakeServer, monkeypatch: Any, tmp_path: Path
) -> None:
    """Atlas preset: config from preset defaults -> SRV -> discover -> tools -> result."""
    _fake_dns(
        monkeypatch,
        srv=[("shard-00.abcde.mongodb.net", 27017)],
        a={"shard-00.abcde.mongodb.net": "203.0.113.8"},
    )
    preset = _mongo_presets(tmp_path)["mongodb-atlas"]
    raw = {
        **preset.defaults,
        "host": "cluster0.abcde.mongodb.net",
        "database": "shop",
        "username": "reader",
    }
    ctx = make_ctx(server, **raw)
    engine = DocumentEngine()
    snapshot = await engine.discover(ctx)
    obj = snapshot.by_path()["orders"]
    item = ExposedItem(
        path=obj.path,
        kind=obj.kind,
        name=obj.name,
        description=None,
        synonyms=(),
        columns=tuple(
            ExposedColumn(c.name, c.type) for c in obj.columns if c.name != "customer.email"
        ),
        row_estimate=obj.row_estimate,
        meta=obj.meta,
    )
    specs = {s.action: s for s in engine.build_tools(ctx, [item])}
    args = {"collection": "orders", "pipeline": [{"$group": {"_id": "$status", "n": {"$sum": 1}}}]}
    args_guard.validate_args(args, specs["run_mongo"].parameters)
    run = await engine.call_tool(ctx, "run_mongo", args, [item], max_rows=50)
    projection = server.aggregates[-1][1][0]["$project"]
    assert "customer.email" not in projection and "customer.name" in projection
    assert run.result.columns
    assert PASSWORD not in run.display_query

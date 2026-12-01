"""Files engine without the API: conversion, discovery, and the DuckDB lockdown."""

# ruff: noqa: S608, ASYNC240  (attack SQL strings; tmp-dir checks in tests)

from __future__ import annotations

import asyncio
import datetime as dt
import uuid
from pathlib import Path

import openpyxl
import pytest

from app.connectors.engines.files.convert import UploadRejected, convert, detect_kind
from app.connectors.engines.files.engine import FilesConfig, FilesEngine, FilesSecret
from app.connectors.engines.files.store import LocalFileStore, sanitize_identifier, unique_name
from app.connectors.guards.sql_validator import SqlPolicy, SqlRejected, validate_sql
from app.connectors.sdk import ConnectorError, SourceContext, StageStatus
from app.core.config import Settings
from tests.conftest import TEST_MASTER_KEY

SALES_CSV = 'Region,Amount,Order Date,Note\nEU,120.5,2026-10-02,=HYPERLINK("http://x")\nAPAC,80,2026-10-05,"a,b"\n'


def make_settings(root: Path, **kw: object) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        env="test",
        database_url="postgresql+asyncpg://unused/unused",
        jwt_secret="test-secret-" + "x" * 40,  # type: ignore[arg-type]
        master_key=TEST_MASTER_KEY,  # type: ignore[arg-type]
        files_storage_dir=str(root),
        **kw,  # type: ignore[arg-type]
    )


ALL_SALES = {"main.sales": ["region", "amount", "order_date", "note"]}


def make_ctx(
    settings: Settings,
    tenant: uuid.UUID,
    source: uuid.UUID,
    exposed: dict[str, list[str]] | None = None,
) -> SourceContext:
    extras: dict[str, object] = {} if exposed is None else {"exposed_columns": exposed}
    return SourceContext(
        tenant_id=tenant,
        source_id=source,
        config=FilesConfig(),
        secret=FilesSecret(),
        settings=settings,
        extras=extras,
    )


def add_csv(store: LocalFileStore, tmp: Path, ctx: SourceContext, name: str, text: str) -> None:
    staging = store.staging_dir(ctx.tenant_id, ctx.source_id)
    src = staging / "in.csv"
    src.write_text(text, encoding="utf-8")
    (table,) = convert(src, "csv", f"{name}.csv", staging)
    store.put(store.key(ctx.tenant_id, ctx.source_id, name), table.parquet, {"filename": "x.csv"})


@pytest.fixture
def env(tmp_path: Path) -> tuple[LocalFileStore, SourceContext, Settings]:
    settings = make_settings(tmp_path / "files")
    store = LocalFileStore(settings.files_storage_dir)
    ctx = make_ctx(settings, uuid.uuid4(), uuid.uuid4(), ALL_SALES)
    add_csv(store, tmp_path, ctx, "sales", SALES_CSV)
    return store, ctx, settings


# ---------------------------------------------------------------- names & types


def test_sanitize_identifier() -> None:
    assert sanitize_identifier("Q3 Sales (EU)", fallback="t") == "q3_sales_eu"
    assert sanitize_identifier("2026 report", fallback="t") == "t_2026_report"
    assert sanitize_identifier("../../etc/passwd", fallback="t") == "etc_passwd"
    assert sanitize_identifier("duckdb_settings", fallback="t") == "t_duckdb_settings"
    assert sanitize_identifier("!!!", fallback="upload") == "upload"
    assert len(sanitize_identifier("x" * 300, fallback="t")) == 63
    assert unique_name("sales", {"sales", "sales_2"}) == "sales_3"


def test_detect_kind_uses_extension_and_content() -> None:
    assert detect_kind("a.csv", b"a,b\n1,2\n") == "csv"
    assert detect_kind("a.TSV", b"a\tb\n") == "tsv"
    assert detect_kind("a.xlsx", b"PK\x03\x04rest") == "xlsx"
    for name, head in [
        ("a.csv", b"PK\x03\x04zip"),  # a zip renamed to .csv
        ("a.csv", b"\x7fELF\x02\x01"),
        ("a.csv", b"MZ\x90\x00"),
        ("a.csv", b"a,b\x00c"),
        ("a.xlsx", b"a,b\n1,2"),  # text renamed to .xlsx
        ("a.xls", b"\xd0\xcf\x11\xe0"),
        ("a.exe", b"MZ"),
        ("a.parquet", b"PAR1"),
        ("noext", b"a,b"),
    ]:
        with pytest.raises(UploadRejected) as info:
            detect_kind(name, head)
        assert info.value.code == "wrong_type"


def test_csv_conversion_infers_types_and_keeps_formulas_as_text(tmp_path: Path) -> None:
    src = tmp_path / "in.csv"
    src.write_text(SALES_CSV, encoding="utf-8")
    (table,) = convert(src, "csv", "Q3 Sales.csv", tmp_path)
    assert table.base_name == "q3_sales"
    assert table.rows == 2
    assert table.columns == [
        ("region", "VARCHAR"),
        ("amount", "DOUBLE"),
        ("order_date", "DATE"),
        ("note", "VARCHAR"),
    ]


def test_csv_latin1_fallback_and_duplicate_headers(tmp_path: Path) -> None:
    src = tmp_path / "in.csv"
    src.write_bytes("Name,name,\ncaf\xe9,1,2\n".encode("latin-1"))
    (table,) = convert(src, "csv", "x.csv", tmp_path)
    names = [c[0] for c in table.columns]
    assert len(set(names)) == 3 and names[0] == "name" and table.rows == 1


def test_xlsx_one_table_per_sheet(tmp_path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Orders"
    ws.append([])  # leading blank row is skipped
    ws.append(["Customer", "Amount", "Ordered", "Formula"])
    ws.append(["Ada", 120.5, dt.date(2026, 10, 2), "=SUM(B3:B4)"])
    ws.append(["Lin", 80, dt.date(2026, 10, 5), None])
    other = wb.create_sheet("Region Map")
    other.append(["region", "manager"])
    other.append(["EU", "Kim"])
    wb.create_sheet("Empty")
    hidden = wb.create_sheet("Secret")
    hidden.append(["x"])
    hidden.sheet_state = "hidden"
    path = tmp_path / "book.xlsx"
    wb.save(path)

    tables = convert(path, "xlsx", "Book.xlsx", tmp_path)
    assert [(t.base_name, t.sheet, t.rows) for t in tables] == [
        ("book_orders", "Orders", 2),
        ("book_region_map", "Region Map", 1),
    ]
    assert tables[0].columns[:3] == [
        ("customer", "VARCHAR"),
        ("amount", "DOUBLE"),
        ("ordered", "DATE"),
    ]


def test_bad_xlsx_rejected(tmp_path: Path) -> None:
    import zipfile

    path = tmp_path / "x.xlsx"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("hello.txt", "not a workbook")
    with pytest.raises(UploadRejected):
        convert(path, "xlsx", "x.xlsx", tmp_path)


def test_store_paths_are_tenant_and_source_scoped(tmp_path: Path) -> None:
    store = LocalFileStore(tmp_path)
    t, s = uuid.uuid4(), uuid.uuid4()
    assert store.key(t, s, "sales") == f"{t}/{s}/sales.parquet"
    for bad in ("../x", "a/b", "Sales", ""):
        with pytest.raises(ValueError):
            store.key(t, s, bad)
    with pytest.raises(ValueError):
        store.delete("../../outside.parquet")


# ---------------------------------------------------------------- engine


async def test_discover_and_test_connection(
    env: tuple[LocalFileStore, SourceContext, Settings],
) -> None:
    _, ctx, settings = env
    engine = FilesEngine()
    snap = await engine.discover(ctx)
    (obj,) = snap.objects
    assert obj.path == "main.sales" and obj.kind == "table" and obj.row_estimate == 2
    assert [c.name for c in obj.columns] == ["region", "amount", "order_date", "note"]
    assert obj.description == "Uploaded from x.csv"
    report = await engine.test_connection(ctx)
    assert report.ok and [s.status for s in report.stages] == [StageStatus.PASSED] * 2

    empty = make_ctx(settings, ctx.tenant_id, uuid.uuid4())
    report = await engine.test_connection(empty)
    assert report.ok and report.stages[0].status == StageStatus.WARNING
    assert (await engine.discover(empty)).objects == []


async def test_run_query(env: tuple[LocalFileStore, SourceContext, Settings]) -> None:
    _, ctx, _ = env
    engine = FilesEngine()
    policy = SqlPolicy(
        dialect=engine.dialect(ctx),
        default_namespace=engine.default_namespace(ctx),
        tables={"main.sales": ("region", "amount", "order_date", "note")},
        max_rows=1,
    )
    sql = validate_sql("SELECT region, amount, note FROM sales ORDER BY amount DESC", policy).sql
    result = await engine.run_query(ctx, sql, max_rows=1)
    assert [c.name for c in result.columns] == ["region", "amount", "note"]
    assert result.rows == [["EU", 120.5, '=HYPERLINK("http://x")']]
    assert result.truncated is True


async def test_engine_blocks_file_and_network_access(
    env: tuple[LocalFileStore, SourceContext, Settings], tmp_path: Path
) -> None:
    """Defence in depth: even SQL that skipped the validator can't escape the source."""
    store, ctx, settings = env
    engine = FilesEngine()
    # Another tenant's source on the same storage root.
    other = make_ctx(settings, uuid.uuid4(), uuid.uuid4())
    add_csv(store, tmp_path, other, "payroll", "name,salary\nZed,999\n")
    other_path = store.tables(other.tenant_id, other.source_id)["payroll"].as_posix()
    secret = tmp_path / "secret.txt"
    secret.write_text("top secret", encoding="utf-8")
    outside = (tmp_path / "out.csv").as_posix()

    attacks = [
        f"SELECT * FROM read_csv('{secret.as_posix()}')",
        f"SELECT * FROM read_text('{secret.as_posix()}')",
        f"SELECT * FROM read_parquet('{other_path}')",
        f"SELECT * FROM '{other_path}'",
        "SELECT * FROM glob('*')",
        f"COPY (SELECT * FROM sales) TO '{outside}'",
        f"ATTACH '{(tmp_path / 'x.db').as_posix()}' AS x",
        "INSTALL httpfs",
        "LOAD httpfs",
        "SET enable_external_access = true",
        "SELECT * FROM read_parquet('https://example.com/x.parquet')",
        "SELECT getenv('PATH')",
    ]
    for sql in attacks:
        with pytest.raises(ConnectorError):
            await engine.run_query(ctx, sql, max_rows=10)
    assert not Path(outside).exists() and not (tmp_path / "x.db").exists()


async def test_engine_errors_hide_storage_paths(
    env: tuple[LocalFileStore, SourceContext, Settings],
) -> None:
    store, ctx, _ = env
    engine = FilesEngine()
    with pytest.raises(ConnectorError) as info:
        await engine.run_query(ctx, "SELECT nope FROM sales", max_rows=10)
    assert str(store.root) not in str(info.value)
    assert store.root.as_posix() not in str(info.value)


async def test_query_timeout_interrupts(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, query_timeout_seconds=0.3)
    store = LocalFileStore(tmp_path)
    ctx = make_ctx(settings, uuid.uuid4(), uuid.uuid4(), {"main.t": ["x"]})
    add_csv(store, tmp_path, ctx, "t", "x\n1\n2\n3\n")
    slow = (
        "SELECT count(*) FROM t a, t b, t c, t d, t e, t f, t g, t h, t i, t j, t k, t l, "
        "t m, t n, t o, t p, t q, t r, t s, t u, t v, t w, t y, t z"
    )
    with pytest.raises(ConnectorError) as info:
        await asyncio.wait_for(FilesEngine().run_query(ctx, slow, max_rows=10), timeout=20)
    assert "longer than" in str(info.value)


# ---------------------------------------------------------------- validator (first layer)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM read_csv('/etc/passwd')",
        "SELECT * FROM read_csv_auto('/etc/passwd')",
        "SELECT * FROM read_parquet('/data/other/tenant.parquet')",
        "SELECT * FROM read_json('/x')",
        "SELECT * FROM '/etc/passwd'",
        "SELECT * FROM 'https://evil.example/x.parquet'",
        "SELECT * FROM glob('*')",
        "SELECT * FROM query('SELECT 1')",
        "SELECT * FROM duckdb_settings()",
        "SELECT * FROM pragma_version()",
        "SELECT read_text('/etc/passwd')",
        "SELECT read_blob('/etc/passwd')",
        "SELECT getenv('HOME')",
        "SELECT current_setting('threads')",
        "SELECT region FROM sales WHERE region IN (SELECT * FROM read_csv('/etc/passwd'))",
        "COPY (SELECT 1) TO '/tmp/x.csv'",
        "COPY sales TO '/tmp/x.csv'",
        "ATTACH 'x.db' AS x",
        "DETACH x",
        "INSTALL httpfs",
        "LOAD httpfs",
        "PRAGMA version",
        "SET enable_external_access = true",
        "EXPORT DATABASE '/tmp/x'",
        "SELECT * FROM x.main.sales",
        "CREATE TABLE t AS SELECT 1",
    ],
)
def test_validator_rejects_duckdb_escapes(sql: str) -> None:
    policy = SqlPolicy(
        dialect="duckdb", default_namespace="main", tables={"main.sales": ("region",)}
    )
    with pytest.raises(SqlRejected):
        validate_sql(sql, policy)


# ---------------------------------------------------------------- hidden data never loaded

PEOPLE_CSV = "id,name,ssn\n1,Ada,111-22-3333\n2,Lin,444-55-6666\n"
LEAKS = [
    "SELECT COLUMNS(*) FROM people",
    "SELECT COLUMNS('ss.*') FROM people",
    "SELECT * FROM (SUMMARIZE people)",
    "SELECT people FROM people",
    "SELECT to_json(people) FROM people",
    "SELECT #3 FROM people",
    "SELECT * FROM people",
    "SELECT * FROM duckdb_columns()",
    "SELECT * FROM payroll",
]


async def test_hidden_columns_and_unexposed_tables_are_absent(tmp_path: Path) -> None:
    """Even with the validator bypassed, DuckDB never holds hidden or unexposed data."""
    settings = make_settings(tmp_path)
    store = LocalFileStore(tmp_path)
    ctx = make_ctx(settings, uuid.uuid4(), uuid.uuid4(), {"main.people": ["id", "name"]})
    add_csv(store, tmp_path, ctx, "people", PEOPLE_CSV)
    add_csv(store, tmp_path, ctx, "payroll", "name,salary\nZed,98765\n")
    path = store.tables(ctx.tenant_id, ctx.source_id)["people"].as_posix()
    engine = FilesEngine()
    for sql in [*LEAKS, f"SELECT * FROM read_parquet('{path}')"]:
        try:
            result = await engine.run_query(ctx, sql, max_rows=100)
        except ConnectorError:
            continue
        dumped = repr(result.model_dump())
        assert "ssn" not in dumped and "111-22" not in dumped, sql
        assert "98765" not in dumped and "salary" not in dumped, sql
    result = await engine.run_query(ctx, "SELECT COLUMNS(*) FROM people", max_rows=100)
    assert [c.name for c in result.columns] == ["id", "name"]
    assert result.rows == [[1, "Ada"], [2, "Lin"]]


async def test_missing_exposure_fails_closed(
    env: tuple[LocalFileStore, SourceContext, Settings],
) -> None:
    _, ctx, settings = env
    engine = FilesEngine()
    for exposed in (None, {}, {"main.nope": ["x"]}, {"other.sales": ["region"]}):
        bare = make_ctx(settings, ctx.tenant_id, ctx.source_id, exposed)
        with pytest.raises(ConnectorError, match="No tables are exposed"):
            await engine.run_query(bare, "SELECT 1", max_rows=10)

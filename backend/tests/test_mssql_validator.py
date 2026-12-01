"""SQL validator corpus for the T-SQL (SQL Server) dialect."""

from __future__ import annotations

import pytest

from app.connectors.guards.sql_validator import SqlPolicy, SqlRejected, validate_sql

POLICY = SqlPolicy(
    dialect="tsql",
    default_namespace="dbo",
    tables={
        "dbo.orders": ("id", "total", "status"),  # hidden: card_number
        "sales.customers": ("id", "name"),
    },
    max_rows=100,
)


def ok(sql: str) -> tuple[str, int]:
    result = validate_sql(sql, POLICY)
    return result.sql, result.limit


def rejected(sql: str) -> str:
    with pytest.raises(SqlRejected) as info:
        validate_sql(sql, POLICY)
    return info.value.code


def test_adds_top_when_missing() -> None:
    sql, limit = ok("SELECT id FROM orders")
    assert sql.startswith("SELECT TOP 101 ") and limit == 101
    assert "[dbo].[orders]" in sql


@pytest.mark.parametrize(
    ("query", "expected"),
    [("SELECT TOP 5000 id FROM orders", 101), ("SELECT TOP (5) id FROM orders", 5)],
)
def test_top_is_clamped(query: str, expected: int) -> None:
    sql, limit = ok(query)
    assert limit == expected and f"TOP {expected} " in sql


def test_top_percent_is_capped() -> None:
    sql, limit = ok("SELECT TOP 10 PERCENT id FROM orders")
    assert limit == 101
    assert sql.startswith("SELECT TOP 101 * FROM (SELECT TOP 10 PERCENT")


def test_offset_fetch_is_capped() -> None:
    sql, limit = ok("SELECT id FROM orders ORDER BY id OFFSET 10 ROWS FETCH NEXT 5000 ROWS ONLY")
    assert limit == 101
    assert sql.startswith("SELECT TOP 101 * FROM (")
    assert "OFFSET 10 ROWS FETCH NEXT 5000 ROWS ONLY" in sql


def test_union_is_capped() -> None:
    sql, limit = ok("SELECT id FROM orders UNION SELECT id FROM sales.customers")
    assert limit == 101 and sql.startswith("SELECT TOP 101 ")


@pytest.mark.parametrize(
    "query",
    [
        "SELECT [id], [total] FROM [dbo].[orders]",
        "SELECT name FROM sales.customers WHERE name LIKE 'a%'",
        "SELECT COUNT(*) FROM orders",
        "SELECT o.* FROM orders o",
        "SELECT status, SUM(total) AS t FROM orders GROUP BY status ORDER BY t DESC",
        "WITH x AS (SELECT id FROM orders) SELECT id FROM x",
        "SELECT TOP 5 WITH TIES id FROM orders ORDER BY total",
    ],
)
def test_accepted(query: str) -> None:
    ok(query)


def test_star_expands_to_visible_columns_only() -> None:
    sql, _ = ok("SELECT * FROM orders")
    assert "card_number" not in sql and "[status]" in sql


@pytest.mark.parametrize(
    ("query", "code"),
    [
        # writes, DDL, procedures, batches
        ("INSERT INTO orders (id) VALUES (1)", "not_select"),
        ("UPDATE orders SET total = 0", "not_select"),
        ("DELETE FROM orders", "not_select"),
        ("SELECT id INTO #copy FROM orders", "forbidden_statement"),
        ("EXEC xp_cmdshell 'dir'", "not_select"),
        ("EXEC sp_executesql N'DROP TABLE orders'", "not_select"),
        ("SELECT id FROM orders; DROP TABLE orders", "multiple_statements"),
        ("SELECT NEXT VALUE FOR dbo.seq", "forbidden_statement"),
        # hints that take locks or change execution
        ("SELECT id FROM orders WITH (TABLOCKX)", "forbidden_statement"),
        ("SELECT id FROM orders WITH (UPDLOCK, HOLDLOCK)", "forbidden_statement"),
        ("SELECT id FROM orders OPTION (MAXRECURSION 0)", "forbidden_statement"),
        # remote / ad-hoc data access and cross-database
        ("SELECT * FROM OPENQUERY(srv, 'SELECT 1')", "table_function"),
        ("SELECT x.id FROM OPENJSON('[1]') AS x", "table_function"),
        ("SELECT a FROM linked.otherdb.dbo.orders", "cross_database"),
        ("SELECT id FROM otherdb.dbo.orders", "cross_database"),
        ("SELECT id FROM #tmp", "table_not_allowed"),
        ("SELECT name FROM sys.objects", "table_not_allowed"),
        ("SELECT id FROM INFORMATION_SCHEMA.TABLES", "table_not_allowed"),
        # dangerous functions
        ("SELECT fn_varbintohexstr(id) FROM orders", "function_not_allowed"),
        ("SELECT sys.fn_varbintohexstr(id) FROM orders", "function_not_allowed"),
        ("SELECT xp_msver() FROM orders", "function_not_allowed"),
        ("SELECT openrowset(1) FROM orders", "function_not_allowed"),
        # hidden columns and whole-row references
        ("SELECT card_number FROM orders", "unknown_column"),
        ("SELECT [card_number] FROM [dbo].[orders]", "unknown_column"),
        ("SELECT id FROM orders WHERE card_number LIKE '4%'", "unknown_column"),
        ("SELECT o FROM orders o", "unknown_column"),
    ],
)
def test_rejected(query: str, code: str) -> None:
    assert rejected(query) == code


@pytest.mark.parametrize(
    "query",
    [
        "WAITFOR DELAY '00:00:10'",
        "SELECT * FROM OPENROWSET(BULK 'C:/secrets.txt', SINGLE_CLOB) AS x",
        "SELECT * FROM OPENDATASOURCE('SQLNCLI', 'Data Source=x').db.dbo.t",
        "DBCC CHECKDB",
        "SELECT id FROM orders FOR UPDATE",
    ],
)
def test_other_dangers_rejected(query: str) -> None:
    rejected(query)

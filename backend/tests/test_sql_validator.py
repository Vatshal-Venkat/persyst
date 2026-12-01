"""The SQL validator is the main guard between the LLM and customer databases."""

from __future__ import annotations

import pytest

from app.connectors.guards.sql_validator import SqlPolicy, SqlRejected, validate_sql

PG = SqlPolicy(
    dialect="postgres",
    default_namespace="public",
    tables={
        "public.orders": ("id", "customer_id", "amount", "ordered_at"),
        "public.customers": ("id", "name", "region"),  # 'email' exists but is hidden
    },
    max_rows=1000,
)
MY = SqlPolicy(
    dialect="mysql",
    default_namespace="shop",
    tables={"shop.orders": ("id", "amount")},
    max_rows=100,
)


def ok(sql: str, policy: SqlPolicy = PG) -> str:
    return validate_sql(sql, policy).sql


def rejected(sql: str, policy: SqlPolicy = PG) -> str:
    with pytest.raises(SqlRejected) as info:
        validate_sql(sql, policy)
    return info.value.code


# ---------------------------------------------------------------- accepted


def test_simple_aggregate() -> None:
    out = ok("SELECT count(*) AS n, sum(amount) FROM orders WHERE ordered_at >= '2026-10-01'")
    assert out.startswith("SELECT COUNT(*) AS")
    assert out.endswith("LIMIT 1001")


def test_qualified_names_joins_ctes_unions_subqueries() -> None:
    ok("SELECT o.amount, c.name FROM public.orders o JOIN customers c ON c.id = o.customer_id")
    ok("WITH big AS (SELECT * FROM orders WHERE amount > 100) SELECT count(*) FROM big")
    ok("SELECT id FROM orders UNION ALL SELECT id FROM customers")
    ok("SELECT name FROM customers WHERE id IN (SELECT customer_id FROM orders)")
    ok("SELECT region, rank() OVER (ORDER BY count(*) DESC) FROM customers GROUP BY region")


def test_cte_may_shadow_nothing_dangerous() -> None:
    # A CTE named like a real-but-unexposed table is just the CTE.
    ok("WITH secrets AS (SELECT id FROM orders) SELECT * FROM secrets")


def test_select_star_never_returns_hidden_columns() -> None:
    out = ok("SELECT * FROM customers")
    assert '"name"' in out and '"region"' in out
    assert "email" not in out


def test_limit_added_kept_or_clamped() -> None:
    assert ok("SELECT id FROM orders LIMIT 10").endswith("LIMIT 10")
    assert ok("SELECT id FROM orders LIMIT 50000").endswith("LIMIT 1001")
    assert ok("SELECT id FROM orders").endswith("LIMIT 1001")
    assert ok("SELECT id FROM orders LIMIT 5 + 5").endswith("LIMIT 1001")


def test_mysql_dialect() -> None:
    out = ok("SELECT `amount` FROM orders ORDER BY id DESC", MY)
    assert out.endswith("LIMIT 101")
    ok("SELECT amount FROM shop.orders", MY)
    assert rejected("SELECT amount FROM other_db.orders", MY) == "table_not_allowed"
    assert rejected("SELECT SLEEP(5)", MY) == "function_not_allowed"
    assert rejected("SELECT LOAD_FILE('/etc/passwd')", MY) == "function_not_allowed"
    assert rejected("SELECT BENCHMARK(1000000, MD5('a'))", MY) == "function_not_allowed"


def test_trailing_semicolon_is_fine() -> None:
    ok("SELECT id FROM orders;")


# ---------------------------------------------------------------- rejected


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM orders",
        "UPDATE orders SET amount = 0",
        "INSERT INTO orders (id) VALUES (1)",
        "DROP TABLE orders",
        "TRUNCATE orders",
        "ALTER TABLE orders ADD COLUMN x int",
        "CREATE TABLE x AS SELECT * FROM orders",
        "GRANT ALL ON orders TO public",
        "COPY orders TO '/tmp/x'",
        "SET statement_timeout = 0",
        "BEGIN",
        "VACUUM orders",
    ],
)
def test_writes_and_ddl_rejected(sql: str) -> None:
    assert rejected(sql) in {"not_select", "forbidden_statement", "syntax_error"}


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1; DROP TABLE orders",
        "SELECT id FROM orders; SELECT id FROM customers",
        "SELECT 1; -- harmless\nDELETE FROM orders",
    ],
)
def test_multiple_statements_rejected(sql: str) -> None:
    assert rejected(sql) == "multiple_statements"


def test_select_into_and_locks_rejected() -> None:
    assert rejected("SELECT * INTO stolen FROM orders") == "forbidden_statement"
    assert rejected("SELECT * FROM orders FOR UPDATE") == "forbidden_statement"


def test_data_modifying_cte_rejected() -> None:
    code = rejected("WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d")
    assert code in {"forbidden_statement", "syntax_error", "not_select"}


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM internal.audit_trail",
        "SELECT * FROM pg_catalog.pg_authid",
        "SELECT usename, passwd FROM pg_shadow",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM users",
        "SELECT o.id FROM orders o JOIN secret_table s ON s.id = o.id",
        "SELECT * FROM orders WHERE id IN (SELECT id FROM admin_users)",
    ],
)
def test_unexposed_tables_rejected(sql: str) -> None:
    assert rejected(sql) == "table_not_allowed"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT pg_sleep(10)",
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT pg_terminate_backend(1)",
        "SELECT lo_import('/etc/passwd')",
        "SELECT * FROM orders WHERE id = (SELECT 1 FROM dblink('host=x', 'select 1') AS t(a int))",
        "SELECT query_to_xml('select * from pg_shadow', true, true, '')",
        "SELECT set_config('app.tenant_id', 'x', false)",
        "SELECT current_setting('app.tenant_id')",
        "SELECT nextval('orders_id_seq')",
    ],
)
def test_dangerous_functions_rejected(sql: str) -> None:
    assert rejected(sql) in {"function_not_allowed", "table_function", "table_not_allowed"}


def test_table_functions_rejected() -> None:
    assert rejected("SELECT * FROM generate_series(1, 1000000000)") == "table_function"


def test_hidden_and_unknown_columns_rejected() -> None:
    assert rejected("SELECT email FROM customers") == "unknown_column"
    assert rejected("SELECT c.email FROM customers c") == "unknown_column"
    assert rejected("SELECT name FROM customers WHERE email LIKE '%@x.com'") == "unknown_column"
    assert rejected("SELECT nope FROM orders") == "unknown_column"


def test_syntax_errors_and_size() -> None:
    assert rejected("SELEC id FROM orders") in {"syntax_error", "not_select"}
    assert rejected("SELECT " + "1," * 20000 + "1") == "too_long"


def test_error_messages_help_the_llm() -> None:
    with pytest.raises(SqlRejected) as info:
        validate_sql("SELECT * FROM refunds", PG)
    assert "public.customers" in info.value.message and "public.orders" in info.value.message


# ---------------------------------------------------------------- whole-row / nameless access
# Hidden columns are enforced by name. These constructs reach every column without naming
# one, so they must be refused (security review 2026-12-01).

DUCK = SqlPolicy(
    dialect="duckdb",
    default_namespace="main",
    tables={"main.sales": ("id", "amount")},  # 'ssn' exists but is hidden
    max_rows=100,
)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT c FROM customers c",
        "SELECT row_to_json(c) FROM customers c",
        "SELECT to_jsonb(customers.*) FROM customers",
        "SELECT (c).* FROM customers c",
        "SELECT (c).email FROM customers c",
        "SELECT json_agg(c) FROM customers c",
        "SELECT ROW(c.*) FROM customers c",
        "SELECT x FROM (SELECT id FROM customers) x",
        "WITH x AS (SELECT id FROM customers) SELECT x FROM x",
        "SELECT id FROM customers c WHERE c IS NOT NULL",
    ],
)
def test_postgres_whole_row_references_rejected(sql: str) -> None:
    assert rejected(sql) == "whole_row"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COLUMNS(*) FROM sales",
        "SELECT COLUMNS('ss.*') FROM sales",
        "SELECT * FROM (SUMMARIZE sales)",
        "SELECT sales FROM sales",
        "SELECT to_json(sales) FROM sales",
        "SELECT #3 FROM sales",
        "SELECT max(sales) FROM sales",
    ],
)
def test_duckdb_nameless_column_access_rejected(sql: str) -> None:
    assert rejected(sql, DUCK) in ("whole_row", "column_not_named")


def test_named_access_still_works() -> None:
    ok("SELECT amount AS orders FROM orders ORDER BY orders")  # alias shares a table name
    ok("SELECT count(*) FROM customers")
    ok("SELECT c.* FROM customers c")  # expanded to visible columns only
    assert "ssn" not in ok("SELECT * FROM sales", DUCK)
    ok("SELECT id, amount FROM sales ORDER BY 1", DUCK)

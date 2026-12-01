"""Validate LLM-written SQL before it touches a customer database.

The LLM is untrusted. A query is accepted only if ALL of these hold:
  1. It parses as exactly one statement in the source's dialect.
  2. It is a read query (SELECT / set operation / WITH ... SELECT), with no write, DDL,
     SELECT INTO, row locks or other side-effecting constructs anywhere in the tree.
  3. Every table it reads is in the exposure allowlist (CTE names excepted).
  4. It calls no denied function (sleep, file access, dblink, query_to_xml, ...).
  5. Every column resolves against the *visible* schema: hidden columns don't exist as far
     as the validator is concerned, and `SELECT *` expands to visible columns only.
  6. A row limit is applied (added, or clamped if larger).
We then execute the SQL re-rendered from the checked AST, never the raw string.

The database role (read-only) and a read-only transaction are further layers beneath this.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import cast

import sqlglot
from sqlglot import exp
from sqlglot.errors import OptimizeError, ParseError, SqlglotError
from sqlglot.optimizer.qualify import qualify

MAX_SQL_LENGTH = 20_000

# Node types that must never appear anywhere in an accepted statement.
_FORBIDDEN_NODE_NAMES = (
    "Insert",
    "Update",
    "Delete",
    "Merge",
    "Create",
    "Drop",
    "Alter",
    "TruncateTable",
    "Command",
    "Into",
    "Lock",
    "Copy",
    "Set",
    "Transaction",
    "Commit",
    "Rollback",
    "Grant",
    "Use",
    "Pragma",
    "Analyze",
    "LoadData",
    "Describe",
    # T-SQL: lock-taking table hints (TABLOCKX, UPDLOCK...), OPTION(...) query hints
    # (MAXRECURSION 0...) and NEXT VALUE FOR (advances a sequence: a write).
    "WithTableHint",
    "QueryOption",
    "NextValueFor",
)
FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = tuple(
    getattr(exp, name) for name in _FORBIDDEN_NODE_NAMES if hasattr(exp, name)
)

DENIED_FUNCTIONS = frozenset(
    {
        # Postgres: arbitrary SQL execution, sleeping, file and server access
        "query_to_xml",
        "query_to_xml_and_xmlschema",
        "query_to_xmlschema",
        "cursor_to_xml",
        "table_to_xml",
        "table_to_xml_and_xmlschema",
        "schema_to_xml",
        "database_to_xml",
        "set_config",
        "current_setting",
        "txid_current",
        "nextval",
        "setval",
        "currval",
        "lastval",
        # MySQL
        "sleep",
        "benchmark",
        "load_file",
        "get_lock",
        "release_lock",
        "release_all_locks",
        "is_free_lock",
        "is_used_lock",
        "master_pos_wait",
        "source_pos_wait",
        "sys_exec",
        "sys_eval",
        "last_insert_id",
        # DuckDB (uploaded files): file/network readers, environment, nested SQL execution.
        # Table-function forms are rejected as table functions already; these catch the
        # scalar forms. The engine also runs with external access disabled.
        "read_csv",
        "read_csv_auto",
        "read_parquet",
        "parquet_scan",
        "read_json",
        "read_json_auto",
        "read_json_objects",
        "read_ndjson",
        "read_ndjson_auto",
        "read_ndjson_objects",
        "read_text",
        "read_blob",
        "read_xlsx",
        "sniff_csv",
        "glob",
        "getenv",
        "query",
        "query_table",
        # SQL Server: remote/ad-hoc data access (table-function forms are rejected as table
        # functions already; these catch any scalar use).
        "openrowset",
        "openquery",
        "opendatasource",
        "openxml",
        # Snowflake: other queries' results, object definitions, stage/file URLs
        "result_scan",
        "last_query_id",
        "get_ddl",
        "get_presigned_url",
        "build_scoped_file_url",
        "build_stage_file_url",
        "get_stage_location",
        "get_absolute_path",
        "get_relative_path",
        # BigQuery: federated queries against other databases
        "external_query",
        "external_object_transform",
    }
)
DENIED_PREFIXES = (
    "pg_",
    "lo_",
    "dblink",
    "sys_",
    "xp_",
    "sp_",
    "fn_",  # SQL Server sys.fn_* (fn_dblog, fn_get_audit_file, fn_xe_file_target_read_file...)
    "duckdb_",
    "pragma_",
    "parquet_",
    "system$",  # Snowflake system functions (SYSTEM$WAIT, SYSTEM$PIPE_STATUS, ...)
)


class SqlRejected(Exception):
    """Message is written for the LLM so it can correct itself."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SqlPolicy:
    dialect: str  # sqlglot dialect: "postgres", "mysql", ...
    default_namespace: str  # schema (Postgres) or database (MySQL) for unqualified tables
    # "namespace.table" (lowercase) -> visible column names (lowercase)
    tables: dict[str, tuple[str, ...]]
    max_rows: int = 1000


@dataclass(frozen=True)
class ValidatedSql:
    sql: str
    original: str
    tables: tuple[str, ...]
    limit: int
    notes: tuple[str, ...] = field(default_factory=tuple)


def _function_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    return node.sql_name().lower()


def _available(policy: SqlPolicy) -> str:
    names = sorted(policy.tables)
    shown = ", ".join(names[:30]) + (" ..." if len(names) > 30 else "")
    return shown or "(none)"


def _parse(sql: str, dialect: str) -> exp.Expression:
    if len(sql) > MAX_SQL_LENGTH:
        raise SqlRejected("too_long", f"The query is longer than {MAX_SQL_LENGTH} characters.")
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except (ParseError, SqlglotError) as exc:
        raise SqlRejected("syntax_error", f"The SQL could not be parsed: {exc}") from None
    if len(statements) != 1:
        raise SqlRejected("multiple_statements", "Send exactly one SELECT statement.")
    return cast(exp.Expression, statements[0])


def _check_shape(stmt: exp.Expression) -> None:
    if not isinstance(stmt, exp.Query):
        raise SqlRejected("not_select", "Only read-only SELECT queries are allowed.")
    for node in stmt.walk():
        if isinstance(node, FORBIDDEN_NODES):
            kind = type(node).__name__.upper()
            raise SqlRejected(
                "forbidden_statement",
                f"{kind} is not allowed. Only read-only SELECT queries are allowed.",
            )


def _check_tables(stmt: exp.Expression, policy: SqlPolicy) -> tuple[str, ...]:
    cte_names = {cte.alias_or_name.lower() for cte in stmt.find_all(exp.CTE)}
    used: list[str] = []
    for table in stmt.find_all(exp.Table):
        name = table.name.lower()
        if not name:
            raise SqlRejected(
                "table_function", "Table functions are not allowed; query exposed tables only."
            )
        if table.catalog:
            raise SqlRejected("cross_database", "Cross-database references are not allowed.")
        if not table.db and name in cte_names:
            continue
        path = f"{(table.db or policy.default_namespace).lower()}.{name}"
        if path not in policy.tables:
            raise SqlRejected(
                "table_not_allowed",
                f"Table '{path}' is not available. Available tables: {_available(policy)}.",
            )
        if path not in used:
            used.append(path)
    return tuple(used)


def _check_functions(stmt: exp.Expression) -> None:
    # Schema-qualified calls (`ml.predict(x)`, `util.my_udf(x)`) reach user-defined or
    # external functions we can't vet by name.
    for dot in stmt.find_all(exp.Dot):
        if isinstance(dot.expression, exp.Func):
            raise SqlRejected(
                "function_not_allowed", "Schema-qualified function calls are not allowed."
            )
    for func in stmt.find_all(exp.Func):
        name = _function_name(func)
        if name in DENIED_FUNCTIONS or name.startswith(DENIED_PREFIXES):
            raise SqlRejected("function_not_allowed", f"The function {name}() is not allowed.")


def _qualify(stmt: exp.Expression, policy: SqlPolicy) -> exp.Expression:
    schema: dict[str, dict[str, dict[str, str]]] = {}
    for path, columns in policy.tables.items():
        namespace, _, table = path.partition(".")
        schema.setdefault(namespace, {})[table] = {col: "TEXT" for col in columns}
    try:
        return qualify(
            stmt,
            schema=cast(dict[str, object], schema),
            db=policy.default_namespace,
            dialect=policy.dialect,
            validate_qualify_columns=True,
            quote_identifiers=True,
        )
    except OptimizeError as exc:
        raise SqlRejected(
            "unknown_column",
            f"{exc}. Use only the columns listed for each table; some columns are hidden.",
        ) from None
    except SqlglotError as exc:
        raise SqlRejected("unsupported_sql", f"This query can't be checked safely: {exc}") from None


# Constructs that reach columns without naming them, so qualification can't check them
# against the visible-column list (DuckDB positional refs, COLUMNS(), SUMMARIZE).
NAMELESS_COLUMN_NODES: tuple[type[exp.Expression], ...] = (
    exp.PositionalColumn,
    exp.Columns,
    exp.Summarize,
)


def _check_columns(stmt: exp.Expression) -> None:
    """After qualification every column must be a named, visible column of a relation.

    Hidden columns are kept out by qualify(validate_qualify_columns=True) refusing names it
    can't resolve. Whole-row references never name a column, so block them explicitly:
    `SELECT s FROM t s`, `row_to_json(s)`, `to_jsonb(t.*)`, `(s).*`, `(s).col`, DuckDB
    `SELECT t FROM t` / `COLUMNS(*)` / `#3` / `SUMMARIZE t`.
    """
    relations: set[str] = set()
    for node in stmt.walk():
        if isinstance(node, (exp.Table, exp.Subquery, exp.CTE)) and node.alias_or_name:
            relations.add(node.alias_or_name.lower())
    for node in stmt.walk():
        if isinstance(node, NAMELESS_COLUMN_NODES):
            raise SqlRejected(
                "column_not_named",
                "Refer to columns by name (positional references, COLUMNS() and SUMMARIZE "
                "aren't allowed).",
            )
        if isinstance(node, exp.TableColumn):
            raise SqlRejected(
                "whole_row",
                f"'{node.name}' is a table, not a column. Select specific columns by name.",
            )
        if isinstance(node, exp.Star) and not isinstance(node.parent, exp.Count):
            raise SqlRejected(
                "whole_row",
                "Select specific columns by name; '*' is only allowed as SELECT * or COUNT(*).",
            )
        if (
            isinstance(node, exp.Column)
            and not node.table
            and node.name.lower() in relations
            and not _is_output_alias(node)
        ):
            raise SqlRejected(
                "whole_row",
                f"'{node.name}' is a table, not a column. Select specific columns by name.",
            )


def _is_output_alias(column: exp.Column) -> bool:
    """`ORDER BY total` where `total` is a SELECT-list alias of the enclosing query."""
    select = column.find_ancestor(exp.Select)
    if select is None:
        return False
    name = column.name.lower()
    return any(isinstance(e, exp.Alias) and e.alias.lower() == name for e in select.expressions)


def _apply_limit(stmt: exp.Expression, max_rows: int) -> tuple[exp.Expression, int]:
    """Ensure at most max_rows + 1 rows (the +1 detects truncation)."""
    cap = max_rows + 1
    assert isinstance(stmt, exp.Query)  # noqa: S101 (checked in _check_shape)
    current = stmt.args.get("limit")
    if current is None:
        return stmt.limit(cap), cap
    value = current.expression if isinstance(current, exp.Limit) else None
    options = current.args.get("limit_options") if isinstance(current, exp.Limit) else None
    percent = bool(options is not None and options.args.get("percent"))  # T-SQL TOP n PERCENT
    if isinstance(value, exp.Literal) and value.is_int and not percent:
        n = int(value.name)
        if n <= cap:
            return stmt, n
        return stmt.limit(cap), cap
    # Non-literal limit (e.g. an expression): wrap so the cap always applies.
    wrapped = exp.select("*").from_(stmt.subquery("persyst_q")).limit(cap)
    return wrapped, cap


def validate_sql(sql: str, policy: SqlPolicy) -> ValidatedSql:
    stmt = _parse(sql.strip(), policy.dialect)
    _check_shape(stmt)
    tables = _check_tables(stmt, policy)
    _check_functions(stmt)
    qualified = _qualify(stmt, policy)
    # Re-check after qualification (defence in depth: qualify must not introduce anything).
    _check_shape(qualified)
    _check_functions(qualified)
    _check_columns(qualified)
    limited, limit = _apply_limit(qualified, policy.max_rows)
    return ValidatedSql(
        sql=limited.sql(dialect=policy.dialect),
        original=sql,
        tables=tables,
        limit=limit,
    )

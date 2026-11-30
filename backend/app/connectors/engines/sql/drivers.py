"""Per-dialect drivers behind the SQL engine."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Literal

from app.connectors.guards.network import ResolvedTarget
from app.connectors.sdk import SchemaSnapshot, SourceContext

Stage = Literal["network", "tls", "auth"]

MAX_OBJECTS = 2000


class SqlDriver(ABC):
    name: str

    @abstractmethod
    async def connect(self, ctx: SourceContext, target: ResolvedTarget) -> Any: ...

    @abstractmethod
    async def close(self, conn: Any) -> None: ...

    @abstractmethod
    async def write_privileges(self, conn: Any) -> list[str]:
        """Human-readable findings that show the user can change data. Empty = read-only."""

    @abstractmethod
    async def discover(self, conn: Any, ctx: SourceContext, limit: int) -> SchemaSnapshot: ...

    @abstractmethod
    def classify_error(self, exc: BaseException) -> tuple[Stage, str]:
        """Map a connect error to the failing stage and a user-facing explanation."""

    # sqlglot dialect name used by the validator
    dialect: str

    @abstractmethod
    def default_namespace(self, ctx: SourceContext) -> str:
        """Schema/database used for unqualified table names."""

    @abstractmethod
    async def execute_readonly(
        self, conn: Any, sql: str, max_rows: int
    ) -> tuple[list[tuple[str, str | None]], list[list[Any]]]:
        """Run one already-validated SELECT inside a READ ONLY transaction.
        Returns (columns as (name, type)), rows (at most max_rows + 1)."""

    @abstractmethod
    def query_error_message(self, exc: BaseException) -> str:
        """A safe, LLM-useful message for a query error (e.g. 'division by zero')."""

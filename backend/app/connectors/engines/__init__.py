"""Engine registry."""

from __future__ import annotations

from app.connectors.engines.bigquery.engine import BigQueryEngine
from app.connectors.engines.document.engine import DocumentEngine
from app.connectors.engines.files.engine import FilesEngine
from app.connectors.engines.mcp.engine import McpEngine
from app.connectors.engines.rest.engine import RestEngine
from app.connectors.engines.snowflake.engine import SnowflakeEngine
from app.connectors.engines.sql.engine import SqlEngine
from app.connectors.sdk import Engine

ENGINES: dict[str, Engine] = {
    engine.key: engine
    for engine in (
        SqlEngine(),
        McpEngine(),
        FilesEngine(),
        DocumentEngine(),
        RestEngine(),
        SnowflakeEngine(),
        BigQueryEngine(),
    )
}


def get_engine(key: str) -> Engine | None:
    return ENGINES.get(key)

"""MySQL driver logic that doesn't need a server. (Live MySQL tests need a MySQL instance;
none is available on this machine yet.)"""

from __future__ import annotations

import pymysql
import pytest

from app.connectors.engines.sql.mysql import MySqlDriver, parse_mysql_grants


def test_read_only_grants_are_clean() -> None:
    lines = [
        "GRANT USAGE ON *.* TO `reader`@`%`",
        "GRANT SELECT, SHOW VIEW ON `shop`.* TO `reader`@`%`",
    ]
    assert parse_mysql_grants(lines) == []


def test_write_grants_are_flagged() -> None:
    lines = [
        "GRANT SELECT, INSERT, UPDATE ON `shop`.* TO `app`@`%`",
        "GRANT ALL PRIVILEGES ON *.* TO `root`@`localhost` WITH GRANT OPTION",
        "GRANT UPDATE (`status`) ON `shop`.`orders` TO `app`@`%`",
    ]
    findings = parse_mysql_grants(lines)
    assert findings[0] == "INSERT, UPDATE on `shop`.*"
    assert findings[1].startswith("ALL PRIVILEGES on *.*")
    assert findings[2] == "UPDATE on `shop`.`orders`"


@pytest.mark.parametrize(
    ("code", "stage"),
    [(1045, "auth"), (1049, "auth"), (1044, "auth"), (2003, "network"), (2026, "tls")],
)
def test_error_classification(code: int, stage: str) -> None:
    exc = pymysql.err.OperationalError(code, "boom")
    assert MySqlDriver().classify_error(exc)[0] == stage


def test_timeout_is_network() -> None:
    assert MySqlDriver().classify_error(TimeoutError())[0] == "network"

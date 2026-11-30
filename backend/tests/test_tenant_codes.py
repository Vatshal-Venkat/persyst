import re

import pytest

from app.tenancy.codes import (
    ALPHABET,
    format_tenant_code,
    generate_tenant_code,
    normalize_tenant_code,
)


def test_generated_codes_use_crockford_alphabet() -> None:
    for _ in range(500):
        code = generate_tenant_code()
        assert len(code) == 8
        assert set(code) <= set(ALPHABET)
        assert not set(code) & set("ILOU")


def test_generated_codes_are_unique_in_practice() -> None:
    codes = {generate_tenant_code() for _ in range(20_000)}
    assert len(codes) == 20_000


def test_format() -> None:
    assert format_tenant_code("7K3M9QXD") == "7K3M-9QXD"
    assert re.fullmatch(r"[0-9A-Z]{4}-[0-9A-Z]{4}", format_tenant_code(generate_tenant_code()))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("7K3M-9QXD", "7K3M9QXD"),
        ("7k3m-9qxd", "7K3M9QXD"),
        (" 7K3M 9QXD ", "7K3M9QXD"),
        ("7K3M9QXD", "7K3M9QXD"),
        ("7K3M-9QXO", "7K3M9QX0"),  # O read as zero
        ("7K3M-9QXI", "7K3M9QX1"),  # I read as one
        ("7K3M-9QXL", "7K3M9QX1"),  # L read as one
    ],
)
def test_normalize_accepts_variants(raw: str, expected: str) -> None:
    assert normalize_tenant_code(raw) == expected


@pytest.mark.parametrize(
    "raw", ["", "7K3M-9QX", "7K3M-9QXDD", "7K3M-9QXU", "7K3M_9QXD!", "ÄÄÄÄ-ÄÄÄÄ"]
)
def test_normalize_rejects_invalid(raw: str) -> None:
    assert normalize_tenant_code(raw) is None

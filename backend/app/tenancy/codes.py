"""Tenant ID: the user-facing company code, e.g. 7K3M-9QXD.

8 characters from Crockford base32 (no I, L, O, U): 32^8 ≈ 1.1e12 combinations.
Stored as 8 uppercase chars without the hyphen; displayed as XXXX-XXXX.
"""

from __future__ import annotations

import secrets

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 8
_ALPHABET_SET = frozenset(ALPHABET)
# Common misreadings accepted on input.
_CONFUSABLES = str.maketrans({"O": "0", "I": "1", "L": "1"})


def generate_tenant_code() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))


def format_tenant_code(code: str) -> str:
    return f"{code[:4]}-{code[4:]}"


def normalize_tenant_code(raw: str) -> str | None:
    """Accept '7k3m-9qxd', '7K3M 9QXD', '7K3M9QXD', 'O' for '0', etc. None if invalid."""
    cleaned = raw.strip().upper().replace("-", "").replace(" ", "").translate(_CONFUSABLES)
    if len(cleaned) != CODE_LENGTH or not set(cleaned) <= _ALPHABET_SET:
        return None
    return cleaned

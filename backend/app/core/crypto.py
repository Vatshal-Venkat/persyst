"""Envelope encryption for customer secrets.

- Each tenant has a random 256-bit data key (DEK), stored only in wrapped (encrypted) form.
- DEKs are wrapped by a key-encryption key (KEK) from a KeyProvider (local key now, KMS later).
- Secrets are encrypted with AES-256-GCM under the tenant's DEK, with associated data that
  binds each ciphertext to its tenant and row, so a ciphertext copied elsewhere won't decrypt.

Blob layout: b"PS1" | key_version (4 bytes, big endian) | nonce (12) | ciphertext+tag
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import struct
import time
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import Settings

MAGIC = b"PS1"
NONCE_LEN = 12
_HEADER = struct.Struct(">I")


class DecryptionError(Exception):
    pass


class KeyProvider(Protocol):
    name: str
    key_id: str

    def wrap(self, dek: bytes) -> bytes: ...
    def unwrap(self, wrapped: bytes) -> bytes: ...


class LocalKeyProvider:
    """KEK held in configuration. Fine for dev/test; production should use KMS."""

    name = "local"

    def __init__(self, master_key_b64: str) -> None:
        try:
            kek = base64.b64decode(master_key_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("PERSYST_MASTER_KEY must be base64") from exc
        if len(kek) != 32:
            raise ValueError("PERSYST_MASTER_KEY must decode to exactly 32 bytes")
        self._aes = AESGCM(kek)
        # Fingerprint only (identifies which KEK wrapped a DEK); not reversible.
        self.key_id = "local:" + hashlib.sha256(b"persyst-kek-id:" + kek).hexdigest()[:16]

    def wrap(self, dek: bytes) -> bytes:
        nonce = os.urandom(NONCE_LEN)
        return nonce + self._aes.encrypt(nonce, dek, b"persyst:dek")

    def unwrap(self, wrapped: bytes) -> bytes:
        try:
            return self._aes.decrypt(wrapped[:NONCE_LEN], wrapped[NONCE_LEN:], b"persyst:dek")
        except InvalidTag as exc:
            raise DecryptionError("cannot unwrap data key (wrong master key?)") from exc


def build_key_provider(settings: Settings) -> KeyProvider:
    if settings.key_provider == "local":
        return LocalKeyProvider(settings.master_key.get_secret_value())
    raise NotImplementedError("AWS KMS key provider is not implemented yet")


def generate_master_key() -> str:
    return base64.b64encode(os.urandom(32)).decode()


def new_dek() -> bytes:
    return AESGCM.generate_key(bit_length=256)


def seal(dek: bytes, key_version: int, plaintext: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(NONCE_LEN)
    return MAGIC + _HEADER.pack(key_version) + nonce + AESGCM(dek).encrypt(nonce, plaintext, aad)


def blob_key_version(blob: bytes) -> int:
    if len(blob) < len(MAGIC) + _HEADER.size + NONCE_LEN + 16 or not blob.startswith(MAGIC):
        raise DecryptionError("not a Persyst secret blob")
    (version,) = _HEADER.unpack_from(blob, len(MAGIC))
    return int(version)


def open_sealed(dek: bytes, blob: bytes, aad: bytes) -> bytes:
    blob_key_version(blob)  # validates header
    start = len(MAGIC) + _HEADER.size
    nonce, ciphertext = blob[start : start + NONCE_LEN], blob[start + NONCE_LEN :]
    try:
        return AESGCM(dek).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise DecryptionError("secret failed authentication") from exc


class DekCache:
    """Short-lived in-memory cache of unwrapped DEKs, keyed by (tenant, version)."""

    def __init__(self, ttl_seconds: float = 300.0) -> None:
        self.ttl = ttl_seconds
        self._items: dict[tuple[str, int], tuple[float, bytes]] = {}

    def get(self, tenant_id: str, version: int) -> bytes | None:
        item = self._items.get((tenant_id, version))
        if item is None or item[0] < time.monotonic():
            self._items.pop((tenant_id, version), None)
            return None
        return item[1]

    def put(self, tenant_id: str, version: int, dek: bytes) -> None:
        self._items[(tenant_id, version)] = (time.monotonic() + self.ttl, dek)

    def clear(self) -> None:
        self._items.clear()

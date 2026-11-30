from __future__ import annotations

import base64
import os

import pytest

from app.core.crypto import (
    DecryptionError,
    LocalKeyProvider,
    blob_key_version,
    generate_master_key,
    new_dek,
    open_sealed,
    seal,
)


def test_seal_roundtrip_and_version() -> None:
    dek = new_dek()
    blob = seal(dek, 7, b'{"password":"s3cret"}', b"aad-1")
    assert b"s3cret" not in blob
    assert blob_key_version(blob) == 7
    assert open_sealed(dek, blob, b"aad-1") == b'{"password":"s3cret"}'


def test_wrong_aad_or_key_fails() -> None:
    dek = new_dek()
    blob = seal(dek, 1, b"x" * 10, b"source-A")
    with pytest.raises(DecryptionError):
        open_sealed(dek, blob, b"source-B")  # ciphertext moved to another row/tenant
    with pytest.raises(DecryptionError):
        open_sealed(new_dek(), blob, b"source-A")


def test_tampered_blob_fails() -> None:
    dek = new_dek()
    blob = bytearray(seal(dek, 1, b"hello world", b"a"))
    blob[-1] ^= 0x01
    with pytest.raises(DecryptionError):
        open_sealed(dek, bytes(blob), b"a")


def test_local_key_provider_wraps_and_unwraps() -> None:
    provider = LocalKeyProvider(generate_master_key())
    dek = new_dek()
    wrapped = provider.wrap(dek)
    assert dek not in wrapped
    assert provider.unwrap(wrapped) == dek
    other = LocalKeyProvider(generate_master_key())
    with pytest.raises(DecryptionError):
        other.unwrap(wrapped)
    assert provider.key_id != other.key_id


@pytest.mark.parametrize("bad", ["not-base64!!", base64.b64encode(os.urandom(16)).decode()])
def test_master_key_must_be_32_bytes_base64(bad: str) -> None:
    with pytest.raises(ValueError):
        LocalKeyProvider(bad)

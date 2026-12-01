"""Secrets stored before upstream's encryption rework must read back unchanged.

Upstream #17992 / #17993 (2026-11-30 sync, batch 9) rewrote the Enterprise
Edition encryption module, removed the `key=` parameter, added a startup check
and a new re-encryption job. The fork encrypts with AWS KMS data keys in
`onyx.utils.encryption` (`ONYXENC2` format). These tests pin three things:

1. Every stored format still decrypts to the same text, in the same settings.
2. AWS KMS mode still writes `ONYXENC2` under the active key version, whichever
   edition's code is loaded and whatever the new upstream key settings say.
3. Upstream's re-encryption job never reads an `ONYXENC2` value as legacy
   ciphertext or plain text, so it can never re-wrap one.

The ciphertexts in `encryption_fixtures_f5f63060c5.json` are fixed bytes written
by the code at fork commit f5f63060c5, the tip before the batch:

- `kms`: `_EnvelopeKeyring.encrypt` of `backend/onyx/utils/encryption.py`, with
  the test data keys below and the AAD of the default `public` schema.
- `cbc`: `_encrypt_string_aes_cbc` of `backend/ee/onyx/utils/encryption.py`, the
  legacy AES-CBC writer, under the `ENCRYPTION_KEY_SECRET` values recorded with
  each entry. Each was also read back at that commit by the AWS-mode legacy
  fallback (`_decrypt_legacy_aes_cbc`).

No AWS call is made: the SSM and KMS helpers are replaced, as in
`test_kms_encryption.py`.
"""

import base64
import json
from collections.abc import Generator
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy.orm import Session

from ee.onyx.db import rotate_encryption_key as rotation
from ee.onyx.utils import encryption as ee_encryption
from onyx.utils import encryption
from onyx.utils.encryption import (
    decrypt_bytes_to_string,
    encrypt_string_to_bytes,
    ensure_secret_encryption_ready,
    validate_encryption_configuration,
)

_FIXTURES = json.loads(
    (Path(__file__).parent / "encryption_fixtures_f5f63060c5.json").read_text(
        encoding="utf-8"
    )
)
KMS_FIXTURES: list[dict[str, Any]] = _FIXTURES["kms"]
CBC_FIXTURES: list[dict[str, Any]] = _FIXTURES["cbc"]

# Test-only data keys. The generator used the same bytes.
DEK_BY_VERSION = {
    1: bytes(range(32)),
    2: bytes(range(32, 64)),
    7: bytes(range(100, 132)),
}
ACTIVE_VERSION = 7
PUBLIC_SCHEMA_AAD = b"onyx-secret-v2:public"
ONYXENC2 = b"ONYXENC2"
UPSTREAM_ENVELOPE_MAGIC = b"\xffONYX"
DEK_PARAM_TEMPLATE = "/onyx/test/encrypted_dek/v{version}"
# A valid upstream ENCRYPTION_KEYS value: one 32-byte key under the id "k1".
UPSTREAM_KEYS_JSON = json.dumps({"k1": base64.b64encode(b"k" * 32).decode()})

EDITIONS = ["mit", "ee"]


def _kms_ids() -> list[str]:
    return [f"v{f['version']}-{i}" for i, f in enumerate(KMS_FIXTURES)]


def _cbc_ids() -> list[str]:
    return [f"key{len(f['key'])}-{i}" for i, f in enumerate(CBC_FIXTURES)]


@pytest.fixture(params=EDITIONS)
def edition(request: pytest.FixtureRequest) -> str:
    """Runs a test under MIT resolution (the fork's production setting,
    LICENSE_ENFORCEMENT_ENABLED=false) and with the EE code loaded."""
    if request.param == "ee":
        request.getfixturevalue("enable_ee")
    return request.param


@pytest.fixture
def aws_calls() -> list[str]:
    return []


@pytest.fixture
def aws_kms_mode(
    monkeypatch: pytest.MonkeyPatch, aws_calls: list[str]
) -> Generator[None, None, None]:
    """SECRET_ENCRYPTION_MODE=aws_kms_envelope with key versions 7 (active), 1
    and 2, loaded by the real keyring loader from stubbed SSM and KMS."""
    for module in (encryption, ee_encryption, rotation):
        monkeypatch.setattr(module, "SECRET_ENCRYPTION_MODE", "aws_kms_envelope")
    monkeypatch.setattr(encryption, "SECRET_ENCRYPTION_REQUIRED", True)
    monkeypatch.setattr(encryption, "SECRET_KEY_VERSION", ACTIVE_VERSION)
    monkeypatch.setattr(encryption, "SECRET_OLD_KEY_VERSIONS", [1, 2])
    monkeypatch.setattr(encryption, "AWS_ENCRYPTED_DEK_PARAM", DEK_PARAM_TEMPLATE)
    monkeypatch.setattr(encryption, "ENCRYPTION_KEY_SECRET", "")
    monkeypatch.setattr(encryption, "_ENCRYPTION_AAD", PUBLIC_SCHEMA_AAD)

    def fetch_from_ssm(param_name: str) -> bytes:
        aws_calls.append(f"ssm:{param_name}")
        return param_name.encode()

    def decrypt_with_kms(encrypted_dek: bytes) -> bytes:
        aws_calls.append("kms")
        version = int(encrypted_dek.decode().rsplit("/v", 1)[1])
        return DEK_BY_VERSION[version]

    monkeypatch.setattr(encryption, "_fetch_encrypted_dek_from_ssm", fetch_from_ssm)
    monkeypatch.setattr(encryption, "_decrypt_dek_with_kms", decrypt_with_kms)
    encryption.clear_secret_encryption_cache()
    yield
    encryption.clear_secret_encryption_cache()


@pytest.fixture
def disabled_mode(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """SECRET_ENCRYPTION_MODE=disabled with no key of any kind."""
    for module in (encryption, ee_encryption, rotation):
        monkeypatch.setattr(module, "SECRET_ENCRYPTION_MODE", "disabled")
    monkeypatch.setattr(encryption, "SECRET_ENCRYPTION_REQUIRED", False)
    for module in (encryption, ee_encryption):
        monkeypatch.setattr(module, "ENCRYPTION_KEY_SECRET", "")
        monkeypatch.setattr(module, "ENCRYPTION_KEYS_JSON", "")
        monkeypatch.setattr(module, "ENCRYPTION_WRITE_KEY_ID", "")
    ee_encryption.get_keyring.cache_clear()
    yield
    ee_encryption.get_keyring.cache_clear()


def _set_legacy_secret(monkeypatch: pytest.MonkeyPatch, secret: str) -> None:
    for module in (encryption, ee_encryption):
        monkeypatch.setattr(module, "ENCRYPTION_KEY_SECRET", secret)
    ee_encryption.get_keyring.cache_clear()


def _open_onyxenc2(blob: bytes) -> tuple[int, str]:
    """Key version and plaintext of an ONYXENC2 value, read with the primitives
    only, so the check does not depend on the module under test."""
    assert blob[:8] == ONYXENC2
    version = blob[8]
    nonce, body = blob[9:21], blob[21:]
    plaintext = AESGCM(DEK_BY_VERSION[version]).decrypt(nonce, body, PUBLIC_SCHEMA_AAD)
    return version, plaintext.decode("utf-8")


def _open_legacy_cbc(blob: bytes, secret: str) -> str:
    encoded = secret.encode()
    key = next(encoded[:size] for size in (32, 24, 16) if len(encoded) >= size)
    decryptor = Cipher(algorithms.AES(key), modes.CBC(blob[:16])).decryptor()
    padded = decryptor.update(blob[16:]) + decryptor.finalize()
    unpadder = padding.PKCS7(algorithms.AES.block_size).unpadder()
    return (unpadder.update(padded) + unpadder.finalize()).decode()


# ---------------------------------------------------------------------------
# The fixtures are what they claim to be
# ---------------------------------------------------------------------------


def test_fixture_set_is_complete() -> None:
    assert len(KMS_FIXTURES) == 15
    assert {f["version"] for f in KMS_FIXTURES} == {1, 2, 7}
    assert len(CBC_FIXTURES) == 25
    assert {len(f["key"]) for f in CBC_FIXTURES} == {16, 20, 24, 32, 41}


@pytest.mark.parametrize("fixture", KMS_FIXTURES, ids=_kms_ids())
def test_kms_fixture_is_an_onyxenc2_value(fixture: dict[str, Any]) -> None:
    version, plaintext = _open_onyxenc2(bytes.fromhex(fixture["hex"]))
    assert version == fixture["version"]
    assert plaintext == fixture["plaintext"]


def test_aad_is_bound_to_the_postgres_schema() -> None:
    from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA

    assert encryption._ENCRYPTION_AAD == (
        f"onyx-secret-v2:{POSTGRES_DEFAULT_SCHEMA or 'public'}".encode()
    )
    assert encryption._ENCRYPTION_MAGIC_PREFIX == ONYXENC2


# ---------------------------------------------------------------------------
# 1. Stored values still decrypt
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("aws_kms_mode", "edition")
@pytest.mark.parametrize("fixture", KMS_FIXTURES, ids=_kms_ids())
def test_onyxenc2_of_every_key_version_decrypts(
    fixture: dict[str, Any],
) -> None:
    blob = bytes.fromhex(fixture["hex"])
    assert decrypt_bytes_to_string(blob) == fixture["plaintext"]


@pytest.mark.usefixtures("aws_kms_mode", "edition")
@pytest.mark.parametrize("fixture", CBC_FIXTURES, ids=_cbc_ids())
def test_legacy_aes_cbc_decrypts_in_aws_kms_mode(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(encryption, "ENCRYPTION_KEY_SECRET", fixture["key"])
    blob = bytes.fromhex(fixture["hex"])
    assert decrypt_bytes_to_string(blob) == fixture["plaintext"]


@pytest.mark.usefixtures("aws_kms_mode", "edition")
@pytest.mark.parametrize("stored", ['{"token": "plain"}', "short", "café •", ""])
def test_plain_text_stored_before_encryption_reads_in_aws_kms_mode(
    stored: str,
) -> None:
    assert decrypt_bytes_to_string(stored.encode("utf-8")) == stored


@pytest.mark.usefixtures("aws_kms_mode", "edition")
def test_onyxenc2_under_an_unloaded_key_version_still_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dropping an old version from SECRET_OLD_KEY_VERSIONS must fail the read,
    not fall through to any other reader."""
    monkeypatch.setattr(encryption, "SECRET_OLD_KEY_VERSIONS", [2])
    encryption.clear_secret_encryption_cache()
    v1 = next(f for f in KMS_FIXTURES if f["version"] == 1)
    with pytest.raises(RuntimeError, match="No decryption key available"):
        decrypt_bytes_to_string(bytes.fromhex(v1["hex"]))


@pytest.mark.usefixtures("disabled_mode", "edition")
@pytest.mark.parametrize("stored", ['{"token": "plain"}', "short", "café •"])
def test_disabled_mode_stores_and_reads_plain_text(stored: str) -> None:
    assert encrypt_string_to_bytes(stored) == stored.encode("utf-8")
    assert decrypt_bytes_to_string(stored.encode("utf-8")) == stored


@pytest.mark.usefixtures("disabled_mode", "enable_ee")
@pytest.mark.parametrize("fixture", CBC_FIXTURES, ids=_cbc_ids())
def test_legacy_aes_cbc_decrypts_with_ee_code_and_disabled_mode(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one setting where upstream's keyring is the reader: EE code loaded
    (LICENSE_ENFORCEMENT_ENABLED unset) and SECRET_ENCRYPTION_MODE=disabled."""
    _set_legacy_secret(monkeypatch, fixture["key"])
    blob = bytes.fromhex(fixture["hex"])
    assert decrypt_bytes_to_string(blob) == fixture["plaintext"]


@pytest.mark.usefixtures("disabled_mode", "enable_ee")
@pytest.mark.parametrize("stored", ["short", '{"token": "stored before the key"}'])
def test_plain_text_reads_with_ee_code_disabled_mode_and_a_legacy_key(
    stored: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_legacy_secret(monkeypatch, "0123456789abcdef0123456789abcdef")
    assert decrypt_bytes_to_string(stored.encode("utf-8")) == stored


# ---------------------------------------------------------------------------
# 2. The write format does not change
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("aws_kms_mode", "edition")
def test_aws_kms_mode_still_writes_onyxenc2_under_the_active_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even with every upstream key setting present: they must not turn the
    upstream envelope or AES-CBC into the writer."""
    for module in (encryption, ee_encryption):
        monkeypatch.setattr(
            module, "ENCRYPTION_KEY_SECRET", "0123456789abcdef0123456789abcdef"
        )
    monkeypatch.setattr(ee_encryption, "ENCRYPTION_KEYS_JSON", UPSTREAM_KEYS_JSON)
    monkeypatch.setattr(ee_encryption, "ENCRYPTION_WRITE_KEY_ID", "k1")
    ee_encryption.get_keyring.cache_clear()
    try:
        for text in ("sk-new-secret", '{"a": 1}', ""):
            blob = encrypt_string_to_bytes(text)
            assert blob.startswith(ONYXENC2 + bytes([ACTIVE_VERSION]))
            assert not blob.startswith(UPSTREAM_ENVELOPE_MAGIC)
            assert _open_onyxenc2(blob) == (ACTIVE_VERSION, text)
            assert decrypt_bytes_to_string(blob) == text
    finally:
        ee_encryption.get_keyring.cache_clear()


@pytest.mark.usefixtures("disabled_mode", "enable_ee")
def test_ee_code_with_disabled_mode_keeps_the_legacy_write_format(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without ENCRYPTION_WRITE_KEY_ID the EE writer stays on AES-CBC, as before
    the batch. The upstream envelope needs that new setting."""
    secret = "0123456789abcdef0123456789abcdef"
    _set_legacy_secret(monkeypatch, secret)
    blob = encrypt_string_to_bytes("sk-legacy-writer")
    assert not blob.startswith(UPSTREAM_ENVELOPE_MAGIC)
    assert not blob.startswith(ONYXENC2)
    assert _open_legacy_cbc(blob, secret) == "sk-legacy-writer"


# ---------------------------------------------------------------------------
# 3. Upstream's re-encryption job cannot touch an ONYXENC2 value
# ---------------------------------------------------------------------------


def _upstream_keyrings() -> list[ee_encryption.Keyring]:
    secret = "0123456789abcdef0123456789abcdef"
    keys_json = UPSTREAM_KEYS_JSON
    return [
        ee_encryption.build_keyring("", "", ""),
        ee_encryption.build_keyring(secret, "", ""),
        ee_encryption.build_keyring(secret, keys_json, "k1"),
        ee_encryption.build_keyring("", keys_json, "k1"),
        ee_encryption.build_keyring(secret, "", ee_encryption.LEGACY_KEY_ID),
    ]


@pytest.mark.parametrize("fixture", KMS_FIXTURES, ids=_kms_ids())
def test_upstream_keyring_refuses_onyxenc2(fixture: dict[str, Any]) -> None:
    blob = bytes.fromhex(fixture["hex"])
    for keyring in _upstream_keyrings():
        with pytest.raises(ee_encryption.UnsupportedCiphertextError):
            ee_encryption.decrypt_with_keyring(keyring, blob)
        assert not ee_encryption.is_current_ciphertext(keyring, blob)


def test_upstream_keyring_refuses_onyxenc2_that_is_valid_utf8() -> None:
    """The case the legacy reader would get wrong: bytes after the prefix that
    happen to decode as text would be returned as a plain-text secret, and the
    re-encryption job would then wrap the ciphertext itself in a new envelope."""
    blob = ONYXENC2 + b"\x01" + b"n" * 12 + b"c" * 32
    blob.decode("utf-8")
    for keyring in _upstream_keyrings():
        with pytest.raises(ee_encryption.UnsupportedCiphertextError):
            ee_encryption.decrypt_with_keyring(keyring, blob)
        for decrypt_current in (False, True):
            classified = rotation.classify_value(
                keyring, blob, is_json=False, decrypt_current=decrypt_current
            )
            assert classified.outcome == rotation.ValueOutcome.UNREADABLE
            assert classified.plaintext is None


@pytest.mark.parametrize("fixture", KMS_FIXTURES, ids=_kms_ids())
def test_rotation_never_classifies_onyxenc2_as_convertible(
    fixture: dict[str, Any],
) -> None:
    blob = bytes.fromhex(fixture["hex"])
    for keyring in _upstream_keyrings():
        for is_json in (False, True):
            for decrypt_current in (False, True):
                classified = rotation.classify_value(
                    keyring, blob, is_json=is_json, decrypt_current=decrypt_current
                )
                # Only STALE is rewritten. UNREADABLE fails every mode of the job.
                assert classified.outcome == rotation.ValueOutcome.UNREADABLE
                assert classified.plaintext is None


@pytest.mark.usefixtures("aws_kms_mode")
@pytest.mark.parametrize("mode", list(rotation.RotationMode))
def test_rotation_job_refuses_to_run_in_aws_kms_mode(
    mode: rotation.RotationMode,
) -> None:
    with (
        patch.object(rotation, "get_keyring") as get_keyring,
        patch.object(rotation, "get_tenant_ids_by_shard") as list_schemas,
        pytest.raises(RuntimeError, match="reencrypt_secret_values"),
    ):
        rotation.rotate_encryption_key(mode)
    get_keyring.assert_not_called()
    list_schemas.assert_not_called()


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self._rows = rows or []
        self.rowcount = 1

    def mappings(self) -> "_FakeResult":
        return self

    def all(self) -> list[dict[str, Any]]:
        return self._rows


class _FakeSession:
    """Serves one page of rows to the fork's re-encryption helper and records
    the updates it issues."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows
        self.updates: list[dict[str, Any]] = []
        self.commits = 0

    def execute(self, _query: Any, params: dict[str, Any]) -> _FakeResult:
        if "limit" in params:
            return _FakeResult(self._rows if params["offset"] == 0 else [])
        self.updates.append(params)
        return _FakeResult()

    def commit(self) -> None:
        self.commits += 1


@pytest.mark.usefixtures("aws_kms_mode", "edition")
def test_fork_reencryption_helper_still_converts_legacy_rows_to_onyxenc2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`python -m onyx.db.reencrypt_secret_values` is the fork's own tool. It
    calls the public wrappers with no `key=`, so it must keep working after
    upstream removed that parameter and deleted the MIT rotation module."""
    from onyx.db import reencrypt_secret_values as fork_reencrypt

    cbc = next(f for f in CBC_FIXTURES if f["plaintext"])
    monkeypatch.setattr(encryption, "ENCRYPTION_KEY_SECRET", cbc["key"])
    versioned = bytes.fromhex(KMS_FIXTURES[0]["hex"])
    session = _FakeSession(
        [
            {"id": 1, "secret_blob": b'{"token": "plain"}'},
            {"id": 2, "secret_blob": bytes.fromhex(cbc["hex"])},
            {"id": 3, "secret_blob": versioned},
        ]
    )
    target = fork_reencrypt.EncryptedColumnTarget(
        table_name="credential", column_name="credential_json", pk_columns=("id",)
    )

    stats = fork_reencrypt._process_target(
        cast(Session, session), target, batch_size=100, apply_changes=True
    )

    assert (stats.rows_scanned, stats.rows_already_versioned) == (3, 1)
    assert (stats.rows_legacy, stats.rows_updated, stats.rows_errors) == (2, 2, 0)
    assert session.commits == 1
    written = {u["pk_id"]: u for u in session.updates}
    assert set(written) == {1, 2}
    assert written[1]["old_blob"] == b'{"token": "plain"}'
    assert _open_onyxenc2(written[1]["new_blob"]) == (
        ACTIVE_VERSION,
        '{"token": "plain"}',
    )
    assert written[2]["old_blob"] == bytes.fromhex(cbc["hex"])
    assert _open_onyxenc2(written[2]["new_blob"]) == (ACTIVE_VERSION, cbc["plaintext"])


# ---------------------------------------------------------------------------
# Startup checks
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("aws_kms_mode", "edition")
@pytest.mark.parametrize(
    "legacy_secret", ["", "short", "0123456789abcdef0123456789abcdef"]
)
def test_startup_check_accepts_the_production_settings_without_calling_aws(
    legacy_secret: str,
    aws_calls: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With or without ENCRYPTION_KEY_SECRET. A secret too short for upstream's
    keyring is still accepted: in this mode it is only a legacy read key."""
    _set_legacy_secret(monkeypatch, legacy_secret)
    try:
        validate_encryption_configuration()
    finally:
        ee_encryption.get_keyring.cache_clear()
    assert aws_calls == []


@pytest.mark.usefixtures("aws_kms_mode", "edition")
def test_readiness_check_loads_every_key_version(
    aws_calls: list[str],
) -> None:
    ensure_secret_encryption_ready()
    assert aws_calls == [
        "ssm:/onyx/test/encrypted_dek/v7",
        "kms",
        "ssm:/onyx/test/encrypted_dek/v1",
        "kms",
        "ssm:/onyx/test/encrypted_dek/v2",
        "kms",
    ]


@pytest.mark.usefixtures("aws_kms_mode", "edition")
def test_startup_check_rejects_an_unknown_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for module in (encryption, ee_encryption):
        monkeypatch.setattr(module, "SECRET_ENCRYPTION_MODE", "aws_kms")
    with pytest.raises(RuntimeError, match="Invalid SECRET_ENCRYPTION_MODE"):
        validate_encryption_configuration()


@pytest.mark.usefixtures("aws_kms_mode", "edition")
def test_startup_check_rejects_a_missing_dek_parameter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(encryption, "AWS_ENCRYPTED_DEK_PARAM", "")
    with pytest.raises(RuntimeError, match="AWS_ENCRYPTED_DEK_PARAM must be set"):
        validate_encryption_configuration()


@pytest.mark.usefixtures("aws_kms_mode", "edition")
def test_startup_check_rejects_old_versions_without_a_version_placeholder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(encryption, "AWS_ENCRYPTED_DEK_PARAM", "/onyx/test/dek")
    with pytest.raises(RuntimeError, match="placeholder"):
        validate_encryption_configuration()


@pytest.mark.usefixtures("disabled_mode")
def test_startup_check_rejects_required_encryption_with_disabled_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(encryption, "SECRET_ENCRYPTION_REQUIRED", True)
    with pytest.raises(RuntimeError, match="Secret encryption is required"):
        validate_encryption_configuration()


@pytest.mark.usefixtures("aws_kms_mode")
def test_celery_startup_stops_the_process_on_unusable_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from onyx.background.celery.apps import app_base

    app_base.validate_encryption_configuration_or_exit()

    monkeypatch.setattr(encryption, "SECRET_ENCRYPTION_MODE", "aws_kms")
    with pytest.raises(SystemExit):
        app_base.validate_encryption_configuration_or_exit()

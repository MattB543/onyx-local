"""Regression tests locking in the encryption-aware cache guard on load().

Secrets must never reach the cache backend (Redis), which is not encrypted at
rest. Since upstream dropped the ``encrypt=`` flag on ``store()``, that
invariant is upheld in two places:

1. Here, by the ``load()`` fallback guard: rows that still carry a legacy
   ``encrypted_value`` (written before the flag removal) are decrypted for the
   caller but never mirrored into the cache — any stale cached entry is evicted.
2. Structurally, in ``onyx/db/encrypted_kv_store.py``, which is the new home for
   instance secrets and has no cache path at all. See
   ``test_encrypted_kv_no_cache.py`` for the test that locks that down.

These are pure unit tests: the cache backend is mocked, the DB session is
mocked, and the ``KVStore`` ORM model is patched out so the test does not
depend on real AWS KMS / Fernet encryption or a live database.
"""

from contextlib import contextmanager
from typing import Any, Iterator
from unittest.mock import MagicMock

import pytest

from onyx.key_value_store.store import REDIS_KEY_PREFIX, PgRedisKVStore


@contextmanager
def _yield_session(session: MagicMock) -> Iterator[MagicMock]:
    yield session


class _FakeKVStore:
    """Lightweight stand-in for the ``KVStore`` ORM model.

    The real model wraps ``encrypted_value`` in an ``EncryptedJson`` column
    whose SQLAlchemy ``set`` event triggers actual encryption (KMS/Fernet)
    and rejects non-dict values. The store-level cache guard under test does
    not care about any of that, so we replace the model with a plain object
    to keep the test hermetic.
    """

    def __init__(self, **kwargs: Any) -> None:
        self.key = kwargs.get("key")
        self.value = kwargs.get("value")
        self.encrypted_value = kwargs.get("encrypted_value")


@pytest.fixture
def patched_store(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[PgRedisKVStore, MagicMock, MagicMock]]:
    """Build a PgRedisKVStore with a mocked cache, mocked DB session, and a
    patched-out KVStore model. Returns (store, cache, db_session)."""
    cache = MagicMock()
    db_session = MagicMock()
    # No existing row by default -> exercises the INSERT branch in store().
    db_session.query.return_value.filter_by.return_value.first.return_value = None

    monkeypatch.setattr(
        "onyx.key_value_store.store.get_session_with_current_tenant",
        lambda: _yield_session(db_session),
    )
    # The row operations live in onyx/db/kv_store.py (upstream #17936).
    monkeypatch.setattr(
        "onyx.db.kv_store.KVStore",
        _FakeKVStore,
    )

    store = PgRedisKVStore(cache=cache)
    yield store, cache, db_session


def test_store_plain_value_is_cached(
    patched_store: tuple[PgRedisKVStore, MagicMock, MagicMock],
) -> None:
    """Non-secret values stored through the plain KV store ARE cached, proving
    the load()-path guard below isn't trivially passing by never caching."""
    store, cache, _ = patched_store

    store.store("feature-flag", {"enabled": True})

    cache.set.assert_called_once()
    cached_key = cache.set.call_args.args[0]
    assert cached_key == REDIS_KEY_PREFIX + "feature-flag"
    cache.delete.assert_not_called()


def test_load_encrypted_value_never_calls_cache_set(
    patched_store: tuple[PgRedisKVStore, MagicMock, MagicMock],
) -> None:
    """Loading an encrypted value must return the decrypted plaintext WITHOUT
    ever caching it; it should evict any stale cache entry instead."""
    store, cache, db_session = patched_store
    cache.get.return_value = None  # force a DB read

    sensitive = MagicMock()
    sensitive.get_value.return_value = {"secret": "swordfish"}
    db_obj = _FakeKVStore(key="api-token", value=None, encrypted_value=sensitive)
    db_session.query.return_value.filter_by.return_value.first.return_value = db_obj

    value = store.load("api-token")

    assert value == {"secret": "swordfish"}
    # Decryption must apply_mask=False (internal backend use).
    sensitive.get_value.assert_called_once_with(apply_mask=False)
    cache.set.assert_not_called()
    cache.delete.assert_called_once_with(REDIS_KEY_PREFIX + "api-token")


def test_load_plain_value_is_cached(
    patched_store: tuple[PgRedisKVStore, MagicMock, MagicMock],
) -> None:
    """Loading a non-encrypted value DOES populate the cache, confirming the
    guard is specific to the encrypted path."""
    store, cache, db_session = patched_store
    cache.get.return_value = None  # force a DB read

    db_obj = _FakeKVStore(
        key="feature-flag", value={"enabled": True}, encrypted_value=None
    )
    db_session.query.return_value.filter_by.return_value.first.return_value = db_obj

    value = store.load("feature-flag")

    assert value == {"enabled": True}
    cache.set.assert_called_once()
    cached_key = cache.set.call_args.args[0]
    assert cached_key == REDIS_KEY_PREFIX + "feature-flag"
    cache.delete.assert_not_called()

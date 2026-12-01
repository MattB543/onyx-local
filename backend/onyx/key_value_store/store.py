import json
from typing import cast

# no-direct-redis: allow the one-time cleanup below scans Redis keys
from redis.client import Redis

from onyx.cache.interface import CacheBackend
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.kv_store import (
    add_kv_store_row__no_commit,
    delete_kv_store_row__no_commit,
    fetch_kv_store_row,
)
from onyx.key_value_store.interface import KeyValueStore, KvKeyNotFoundError
from onyx.utils.logger import setup_logger
from onyx.utils.special_types import JSON_ro

logger = setup_logger()


REDIS_KEY_PREFIX = "onyx_kv_store:"
KV_REDIS_KEY_EXPIRATION = 60 * 60 * 24  # 1 Day
KV_REDIS_LEGACY_CLEANUP_MARKER_KEY = "onyx_kv_store_cleanup_v2_done"
_REDIS_DELETE_BATCH_SIZE = 256


def cleanup_legacy_kv_store_redis_cache(redis_client: Redis | None = None) -> None:
    """Remove pre-upgrade KV Redis entries that may contain plaintext for
    encrypted values.  This runs at startup and marks completion in Redis to
    avoid repeated scans.

    The scan is inherently Redis-specific (uses ``scan_iter``), so this
    function accepts a ``Redis`` client directly rather than going through
    the ``CacheBackend`` abstraction.
    """
    if redis_client is None:
        # no-direct-redis: allow the scan below is Redis-specific
        from onyx.redis.redis_pool import get_redis_client

        # no-direct-redis: allow the scan below is Redis-specific
        redis_client = get_redis_client()

    try:
        if redis_client.get(KV_REDIS_LEGACY_CLEANUP_MARKER_KEY):
            return
    except Exception as e:
        logger.error("Failed to read KV Redis cleanup marker: %s", str(e))
        return

    deleted_count = 0
    keys_to_delete: list[bytes | str] = []
    try:
        for redis_key in redis_client.scan_iter(match=f"{REDIS_KEY_PREFIX}*"):
            if not isinstance(redis_key, (bytes, str)):
                continue
            keys_to_delete.append(redis_key)
            if len(keys_to_delete) >= _REDIS_DELETE_BATCH_SIZE:
                deleted_count += redis_client.delete(*keys_to_delete)
                keys_to_delete = []

        if keys_to_delete:
            deleted_count += redis_client.delete(*keys_to_delete)

        redis_client.set(KV_REDIS_LEGACY_CLEANUP_MARKER_KEY, "1")
        logger.notice(  # type: ignore[attr-defined]
            "Completed legacy KV Redis cleanup; deleted %s key(s).",
            deleted_count,
        )
    except Exception as e:
        logger.error("Failed to clean up legacy KV Redis cache: %s", str(e))


class PgRedisKVStore(KeyValueStore):
    def __init__(self, cache: CacheBackend | None = None) -> None:
        self._cache = cache

    def _get_cache(self) -> CacheBackend:
        if self._cache is None:
            from onyx.cache.factory import get_cache_backend

            self._cache = get_cache_backend()
        return self._cache

    def store(self, key: str, val: JSON_ro) -> None:
        # Not encrypted in Cache backend (typically Redis)
        try:
            self._get_cache().set(
                REDIS_KEY_PREFIX + key, json.dumps(val), ex=KV_REDIS_KEY_EXPIRATION
            )
        except Exception as e:
            # Fallback gracefully to Postgres if Cache backend fails
            logger.error(
                "Failed to set value in Cache backend for key '%s': %s", key, str(e)
            )

        with get_session_with_current_tenant() as db_session:
            obj = fetch_kv_store_row(db_session, key)
            if obj:
                obj.value = val
                # Clear any ciphertext written by the pre-flag-removal code path.
                obj.encrypted_value = None
            else:
                delete_kv_store_row__no_commit(db_session, key)  # just in case
                add_kv_store_row__no_commit(db_session, key, val)
            db_session.commit()

    def load(self, key: str, refresh_cache: bool = False) -> JSON_ro:
        if not refresh_cache:
            try:
                cached = self._get_cache().get(REDIS_KEY_PREFIX + key)
                if cached is not None:
                    return json.loads(cached.decode("utf-8"))
            except Exception as e:
                logger.error(
                    "Failed to get value from cache for key '%s': %s", key, str(e)
                )

        with get_session_with_current_tenant() as db_session:
            obj = fetch_kv_store_row(db_session, key)
            if not obj:
                raise KvKeyNotFoundError

            if obj.value is not None:
                value = obj.value
                should_cache = True
            elif obj.encrypted_value is not None:
                # Unwrap SensitiveValue - this is internal backend use
                value = obj.encrypted_value.get_value(apply_mask=False)
                should_cache = False
            else:
                value = None
                should_cache = True

            if should_cache:
                try:
                    self._get_cache().set(
                        REDIS_KEY_PREFIX + key,
                        json.dumps(value),
                        ex=KV_REDIS_KEY_EXPIRATION,
                    )
                except Exception as e:
                    logger.error(
                        "Failed to set value in cache for key '%s': %s", key, e
                    )
            else:
                try:
                    self._get_cache().delete(REDIS_KEY_PREFIX + key)
                except Exception as e:
                    logger.error(
                        "Failed to delete cache value for encrypted key '%s': %s", key, e
                    )

            return cast(JSON_ro, value)

    def delete(self, key: str) -> None:
        try:
            self._get_cache().delete(REDIS_KEY_PREFIX + key)
        except Exception as e:
            logger.error(
                "Failed to delete value from cache for key '%s': %s", key, str(e)
            )

        with get_session_with_current_tenant() as db_session:
            result = delete_kv_store_row__no_commit(db_session, key)
            if result == 0:
                raise KvKeyNotFoundError
            db_session.commit()

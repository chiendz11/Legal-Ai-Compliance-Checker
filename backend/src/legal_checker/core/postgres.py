"""Shared PostgreSQL connection pooling. Queries belong to module repositories."""

import atexit
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

_POOLS: dict[tuple[int, str], ConnectionPool] = {}
_POOL_LOCK = threading.Lock()


def _pool_enabled() -> bool:
    return os.getenv("DB_POOL_ENABLED", "on").strip().lower() in {"1", "true", "yes", "on"}


def _pool_settings() -> tuple[int, int, float]:
    min_size = max(0, int(os.getenv("DB_POOL_MIN_SIZE", "0")))
    max_size = max(1, int(os.getenv("DB_POOL_MAX_SIZE", "10")))
    if min_size > max_size:
        min_size = max_size
    timeout = max(1.0, float(os.getenv("DB_POOL_TIMEOUT_SECONDS", "10")))
    return min_size, max_size, timeout


def _get_pool(database_url: str) -> ConnectionPool:
    pid = os.getpid()
    key = (pid, database_url)
    with _POOL_LOCK:
        stale_keys = [existing_key for existing_key in _POOLS if existing_key[0] != pid]
        for stale_key in stale_keys:
            _POOLS.pop(stale_key, None)
        pool = _POOLS.get(key)
        if pool is None or pool.closed:
            min_size, max_size, timeout = _pool_settings()
            pool = ConnectionPool(
                database_url,
                min_size=min_size,
                max_size=max_size,
                timeout=timeout,
                kwargs={
                    "row_factory": dict_row,
                    "connect_timeout": 10,
                    "options": "-c timezone=UTC",
                },
                open=True,
            )
            _POOLS[key] = pool
        return pool


def close_all_pools() -> None:
    """Close open connection pools in this process cleanly on shutdown or test teardown."""
    with _POOL_LOCK:
        pools = list(_POOLS.values())
        _POOLS.clear()
    for pool in pools:
        if not pool.closed:
            pool.close()


atexit.register(close_all_pools)


@contextmanager
def connect_postgres(database_url: str) -> Iterator[psycopg.Connection]:
    """Borrow a pooled connection (or open a direct one when DB_POOL_ENABLED=off)."""
    if not _pool_enabled():
        with psycopg.connect(database_url, row_factory=dict_row, connect_timeout=10) as connection:
            connection.execute("SET TIME ZONE 'UTC'")
            yield connection
        return

    pool = _get_pool(database_url)
    with pool.connection() as connection:
        try:
            yield connection
            if (
                not connection.closed
                and connection.info.transaction_status != TransactionStatus.IDLE
            ):
                connection.commit()
        except BaseException:
            if (
                not connection.closed
                and connection.info.transaction_status != TransactionStatus.IDLE
            ):
                connection.rollback()
            raise

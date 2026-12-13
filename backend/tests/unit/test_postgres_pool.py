"""Unit tests for psycopg_pool integration in legal_checker.core.postgres."""

import os
from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest
from legal_checker.core import postgres
from psycopg.pq import TransactionStatus


def test_connect_postgres_reuses_pool_per_pid_and_commits_or_rolls_back(monkeypatch):
    created = []
    postgres.close_all_pools()

    class FakeConn:
        def __init__(self, tx_status=TransactionStatus.INTRANS):
            self.closed = False
            self.info = MagicMock(transaction_status=tx_status)
            self.commits = 0
            self.rollbacks = 0

        def commit(self):
            self.commits += 1
            self.info.transaction_status = TransactionStatus.IDLE

        def rollback(self):
            self.rollbacks += 1
            self.info.transaction_status = TransactionStatus.IDLE

    class FakePool:
        def __init__(self, dsn, **kwargs):
            self.dsn = dsn
            self.kwargs = kwargs
            self.closed = False
            self.conns = []
            created.append(self)

        @contextmanager
        def connection(self):
            conn = FakeConn()
            self.conns.append(conn)
            yield conn

        def close(self):
            self.closed = True

    monkeypatch.setattr(postgres, "ConnectionPool", FakePool)
    monkeypatch.setenv("DB_POOL_ENABLED", "on")
    monkeypatch.setenv("DB_POOL_MIN_SIZE", "1")
    monkeypatch.setenv("DB_POOL_MAX_SIZE", "6")

    try:
        with postgres.connect_postgres("postgresql://u:p@localhost/db") as c1:
            assert c1.commits == 0
        assert c1.commits == 1
        assert c1.rollbacks == 0

        with postgres.connect_postgres("postgresql://u:p@localhost/db") as c2:
            assert len(created) == 1
            assert created[0].kwargs["kwargs"]["options"] == "-c timezone=UTC"
        assert c2.commits == 1

        with pytest.raises(RuntimeError, match="boom"):
            with postgres.connect_postgres("postgresql://u:p@localhost/db") as c3:
                raise RuntimeError("boom")
        assert c3.commits == 0
        assert c3.rollbacks == 1

        # Simulate forked child PID: drop parent pool handle without closing parent sockets.
        monkeypatch.setattr(os, "getpid", lambda: 999999)
        with postgres.connect_postgres("postgresql://u:p@localhost/db"):
            pass
        assert len(created) == 2
        assert created[0].closed is False
    finally:
        postgres.close_all_pools()
        assert created[1].closed is True


def test_connect_postgres_falls_back_to_direct_when_pool_disabled(monkeypatch):
    postgres.close_all_pools()
    direct_conn = MagicMock()
    direct_cm = MagicMock()
    direct_cm.__enter__.return_value = direct_conn
    direct_cm.__exit__.return_value = False
    direct_mock = MagicMock(return_value=direct_cm)
    pool_mock = MagicMock()

    monkeypatch.setenv("DB_POOL_ENABLED", "off")
    monkeypatch.setattr(postgres.psycopg, "connect", direct_mock)
    monkeypatch.setattr(postgres, "ConnectionPool", pool_mock)

    with postgres.connect_postgres("postgresql://u:p@localhost/db") as conn:
        assert conn is direct_conn
    pool_mock.assert_not_called()
    direct_conn.execute.assert_called_once_with("SET TIME ZONE 'UTC'")

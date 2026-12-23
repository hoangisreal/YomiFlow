"""``transaction()`` on errors: the caller sees the real one and nothing stays open."""

import sqlite3
from pathlib import Path

import pytest

from yomiflow.infra.store.db import connect, transaction


def test_transaction_reports_the_real_error_when_sqlite_already_rolled_back(
    tmp_path: Path,
) -> None:
    conn = connect(tmp_path / "s.db")
    with pytest.raises(sqlite3.OperationalError, match="disk is full"), transaction(conn):
        conn.execute("ROLLBACK")  # what SQLite does by itself on a full disk
        raise sqlite3.OperationalError("database or disk is full")
    assert not conn.in_transaction
    conn.close()


def test_a_commit_that_fails_leaves_no_open_transaction(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    conn.execute("CREATE TABLE p (id INTEGER PRIMARY KEY)")
    conn.execute("CREATE TABLE c (p INTEGER REFERENCES p(id) DEFERRABLE INITIALLY DEFERRED)")
    with pytest.raises(sqlite3.IntegrityError), transaction(conn):
        conn.execute("INSERT INTO c VALUES (7)")  # refused at COMMIT, which stays open
    assert not conn.in_transaction  # or every later write would join it and never be saved
    conn.close()

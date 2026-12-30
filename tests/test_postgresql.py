"""Role creation and removal against a real PostgreSQL.

TEST_DATABASE_URL must be a superuser URL for a throwaway server.
"""

import os
import secrets
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from psycopg import errors

from credopsai import postgresql
from credopsai.catalog import Database
from credopsai.database import NotReady, UsernameTaken

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL is not set")


@pytest.fixture
def db(monkeypatch):
    """A broker with only the rights bootstrap_postgresql.sql gives it, and two group roles."""
    tag = secrets.token_hex(4)
    broker, ro, rw = f"broker_{tag}", f"ro_{tag}", f"rw_{tag}"
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute(f"CREATE ROLE {broker} LOGIN CREATEROLE PASSWORD 'test'")
        admin.execute(f"GRANT pg_signal_backend TO {broker}")
        admin.execute(f"CREATE ROLE {ro} NOLOGIN")
        admin.execute(f"CREATE ROLE {rw} NOLOGIN")
        admin.execute(f"CREATE TABLE t_{tag} (id int)")
        admin.execute(f"GRANT SELECT ON t_{tag} TO {ro}")
        admin.execute(f"GRANT {ro} TO {broker} WITH ADMIN OPTION")

    @contextmanager
    def connect(_db):
        with psycopg.connect(URL, user=broker, password="test", autocommit=True) as conn:
            yield conn

    monkeypatch.setattr(postgresql, "_connect", connect)
    with psycopg.connect(URL) as conn:
        name = conn.info.dbname
    yield Database(
        tag, "", "aurora-postgresql", "h", 5432, name, "r", {"read_only": ro, "read_write": rw}, "active"
    )
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute(f"DROP TABLE t_{tag}")
        admin.execute(f"DROP OWNED BY {broker}")
        for role in (broker, ro, rw):
            admin.execute(f"DROP ROLE {role}")


def test_preflight(db):
    postgresql.preflight(db, db.roles["read_only"], "new_user")
    with pytest.raises(NotReady, match="can't grant"):
        postgresql.preflight(db, db.roles["read_write"], "new_user")  # exists, but not granted to the broker
    with pytest.raises(NotReady, match="missing"):
        postgresql.preflight(db, "no_such_role", "new_user")


def test_login_works_is_limited_and_is_removed_with_its_sessions(db):
    role, grant_id = f"dana_{db.name}", "0123456789abcdef"
    expires = datetime.now(UTC) + timedelta(hours=1)
    password = postgresql.create_role(db, role, db.roles["read_only"], grant_id, expires)
    with pytest.raises(UsernameTaken):
        postgresql.preflight(db, db.roles["read_only"], role)

    session = psycopg.connect(URL, user=role, password=password, autocommit=True)
    session.execute(f"SELECT * FROM t_{db.name}")
    with pytest.raises(errors.InsufficientPrivilege):
        session.execute(f"INSERT INTO t_{db.name} VALUES (1)")
    session.execute("CREATE TEMP TABLE scratch (id int)")  # must not block removal

    postgresql.remove_role(db, role, "another-grant")  # not ours: must leave it alone
    session.execute("SELECT 1")

    postgresql.remove_role(db, role, grant_id)
    time.sleep(0.1)
    with pytest.raises(psycopg.OperationalError):
        session.execute("SELECT 1")
    with psycopg.connect(URL) as admin:
        assert not admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
    postgresql.remove_role(db, role, grant_id)  # repeating is harmless


def test_existing_accounts_are_never_removed(db):
    """A username that matches an account CredOPSAi didn't create must be left alone."""
    existing = db.roles["read_only"]
    with pytest.raises(errors.DuplicateObject):
        postgresql.create_role(db, existing, db.roles["read_only"], "0123456789abcdef", datetime.now(UTC))
    postgresql.remove_role(db, existing, "0123456789abcdef")
    postgresql.preflight(db, existing, "new_user")  # the group role is still there

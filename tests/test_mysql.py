"""User creation and removal against a real MySQL 8.0 server.

TEST_MYSQL must be host:port:root-password for a throwaway server.
"""

import os
import secrets
import time
from contextlib import contextmanager
from datetime import UTC, datetime

import pymysql
import pytest

from credopsai import mysql
from credopsai.catalog import Database
from credopsai.database import NotReady, UsernameTaken

TARGET = os.environ.get("TEST_MYSQL")
pytestmark = pytest.mark.skipif(not TARGET, reason="TEST_MYSQL is not set")
GRANT_ID = "0123456789abcdef"


def connect(user, password, **options):
    host, port, _ = TARGET.split(":", 2)
    tls = {"ssl": {"check_hostname": False, "verify_mode": "none"}}
    return pymysql.connect(
        host=host, port=int(port), user=user, password=password, autocommit=True, **tls, **options
    )


@contextmanager
def root():
    conn = connect("root", TARGET.split(":", 2)[2])
    with conn.cursor() as cursor:
        yield cursor
    conn.close()


@pytest.fixture
def db(monkeypatch):
    """A broker with only the rights bootstrap_mysql.sql gives it, and two roles."""
    tag = secrets.token_hex(4)
    broker, schema, ro, rw = f"broker_{tag}", f"s_{tag}", f"ro_{tag}", f"rw_{tag}"
    with root() as admin:
        for statement in (
            f"CREATE DATABASE {schema}",
            f"CREATE TABLE {schema}.t (id int)",
            f"CREATE USER {broker} IDENTIFIED BY 'test'",
            f"GRANT CREATE USER, PROCESS, CONNECTION_ADMIN ON *.* TO {broker}",
            f"GRANT SELECT (user, host, user_attributes) ON mysql.user TO {broker}",
            f"CREATE ROLE {ro}, {rw}",
            f"GRANT SELECT ON {schema}.* TO {ro}",
            f"GRANT {ro} TO {broker} WITH ADMIN OPTION",
        ):
            admin.execute(statement)

    @contextmanager
    def as_broker(_db):
        conn = connect(broker, "test")
        with conn.cursor() as cursor:
            yield cursor
        conn.close()

    monkeypatch.setattr(mysql, "_connect", as_broker)
    roles = {"read_only": ro, "read_write": rw}
    yield Database(tag, "", "aurora-mysql", "h", 3306, schema, "r", roles, "active")
    with root() as admin:
        admin.execute(f"DROP DATABASE {schema}")
        admin.execute(f"DROP USER {broker}")
        admin.execute(f"DROP ROLE {ro}, {rw}")


def test_preflight(db):
    ro = db.roles["read_only"]
    mysql.preflight(db, ro, "new_user")
    with pytest.raises(NotReady, match="can't grant"):
        mysql.preflight(db, db.roles["read_write"], "new_user")  # exists, but not the broker's
    with pytest.raises(UsernameTaken):
        mysql.preflight(db, ro, "root")
    with pytest.raises(NotReady, match="schema"):
        mysql.preflight(Database(**{**vars(db), "dbname": "nope"}), ro, "new_user")


def test_login_works_is_limited_and_is_removed_with_its_sessions(db):
    user = f"dana_{db.name}"
    password = mysql.create_role(db, user, db.roles["read_only"], GRANT_ID, datetime.now(UTC))
    with pytest.raises(UsernameTaken):
        mysql.preflight(db, db.roles["read_only"], user)

    session = connect(user, password, database=db.dbname)
    cursor = session.cursor()
    cursor.execute("SELECT * FROM t")
    with pytest.raises(pymysql.err.OperationalError, match="INSERT command denied"):
        cursor.execute("INSERT INTO t VALUES (1)")

    mysql.remove_role(db, user, "another-grant")  # not ours: must leave it alone
    cursor.execute("SELECT 1")

    mysql.remove_role(db, user, GRANT_ID)
    time.sleep(0.1)
    with pytest.raises(pymysql.MySQLError):
        cursor.execute("SELECT 1")
    with pytest.raises(pymysql.err.OperationalError, match="Access denied"):
        connect(user, password)
    mysql.remove_role(db, user, GRANT_ID)  # repeating is harmless


def test_existing_accounts_are_never_removed(db):
    with root() as admin:
        admin.execute(f"CREATE USER app_{db.name} IDENTIFIED BY 'app'")
    with pytest.raises(pymysql.err.OperationalError):
        mysql.create_role(db, f"app_{db.name}", db.roles["read_only"], GRANT_ID, datetime.now(UTC))
    mysql.remove_role(db, f"app_{db.name}", GRANT_ID)
    connect(f"app_{db.name}", "app").close()
    with root() as admin:
        admin.execute(f"DROP USER app_{db.name}")

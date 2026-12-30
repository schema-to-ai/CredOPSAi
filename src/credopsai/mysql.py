"""Temporary users on Aurora MySQL version 3 (MySQL 8.0).

MySQL has no equivalent of PostgreSQL's VALID UNTIL, so the sweeper alone enforces expiry.
"""

import secrets
import time
from contextlib import contextmanager
from datetime import datetime

import pymysql

from .catalog import Database
from .database import BROKER, CA_BUNDLE, NotReady, UsernameTaken, iam_token, marker

DriverError = pymysql.MySQLError


@contextmanager
def _connect(db: Database):
    conn = pymysql.connect(
        host=db.host,
        port=db.port,
        user=BROKER,
        password=iam_token(db),
        ssl_ca=CA_BUNDLE,
        ssl_verify_cert=True,
        ssl_verify_identity=True,
        connect_timeout=8,
        read_timeout=15,
        autocommit=True,
    )
    try:
        with conn.cursor() as cursor:
            yield cursor
    finally:
        conn.close()


def _one(cursor, query: str, args: tuple = ()):
    cursor.execute(query, args)
    return cursor.fetchone()


def preflight(db: Database, group: str, role: str) -> None:
    with _connect(db) as cursor:
        cursor.execute("SET ROLE ALL")  # the broker sees a schema only through its roles
        try:
            cursor.connection.select_db(db.dbname)
        except pymysql.MySQLError as error:
            raise NotReady(f"schema {db.dbname} is missing or not visible to the broker") from error
        if _one(cursor, "SELECT @@innodb_read_only")[0]:
            raise NotReady("the endpoint is a reader; register the writer endpoint")
        can_grant = _one(
            cursor,
            "SELECT 1 FROM information_schema.applicable_roles WHERE role_name = %s AND is_grantable = 'YES'",
            (group,),
        )
        if not can_grant:
            raise NotReady(f"role {group} is missing, or the broker can't grant it")
        if _one(cursor, "SELECT 1 FROM mysql.user WHERE user = %s", (role,)):
            raise UsernameTaken(role)


def create_role(db: Database, role: str, group: str, grant_id: str, expires_at: datetime) -> str:
    """Create the user and return its password.

    The grant ID is stored on the user by the same statement that creates it. Users choose
    their own usernames, so this is what proves later that a user is ours to remove.
    """
    password = secrets.token_urlsafe(32)
    with _connect(db) as cursor:
        # MySQL masks the password in its own logs.
        cursor.execute(
            "CREATE USER %s@'%%' IDENTIFIED BY %s REQUIRE SSL WITH MAX_USER_CONNECTIONS 5 COMMENT %s",
            (role, password, marker(grant_id)),
        )
        cursor.execute("GRANT %s@'%%' TO %s@'%%'", (group, role))
        # Without this, the user would have to run SET ROLE after every login.
        cursor.execute("ALTER USER %s@'%%' DEFAULT ROLE %s@'%%'", (role, group))
    return password


def remove_role(db: Database, role: str, grant_id: str) -> None:
    """Block new logins, end open sessions, then drop the user. Safe to repeat.

    Does nothing unless the user was created for this grant. Dropping a MySQL user does
    not end its open sessions, so that has to happen first.
    """
    with _connect(db) as cursor:
        ours = _one(
            cursor,
            "SELECT 1 FROM mysql.user WHERE user = %s AND host = '%%' "
            "AND user_attributes->>'$.metadata.comment' = %s",
            (role, marker(grant_id)),
        )
        if not ours:
            return
        cursor.execute("ALTER USER %s@'%%' ACCOUNT LOCK", (role,))
        for _ in range(20):
            cursor.execute("SELECT id FROM information_schema.processlist WHERE user = %s", (role,))
            sessions = cursor.fetchall()
            if not sessions:
                break
            for (session,) in sessions:
                try:
                    cursor.execute("KILL %s", (session,))
                except pymysql.err.OperationalError as error:
                    if error.args[0] != pymysql.constants.ER.NO_SUCH_THREAD:
                        raise
            time.sleep(0.25)
        else:
            raise RuntimeError(f"sessions of {role} did not end")
        cursor.execute("DROP USER %s@'%%'", (role,))

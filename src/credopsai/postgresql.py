"""Temporary users on Aurora PostgreSQL."""

import secrets
import time
from contextlib import contextmanager
from datetime import datetime

import psycopg
from psycopg import sql

from .catalog import Database
from .database import BROKER, CA_BUNDLE, NotReady, UsernameTaken, iam_token, marker

DriverError = psycopg.Error


@contextmanager
def _connect(db: Database):
    # autocommit: each cleanup step must hold even if a later one fails.
    with psycopg.connect(
        host=db.host,
        port=db.port,
        dbname=db.dbname,
        user=BROKER,
        password=iam_token(db),
        sslmode="verify-full",
        sslrootcert=CA_BUNDLE,
        connect_timeout=8,
        autocommit=True,
    ) as conn:
        yield conn


def preflight(db: Database, group: str, role: str) -> None:
    """Prove the database is reachable and correctly set up, before creating anything."""
    with _connect(db) as conn:
        dbname, is_replica = conn.execute("SELECT current_database(), pg_is_in_recovery()").fetchone()
        if dbname != db.dbname:
            raise NotReady(f"connected to {dbname}, expected {db.dbname}")
        if is_replica:
            raise NotReady("the endpoint is a read replica; register the writer endpoint")
        can_grant = conn.execute(
            "SELECT pg_has_role(current_user, oid, 'MEMBER WITH ADMIN OPTION') "
            "FROM pg_roles WHERE rolname = %s",
            (group,),
        ).fetchone()
        if not can_grant or not can_grant[0]:
            raise NotReady(f"role {group} is missing, or the broker can't grant it")
        if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
            raise UsernameTaken(role)


def create_role(db: Database, role: str, group: str, grant_id: str, expires_at: datetime) -> str:
    """Create the login and return its password.

    The role carries its grant ID as a comment, set in the same transaction. Users choose
    their own usernames, so this is what proves later that a role is ours to remove.
    """
    password = secrets.token_urlsafe(32)
    with _connect(db) as conn:
        # Send a hash, so the password can't end up in the server's statement log.
        verifier = conn.pgconn.encrypt_password(password.encode(), role.encode(), b"scram-sha-256").decode()
        with conn.transaction():
            conn.execute(
                sql.SQL(
                    "CREATE ROLE {role} LOGIN PASSWORD {verifier} VALID UNTIL {expires} "
                    "CONNECTION LIMIT 5 IN ROLE {group}"
                ).format(
                    role=sql.Identifier(role),
                    verifier=sql.Literal(verifier),
                    expires=sql.Literal(expires_at.isoformat()),
                    group=sql.Identifier(group),
                )
            )
            conn.execute(
                sql.SQL("COMMENT ON ROLE {} IS {}").format(
                    sql.Identifier(role), sql.Literal(marker(grant_id))
                )
            )
    return password


def remove_role(db: Database, role: str, grant_id: str) -> None:
    """Block new logins, end open sessions, then drop the role. Safe to repeat.

    Does nothing unless the role was created for this grant.

    VALID UNTIL is not enough: it only stops new password logins, so a session
    that is already open would carry on past the expiry time.
    """
    with _connect(db) as conn:
        ours = conn.execute(
            "SELECT 1 FROM pg_roles WHERE rolname = %s AND shobj_description(oid, 'pg_authid') = %s",
            (role, marker(grant_id)),
        ).fetchone()
        if not ours:
            return
        conn.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(sql.Identifier(role)))
        # Wait for the sessions to go: their temporary tables would block the drop.
        for _ in range(20):
            open_sessions = conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = %s", (role,)
            ).fetchall()
            if not open_sessions:
                break
            time.sleep(0.25)
        conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))

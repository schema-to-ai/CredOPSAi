"""Create and remove temporary database users, whatever the engine.

postgresql.py and mysql.py each provide the same three functions:

preflight     prove the database is reachable and correctly set up
create_role   create the user, marked with its grant ID, and return its password
remove_role   end its sessions and drop it, but only if it carries that mark
"""

import os
from datetime import datetime
from importlib import import_module

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from .catalog import Database

BROKER = os.environ.get("BROKER_DB_USER", "credopsai_broker")
CA_BUNDLE = os.environ.get("CA_BUNDLE", "certs/global-bundle.pem")
MODULES = {"aurora-postgresql": ".postgresql", "aurora-mysql": ".mysql"}


class NotReady(Exception):
    """The database can't be reached, or isn't what the metadata says it is."""


class UsernameTaken(Exception):
    pass


def _aws_session(db: Database) -> boto3.Session:
    """Our own credentials, or for another account, ones borrowed from its connect role.

    That role's trust policy decides whether to accept us. See cross-account-role.yaml.
    """
    if not db.connect_role_arn:
        return boto3.Session()
    borrowed = boto3.client("sts").assume_role(
        RoleArn=db.connect_role_arn,
        RoleSessionName=f"credopsai-{db.name}"[:64],  # shows up in that account's CloudTrail
        DurationSeconds=900,
    )["Credentials"]
    return boto3.Session(
        aws_access_key_id=borrowed["AccessKeyId"],
        aws_secret_access_key=borrowed["SecretAccessKey"],
        aws_session_token=borrowed["SessionToken"],
    )


def iam_token(db: Database) -> str:
    """An IAM DB Auth token for the broker, valid for 15 minutes. No password is stored."""
    client = _aws_session(db).client("rds", region_name=db.region)
    return client.generate_db_auth_token(
        DBHostname=db.host, Port=db.port, DBUsername=BROKER, Region=db.region
    )


def marker(grant_id: str) -> str:
    return f"credopsai:{grant_id}"


def _engine(db: Database):
    return import_module(MODULES[db.engine], __package__)


def preflight(db: Database, group: str, role: str) -> None:
    engine = _engine(db)
    try:
        engine.preflight(db, group, role)
    except (engine.DriverError, ClientError, BotoCoreError) as error:
        raise NotReady(f"{type(error).__name__}: {error}") from error


def create_role(db: Database, role: str, group: str, grant_id: str, expires_at: datetime) -> str:
    return _engine(db).create_role(db, role, group, grant_id, expires_at)


def remove_role(db: Database, role: str, grant_id: str) -> None:
    _engine(db).remove_role(db, role, grant_id)

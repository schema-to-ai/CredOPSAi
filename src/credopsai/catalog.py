"""The metadata database: which databases exist and how to reach them.

Connection details always come from here. A user can only name a database; its
host and port are never taken from the chat.
"""

import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime

import boto3

from .models import GrantRequest

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_$-]{0,62}")
# The broker sends a login token to this host, so accept only RDS endpoints.
HOST = re.compile(r"[a-z0-9.-]+\.rds\.amazonaws\.com(\.cn)?")

# Lets a metadata record name only a role made for this purpose. IAM enforces the exact list.
CONNECT_ROLE = re.compile(r"arn:aws[a-z-]*:iam::[0-9]{12}:role/credopsai-[\w+=,.@-]{1,54}", re.ASCII)


class Invalid(Exception):
    pass


@dataclass(frozen=True)
class Database:
    name: str
    description: str
    engine: str
    host: str
    port: int
    dbname: str
    region: str
    roles: dict[str, str]  # access level -> database role
    status: str
    connect_role_arn: str | None = None  # only for a cluster in another AWS account

    @classmethod
    def from_item(cls, item: dict) -> "Database":
        """Build from a metadata record, rejecting anything malformed."""
        try:
            db = cls(
                name=item["name"],
                description=item.get("description", ""),
                engine=item["engine"],
                host=item["host"],
                port=int(item["port"]),
                dbname=item["dbname"],
                region=item["region"],
                roles=dict(item["roles"]),
                status=item["status"],
                connect_role_arn=item.get("connect_role_arn"),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise Invalid(f"metadata record is incomplete: {error!r}") from error
        checks = {
            "name": NAME.fullmatch(db.name),
            "engine": db.engine in {"aurora-postgresql", "aurora-mysql"},
            "host": HOST.fullmatch(db.host),
            "port": 1 <= db.port <= 65535,
            "dbname": IDENTIFIER.fullmatch(db.dbname),
            "roles": db.roles
            and set(db.roles) <= {"read_only", "read_write"}
            and all(IDENTIFIER.fullmatch(role) for role in db.roles.values()),
            "status": db.status in {"active", "disabled"},
            "connect_role_arn": db.connect_role_arn is None or CONNECT_ROLE.fullmatch(db.connect_role_arn),
        }
        bad = [field for field, ok in checks.items() if not ok]
        if bad:
            raise Invalid(f"metadata record has invalid {', '.join(bad)}")
        return db


def _table():
    return boto3.resource("dynamodb").Table(os.environ["DATABASES_TABLE"])


def get(name: str) -> Database:
    item = _table().get_item(Key={"name": name}, ConsistentRead=True).get("Item")
    if not item:
        raise Invalid(f"{name} is not registered.")
    return Database.from_item(item)


def validate(request: GrantRequest) -> Database:
    """Check the requested database and access level against its metadata record."""
    db = get(request.database)
    if db.status != "active":
        raise Invalid(f"{db.name} is not accepting requests.")
    if request.access not in db.roles:
        raise Invalid(f"{db.name} does not offer {request.access} access.")
    return db


def record_check(name: str, result: str) -> None:
    """Keep the latest connectivity result beside the record it describes."""
    _table().update_item(
        Key={"name": name},
        UpdateExpression="SET last_check_at = :at, last_check_result = :result",
        ConditionExpression="attribute_exists(#n)",
        ExpressionAttributeNames={"#n": "name"},
        ExpressionAttributeValues={
            ":at": datetime.now(UTC).isoformat(timespec="seconds"),
            ":result": result,
        },
    )

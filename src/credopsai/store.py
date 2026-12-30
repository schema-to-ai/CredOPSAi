"""Grant records in DynamoDB: the audit trail, and the sweeper's to-do list.

`open` exists only on grants that still need cleaning up. It is the key of the
`open-by-expiry` index, so removing it takes the grant off the sweeper's list
while the record itself stays for audit.
"""

import os
from datetime import UTC, datetime

import boto3
from boto3.dynamodb.conditions import Key


def _table():
    return boto3.resource("dynamodb").Table(os.environ["GRANTS_TABLE"])


def _now() -> int:
    return int(datetime.now(UTC).timestamp())


def begin(grant: dict) -> None:
    _table().put_item(
        Item={**grant, "open": "yes", "status": "pending", "created_at": _now()},
        ConditionExpression="attribute_not_exists(grant_id)",
    )


def _set(grant_id: str, status: str, extra: str = "", values: dict | None = None) -> None:
    _table().update_item(
        Key={"grant_id": grant_id},
        UpdateExpression=f"SET #s = :s, updated_at = :now{extra}",
        ExpressionAttributeNames={"#s": "status", **({"#o": "open"} if "#o" in extra else {})},
        ExpressionAttributeValues={":s": status, ":now": _now(), **(values or {})},
    )


def mark_active(grant_id: str) -> None:
    _set(grant_id, "active")


def mark_failed(grant_id: str) -> None:
    """Expire it now, so the next sweep removes anything half-created."""
    _set(grant_id, "failed", ", expires_at = :now")


def mark_removed(grant_id: str) -> None:
    _set(grant_id, "removed", " REMOVE #o")


def expired() -> list[dict]:
    query = {
        "IndexName": "open-by-expiry",
        "KeyConditionExpression": Key("open").eq("yes") & Key("expires_at").lte(_now()),
    }
    items: list[dict] = []
    while True:
        page = _table().query(**query)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            return items
        query["ExclusiveStartKey"] = page["LastEvaluatedKey"]

import base64
import json

import boto3
import pytest
from moto import mock_aws

from credopsai import policy

RULES = {
    "rules": [
        {
            "groups": ["developers"],
            "databases": ["orders-dev"],
            "access": ["read_only"],
            "hours": 8,
        }
    ]
}
RECORD = {
    "name": "orders-dev",
    "description": "Orders",
    "engine": "aurora-postgresql",
    "host": "orders.cluster-x.us-west-2.rds.amazonaws.com",
    "port": 5432,
    "dbname": "orders",
    "region": "us-west-2",
    "status": "active",
    "roles": {"read_only": "orders_ro", "read_write": "orders_rw"},
}


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    for name, value in {
        "AWS_ACCESS_KEY_ID": "test",
        "AWS_SECRET_ACCESS_KEY": "test",
        "AWS_REGION": "us-west-2",
        "AWS_DEFAULT_REGION": "us-west-2",
        "ALLOWED_GROUPS": "credopsai-users",
        "GRANTS_TABLE": "grants",
        "DATABASES_TABLE": "databases",
        "HANDOFF_BUCKET": "handoff-test",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(policy, "load", lambda: policy.Policy(RULES))


@pytest.fixture
def aws():
    with mock_aws():
        dynamo = boto3.resource("dynamodb")
        databases = dynamo.create_table(
            TableName="databases",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": "name", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "name", "KeyType": "HASH"}],
        )
        databases.put_item(Item=RECORD)
        grants = dynamo.create_table(
            TableName="grants",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": "grant_id", "AttributeType": "S"},
                {"AttributeName": "open", "AttributeType": "S"},
                {"AttributeName": "expires_at", "AttributeType": "N"},
            ],
            KeySchema=[{"AttributeName": "grant_id", "KeyType": "HASH"}],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "open-by-expiry",
                    "KeySchema": [
                        {"AttributeName": "open", "KeyType": "HASH"},
                        {"AttributeName": "expires_at", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
        )
        boto3.client("s3").create_bucket(
            Bucket="handoff-test", CreateBucketConfiguration={"LocationConstraint": "us-west-2"}
        )
        yield {"databases": databases, "grants": grants}


@pytest.fixture
def request_as():
    """Build an API Gateway event for a user with these groups."""

    def build(body, groups=("credopsai-users", "developers"), authorized=True, **claims):
        payload = {"email": "Dana@example.com", "groups": list(groups), **claims}
        encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
        return {
            "requestContext": {"authorizer": {"jwt": {"claims": {}}} if authorized else {}},
            "headers": {"authorization": f"Bearer header.{encoded}.signature"},
            "body": json.dumps(body),
        }

    return build

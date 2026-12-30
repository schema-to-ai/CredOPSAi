"""Security gates in front of the chatbot and the login-creating Lambda."""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import boto3
import pytest
from botocore.exceptions import ClientError

from credopsai import catalog, database, delivery, handlers, intent
from credopsai.models import GrantRequest, Intent

from .conftest import RECORD

GOOD = {"database": "orders-dev", "username": "dana_ro", "access": "read_only"}


@pytest.fixture
def calls(monkeypatch):
    """Replace the database and the model, recording what reaches them."""
    seen = []
    monkeypatch.setattr(database, "preflight", lambda *a: seen.append("preflight"))
    monkeypatch.setattr(database, "create_role", lambda *a: seen.append("create") or "s3cret-pw")
    monkeypatch.setattr(database, "remove_role", lambda db, role, _id: seen.append(("remove", role)))

    def parse(messages, options):
        seen.append(("model", options))
        return Intent(ready=True, reply="ok", **GOOD)

    monkeypatch.setattr(intent, "parse", parse)
    return seen


def send(handler, event):
    response = handler(event, None)
    return response["statusCode"], json.loads(response["body"])


@pytest.mark.parametrize("handler", [handlers.chat, handlers.grant])
@pytest.mark.parametrize(
    ("overrides", "status"),
    [
        ({"authorized": False}, 401),
        ({"email": None}, 401),
        ({"email_verified": False}, 401),
        ({"groups": ()}, 403),
        ({"groups": ("developers",)}, 403),  # has database rules, but may not use the chatbot
    ],
)
def test_outsiders_reach_nothing(aws, calls, request_as, handler, overrides, status):
    body = {"messages": ["hi"], **GOOD}
    assert send(handler, request_as(body, **overrides))[0] == status
    assert calls == []


def test_nobody_gets_in_when_no_group_is_configured(aws, calls, request_as, monkeypatch):
    monkeypatch.delenv("ALLOWED_GROUPS")
    assert send(handlers.chat, request_as({"messages": ["hi"]}))[0] == 403
    assert calls == []


def test_chat_shows_the_model_only_permitted_databases(aws, calls, request_as):
    aws["databases"].put_item(Item={**RECORD, "name": "payroll-prod"})
    status, body = send(handlers.chat, request_as({"messages": ["orders please"]}))
    assert status == 200
    assert body["proposal"] == GOOD
    assert body["set_by_policy"] == {"engine": "aurora-postgresql", "port": 5432, "hours": 8}
    assert [(o["database"], o["access"]) for o in calls[0][1]] == [("orders-dev", "read_only")]
    assert "create" not in calls


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"access": "read_write"}, 403),
        ({"database": "payroll-prod"}, 403),
        ({"access": "superuser"}, 400),
        ({"username": ""}, 400),
        ({"username": "Dana"}, 400),
        ({"username": "x; DROP ROLE y"}, 400),
        ({"username": "dana_ro\n"}, 400),
        ({"username": "rds_superuser"}, 400),
        ({"username": "mysql_admin"}, 400),
        ({"port": 5433}, 400),
        ({"hours": 500}, 400),
        ({"host": "evil.example.com"}, 400),
    ],
)
def test_bad_grants_never_touch_a_database(aws, calls, request_as, change, status):
    assert send(handlers.grant, request_as({**GOOD, **change}))[0] == status
    assert calls == []


@pytest.mark.parametrize(
    "change",
    [
        {"status": "disabled"},
        {"engine": "sqlite"},
        {"host": "evil.example.com"},
        {"host": "x.rds.amazonaws.com.evil.example"},
        {"port": 70000},
        {"dbname": "orders host=evil"},
        {"roles": {}},
        {"connect_role_arn": "arn:aws:iam::222222222222:role/Admin"},
    ],
)
def test_bad_metadata_is_rejected(aws, calls, request_as, change):
    aws["databases"].put_item(Item={**RECORD, **change})
    assert send(handlers.grant, request_as(GOOD))[0] == 422
    assert calls == []


def test_taken_username_creates_nothing(aws, calls, request_as, monkeypatch):
    def taken(*_):
        raise database.UsernameTaken

    monkeypatch.setattr(database, "preflight", taken)
    assert send(handlers.grant, request_as(GOOD))[0] == 409
    assert calls == []
    assert aws["grants"].scan()["Count"] == 0


@pytest.mark.parametrize("error", ["down", "replica"])
def test_nothing_is_created_when_connectivity_fails(aws, calls, request_as, monkeypatch, error):
    def fail(*_):
        raise database.NotReady(error)

    monkeypatch.setattr(database, "preflight", fail)
    assert send(handlers.grant, request_as(GOOD))[0] == 503
    assert calls == []
    assert aws["grants"].scan()["Count"] == 0
    record = aws["databases"].get_item(Key={"name": "orders-dev"})["Item"]
    assert record["last_check_result"].startswith("failed")


def test_grant_returns_a_one_minute_link_and_never_the_password(aws, calls, request_as, caplog):
    status, body = send(handlers.grant, request_as(GOOD))
    assert status == 201
    assert calls == ["preflight", "create"]
    url = urlparse(body["download_url"])
    assert url.hostname == "handoff-test.s3.us-west-2.amazonaws.com"
    query = parse_qs(url.query)
    assert query["X-Amz-Expires"] == ["60"]
    assert query["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
    stored = boto3.client("s3").get_object(Bucket="handoff-test", Key=url.path.lstrip("/"))
    assert json.load(stored["Body"])["password"] == "s3cret-pw"

    grant = aws["grants"].scan()["Items"][0]
    assert (grant["email"], grant["status"]) == ("dana@example.com", "active")
    for place in (json.dumps(body), str(grant), caplog.text):
        assert "s3cret-pw" not in place
    assert "X-Amz-Signature" not in caplog.text


def test_half_finished_grant_is_swept(aws, calls, request_as, monkeypatch):
    def fail(*_):
        raise RuntimeError("s3 down")

    monkeypatch.setattr(delivery, "store", fail)
    assert send(handlers.grant, request_as(GOOD))[0] == 502
    handlers.sweep({}, None)
    grant = aws["grants"].scan()["Items"][0]
    assert calls[-1] == ("remove", grant["role"])
    assert grant["status"] == "removed" and "open" not in grant


def test_purge_deletes_only_expired_objects(aws, monkeypatch):
    db = catalog.get("orders-dev")
    delivery.store("a" * 16, db, "role", "pw", datetime.now(UTC))
    assert delivery.purge() == 0
    monkeypatch.setattr(delivery, "KEEP", timedelta(seconds=-5))
    assert delivery.purge() == 1


@pytest.mark.parametrize("engine", ["aurora-postgresql", "aurora-mysql"])
def test_driver_errors_become_not_ready(aws, monkeypatch, engine):
    db = catalog.Database.from_item({**RECORD, "engine": engine})
    module = database._engine(db)

    def down(_db):
        raise module.DriverError("connection refused")

    monkeypatch.setattr(module, "_connect", down)
    with pytest.raises(database.NotReady, match="refused"):
        database.preflight(db, "orders_ro", "dana_ro")


REMOTE_ROLE = "arn:aws:iam::222222222222:role/credopsai-connect"


def signer(token):
    """The access key that signed an IAM DB Auth token."""
    query = parse_qs(urlparse(f"https://{token}").query)
    assert query["Action"] == ["connect"]
    assert query["DBUser"] == ["credopsai_broker"]
    assert query["X-Amz-Expires"] == ["900"]
    return query["X-Amz-Credential"][0].split("/")[0]


def test_iam_token_uses_own_credentials_in_the_same_account(aws):
    assert signer(database.iam_token(catalog.get("orders-dev"))) == os.environ["AWS_ACCESS_KEY_ID"]


def test_iam_token_uses_the_connect_role_in_another_account(aws):
    aws["databases"].put_item(Item={**RECORD, "connect_role_arn": REMOTE_ROLE})
    key = signer(database.iam_token(catalog.get("orders-dev")))
    assert key.startswith("ASIA")  # temporary credentials from sts:AssumeRole


def test_untrusted_by_the_other_account_creates_nothing(aws, request_as, monkeypatch):
    def refused(_db):
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "AssumeRole")

    monkeypatch.setattr(database, "_aws_session", refused)
    assert send(handlers.grant, request_as(GOOD))[0] == 503
    assert aws["grants"].scan()["Count"] == 0


def test_published_schema_and_prompt_match_the_code():
    root = Path(__file__).resolve().parent.parent
    schema = json.loads((root / "docs/grant-request.schema.json").read_text())
    assert schema == GrantRequest.model_json_schema()
    assert intent.SYSTEM in (root / "README.md").read_text()


def test_router(aws, calls, request_as):
    def through_api(route, body, **extra):
        return handlers.main({**request_as(body), "routeKey": route, **extra}, None)["statusCode"]

    assert through_api("POST /chat", {"messages": ["hi"]}) == 200
    assert "create" not in calls
    assert through_api("POST /grants", GOOD) == 201
    assert "create" in calls
    assert through_api("POST /other", GOOD) == 404
    # A web request can't pass itself off as the schedule.
    assert through_api("POST /other", GOOD, source="aws.events") == 404
    assert handlers.main({"source": "aws.events"}, None) is None
    with pytest.raises(ValueError, match="unexpected"):
        handlers.main({}, None)

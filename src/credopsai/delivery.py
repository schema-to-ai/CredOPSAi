"""Hand credentials over through an encrypted S3 object and a one-minute link.

Anyone holding the link can use it until it expires, so it goes only into the HTTPS
response to the user who asked. Never log it.
"""

import json
import os
from datetime import UTC, datetime, timedelta

import boto3
from botocore.config import Config

from .catalog import Database

PREFIX = "handoff/"
URL_SECONDS = 60
KEEP = timedelta(minutes=2)


def _s3():
    # Regional endpoint and Signature V4: both are needed for links to KMS-encrypted objects.
    region = os.environ["AWS_REGION"]
    return boto3.client(
        "s3",
        region_name=region,
        endpoint_url=f"https://s3.{region}.amazonaws.com",
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )


def store(grant_id: str, db: Database, role: str, password: str, expires_at: datetime) -> str:
    """Write the login to S3 and return its key. The bucket encrypts it with a KMS key."""
    key = f"{PREFIX}{grant_id}.json"
    _s3().put_object(
        Bucket=os.environ["HANDOFF_BUCKET"],
        Key=key,
        Body=json.dumps(
            {
                "engine": db.engine,
                "host": db.host,
                "port": db.port,
                "dbname": db.dbname,
                "username": role,
                "password": password,
                "tls": "required",
                "expires_at": expires_at.isoformat(),
            },
            indent=2,
        ).encode(),
        ContentType="application/json",
        ContentDisposition=f'attachment; filename="credopsai-{db.name}.json"',
        CacheControl="no-store",
    )
    return key


def link(key: str) -> str:
    return _s3().generate_presigned_url(
        "get_object",
        Params={"Bucket": os.environ["HANDOFF_BUCKET"], "Key": key},
        ExpiresIn=URL_SECONDS,
    )


def purge() -> int:
    """Delete every object whose link must have expired. Returns how many."""
    client, bucket = _s3(), os.environ["HANDOFF_BUCKET"]
    cutoff = datetime.now(UTC) - KEEP
    count = 0
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=PREFIX):
        for item in page.get("Contents", []):
            if item["LastModified"] < cutoff:
                client.delete_object(Bucket=bucket, Key=item["Key"])
                count += 1
    return count

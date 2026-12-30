#!/usr/bin/env python3
"""Load databases into the metadata table.

DATABASES_TABLE=<DatabasesTableName output> python3 scripts/register_db.py metadata/databases.yaml
"""

import os
import sys
from pathlib import Path

import boto3
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from credopsai.catalog import Database


def main() -> None:
    items = yaml.safe_load(Path(sys.argv[1]).read_text())
    for item in items:
        Database.from_item(item)  # reject the whole file if any record is malformed
    table = boto3.resource("dynamodb").Table(os.environ["DATABASES_TABLE"])
    for item in items:
        table.put_item(Item=item)
        print(f"registered {item['name']}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main()

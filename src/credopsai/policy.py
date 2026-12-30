"""The access decision. Plain code reading a plain file; no model involved."""

from functools import lru_cache
from pathlib import Path

import yaml

from .identity import User
from .models import GrantRequest


class Denied(Exception):
    pass


class Policy:
    def __init__(self, doc: dict):
        self.rules = doc["rules"]

    def permitted(self, user: User) -> dict[tuple[str, str], float]:
        """Every (database, access) this user may request, and how many hours it lasts."""
        result: dict[tuple[str, str], float] = {}
        for rule in self.rules:
            if user.groups.isdisjoint(rule["groups"]):
                continue
            for database in rule["databases"]:
                for access in rule["access"]:
                    key = (database, access)
                    result[key] = max(result.get(key, 0), float(rule["hours"]))
        return result

    def authorize(self, user: User, request: GrantRequest) -> float:
        """Return how many hours the login lasts, or raise Denied."""
        hours = self.permitted(user).get((request.database, request.access))
        # Same message whether or not the database exists.
        if hours is None:
            raise Denied(f"You are not allowed {request.access} access to {request.database}.")
        return hours


@lru_cache(maxsize=1)
def load() -> Policy:
    return Policy(yaml.safe_load(Path(__file__).with_name("policy.yaml").read_text()))

"""Who is calling, and whether they may use CredOPSAi at all.

API Gateway has already verified the ID token's signature, issuer, audience and expiry.
"""

import base64
import json
import os
from dataclasses import dataclass


class NotAuthenticated(Exception):
    pass


class NotAllowed(Exception):
    pass


@dataclass(frozen=True)
class User:
    email: str
    groups: frozenset[str]


def from_event(event: dict) -> User:
    """Return the caller, or raise. Both endpoints call this before anything else."""
    # Only trust the token if the JWT authorizer ran on this request.
    context = event.get("requestContext", {})
    if not context.get("authorizer", {}).get("jwt"):
        raise NotAuthenticated("no verified token on this request")

    # The authorizer flattens list claims into one string, which makes group names
    # containing spaces ambiguous. Read the same, already verified, token instead.
    token = event["headers"]["authorization"].split()[-1]
    payload = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))

    email = claims.get("email")
    if not email or str(claims.get("email_verified", "true")).lower() == "false":
        raise NotAuthenticated("the token needs a verified email claim")

    groups = claims.get(os.environ.get("GROUPS_CLAIM", "groups")) or []
    if isinstance(groups, str):
        groups = [groups]
    user = User(email=email.lower(), groups=frozenset(groups))

    # If ALLOWED_GROUPS is missing or empty, nobody gets in.
    allowed = {g.strip() for g in os.environ.get("ALLOWED_GROUPS", "").split(",")} - {""}
    if user.groups.isdisjoint(allowed):
        raise NotAllowed(f"{user.email} is not in a group that may use CredOPSAi")
    return user

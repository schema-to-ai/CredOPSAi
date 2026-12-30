"""The Lambda function. main() routes each event to one of three handlers.

chat    asks the model to extract the inputs; changes nothing
grant   creates logins; never calls the model
sweep   removes whatever has expired
"""

import base64
import json
import logging
import secrets
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError

from . import catalog, database, delivery, identity, intent, policy, store
from .models import USERNAME_RULE, GrantRequest

log = logging.getLogger()
log.setLevel(logging.INFO)


def _reply(status: int, **body) -> dict:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json", "cache-control": "no-store"},
        "body": json.dumps(body),
    }


def _body(event: dict):
    raw = event.get("body") or "{}"
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw)
    return json.loads(raw)


def _gated(handler):
    """Let the handler run only for an authenticated member of an allowed group."""

    def wrapper(event, _context):
        try:
            user = identity.from_event(event)
        except identity.NotAuthenticated as error:
            return _reply(401, error=str(error))
        except identity.NotAllowed as error:
            log.warning("blocked: %s", error)
            return _reply(403, error="You don't have access to CredOPSAi.")
        return handler(user, event)

    return wrapper


def _options(permitted: dict[tuple[str, str], float]) -> list[dict]:
    """What to show the model: permitted, registered and active databases only."""
    options = []
    for name, access in sorted(permitted):
        try:
            db = catalog.get(name)
        except catalog.Invalid as error:
            log.error("policy names %s, but: %s", name, error)
            continue
        if db.status == "active" and access in db.roles:
            options.append({"database": name, "description": db.description, "access": access})
    return options


@_gated
def chat(user, event):
    """POST /chat {"messages": ["..."]} -> a question, or a proposal to confirm."""
    try:
        messages = _body(event)["messages"]
    except (ValueError, KeyError, TypeError):
        messages = None
    if (
        not isinstance(messages, list)
        or not 1 <= len(messages) <= 20
        or not all(isinstance(m, str) and m.strip() and len(m) <= 2000 for m in messages)
    ):
        return _reply(400, error="messages must be 1-20 non-empty strings of up to 2000 characters")

    rules = policy.load()
    options = _options(rules.permitted(user))
    if not options:
        return _reply(403, error="No database is available to your groups.")

    try:
        parsed = intent.parse(messages, options)
    except intent.IntentUnavailable as error:
        log.exception("intent parsing failed")
        return _reply(503, error=str(error))

    if not parsed.ready:
        return _reply(200, reply=parsed.reply)

    # Check now, so the user isn't asked to confirm something that would be refused.
    try:
        proposal = GrantRequest(**parsed.model_dump(include=set(GrantRequest.model_fields)))
        hours = rules.authorize(user, proposal)
        db = catalog.validate(proposal)
    except ValidationError:
        return _reply(200, reply=f"I need a database, a username ({USERNAME_RULE}), and read or write.")
    except (policy.Denied, catalog.Invalid) as error:
        return _reply(200, reply=str(error))
    return _reply(
        200,
        reply=parsed.reply,
        proposal=proposal.model_dump(),
        set_by_policy={"engine": db.engine, "port": db.port, "hours": hours},
    )


@_gated
def grant(user, event):
    """POST /grants {database, username, access} -> a one-minute link."""
    # Everything is checked again here: a caller can skip /chat entirely.
    try:
        request = GrantRequest.model_validate(_body(event))
    except ValueError:  # covers bad JSON and pydantic's ValidationError
        return _reply(400, error=f"Send only database, username ({USERNAME_RULE}) and access.")
    try:
        hours = policy.load().authorize(user, request)
        db = catalog.validate(request)
    except policy.Denied as error:
        log.warning("denied %s: %s", user.email, error)
        return _reply(403, error=str(error))
    except catalog.Invalid as error:
        log.warning("invalid request from %s: %s", user.email, error)
        return _reply(422, error=str(error))

    group = db.roles[request.access]
    try:
        database.preflight(db, group, request.username)
    except database.UsernameTaken:
        return _reply(409, error=f"{request.username} already exists. Choose another username.")
    except database.NotReady as error:
        log.error("preflight failed for %s: %s", db.name, error)
        catalog.record_check(db.name, "failed")
        return _reply(503, error=f"{db.name} is not reachable or not set up. Nothing was created.")
    catalog.record_check(db.name, "ok")

    grant_id = secrets.token_hex(8)
    expires_at = datetime.now(UTC) + timedelta(hours=hours)

    # Record first: if anything below dies, the sweeper still knows to clean up.
    store.begin(
        {
            "grant_id": grant_id,
            "email": user.email,
            "database": db.name,
            "access": request.access,
            "role": request.username,
            "expires_at": int(expires_at.timestamp()),
        }
    )
    try:
        password = database.create_role(db, request.username, group, grant_id, expires_at)
        key = delivery.store(grant_id, db, request.username, password, expires_at)
        url = delivery.link(key)
        store.mark_active(grant_id)
    except Exception:
        log.exception("grant %s failed", grant_id)
        store.mark_failed(grant_id)
        return _reply(502, error=f"Could not create the login. Reference: {grant_id}")

    return _reply(
        201,
        grant_id=grant_id,
        username=request.username,
        expires_at=expires_at.isoformat(),
        download_url=url,
        download_seconds=delivery.URL_SECONDS,
    )


def sweep(_event, _context):
    """Runs on a schedule. One failure must not block the rest."""
    failed = []
    try:
        delivery.purge()
    except Exception:
        log.exception("could not purge handoff objects")
        failed.append("handoff objects")
    for item in store.expired():
        try:
            database.remove_role(catalog.get(item["database"]), item["role"], item["grant_id"])
            store.mark_removed(item["grant_id"])
            log.info("removed %s from %s", item["role"], item["database"])
        except Exception:
            log.exception("could not remove %s from %s", item["role"], item["database"])
            failed.append(item["grant_id"])
    if failed:
        # Surfaces in the Lambda error metric. They stay listed and are retried.
        raise RuntimeError(f"{len(failed)} items still need removing: {failed}")


ROUTES = {"POST /chat": chat, "POST /grants": grant}


def main(event, context):
    """Entry point. API Gateway sets routeKey; the schedule sets source."""
    if "routeKey" in event:
        handler = ROUTES.get(event["routeKey"])
        return handler(event, context) if handler else _reply(404, error="Not found.")
    if event.get("source") == "aws.events":
        return sweep(event, context)
    raise ValueError("unexpected event")

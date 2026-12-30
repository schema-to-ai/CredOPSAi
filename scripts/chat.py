#!/usr/bin/env python3
"""A small terminal chat for CredOPSAi. Standard library only.

export CREDOPSAI_API_URL=https://....execute-api.us-west-2.amazonaws.com
export CREDOPSAI_TOKEN=<OIDC ID token>
"""

import json
import os
import urllib.error
import urllib.request


def post(path: str, body: dict) -> dict:
    api = os.environ["CREDOPSAI_API_URL"].rstrip("/")
    if not api.startswith("https://"):
        raise SystemExit("CREDOPSAI_API_URL must start with https://")
    request = urllib.request.Request(
        api + path,
        data=json.dumps(body).encode(),
        headers={
            "authorization": f"Bearer {os.environ['CREDOPSAI_TOKEN']}",
            "content-type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=35) as response:  # nosec B310
            return json.load(response)
    except urllib.error.HTTPError as error:
        text = error.read().decode()
        try:
            detail = json.loads(text)
            return {"error": detail.get("error") or detail.get("message") or text}
        except ValueError:
            return {"error": f"HTTP {error.code}: {text}"}


def main() -> None:
    print("Which database, what username, and read or write? (Ctrl-C to quit)")
    messages: list[str] = []
    while True:
        text = input("> ").strip()
        if not text:
            continue
        messages.append(text)
        answer = post("/chat", {"messages": messages})
        print(answer.get("error") or answer["reply"])

        proposal = answer.get("proposal")
        if not proposal:
            continue
        for key, value in {**proposal, **answer["set_by_policy"]}.items():
            print(f"  {key:<9} {value}")
        if input("Create this login? [y/N] ").strip().lower() != "y":
            print("Not created. Tell me what to change.")
            continue

        result = post("/grants", proposal)
        if "error" in result:
            print(result["error"])
            continue
        print(f"Created {result['username']}, valid until {result['expires_at']}.")
        print(f"Download it within {result['download_seconds']} seconds, and don't share the link:")
        print(result["download_url"])
        messages.clear()


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print()

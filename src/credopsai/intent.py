"""Turn plain language into a proposal, using Claude on Amazon Bedrock."""

import json
import os
from functools import lru_cache
from pathlib import Path

import anthropic
from pydantic import ValidationError

from .models import Intent

SYSTEM = Path(__file__).with_name("system_prompt.txt").read_text().strip()


class IntentUnavailable(Exception):
    pass


class IntentRefused(IntentUnavailable):
    """The model declined to answer, as opposed to the call failing."""


@lru_cache(maxsize=1)
def _client() -> anthropic.AnthropicBedrock:
    # API Gateway gives up after 30 seconds, so fail before it does.
    return anthropic.AnthropicBedrock(timeout=25.0, max_retries=0)


def parse(messages: list[str], options: list[dict]) -> Intent:
    """`options` is what this user may request; the model is shown nothing else."""
    try:
        response = _client().messages.parse(
            model=os.environ["MODEL_ID"],
            max_tokens=4000,
            system=f"{SYSTEM}\n\nPermitted for this user:\n{json.dumps(options, indent=2)}",
            messages=[{"role": "user", "content": [{"type": "text", "text": m} for m in messages]}],
            output_config={"effort": "low"},
            output_format=Intent,
        )
    except ValidationError as error:
        raise IntentUnavailable("The model's answer was incomplete. Please try again.") from error
    except anthropic.RateLimitError as error:
        raise IntentUnavailable("The model is busy. Please try again shortly.") from error
    except anthropic.APIStatusError as error:
        raise IntentUnavailable(f"The model call failed ({error.status_code}).") from error
    except anthropic.APIConnectionError as error:
        raise IntentUnavailable("Could not reach the model. Please try again.") from error

    if response.stop_reason == "refusal":
        raise IntentRefused("I can't help with that request.")
    if response.stop_reason != "end_turn" or response.parsed_output is None:
        raise IntentUnavailable("I couldn't process that. Please rephrase it.")
    return response.parsed_output

"""Models from Anthropic, OpenAI and Google."""

import os
from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from loop_server.config import PLAN, Settings
from loop_server.plan import ClaudePlan

# The packages would only complain at the first message, or not say which key is missing.
KEYS = {
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
    "google_genai": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
}

# Seconds for one call. The longest reply that we allow must fit, as the answer comes in one piece.
# The clients would wait 10 minutes, or forever.
SECONDS = 300

# Each client makes one try. The agent tries again by itself, so that the log shows it: see
# guard.py. For Google the number counts tries, and for the others tries after the first.
OPTIONS: dict[str, dict[str, Any]] = {
    "anthropic": {"max_retries": 0, "timeout": SECONDS},
    "openai": {
        "max_retries": 0,
        "timeout": SECONDS,
        "use_responses_api": True,
        # Do not store conversations at OpenAI.
        "store": False,
        # The tier our prices are for, whatever the OpenAI project has as its default.
        "service_tier": "default",
    },
    "google_genai": {"max_retries": 1, "timeout": SECONDS},
}


def make_model(settings: Settings) -> BaseChatModel:
    provider, _, name = settings.model.partition(":")
    if provider == PLAN:
        if not settings.claude_person or not settings.claude_relay_key.get_secret_value():
            raise ValueError(
                f"LOOP_MODEL is {settings.model}, which needs LOOP_CLAUDE_PERSON and "
                "LOOP_CLAUDE_RELAY_KEY to be set."
            )
        return ClaudePlan(
            model=name,
            url=settings.claude_relay_url,
            key=settings.claude_relay_key,
            max_tokens=settings.max_output_tokens,
        )
    keys = KEYS.get(provider)
    if keys and not any(os.environ.get(key) for key in keys):
        raise ValueError(f"LOOP_MODEL is {settings.model}, which needs {keys[0]} to be set.")
    return init_chat_model(
        settings.model, max_tokens=settings.max_output_tokens, **OPTIONS.get(provider, {})
    )

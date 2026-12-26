"""Models from Anthropic, OpenAI and Google."""

import os
from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from loop_server.config import Settings

# The packages would only complain at the first message, or not say which key is missing.
KEYS = {
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
    "google_genai": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
}

# Each client makes one try. The agent tries again by itself, so that the log shows it: see
# guard.py. For Google the number counts tries, and for the others tries after the first.
OPTIONS: dict[str, dict[str, Any]] = {
    "anthropic": {"max_retries": 0},
    "openai": {
        "max_retries": 0,
        "use_responses_api": True,
        # Do not store conversations at OpenAI.
        "store": False,
        # The tier our prices are for, whatever the OpenAI project has as its default.
        "service_tier": "default",
    },
    "google_genai": {
        "max_retries": 1,
        # Seconds for one call, which is then tried again. Google's client waits forever by
        # default. The longest reply we allow must fit.
        "timeout": 300,
    },
}


def make_model(settings: Settings) -> BaseChatModel:
    provider = settings.model.partition(":")[0]
    keys = KEYS.get(provider)
    if keys and not any(os.environ.get(key) for key in keys):
        raise ValueError(f"LOOP_MODEL is {settings.model}, which needs {keys[0]} to be set.")
    return init_chat_model(
        settings.model, max_tokens=settings.max_output_tokens, **OPTIONS.get(provider, {})
    )

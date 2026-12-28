"""Models from Anthropic, OpenAI and Google."""

import os
from collections.abc import Callable
from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from loop_server.config import KNOWN_PRICES, PLAN, Settings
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
                f"The model {settings.model} needs LOOP_CLAUDE_PERSON and "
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
        raise ValueError(f"The model {settings.model} needs {keys[0]} to be set.")
    return init_chat_model(
        settings.model, max_tokens=settings.max_output_tokens, **OPTIONS.get(provider, {})
    )


class Models:
    """The models that this server can use, besides the one in the settings."""

    def __init__(
        self, settings: Settings, make: Callable[[Settings], BaseChatModel] = make_model
    ) -> None:
        self.settings = settings
        self.make = make
        self.made: dict[str, BaseChatModel] = {}

    def settings_for(self, name: str) -> Settings:
        return self.settings.model_copy(update={"model": name})

    def get(self, name: str) -> BaseChatModel:
        """Raises ValueError or ImportError if it is not set up here."""
        if name not in self.made:
            settings = self.settings_for(name)
            settings.price()
            self.made[name] = self.make(settings)
        return self.made[name]

    def problem(self, name: str) -> str | None:
        """Why it cannot be used, or None."""
        try:
            self.get(name)
        except (ValueError, ImportError) as error:
            return str(error)
        return None

    def usable(self) -> list[str]:
        plan = [
            name.replace("anthropic:", f"{PLAN}:", 1)
            for name in KNOWN_PRICES
            if name.startswith("anthropic:")
        ]
        names = [self.settings.model, *plan, *KNOWN_PRICES, *self.settings.prices]
        return [name for name in dict.fromkeys(names) if self.problem(name) is None]

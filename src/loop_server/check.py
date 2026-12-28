"""Tries out the settings: are they complete, and do the services accept the keys?"""

import os

import aiohttp
from pydantic import ValidationError
from slack_sdk.errors import SlackApiError

from loop_server.config import (
    ApiSettings,
    GitHubSettings,
    GmailSettings,
    Settings,
    SlackSettings,
    UiSettings,
)
from loop_server.gmail import Gmail, GmailError, SignInExpired
from loop_server.loom import make_loom
from loop_server.models import KEYS, make_model
from loop_server.plan import ClaudePlan, PlanProblem, RelayAway
from loop_server.pulls import GitHub, GitHubError
from loop_server.slack import make_client

# Where each provider describes a model. Asking is free, and needs a key that works.
MODEL_URLS = {
    "anthropic": ("ANTHROPIC_BASE_URL", "https://api.anthropic.com", "/v1/models/"),
    "openai": ("OPENAI_BASE_URL", "https://api.openai.com/v1", "/models/"),
    "google_genai": (
        "GOOGLE_GEMINI_BASE_URL",
        "https://generativelanguage.googleapis.com",
        "/v1beta/models/",
    ),
}
# Answers that mean the key or the name is wrong, not that the service has a bad moment.
REFUSED = (400, 401, 403, 404)
KEY_REFUSED = 401


async def problem_with(part: str) -> str | None:
    """Why a part cannot run with the current settings, or None. Never repeats a secret."""
    try:
        if part == "worker":
            return await _worker(Settings())
        if part == "email":
            return await _email(GmailSettings())
        if part == "github":
            return await _github(GitHubSettings())
        if part == "slack":
            return await _slack(SlackSettings())
        if part == "ui":
            UiSettings()
            return None
        ApiSettings()
    except ValidationError as error:
        # Its own text would show the values.
        return "\n".join(
            f"LOOP_{'_'.join(map(str, item['loc'])).upper()}: {item['msg']}"
            for item in error.errors(include_input=False)
        )
    except (aiohttp.ClientError, TimeoutError):
        # Being offline says nothing about the settings.
        return None
    return None


async def _worker(settings: Settings) -> str | None:
    try:
        settings.price()
        model = make_model(settings)
        make_loom(settings)
    except (ValueError, ImportError) as error:
        return str(error)
    if isinstance(model, ClaudePlan):
        try:
            await model.check()
        except PlanProblem as error:
            # Signing in again is enough, and must not need a restart of the worker.
            return str(error) if error.status == KEY_REFUSED else None
        except RelayAway:
            pass  # It may start later than the worker does.
        return None
    provider, _, name = settings.model.partition(":")
    if provider not in MODEL_URLS:
        return None
    key = next(filter(None, map(os.environ.get, KEYS[provider])))
    variable, usual, path = MODEL_URLS[provider]
    headers = {
        "anthropic": {"x-api-key": key, "anthropic-version": "2023-06-01"},
        "openai": {"Authorization": f"Bearer {key}"},
        "google_genai": {"x-goog-api-key": key},
    }[provider]
    url = (os.environ.get(variable) or usual).rstrip("/") + path + name
    async with _session() as session, session.get(url, headers=headers) as response:
        if response.status in REFUSED:
            return f"{provider} refused the key or the model {name} (status {response.status})."
    return None


async def _email(settings: GmailSettings) -> str | None:
    token = settings.gmail_refresh_token.get_secret_value()
    if not token:
        return None
    async with _session() as session:
        try:
            await Gmail(session, settings, token).connect()
        except SignInExpired as error:
            return str(error)
        except GmailError as error:
            if error.status in REFUSED:
                return f"Google refused the Gmail settings (status {error.status})."
    return None


async def _github(settings: GitHubSettings) -> str | None:
    async with _session() as session:
        github = GitHub(session, settings.github_token.get_secret_value())
        for repository in settings.github_repos:
            try:
                await github.newest(repository)
            except GitHubError as error:
                if error.status in REFUSED:
                    return (
                        f"GitHub did not let LOOP_GITHUB_TOKEN read the pull requests of "
                        f"{repository} (status {error.status})."
                    )
    return None


async def _slack(settings: SlackSettings) -> str | None:
    try:
        await make_client(settings.slack_bot_token.get_secret_value()).auth_test()
    except SlackApiError as error:
        if error.response.get("error") in ("invalid_auth", "not_authed", "account_inactive"):
            return "Slack refused LOOP_SLACK_BOT_TOKEN."
    return None


def _session() -> aiohttp.ClientSession:
    return aiohttp.ClientSession(trust_env=True, timeout=aiohttp.ClientTimeout(total=20))

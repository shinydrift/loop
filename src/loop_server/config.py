"""Settings, read from LOOP_* environment variables or a .env file."""

import re
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from pydantic import BaseModel, Field, SecretStr, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from loop_server.people import as_person

# "owner/name" on GitHub. Not only dots, which would mean another place in its API.
REPOSITORY = r"(?!\.+/)[\w.-]+/(?!\.+$)[\w.-]+"
# The only ones that Google sends people back to without https.
LOCAL_HOSTS = ("127.0.0.1", "localhost")


class Price(BaseModel):
    """US dollars per million tokens."""

    input: Decimal = Field(ge=0)
    output: Decimal = Field(ge=0)
    cache_read: Decimal = Field(ge=0)
    cache_write: Decimal = Field(ge=0)
    # Above this many input tokens, the whole call costs more: twice for input, 1.5 times for
    # output, as OpenAI charges.
    long_input_from: int | None = None


# Each provider's own standard API rates, December 2026. Check them when you change the model.
KNOWN_PRICES = {
    "anthropic:claude-opus-5-6": Price(input=4, output=20, cache_read="0.20", cache_write=5),
    "anthropic:claude-sonnet-5-6": Price(input=2, output=10, cache_read="0.10", cache_write="2.50"),
    "openai:gpt-6.3-astra": Price(
        input=8, output=40, cache_read="0.40", cache_write=10, long_input_from=272_000
    ),
    "openai:gpt-6.2-sol": Price(
        input=2, output=10, cache_read="0.10", cache_write="2.50", long_input_from=272_000
    ),
    "openai:gpt-6-luna": Price(
        input="0.10", output="0.50", cache_read="0.01", cache_write="0.125", long_input_from=272_000
    ),
    # Google charges 1.25 times the input price for cache writes from 12 January 2027, but does
    # not report them. So all new input counts at that rate: 5 instead of 4, and so on.
    "google_genai:gemini-4-carbon": Price(input=5, output=20, cache_read="0.20", cache_write=5),
    "google_genai:gemini-4-neon": Price(
        input="3.75", output=15, cache_read="0.15", cache_write="3.75"
    ),
    "google_genai:gemini-4-hydrogen": Price(
        input="1.875", output="7.50", cache_read="0.075", cache_write="1.875"
    ),
    # The rates from 1 January 2027. Until then Google charges half.
    "google_genai:gemini-3.8-flash": Price(
        input="1.50", output="7.50", cache_read="0.15", cache_write="1.50"
    ),
    "google_genai:gemini-3.6-flash": Price(
        input="1.50", output="7.50", cache_read="0.15", cache_write="1.50"
    ),
}


# "claude_plan:claude-opus-5-6" is that model through somebody's own Claude plan. See plan.py.
PLAN = "claude_plan"


def web_address(value: str) -> str:
    """One that Google sends people back to."""
    parts = urlsplit(value)
    local = parts.scheme == "http" and parts.hostname in LOCAL_HOSTS
    if not parts.hostname or not (local or parts.scheme == "https"):
        raise ValueError("Use an https:// address, or http://127.0.0.1 with a port.")
    return value.rstrip("/")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LOOP_", env_file=".env", extra="ignore")

    database_url: str
    # Any "provider:model" that LangChain's init_chat_model accepts.
    model: str = "anthropic:claude-opus-5-6"
    # Longest single model reply. Also limits how far one call can pass a spend cap.
    max_output_tokens: int = Field(default=16_000, ge=1)

    # A run that has spent this much, or any run once the day has, makes no more model calls.
    max_run_usd: Decimal = Field(default=Decimal(1), gt=0)
    max_day_usd: Decimal = Field(default=Decimal(10), gt=0)
    # Parts of the daily limit, so that nobody can use up all of it: what strangers start by sending
    # email or opening pull requests, and what one person starts.
    max_outside_day_usd: Decimal = Field(default=Decimal(5), gt=0)
    max_person_day_usd: Decimal = Field(default=Decimal(5), gt=0)
    # What rereading one person's conversations may cost in a night. 0 turns that off.
    max_dream_usd: Decimal = Field(default=Decimal("0.50"), ge=0)
    # What reading the answers of one agent for its goals may cost in a week. 0 turns that off.
    max_goal_usd: Decimal = Field(default=Decimal("0.50"), ge=0)
    # Prices for models missing from KNOWN_PRICES, as JSON keyed by "provider:model".
    prices: dict[str, Price] = {}

    # A question that nobody answered for this long counts as a no. Longer than a weekend.
    approval_hours: float = Field(default=72, gt=0)
    # Conversations, emails and tool results are deleted this many days after the last message. 0
    # keeps them forever. Not shorter than 30, as loop looks for a reply to a draft for 14 days.
    keep_days: int = Field(default=0, ge=0)

    # How long a silent worker keeps a run before another may take it over.
    lease_seconds: float = Field(default=30, gt=0)
    poll_seconds: float = Field(default=1, gt=0)
    concurrency: int = Field(default=4, ge=1)
    max_attempts: int = Field(default=5, ge=1)
    # From this size on, a conversation goes on in a new part, with a short handover. A call that
    # finds nothing in the provider's cache then costs $0.09 to $0.50, depending on the model.
    conversation_tokens: int = Field(default=50_000, ge=5_000)
    # Graph steps allowed in one attempt, so a looping agent stops.
    max_steps: int = Field(default=200, ge=1)

    # For a model that starts with "claude_plan:". The only person whom it serves, by their email
    # address in Slack, who has to be the one that is signed in to Claude Code.
    claude_person: str = ""
    # Where relay/claude_relay.py answers, as seen from the worker.
    claude_relay_url: str = "http://relay:8787"
    # What the relay asks for, so that nothing else can use the plan.
    claude_relay_key: SecretStr = SecretStr("")

    # Where the sandboxes listen, each with its own socket. Empty: agents cannot run code.
    sandbox_folder: str = ""

    # Where Loom answers, such as http://loom:8765/mcp. Empty means no business data for agents.
    loom_url: str = ""
    # Where the Loom answers that keeps what agents know. Empty means that they cannot keep any.
    knowledge_url: str = ""
    # Where the Loom answers that has the team's documents. Empty means that agents have none.
    documents_url: str = ""
    # The key that tells Loom who is asking, from "loop-server loom-key".
    loom_key_file: Path = Path("loom-key.pem")
    # The tools that agents may use, from "loop-server loom-tools".
    loom_tools: Path = Path("loom/tools.json")

    # The folder of skills that agents can share. Agents have none if it is not there.
    skills_path: Path = Path("skills")
    # The skills of the assistant itself, by name, with commas between them.
    assistant_skills: Annotated[list[str], NoDecode] = []

    # For people's own sign-ins. The key encrypts them. To change it, put the new key in front of
    # the old one, with a comma between them.
    encryption_key: SecretStr = SecretStr("")
    # From the GitHub App that people sign in to.
    github_client_id: str = ""
    # Only connect a GitHub account that has the person's own address, confirmed. The GitHub App
    # needs the account permission "Email addresses" (read-only) for this.
    github_check_email: bool = False
    # From the OAuth client in Google Cloud.
    gmail_client_id: str = ""
    gmail_client_secret: SecretStr = SecretStr("")
    # Where browsers reach "loop-server api". People come back to it from Google's sign-in.
    public_url: str = "http://127.0.0.1:8000"

    # Hosts in the server's own network that admins may connect loop to, with commas between them.
    # All other connections have to be at a public https address.
    internal_hosts: Annotated[list[str], NoDecode] = []

    @property
    def is_local(self) -> bool:
        return urlsplit(self.public_url).hostname in LOCAL_HOSTS

    @field_validator("assistant_skills", mode="before")
    @classmethod
    def split_skills(cls, value: Any) -> list[str]:
        names = value.split(",") if isinstance(value, str) else value
        return list(dict.fromkeys(name.strip() for name in names if name.strip()))

    @field_validator("internal_hosts", mode="before")
    @classmethod
    def split_hosts(cls, value: Any) -> list[str]:
        names = value.split(",") if isinstance(value, str) else value
        return [name.strip().lower() for name in names if name.strip()]

    @field_validator("keep_days")
    @classmethod
    def long_enough(cls, value: int) -> int:
        if 0 < value < 30:
            raise ValueError("Use 30 days or more, or 0 to keep everything.")
        return value

    @field_validator("public_url")
    @classmethod
    def check_url(cls, value: str) -> str:
        return web_address(value)

    @field_validator("encryption_key")
    @classmethod
    def check_key(cls, value: SecretStr) -> SecretStr:
        try:
            for part in value.get_secret_value().split(",") if value.get_secret_value() else []:
                Fernet(part.strip())
        except ValueError:
            raise ValueError("This is not a key. The README says how to make one.") from None
        return value

    @field_validator("github_client_id")
    @classmethod
    def needs_key(cls, value: str, info: ValidationInfo) -> str:
        if value and "encryption_key" in info.data and not info.data["encryption_key"]:
            raise ValueError("Set LOOP_ENCRYPTION_KEY too, to encrypt the sign-ins.")
        return value

    @field_validator("claude_person")
    @classmethod
    def check_person(cls, value: str) -> str:
        person = as_person(value) if value else ""
        if person is None:
            raise ValueError("Use the email address that the person has in Slack.")
        return person

    @property
    def uses_plan(self) -> bool:
        return self.model.startswith(f"{PLAN}:")

    def price(self) -> Price:
        # A plan costs nothing per call. Counted like the API, the caps still stop a run gone wild.
        name = self.model.replace(f"{PLAN}:", "anthropic:", 1) if self.uses_plan else self.model
        price = {**KNOWN_PRICES, **self.prices}.get(name)
        if price is None:
            raise ValueError(
                f"No price for {self.model}, so its spending cannot be capped. "
                f"Add it to LOOP_PRICES, or use one of: {', '.join(KNOWN_PRICES)}."
            )
        return price


class ApiSettings(Settings):
    # Callers send this as "Authorization: Bearer <key>".
    api_key: SecretStr = Field(min_length=16)
    # A key for each person, as "ann@example.com=<key>" with commas between them. With it they see
    # and decide only what is theirs.
    api_keys: Annotated[dict[str, SecretStr], NoDecode] = {}

    @field_validator("api_keys", mode="before")
    @classmethod
    def split_keys(cls, value: Any) -> dict[str, str]:
        if not isinstance(value, str):
            return value
        found: dict[str, str] = {}
        for entry in filter(None, (part.strip() for part in value.split(","))):
            email, _, key = entry.partition("=")
            person = as_person(email)
            if person is None or person in found or len(key) < 16:
                raise ValueError(
                    "Write each key as email=key, one per person, with at least 16 characters."
                )
            found[person] = key
        if len(set(found.values())) < len(found):
            raise ValueError("Two people have the same key.")
        return found


class SlackSettings(Settings):
    # From the Slack app: starts with "xoxb-".
    slack_bot_token: SecretStr
    # An app-level token with connections:write: starts with "xapp-".
    slack_app_token: SecretStr
    # Where summaries of new pull requests go: a channel id. Only used with GitHub.
    github_slack_channel: str = ""


class GitHubSettings(Settings):
    # For summaries set up here instead of in Slack: a fine-grained token that can only read pull
    # requests, "owner/name" with commas between several, and a channel id.
    github_token: SecretStr = SecretStr("")
    github_repos: Annotated[list[str], NoDecode] = []
    github_slack_channel: str = ""
    github_check_seconds: float = Field(default=60, gt=0)

    @field_validator("github_token")
    @classmethod
    def some_access(cls, value: SecretStr, info: ValidationInfo) -> SecretStr:
        if not value and not info.data.get("github_client_id"):
            raise ValueError("Set this, or LOOP_GITHUB_CLIENT_ID for people's own access.")
        return value

    @field_validator("github_slack_channel")
    @classmethod
    def some_channel(cls, value: str, info: ValidationInfo) -> str:
        if info.data.get("github_token") and not value:
            raise ValueError("Say where the summaries go.")
        return value

    @field_validator("github_repos", mode="before")
    @classmethod
    def split(cls, value: Any, info: ValidationInfo) -> list[str]:
        if not info.data.get("github_token"):
            return []
        names = value.split(",") if isinstance(value, str) else value
        # GitHub ignores case in names, and the database does not.
        names = list(dict.fromkeys(name.strip().lower() for name in names if name.strip()))
        if not names or not all(re.fullmatch(REPOSITORY, name) for name in names):
            raise ValueError("Write repositories as owner/name, with commas between them.")
        return names


class GmailClientSettings(BaseSettings):
    model_config = Settings.model_config

    gmail_client_id: str = Field(min_length=1)
    gmail_client_secret: SecretStr = Field(min_length=1)


class UiSettings(GmailClientSettings, Settings):
    # Where browsers reach "loop-server ui". It has the host to itself, or a port of its own.
    ui_url: str = "http://127.0.0.1:8001"

    @field_validator("ui_url")
    @classmethod
    def check_ui_url(cls, value: str) -> str:
        value = web_address(value)
        if urlsplit(value).path:
            raise ValueError("Leave out the path, as the application needs the whole address.")
        return value


class GmailSettings(GmailClientSettings, Settings):
    # Without LOOP_ENCRYPTION_KEY, "loop-server gmail-login" prints it. With it, sign-ins are kept
    # in the database and this stays empty.
    gmail_refresh_token: SecretStr = SecretStr("")
    email_check_seconds: float = 60

    @field_validator("gmail_refresh_token")
    @classmethod
    def some_sign_in(cls, value: SecretStr, info: ValidationInfo) -> SecretStr:
        if not value and not info.data.get("encryption_key"):
            raise ValueError("Set this, or LOOP_ENCRYPTION_KEY to keep sign-ins in the database.")
        return value

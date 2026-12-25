"""Settings, read from LOOP_* environment variables or a .env file."""

from decimal import Decimal

from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Price(BaseModel):
    """US dollars per million tokens."""

    input: Decimal = Field(ge=0)
    output: Decimal = Field(ge=0)
    cache_read: Decimal = Field(ge=0)
    cache_write: Decimal = Field(ge=0)


# Anthropic's own API rates, December 2026. Check them when you change the model.
KNOWN_PRICES = {
    "anthropic:claude-opus-5-6": Price(input=4, output=20, cache_read="0.20", cache_write=5),
    "anthropic:claude-sonnet-5-6": Price(input=2, output=10, cache_read="0.10", cache_write="2.50"),
}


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
    # Prices for models missing from KNOWN_PRICES, as JSON keyed by "provider:model".
    prices: dict[str, Price] = {}

    # How long a silent worker keeps a run before another may take it over.
    lease_seconds: float = Field(default=30, gt=0)
    poll_seconds: float = Field(default=1, gt=0)
    concurrency: int = Field(default=4, ge=1)
    max_attempts: int = Field(default=5, ge=1)
    # Graph steps allowed in one attempt, so a looping agent stops.
    max_steps: int = Field(default=200, ge=1)

    def price(self) -> Price:
        price = {**KNOWN_PRICES, **self.prices}.get(self.model)
        if price is None:
            raise ValueError(
                f"No price for {self.model}, so its spending cannot be capped. "
                "Add it to LOOP_PRICES."
            )
        return price


class ApiSettings(Settings):
    # Callers send this as "Authorization: Bearer <key>".
    api_key: SecretStr = Field(min_length=16)


class SlackSettings(Settings):
    # From the Slack app: starts with "xoxb-".
    slack_bot_token: SecretStr
    # An app-level token with connections:write: starts with "xapp-".
    slack_app_token: SecretStr


class GmailClientSettings(BaseSettings):
    model_config = Settings.model_config

    # From the OAuth client in Google Cloud, of the type "Desktop app".
    gmail_client_id: str = Field(min_length=1)
    gmail_client_secret: SecretStr = Field(min_length=1)


class GmailSettings(GmailClientSettings, Settings):
    # "loop-server gmail-login" prints it.
    gmail_refresh_token: SecretStr = Field(min_length=1)
    email_check_seconds: float = 60

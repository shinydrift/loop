"""Settings, read from LOOP_* environment variables or a .env file."""

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LOOP_", env_file=".env", extra="ignore")

    database_url: str
    # Any "provider:model" that LangChain's init_chat_model accepts.
    model: str = "anthropic:claude-sonnet-5-6"

    # How long a silent worker keeps a run before another may take it over.
    lease_seconds: float = Field(default=30, gt=0)
    poll_seconds: float = Field(default=1, gt=0)
    concurrency: int = Field(default=4, ge=1)
    max_attempts: int = Field(default=5, ge=1)
    # Graph steps allowed in one attempt, so a looping agent stops.
    max_steps: int = Field(default=200, ge=1)


class ApiSettings(Settings):
    # Callers send this as "Authorization: Bearer <key>".
    api_key: SecretStr = Field(min_length=16)

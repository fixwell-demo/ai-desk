from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["local", "test", "production"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        # A validation error must not print the database URL, which holds a password.
        hide_input_in_errors=True,
    )

    database_url: str = Field(validation_alias="DATABASE_URL")
    environment: Environment = Field(default="local", validation_alias="APP_ENV")
    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    anthropic_model: str = Field(default="claude-haiku-5-5", validation_alias="ANTHROPIC_MODEL")

    @field_validator("anthropic_api_key", mode="before")
    @classmethod
    def _empty_key_is_not_set(cls, value: object) -> object:
        # .env.example ships the variable with an empty value.
        return None if value == "" else value


@lru_cache
def get_settings() -> Settings:
    # Required fields come from the environment, which the type checker cannot see.
    return Settings()  # pyright: ignore[reportCallIssue]

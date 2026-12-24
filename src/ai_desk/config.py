from functools import lru_cache
from typing import Literal

from pydantic import Field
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


@lru_cache
def get_settings() -> Settings:
    # Required fields come from the environment, which the type checker cannot see.
    return Settings()  # pyright: ignore[reportCallIssue]

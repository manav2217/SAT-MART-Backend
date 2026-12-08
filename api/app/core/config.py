"""Application settings. Every value comes from an environment variable."""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: Literal["local", "test", "production"] = "local"
    app_version: str = "dev"
    log_level: str = "INFO"

    # SQLAlchemy URL, e.g. postgresql+asyncpg://user:password@host:5432/dbname
    database_url: str
    # All tables live in this schema, separate from anything else in the database.
    db_schema: str = Field(default="app", pattern=r"^[a-z_][a-z0-9_]*$")
    db_pool_size: int = 5


@lru_cache
def get_settings() -> Settings:
    # Values are read from the environment, so no arguments are passed here.
    return Settings()  # pyright: ignore[reportCallIssue]

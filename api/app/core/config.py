"""Application settings. Every value comes from an environment variable."""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: Literal["local", "test", "production"] = "local"
    app_version: str = "dev"
    log_level: str = "INFO"

    # SQLAlchemy URL, e.g. postgresql+asyncpg://user:password@host:5432/dbname
    database_url: str
    db_pool_size: int = 5

    # Login tokens are issued by the identity provider (Supabase Auth) and
    # verified here. Set AUTH_JWKS_URL for projects that sign with a key pair,
    # or AUTH_JWT_SECRET for projects that still sign with a shared secret.
    auth_jwks_url: str | None = None
    auth_jwt_secret: SecretStr | None = None
    auth_issuer: str | None = None
    auth_audience: str | None = "authenticated"


@lru_cache
def get_settings() -> Settings:
    # Values are read from the environment, so no arguments are passed here.
    return Settings()  # pyright: ignore[reportCallIssue]

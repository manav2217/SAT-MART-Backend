"""Application settings. Every value comes from an environment variable."""

from functools import lru_cache
from typing import Literal, Self

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: Literal["local", "test", "production"] = "local"
    app_version: str = "dev"
    log_level: str = "INFO"

    # SQLAlchemy URL, e.g. postgresql+asyncpg://user:password@host:5432/dbname
    database_url: str
    db_pool_size: int = 5
    # Extra connections opened under load, closed again when idle. Keep
    # instances x (pool + overflow) below what the database's pooler allows.
    db_max_overflow: int = 10

    # Login tokens are issued by the identity provider (Supabase Auth) and
    # verified here. Set AUTH_JWKS_URL for projects that sign with a key pair,
    # or AUTH_JWT_SECRET for projects that still sign with a shared secret.
    auth_jwks_url: str | None = None
    auth_jwt_secret: SecretStr | None = None
    auth_issuer: str | None = None
    auth_audience: str | None = "authenticated"

    # Where uploaded images are kept. "local" writes to MEDIA_LOCAL_DIR and the
    # API serves them at /media (development only). "supabase" uploads to a
    # public Supabase Storage bucket.
    media_backend: Literal["local", "supabase"] = "local"
    media_local_dir: str = ".media"
    # Public address that image paths are appended to. Leave unset to use the
    # default of the chosen backend.
    media_public_base_url: str | None = None
    media_bucket: str = "images"
    supabase_url: str | None = None
    supabase_service_key: SecretStr | None = None

    # Online payments (Razorpay). Leave unset and shops can only take cash.
    razorpay_key_id: str | None = None
    razorpay_key_secret: SecretStr | None = None
    # Signs the webhook Razorpay calls. Set it in Razorpay's webhook settings too.
    razorpay_webhook_secret: SecretStr | None = None

    # Push notifications: the Firebase service account, as its JSON text.
    # Unset: nothing is pushed; the dashboard's notification list still fills.
    fcm_service_account: SecretStr | None = None
    # Opened when a staff member clicks a web notification.
    dashboard_url: str | None = None

    # Web pages on these addresses may call the API from a browser, e.g.
    # "https://dashboard.example.in,https://staging.example.in". Phone apps do
    # not need this. Unset: only pages served from the API's own address.
    cors_origins: str = ""

    # Lets a scheduler call /internal/tasks/... . Unset: those endpoints do not exist.
    tasks_token: SecretStr | None = None

    @property
    def cors_origin_list(self) -> list[str]:
        return [
            origin.strip().rstrip("/") for origin in self.cors_origins.split(",") if origin.strip()
        ]

    @model_validator(mode="after")
    def _cors_origins_are_exact_addresses(self) -> Self:
        # "*" would let any website call the API with a signed-in person's token
        # if it ever got hold of one; naming the sites costs nothing.
        for origin in self.cors_origin_list:
            if "*" in origin or not origin.startswith(("https://", "http://")):
                raise ValueError(
                    f"CORS_ORIGINS: {origin!r} must be a full address such as https://example.in."
                )
        return self

    @model_validator(mode="after")
    def _production_needs_a_real_image_host(self) -> Self:
        # A container's own disk is lost on every deploy and is not shared
        # between instances, so images kept there would disappear.
        if self.environment == "production" and self.media_backend == "local":
            raise ValueError("MEDIA_BACKEND=local cannot be used when ENVIRONMENT=production.")
        return self


@lru_cache
def get_settings() -> Settings:
    # Values are read from the environment, so no arguments are passed here.
    return Settings()  # pyright: ignore[reportCallIssue]

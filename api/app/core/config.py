"""Application settings. Every value comes from an environment variable."""

import os
from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# The shared secret docker-compose and the dev-token scripts use. Public, so
# production refuses it.
DEV_JWT_SECRET = "local-development-secret-not-used-anywhere-else"  # noqa: S105
MIN_SECRET_LENGTH = 32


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

    # Sign-in codes by SMS (app/modules/sms): Supabase calls our "Send SMS" hook
    # with this secret ("v1,whsec_..."), and we send through MSG91 with this
    # auth key and DLT-registered OTP template. Unset: the hook does not exist.
    send_sms_hook_secret: SecretStr | None = None
    msg91_auth_key: SecretStr | None = None
    msg91_otp_template_id: str | None = None

    # Online payments (Razorpay). Leave unset and the shop can only take cash.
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

    # How many proxies in front of the API append the caller's address to
    # X-Forwarded-For. Cloud Run: 1 (Google's front end). 0: use the socket address.
    trusted_proxy_hops: int = Field(default=0, ge=0, le=3)

    # Who may call /internal/tasks/... (app/modules/tasks/auth.py). Production:
    # Cloud Scheduler's OIDC tokens, for this service account and audience (the
    # API's address). Otherwise a shared token. Neither: those endpoints do not exist.
    tasks_service_account: str | None = None
    tasks_audience: str | None = None
    tasks_token: SecretStr | None = None

    # Key for the one-way fingerprints of callers' addresses that limit error
    # reports. Its own secret, so no other key can be learned from them.
    fingerprint_secret: SecretStr | None = None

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
    def _cloud_run_is_production(self) -> Self:
        # Cloud Run sets these itself. A forgotten ENVIRONMENT there would skip
        # every production check below.
        if (os.environ.get("K_SERVICE") or os.environ.get("CLOUD_RUN_JOB")) and (
            self.environment != "production"
        ):
            raise ValueError("Running on Cloud Run: set ENVIRONMENT=production.")
        return self

    @model_validator(mode="after")
    def _production_login_is_safe(self) -> Self:
        # Anyone holding the token-signing secret can sign in as anyone, owners
        # included, so production refuses settings that make that easy.
        if self.environment != "production":
            return self
        if not self.auth_issuer:
            raise ValueError("ENVIRONMENT=production needs AUTH_ISSUER.")
        if not self.auth_jwks_url:
            if self.auth_jwt_secret is None:
                raise ValueError("ENVIRONMENT=production needs AUTH_JWKS_URL or AUTH_JWT_SECRET.")
            secret = self.auth_jwt_secret.get_secret_value()
            if secret == DEV_JWT_SECRET:
                raise ValueError("AUTH_JWT_SECRET is the public development secret.")
            if len(secret) < MIN_SECRET_LENGTH:
                raise ValueError(
                    f"AUTH_JWT_SECRET must be at least {MIN_SECRET_LENGTH} characters."
                )
        oidc = bool(self.tasks_service_account and self.tasks_audience)
        token = self.tasks_token.get_secret_value() if self.tasks_token else ""
        if not oidc and len(token) < MIN_SECRET_LENGTH:
            raise ValueError(
                "ENVIRONMENT=production needs TASKS_SERVICE_ACCOUNT and TASKS_AUDIENCE, "
                f"or a TASKS_TOKEN of at least {MIN_SECRET_LENGTH} characters."
            )
        fingerprint = self.fingerprint_secret.get_secret_value() if self.fingerprint_secret else ""
        if len(fingerprint) < MIN_SECRET_LENGTH:
            raise ValueError(
                "ENVIRONMENT=production needs a FINGERPRINT_SECRET of at least "
                f"{MIN_SECRET_LENGTH} characters."
            )
        return self

    @model_validator(mode="after")
    def _scheduler_oidc_is_complete(self) -> Self:
        if bool(self.tasks_service_account) != bool(self.tasks_audience):
            raise ValueError("Set both TASKS_SERVICE_ACCOUNT and TASKS_AUDIENCE, or neither.")
        if self.tasks_audience and not self.tasks_audience.startswith("https://"):
            raise ValueError("TASKS_AUDIENCE must be the API's https:// address.")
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

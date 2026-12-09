"""Production refuses to start with settings that would let anyone sign in."""

from typing import Any

import pytest
from pydantic import ValidationError

from app.core.config import DEV_JWT_SECRET, Settings

GOOD = {
    "environment": "production",
    "database_url": "postgresql+asyncpg://x/y",
    "media_backend": "supabase",
    "auth_jwks_url": "https://ref.supabase.co/auth/v1/.well-known/jwks.json",
    "auth_issuer": "https://ref.supabase.co/auth/v1",
    "tasks_token": "t" * 44,
    "fingerprint_secret": "f" * 44,
}


def settings(**changes: Any) -> Settings:
    values = {**GOOD, **changes}
    return Settings(_env_file=None, **{k: v for k, v in values.items() if v is not None})  # pyright: ignore[reportCallIssue]


@pytest.fixture(autouse=True)
def not_on_cloud_run(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "K_SERVICE",
        "CLOUD_RUN_JOB",
        "AUTH_JWT_SECRET",
        "AUTH_JWKS_URL",
        "TASKS_TOKEN",
        "TASKS_SERVICE_ACCOUNT",
        "TASKS_AUDIENCE",
        "FINGERPRINT_SECRET",
    ):
        monkeypatch.delenv(name, raising=False)


def test_a_complete_production_setup_is_accepted() -> None:
    assert settings().environment == "production"
    strong = "s" * 40
    assert settings(auth_jwks_url=None, auth_jwt_secret=strong).auth_jwt_secret is not None
    # The scheduler may sign in with Google OIDC instead of a shared token.
    oidc = settings(
        tasks_token=None,
        tasks_service_account="scheduler@p.iam.gserviceaccount.com",
        tasks_audience="https://api.example.in",
    )
    assert oidc.tasks_token is None


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"auth_issuer": None}, "AUTH_ISSUER"),
        ({"auth_jwks_url": None}, "AUTH_JWKS_URL or AUTH_JWT_SECRET"),
        ({"auth_jwks_url": None, "auth_jwt_secret": DEV_JWT_SECRET}, "development secret"),
        ({"auth_jwks_url": None, "auth_jwt_secret": "short"}, "at least 32"),
        ({"tasks_token": None}, "TASKS_TOKEN"),
        ({"tasks_token": "short"}, "TASKS_TOKEN"),
        ({"fingerprint_secret": None}, "FINGERPRINT_SECRET"),
        ({"fingerprint_secret": "t" * 44, "tasks_token": None}, "TASKS_SERVICE_ACCOUNT"),
        ({"fingerprint_secret": "short"}, "FINGERPRINT_SECRET"),
        ({"tasks_service_account": "s@p.iam.gserviceaccount.com"}, "both"),
        (
            {"tasks_service_account": "s@p.iam.gserviceaccount.com", "tasks_audience": "x"},
            "https://",
        ),
    ],
)
def test_unsafe_production_login_settings_are_refused(
    changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        settings(**changes)


def test_local_development_keeps_working_without_them() -> None:
    local = settings(
        environment="local",
        media_backend="local",
        auth_issuer=None,
        tasks_token=None,
        auth_jwks_url=None,
        auth_jwt_secret=DEV_JWT_SECRET,
    )
    assert local.environment == "local"


@pytest.mark.parametrize("variable", ["K_SERVICE", "CLOUD_RUN_JOB"])
def test_on_cloud_run_the_environment_must_be_production(
    monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.setenv(variable, "satmart-api")
    with pytest.raises(ValidationError, match="ENVIRONMENT=production"):
        settings(environment="local", media_backend="local")

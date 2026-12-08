"""The real token verifiers, with tokens signed in the test. No network."""

import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from app.modules.identity.tokens import (
    InvalidTokenError,
    JwtVerifier,
    shared_secret_verifier,
)

SECRET = "a-test-secret-that-is-long-enough-for-hs256"  # noqa: S105 - test value
ISSUER = "https://auth.example.test/auth/v1"
AUDIENCE = "authenticated"


def claims(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "sub": "user-1",
        "aud": AUDIENCE,
        "iss": ISSUER,
        "exp": int(time.time()) + 300,
        "phone": "919999999999",
        "email": "",
    }
    base.update(overrides)
    return {key: value for key, value in base.items() if value is not None}


def hs256(payload: dict[str, Any], secret: str = SECRET) -> str:
    return jwt.encode(payload, secret, algorithm="HS256")


@pytest.fixture
def verifier() -> JwtVerifier:
    return shared_secret_verifier(SECRET, ISSUER, AUDIENCE)


async def test_a_valid_token_gives_the_subject_phone_and_email(verifier: JwtVerifier) -> None:
    result = await verifier.verify(hs256(claims(email="a@example.test")))

    assert result.subject == "user-1"
    assert result.phone == "919999999999"
    assert result.email == "a@example.test"


async def test_empty_claims_become_none(verifier: JwtVerifier) -> None:
    result = await verifier.verify(hs256(claims(email="", phone=None)))

    assert result.email is None
    assert result.phone is None


@pytest.mark.parametrize(
    "payload",
    [
        claims(exp=int(time.time()) - 10),
        claims(aud="someone-else"),
        claims(iss="https://attacker.example.test"),
        claims(sub=None),
        claims(sub=""),
        claims(exp=None),
    ],
    ids=["expired", "wrong audience", "wrong issuer", "no subject", "empty subject", "no expiry"],
)
async def test_a_token_with_bad_claims_is_rejected(
    verifier: JwtVerifier, payload: dict[str, Any]
) -> None:
    with pytest.raises(InvalidTokenError):
        await verifier.verify(hs256(payload))


async def test_a_token_signed_with_another_secret_is_rejected(verifier: JwtVerifier) -> None:
    forged = hs256(claims(), secret="some-other-secret-of-sufficient-length-xx")  # noqa: S106

    with pytest.raises(InvalidTokenError):
        await verifier.verify(forged)


async def test_an_unsigned_token_is_rejected(verifier: JwtVerifier) -> None:
    unsigned = jwt.encode(claims(), key="", algorithm="none")

    with pytest.raises(InvalidTokenError):
        await verifier.verify(unsigned)


async def test_garbage_is_rejected(verifier: JwtVerifier) -> None:
    with pytest.raises(InvalidTokenError):
        await verifier.verify("not-a-token")


async def test_a_key_pair_signed_token_is_verified_with_the_public_key() -> None:
    private_key = ec.generate_private_key(ec.SECP256R1())
    public_key = private_key.public_key()

    async def key_for_token(_: str) -> Any:
        return public_key

    verifier = JwtVerifier(
        key_for_token=key_for_token, algorithms=["ES256"], issuer=ISSUER, audience=AUDIENCE
    )
    token = jwt.encode(claims(), private_key, algorithm="ES256")

    assert (await verifier.verify(token)).subject == "user-1"


async def test_a_shared_secret_token_is_rejected_by_a_key_pair_verifier() -> None:
    """Guards against the algorithm-confusion attack."""
    public_key = ec.generate_private_key(ec.SECP256R1()).public_key()

    async def key_for_token(_: str) -> Any:
        return public_key

    verifier = JwtVerifier(
        key_for_token=key_for_token, algorithms=["ES256"], issuer=ISSUER, audience=AUDIENCE
    )

    with pytest.raises(InvalidTokenError):
        await verifier.verify(hs256(claims()))

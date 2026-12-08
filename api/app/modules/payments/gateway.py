"""The payment provider (Razorpay), behind an interface so tests use a fake.

One Razorpay account serves the whole platform for now. Giving each tenant its
own account later means choosing the gateway per tenant in `get_payment_gateway`;
nothing else needs to change.
"""

import hashlib
import hmac
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

import httpx

from app.core.config import Settings, get_settings

RAZORPAY_API = "https://api.razorpay.com/v1"


class GatewayError(Exception):
    """The payment provider refused or could not be reached."""


@dataclass(frozen=True)
class GatewayOrder:
    id: str
    amount_paise: int
    currency: str


class PaymentGateway(Protocol):
    @property
    def key_id(self) -> str:
        """The public key the app gives to the provider's checkout."""
        ...

    async def create_order(
        self, *, amount_paise: int, receipt: str, notes: dict[str, str]
    ) -> GatewayOrder: ...

    def payment_signature_is_valid(
        self, *, provider_order_id: str, provider_payment_id: str, signature: str
    ) -> bool: ...

    def webhook_signature_is_valid(self, *, body: bytes, signature: str) -> bool: ...


def _hmac_hex(secret: str, message: bytes) -> str:
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def _same(expected: str, given: str) -> bool:
    # Compared as bytes: a signature with odd characters is wrong, not an error.
    return hmac.compare_digest(expected.encode(), given.encode())


class RazorpayGateway:
    def __init__(
        self,
        *,
        key_id: str,
        key_secret: str,
        webhook_secret: str | None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._key_id = key_id
        self._key_secret = key_secret
        self._webhook_secret = webhook_secret
        self._transport = transport

    @property
    def key_id(self) -> str:
        return self._key_id

    async def create_order(
        self, *, amount_paise: int, receipt: str, notes: dict[str, str]
    ) -> GatewayOrder:
        body = {"amount": amount_paise, "currency": "INR", "receipt": receipt[:40], "notes": notes}
        try:
            async with httpx.AsyncClient(
                transport=self._transport, timeout=15, auth=(self._key_id, self._key_secret)
            ) as client:
                response = await client.post(f"{RAZORPAY_API}/orders", json=body)
        except httpx.HTTPError as exc:
            raise GatewayError(f"payment provider not reachable: {type(exc).__name__}") from exc
        if response.status_code >= 300:
            raise GatewayError(f"payment provider answered {response.status_code}")
        try:
            data = response.json()
            return GatewayOrder(
                id=str(data["id"]), amount_paise=int(data["amount"]), currency=str(data["currency"])
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise GatewayError("payment provider sent an answer that could not be read") from exc

    def payment_signature_is_valid(
        self, *, provider_order_id: str, provider_payment_id: str, signature: str
    ) -> bool:
        message = f"{provider_order_id}|{provider_payment_id}".encode()
        return _same(_hmac_hex(self._key_secret, message), signature)

    def webhook_signature_is_valid(self, *, body: bytes, signature: str) -> bool:
        if not self._webhook_secret:
            return False
        return _same(_hmac_hex(self._webhook_secret, body), signature)


def build_gateway(settings: Settings) -> PaymentGateway | None:
    if not settings.razorpay_key_id or settings.razorpay_key_secret is None:
        return None
    webhook_secret = settings.razorpay_webhook_secret
    return RazorpayGateway(
        key_id=settings.razorpay_key_id,
        key_secret=settings.razorpay_key_secret.get_secret_value(),
        webhook_secret=webhook_secret.get_secret_value() if webhook_secret else None,
    )


@lru_cache
def get_payment_gateway() -> PaymentGateway | None:
    """None when online payments are not set up."""
    return build_gateway(get_settings())

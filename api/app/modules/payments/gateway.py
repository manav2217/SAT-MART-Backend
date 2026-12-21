"""The payment provider (Razorpay), behind an interface so tests use a fake.

One Razorpay account, the shop's, takes every payment.
"""

import hashlib
import hmac
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Protocol, cast

import httpx

from app.core.config import Settings, get_settings

RAZORPAY_API = "https://api.razorpay.com/v1"


class GatewayError(Exception):
    """The payment provider refused or could not be reached.

    The message never holds the provider's own words, which can repeat what
    was sent (a key, say). `description` has them, for staff to read on a
    failed refund; it is never shown to customers or logged.
    """

    def __init__(self, message: str, description: str = "") -> None:
        super().__init__(message)
        self.description = description


@dataclass(frozen=True)
class GatewayOrder:
    id: str
    amount_paise: int
    currency: str


@dataclass(frozen=True)
class GatewayRefund:
    id: str
    payment_id: str
    amount_paise: int
    # The provider's word: "pending", "processed" or "failed".
    status: str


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

    async def refund_payment(
        self, *, payment_id: str, amount_paise: int, idempotency_key: str, notes: dict[str, str]
    ) -> GatewayRefund: ...

    async def list_refunds(self, *, payment_id: str) -> list[GatewayRefund]: ...

    async def get_refund(self, *, refund_id: str) -> GatewayRefund: ...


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

    async def _call(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(
                transport=self._transport, timeout=15, auth=(self._key_id, self._key_secret)
            ) as client:
                response = await client.request(
                    method, f"{RAZORPAY_API}{path}", json=body, headers=headers
                )
        except httpx.HTTPError as exc:
            raise GatewayError(f"payment provider not reachable: {type(exc).__name__}") from exc
        if response.status_code >= 300:
            raise GatewayError(
                f"payment provider answered {response.status_code}", _description(response)
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise GatewayError("payment provider sent an answer that could not be read") from exc
        if not isinstance(data, dict):
            raise GatewayError("payment provider sent an answer that could not be read")
        return cast(dict[str, Any], data)

    async def create_order(
        self, *, amount_paise: int, receipt: str, notes: dict[str, str]
    ) -> GatewayOrder:
        body: dict[str, object] = {
            "amount": amount_paise,
            "currency": "INR",
            "receipt": receipt[:40],
            "notes": notes,
        }
        data = await self._call("POST", "/orders", body=body)
        try:
            return GatewayOrder(
                id=str(data["id"]), amount_paise=int(data["amount"]), currency=str(data["currency"])
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise GatewayError("payment provider sent an answer that could not be read") from exc

    async def refund_payment(
        self, *, payment_id: str, amount_paise: int, idempotency_key: str, notes: dict[str, str]
    ) -> GatewayRefund:
        data = await self._call(
            "POST",
            f"/payments/{payment_id}/refund",
            body={"amount": amount_paise, "speed": "normal", "notes": notes},
            # Asking again with the same key gives back the same refund.
            headers={"X-Refund-Idempotency": idempotency_key},
        )
        return _refund(data)

    async def list_refunds(self, *, payment_id: str) -> list[GatewayRefund]:
        data = await self._call("GET", f"/payments/{payment_id}/refunds")
        items = data.get("items")
        if not isinstance(items, list):
            raise GatewayError("payment provider sent an answer that could not be read")
        return [_refund(cast(dict[str, Any], item)) for item in cast(list[object], items)]

    async def get_refund(self, *, refund_id: str) -> GatewayRefund:
        return _refund(await self._call("GET", f"/refunds/{refund_id}"))

    def payment_signature_is_valid(
        self, *, provider_order_id: str, provider_payment_id: str, signature: str
    ) -> bool:
        message = f"{provider_order_id}|{provider_payment_id}".encode()
        return _same(_hmac_hex(self._key_secret, message), signature)

    def webhook_signature_is_valid(self, *, body: bytes, signature: str) -> bool:
        if not self._webhook_secret:
            return False
        return _same(_hmac_hex(self._webhook_secret, body), signature)


def _refund(data: object) -> GatewayRefund:
    try:
        entity = cast(dict[str, Any], data)
        return GatewayRefund(
            id=str(entity["id"]),
            payment_id=str(entity["payment_id"]),
            amount_paise=int(entity["amount"]),
            status=str(entity.get("status") or "pending"),
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise GatewayError("payment provider sent a refund that could not be read") from exc


def _description(response: httpx.Response) -> str:
    try:
        data: object = response.json()
    except ValueError:
        return ""
    error = cast(dict[str, Any], data).get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict):
        return ""
    return str(cast(dict[str, Any], error).get("description") or "")[:150]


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

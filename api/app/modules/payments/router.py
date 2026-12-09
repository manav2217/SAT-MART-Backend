import json
import logging
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError, not_found
from app.modules.identity.deps import CurrentUser
from app.modules.notifications.kick import deliver_soon
from app.modules.orders import repository as order_repository
from app.modules.orders.router import order_out
from app.modules.orders.schemas import OrderOut
from app.modules.payments import service
from app.modules.payments.gateway import PaymentGateway, get_payment_gateway
from app.modules.tenancy import repository as tenancy_repository

logger = logging.getLogger(__name__)
router = APIRouter(tags=["payments"])

Session = Annotated[AsyncSession, Depends(get_session, scope="function")]
Gateway = Annotated[PaymentGateway | None, Depends(get_payment_gateway)]

MAX_WEBHOOK_BYTES = 256 * 1024


class CheckoutOut(BaseModel):
    """Pass these to the Razorpay checkout in the app."""

    provider: str = "razorpay"
    key_id: str
    provider_order_id: str
    amount_paise: int
    currency: str
    prefill_contact: str | None
    prefill_email: str | None


class PaymentResult(BaseModel):
    """What the Razorpay checkout returned to the app."""

    razorpay_order_id: Annotated[str, Field(min_length=1, max_length=64)]
    razorpay_payment_id: Annotated[str, Field(min_length=1, max_length=64)]
    razorpay_signature: Annotated[str, Field(min_length=1, max_length=256)]


def _require(gateway: PaymentGateway | None) -> PaymentGateway:
    if gateway is None:
        raise AppError(503, "payment.not_configured", "Online payment is not available")
    return gateway


@router.post("/orders/{order_id}/payment")
async def start_payment(
    user: CurrentUser, order_id: UUID, session: Session, gateway: Gateway
) -> CheckoutOut:
    """Opens the payment for an online order. Safe to call again, e.g. to retry."""
    order = await order_repository.get_own_order(session, user_id=user.id, order_id=order_id)
    if order is None:
        raise not_found("order")
    store = await tenancy_repository.get_active_store(session, store_id=order.store_id)
    receipt = f"{store.slug if store else 'order'}-{order.order_no}"
    checkout = await service.start_payment(
        session, _require(gateway), user, order_id, receipt=receipt
    )
    return CheckoutOut(
        key_id=checkout.key_id,
        provider_order_id=checkout.provider_order_id,
        amount_paise=checkout.amount_paise,
        currency=checkout.currency,
        prefill_contact=checkout.contact,
        prefill_email=checkout.email,
    )


@router.post("/orders/{order_id}/payment/verify", dependencies=[Depends(deliver_soon)])
async def verify_payment(
    user: CurrentUser, order_id: UUID, result: PaymentResult, session: Session, gateway: Gateway
) -> OrderOut:
    """Confirms a payment straight after checkout, without waiting for the webhook."""
    order = await service.confirm_from_app(
        session,
        _require(gateway),
        user,
        order_id,
        provider_order_id=result.razorpay_order_id,
        provider_payment_id=result.razorpay_payment_id,
        signature=result.razorpay_signature,
    )
    return await order_out(session, order)


@router.post("/webhooks/razorpay", include_in_schema=False, dependencies=[Depends(deliver_soon)])
async def razorpay_webhook(request: Request, session: Session, gateway: Gateway) -> dict[str, str]:
    """Called by Razorpay. Trusted only if the signature matches the exact bytes sent."""
    body = await request.body()
    signature = request.headers.get("x-razorpay-signature", "")
    if (
        gateway is None
        or len(body) > MAX_WEBHOOK_BYTES
        or not gateway.webhook_signature_is_valid(body=body, signature=signature)
    ):
        raise AppError(401, "webhook.bad_signature", "Bad signature")
    try:
        event: Any = json.loads(body)
    except ValueError as exc:
        raise AppError(400, "webhook.unreadable", "The event could not be read") from exc
    outcome = (
        await service.handle_webhook(session, event)  # pyright: ignore[reportUnknownArgumentType]
        if isinstance(event, dict)
        else "ignored"
    )
    logger.info("razorpay webhook %s", outcome)
    # Always 200 once the signature is good, so the provider does not retry
    # events we have deliberately ignored.
    return {"status": outcome}

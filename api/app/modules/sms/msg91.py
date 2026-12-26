"""Sends sign-in codes by SMS through MSG91 (https://docs.msg91.com/otp/sendotp).

Supabase makes and checks the code; MSG91 only delivers it, with the OTP
template registered for India's DLT rules. The code is passed in, so MSG91
sends exactly the one Supabase will accept.
"""

import logging
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Protocol, cast

import httpx

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

SEND_OTP_URL = "https://control.msg91.com/api/v5/otp"
# Supabase allows its hook 5 seconds in all; leave room for our own work.
TIMEOUT_SECONDS = 3.5


class SmsError(Exception):
    """MSG91 refused or could not be reached. The message is safe to log."""


class SmsSender(Protocol):
    async def send_code(self, *, mobile: str, code: str) -> None:
        """`mobile`: +91 and ten digits. Raises SmsError."""
        ...


@dataclass
class Msg91Sender:
    auth_key: str
    template_id: str
    transport: httpx.AsyncBaseTransport | None = None

    async def send_code(self, *, mobile: str, code: str) -> None:
        params = {
            "template_id": self.template_id,
            # International format without the "+": 919876543210.
            "mobile": mobile.removeprefix("+"),
            "otp": code,
            "otp_length": str(len(code)),
            # Answer with the real outcome, not a cached "accepted".
            "realTimeResponse": "1",
        }
        try:
            async with httpx.AsyncClient(
                transport=self.transport, timeout=TIMEOUT_SECONDS
            ) as client:
                response = await client.post(
                    SEND_OTP_URL,
                    params=params,
                    headers={"authkey": self.auth_key, "content-type": "application/json"},
                    json={},
                )
        except httpx.HTTPError as exc:
            raise SmsError(f"MSG91 could not be reached ({type(exc).__name__})") from exc
        try:
            answer: Any = response.json()
        except ValueError:
            answer = None
        body = cast(dict[str, Any], answer) if isinstance(answer, dict) else {}
        # MSG91 answers some refusals with 200 too: only "type": "success" counts.
        if response.status_code >= 300 or body.get("type") != "success":
            why = body.get("message") if isinstance(body.get("message"), str) else ""
            raise SmsError(f"MSG91 answered {response.status_code}: {why}".rstrip(": "))
        logger.info("sign-in code sent to %s (request %s)", masked(mobile), body.get("request_id"))


def masked(mobile: str) -> str:
    """+91******3210: enough to tell numbers apart in the logs."""
    return f"{mobile[:3]}******{mobile[-4:]}" if len(mobile) >= 7 else "***"


def build_sender(settings: Settings) -> SmsSender | None:
    if settings.msg91_auth_key is None or not settings.msg91_otp_template_id:
        return None
    return Msg91Sender(
        auth_key=settings.msg91_auth_key.get_secret_value(),
        template_id=settings.msg91_otp_template_id,
    )


@lru_cache
def get_sms_sender() -> SmsSender | None:
    """None when SMS sending is not set up."""
    return build_sender(get_settings())

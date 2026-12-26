"""Supabase's "Send SMS" hook: Supabase calls this instead of sending sign-in
codes itself, and we send them through MSG91.

Supabase signs each call the Standard Webhooks way
(https://www.standardwebhooks.com): an HMAC-SHA256 of "id.timestamp.body",
keyed with the hook secret Supabase shows ("v1,whsec_<base64>"). Unsigned,
old or altered calls are refused, so nobody else can make us send SMS.

Supabase reads only JSON answers ("Content-Type: application/json"), errors
shaped {"error": {"http_code": ..., "message": ...}}, within 5 seconds.
"""

import base64
import hashlib
import hmac
import json
import logging
import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.core.config import Settings, get_settings
from app.core.phone import india_mobile
from app.modules.sms.msg91 import SmsError, SmsSender, get_sms_sender, masked

logger = logging.getLogger(__name__)
router = APIRouter(tags=["sms"])

# Supabase sends at most 20 KB.
MAX_BODY_BYTES = 64 * 1024
# How old (or how far in the future) a signed call may be.
TOLERANCE_SECONDS = 5 * 60


def _key(secret: str) -> bytes | None:
    """The HMAC key from "v1,whsec_<base64>" (or "whsec_<base64>")."""
    value = secret.strip().removeprefix("v1,").removeprefix("whsec_")
    try:
        return base64.b64decode(value, validate=True)
    except ValueError:
        return None


def signature_is_valid(
    *, secret: str, body: bytes, msg_id: str, timestamp: str, signatures: str, now: float
) -> bool:
    key = _key(secret)
    if not key or not msg_id or not timestamp.isdigit():
        return False
    if abs(now - int(timestamp)) > TOLERANCE_SECONDS:
        return False
    signed = f"{msg_id}.{timestamp}.".encode() + body
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    # Space-separated "v1,<base64>" entries; any one matching is enough.
    return any(
        version == "v1" and hmac.compare_digest(value, expected)
        for version, _, value in (entry.partition(",") for entry in signatures.split())
    )


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": {"http_code": status, "message": message}}, status_code=status)


@router.post("/webhooks/supabase/send-sms", include_in_schema=False)
async def send_sms(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    sender: Annotated[SmsSender | None, Depends(get_sms_sender)],
) -> JSONResponse:
    secret = settings.send_sms_hook_secret
    if secret is None or sender is None:
        # Not set up here: as if the address did not exist.
        return _error(404, "Not found")
    body = await request.body()
    headers = request.headers
    if len(body) > MAX_BODY_BYTES or not signature_is_valid(
        secret=secret.get_secret_value(),
        body=body,
        msg_id=headers.get("webhook-id", ""),
        timestamp=headers.get("webhook-timestamp", ""),
        signatures=headers.get("webhook-signature", ""),
        now=time.time(),
    ):
        logger.warning("send-sms hook: bad signature")
        return _error(401, "Bad signature")

    try:
        payload: Any = json.loads(body)
        phone = payload["user"]["phone"]
        code = payload["sms"]["otp"]
    except (ValueError, KeyError, TypeError):
        return _error(400, "The request could not be read")
    mobile = india_mobile(phone) if isinstance(phone, str) else None
    if mobile is None:
        return _error(400, "Only Indian mobile numbers can sign in")
    if not (isinstance(code, str) and code.isdigit() and 4 <= len(code) <= 10):
        return _error(400, "The code is not right")

    try:
        await sender.send_code(mobile=mobile, code=code)
    except SmsError as exc:
        logger.error("sign-in code to %s not sent: %s", masked(mobile), exc)
        return _error(500, "The code could not be sent. Try again in a minute.")
    return JSONResponse({})

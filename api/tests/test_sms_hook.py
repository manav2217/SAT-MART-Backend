"""Sign-in codes: Supabase's signed "Send SMS" hook, delivered through MSG91."""

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import SecretStr

from app.core.config import get_settings
from app.modules.sms import msg91
from app.modules.sms.msg91 import Msg91Sender, SmsError, get_sms_sender

KEY = b"a test key of thirty-two bytes!!"
SECRET = "v1,whsec_" + base64.b64encode(KEY).decode()
URL = "/v1/webhooks/supabase/send-sms"


class FakeSender:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.fail: str | None = None

    async def send_code(self, *, mobile: str, code: str) -> None:
        if self.fail:
            raise SmsError(self.fail)
        self.sent.append((mobile, code))


@pytest.fixture
def sender(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> FakeSender:
    fake = FakeSender()
    app.dependency_overrides[get_sms_sender] = lambda: fake
    monkeypatch.setattr(get_settings(), "send_sms_hook_secret", SecretStr(SECRET))
    return fake


def payload(phone: str = "919876543210", code: str = "123456") -> bytes:
    return json.dumps(
        {"user": {"id": "u1", "phone": phone, "aud": "authenticated"}, "sms": {"otp": code}}
    ).encode()


def signed(
    body: bytes, *, key: bytes = KEY, msg_id: str = "msg_1", at: int | None = None
) -> dict[str, str]:
    timestamp = str(int(time.time()) if at is None else at)
    digest = hmac.new(key, f"{msg_id}.{timestamp}.".encode() + body, hashlib.sha256).digest()
    return {
        "webhook-id": msg_id,
        "webhook-timestamp": timestamp,
        "webhook-signature": f"v1,{base64.b64encode(digest).decode()}",
        "content-type": "application/json",
    }


async def hook(api: AsyncClient, body: bytes, headers: dict[str, str]) -> httpx.Response:
    return await api.post(URL, content=body, headers=headers)


def error_of(response: httpx.Response) -> tuple[int, int]:
    # Supabase reads only JSON, shaped {"error": {"http_code", "message"}}.
    assert response.headers["content-type"] == "application/json"
    return response.status_code, response.json()["error"]["http_code"]


async def test_a_signed_request_sends_the_code_to_the_number(
    api: AsyncClient, sender: FakeSender
) -> None:
    body = payload("+919876543210", "561166")

    response = await hook(api, body, signed(body))

    assert (response.status_code, response.json()) == (200, {})
    assert response.headers["content-type"] == "application/json"
    assert sender.sent == [("+919876543210", "561166")]


async def test_supabases_number_without_a_plus_is_understood(
    api: AsyncClient, sender: FakeSender
) -> None:
    body = payload("919876543210")
    assert (await hook(api, body, signed(body))).status_code == 200
    assert sender.sent == [("+919876543210", "123456")]


async def test_one_matching_signature_among_several_is_enough(
    api: AsyncClient, sender: FakeSender
) -> None:
    """Supabase may list signatures for an old and a new secret while rotating."""
    body = payload()
    headers = signed(body)
    headers["webhook-signature"] = "v1,bm90IGl0 " + headers["webhook-signature"]
    assert (await hook(api, body, headers)).status_code == 200


Headers = dict[str, str]


def _wrong(body: bytes, h: Headers) -> tuple[bytes, Headers]:
    return body, {**h, "webhook-signature": "v1,AAAA"}


def _none(body: bytes, h: Headers) -> tuple[bytes, Headers]:
    return body, {k: v for k, v in h.items() if "signature" not in k}


def _body_changed(body: bytes, h: Headers) -> tuple[bytes, Headers]:
    return body.replace(b"123456", b"999999"), h


def _id_changed(body: bytes, h: Headers) -> tuple[bytes, Headers]:
    return body, {**h, "webhook-id": "msg_2"}


def _other_key(body: bytes, _: Headers) -> tuple[bytes, Headers]:
    return body, signed(body, key=b"another key, not the shop's one!")


def _too_old(body: bytes, _: Headers) -> tuple[bytes, Headers]:
    return body, signed(body, at=int(time.time()) - 6 * 60)


def _in_future(body: bytes, _: Headers) -> tuple[bytes, Headers]:
    return body, signed(body, at=int(time.time()) + 6 * 60)


def _bad_time(body: bytes, h: Headers) -> tuple[bytes, Headers]:
    return body, {**h, "webhook-timestamp": "soon"}


@pytest.mark.parametrize(
    "spoil",
    [_wrong, _none, _body_changed, _id_changed, _other_key, _too_old, _in_future, _bad_time],
)
async def test_an_unsigned_or_altered_request_sends_nothing(
    api: AsyncClient, sender: FakeSender, spoil: Callable[[bytes, Headers], tuple[bytes, Headers]]
) -> None:
    body, headers = spoil(payload(), signed(payload()))

    response = await hook(api, body, headers)

    assert error_of(response) == (401, 401)
    assert sender.sent == []


async def test_a_huge_request_is_refused(api: AsyncClient, sender: FakeSender) -> None:
    body = payload()[:-1] + b', "pad": "' + b"x" * 70_000 + b'"}'
    assert error_of(await hook(api, body, signed(body))) == (401, 401)
    assert sender.sent == []


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(payload("+14155550100"), id="not-indian"),
        pytest.param(payload("12345"), id="not-a-number"),
        pytest.param(payload(code="12ab56"), id="code-not-digits"),
        pytest.param(payload(code="12"), id="code-too-short"),
        pytest.param(b'{"user": {}}', id="no-sms"),
        pytest.param(b"not json", id="not-json"),
    ],
)
async def test_what_cannot_be_sent_is_refused(
    api: AsyncClient, sender: FakeSender, body: bytes
) -> None:
    assert error_of(await hook(api, body, signed(body))) == (400, 400)
    assert sender.sent == []


async def test_msg91_failing_is_reported_to_supabase_without_details(
    api: AsyncClient, sender: FakeSender
) -> None:
    sender.fail = "MSG91 answered 200: Template ID entered is incomplete"
    body = payload()

    response = await hook(api, body, signed(body))

    assert error_of(response) == (500, 500)
    assert "Template" not in response.text


async def test_without_the_setup_the_hook_does_not_exist(
    api: AsyncClient, app: FastAPI, sender: FakeSender, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = payload()
    monkeypatch.setattr(get_settings(), "send_sms_hook_secret", None)
    assert error_of(await hook(api, body, signed(body))) == (404, 404)

    monkeypatch.setattr(get_settings(), "send_sms_hook_secret", SecretStr(SECRET))
    app.dependency_overrides[get_sms_sender] = lambda: None
    assert error_of(await hook(api, body, signed(body))) == (404, 404)
    assert sender.sent == []


# --- MSG91 ------------------------------------------------------------------


def msg91_answering(status: int, body: Any, seen: list[httpx.Request]) -> Msg91Sender:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=body)

    return Msg91Sender(
        auth_key="auth-key", template_id="tmpl-1", transport=httpx.MockTransport(handle)
    )


async def test_msg91_is_asked_to_send_exactly_supabases_code() -> None:
    seen: list[httpx.Request] = []
    sender = msg91_answering(200, {"type": "success", "request_id": "r1"}, seen)

    await sender.send_code(mobile="+919876543210", code="561166")

    (request,) = seen
    assert (request.method, str(request.url).split("?")[0]) == ("POST", msg91.SEND_OTP_URL)
    assert dict(request.url.params) == {
        "template_id": "tmpl-1",
        "mobile": "919876543210",
        "otp": "561166",
        "otp_length": "6",
        "realTimeResponse": "1",
    }
    assert request.headers["authkey"] == "auth-key"
    # The key is in a header, never in the address (which may be logged).
    assert "auth-key" not in str(request.url)


@pytest.mark.parametrize(
    ("status", "body", "why"),
    [
        (200, {"type": "error", "message": "Template ID entered is incomplete"}, "Template ID"),
        (401, {"type": "error", "message": "Authentication failure"}, "401"),
        (500, "oops", "500"),
    ],
)
async def test_msg91_refusing_is_an_error(status: int, body: Any, why: str) -> None:
    sender = msg91_answering(status, body, [])
    with pytest.raises(SmsError, match=why):
        await sender.send_code(mobile="+919876543210", code="123456")


async def test_msg91_out_of_reach_is_an_error() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow", request=request)

    sender = Msg91Sender(auth_key="k", template_id="t", transport=httpx.MockTransport(handle))
    with pytest.raises(SmsError, match="could not be reached"):
        await sender.send_code(mobile="+919876543210", code="123456")


def test_numbers_in_logs_are_masked() -> None:
    assert msg91.masked("+919876543210") == "+91******3210"

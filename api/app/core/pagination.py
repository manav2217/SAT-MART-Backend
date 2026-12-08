"""Cursor pagination: a page of rows and an opaque cursor for the next page."""

import base64
import json
from typing import Any

from pydantic import BaseModel

from app.core.errors import AppError


class Page[T](BaseModel):
    items: list[T]
    # Pass back as `cursor` to get the next page. Null on the last page.
    next_cursor: str | None


def encode_cursor(values: list[Any]) -> str:
    raw = json.dumps(values, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str, length: int) -> list[Any]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        values = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise invalid_cursor() from exc
    if not isinstance(values, list):
        raise invalid_cursor()
    decoded: list[Any] = values  # pyright: ignore[reportUnknownVariableType]
    if len(decoded) != length:
        raise invalid_cursor()
    return decoded


def invalid_cursor() -> AppError:
    return AppError(422, "request.invalid_cursor", "The cursor is not valid")

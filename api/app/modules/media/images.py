"""Rules for uploaded images: allowed types, size, and where they are stored."""

import re

from app.core.errors import AppError
from app.core.ids import uuid7

MAX_IMAGE_BYTES = 5 * 1024 * 1024


def too_large() -> AppError:
    return AppError(413, "image.too_large", "The image is too large", "The limit is 5 MB.")


def detect_image_type(data: bytes) -> tuple[str, str]:
    """(content type, file extension), decided from the bytes, not from what the caller says."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    raise AppError(
        415, "image.unsupported_type", "Not a supported image", "Upload a JPEG, PNG or WebP file."
    )


# Where uploads go in the media store.
PREFIX = "catalogue/"
# Uploads made before the shop became the only one were kept under
# "<tenant id>/<store id>/". Rows may still point there, and those paths stay valid.
_OLD_PREFIX = re.compile(r"^[0-9a-f-]{36}/[0-9a-f-]{36}/")


def new_image_path(extension: str) -> str:
    return f"{PREFIX}{uuid7()}.{extension}"


def check_image_path(path: str | None) -> None:
    """An image path saved on a row must be one the API handed out on upload."""
    if path is None:
        return
    old = _OLD_PREFIX.match(path)
    prefix = old.group(0) if old else PREFIX
    name = path.removeprefix(prefix)
    if not path.startswith(prefix) or not name or "/" in name or ".." in name:
        raise AppError(
            422,
            "image.invalid_path",
            "The image path is not valid",
            "Upload the image first and use the path that comes back.",
        )

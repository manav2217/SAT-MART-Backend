"""Rules for uploaded images: allowed types, size, and where they are stored."""

from uuid import UUID

from app.core.errors import AppError
from app.core.ids import uuid7
from app.modules.tenancy.context import StoreScope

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


def new_image_path(scope: StoreScope, extension: str) -> str:
    return f"{_prefix(scope.tenant_id, scope.store_id)}{uuid7()}.{extension}"


def check_image_path(scope: StoreScope, path: str | None) -> None:
    """An image path saved on a row must be one this store uploaded."""
    if path is None:
        return
    prefix = _prefix(scope.tenant_id, scope.store_id)
    name = path.removeprefix(prefix)
    if not path.startswith(prefix) or not name or "/" in name or ".." in name:
        raise AppError(
            422,
            "image.invalid_path",
            "The image path is not valid",
            "Upload the image first and use the path that comes back.",
        )


def _prefix(tenant_id: UUID, store_id: UUID) -> str:
    return f"{tenant_id}/{store_id}/"

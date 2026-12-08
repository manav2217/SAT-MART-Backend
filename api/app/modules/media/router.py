from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app.core.errors import AppError
from app.modules.media import images
from app.modules.media.storage import MediaStorage, StorageError, get_media_storage
from app.modules.tenancy.context import StoreContext, require
from app.modules.tenancy.permissions import Permission

router = APIRouter(tags=["media"])


class UploadedImage(BaseModel):
    # Save this on an item, category or banner as `image_path`.
    path: str
    url: str


@router.post(
    "/admin/stores/{store_id}/images",
    status_code=201,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                media_type: {"schema": {"type": "string", "format": "binary"}}
                for media_type in ("image/jpeg", "image/png", "image/webp")
            },
        }
    },
)
async def upload_image(
    request: Request,
    context: Annotated[StoreContext, Depends(require(Permission.CATALOGUE_MANAGE))],
    storage: Annotated[MediaStorage, Depends(get_media_storage)],
) -> UploadedImage:
    """Upload one image. The request body is the file itself (JPEG, PNG or WebP, up to 5 MB)."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > images.MAX_IMAGE_BYTES:
        raise images.too_large()

    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > images.MAX_IMAGE_BYTES:
            raise images.too_large()

    content_type, extension = images.detect_image_type(bytes(data))
    path = images.new_image_path(context, extension)
    try:
        await storage.save(path, bytes(data), content_type)
    except StorageError as exc:
        raise AppError(
            502, "image.storage_unavailable", "The image could not be saved", "Try again."
        ) from exc
    return UploadedImage(path=path, url=storage.public_url(path))

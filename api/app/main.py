"""Application entry point: `uvicorn app.main:app`."""

import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api_docs import DESCRIPTION
from app.core.config import Settings, get_settings
from app.core.db import get_engine
from app.core.db_roles import refuse_powerful_login
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging
from app.core.middleware import (
    REQUEST_ID_HEADER,
    BodySizeLimitMiddleware,
    RequestContextMiddleware,
)
from app.modules.addresses.router import router as addresses_router
from app.modules.catalogue.router import router as catalogue_router
from app.modules.diagnostics.router import router as diagnostics_router
from app.modules.health.router import router as health_router
from app.modules.identity.router import router as identity_router
from app.modules.media.router import router as media_router
from app.modules.notifications.router import router as notifications_router
from app.modules.orders.admin import router as staff_orders_router
from app.modules.orders.router import router as orders_router
from app.modules.payments.router import router as payments_router
from app.modules.shop.members import router as members_router
from app.modules.shop.router import router as shop_router
from app.modules.sms.hook import router as sms_hook_router
from app.modules.stats.router import router as stats_router
from app.modules.sync.router import router as sync_router
from app.modules.tasks.router import router as tasks_router


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
    # The API on Cloud Run (K_SERVICE; the jobs set CLOUD_RUN_JOB instead) must
    # not run as the schema's owner. Migrations and operator commands do.
    if get_settings().environment == "production" and os.environ.get("K_SERVICE"):
        await refuse_powerful_login(get_engine())
    yield
    await get_engine().dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    # The interactive docs and the API description are for development; in
    # production they would only map the API out for strangers. The web and
    # mobile clients are generated from `create_app().openapi()`, not the URL.
    public_docs = settings.environment != "production"
    app = FastAPI(
        title="SAT MART API",
        description=DESCRIPTION,
        version=settings.app_version,
        lifespan=lifespan,
        docs_url="/docs" if public_docs else None,
        redoc_url="/redoc" if public_docs else None,
        openapi_url="/openapi.json" if public_docs else None,
    )
    app.add_middleware(BodySizeLimitMiddleware)
    app.add_middleware(RequestContextMiddleware)
    if settings.cors_origin_list:
        # Added last so it wraps everything: error replies carry the headers too.
        # Logins travel in the Authorization header, never in cookies, so
        # credentials stay off.
        request_id_header = REQUEST_ID_HEADER.decode("latin-1")
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origin_list,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "Idempotency-Key", request_id_header],
            expose_headers=[request_id_header],
            max_age=600,
        )
    register_error_handlers(app)
    app.include_router(health_router)

    v1 = APIRouter(prefix="/v1")
    v1.include_router(identity_router)
    v1.include_router(shop_router)
    v1.include_router(catalogue_router)
    v1.include_router(media_router)
    v1.include_router(sync_router)
    v1.include_router(addresses_router)
    v1.include_router(orders_router)
    v1.include_router(payments_router)
    v1.include_router(sms_hook_router)
    v1.include_router(staff_orders_router)
    v1.include_router(members_router)
    v1.include_router(stats_router)
    v1.include_router(notifications_router)
    v1.include_router(diagnostics_router)
    app.include_router(v1)
    app.include_router(tasks_router)

    if settings.media_backend == "local":
        # Development only. In production images are served by the image host.
        media_dir = Path(settings.media_local_dir)
        media_dir.mkdir(parents=True, exist_ok=True)
        app.mount("/media", StaticFiles(directory=media_dir), name="media")
    return app


app = create_app()

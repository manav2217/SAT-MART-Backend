"""Dependencies that answer "who is calling?"."""

from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session
from app.core.errors import unauthorized
from app.modules.identity import service
from app.modules.identity.models import User
from app.modules.identity.tokens import InvalidTokenError, TokenVerifier, build_verifier

_bearer = HTTPBearer(auto_error=False, description="Access token from the identity provider")


@lru_cache
def get_token_verifier() -> TokenVerifier:
    return build_verifier(get_settings())


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    verifier: Annotated[TokenVerifier, Depends(get_token_verifier)],
    session: Annotated[AsyncSession, Depends(get_session, scope="function")],
) -> User:
    if credentials is None:
        raise unauthorized()
    try:
        claims = await verifier.verify(credentials.credentials)
    except InvalidTokenError as exc:
        raise unauthorized("Your session has expired or is not valid.") from exc
    return await service.get_or_create_user(session, claims)


CurrentUser = Annotated[User, Depends(get_current_user)]

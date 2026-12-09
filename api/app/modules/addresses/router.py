"""A customer's address book. Every query is limited to the signed-in user."""

from typing import Annotated, Self
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError, not_found
from app.modules.addresses.models import Address
from app.modules.identity.deps import CurrentUser

router = APIRouter(tags=["addresses"])

Session = Annotated[AsyncSession, Depends(get_session, scope="function")]
MAX_ADDRESSES = 20

Text200 = Annotated[str, Field(min_length=1, max_length=200)]
Line = Annotated[str, Field(min_length=1, max_length=300)]
Phone = Annotated[str, Field(pattern=r"^\+?[0-9]{10,15}$")]
Pincode = Annotated[str, Field(pattern=r"^[0-9]{6}$")]


class AddressOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    label: str
    recipient_name: str
    phone: str
    line1: str
    line2: str | None
    landmark: str | None
    city: str
    state: str | None
    pincode: str
    is_default: bool


class AddressCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    label: Annotated[str, Field(min_length=1, max_length=50)] = "Home"
    recipient_name: Text200
    phone: Phone
    line1: Line
    line2: Annotated[str | None, Field(max_length=300)] = None
    landmark: Annotated[str | None, Field(max_length=200)] = None
    city: Annotated[str, Field(min_length=1, max_length=100)]
    state: Annotated[str | None, Field(max_length=100)] = None
    pincode: Pincode
    is_default: bool = False


class AddressPatch(BaseModel):
    """Only the fields that are sent are changed."""

    model_config = ConfigDict(str_strip_whitespace=True)

    label: Annotated[str | None, Field(min_length=1, max_length=50)] = None
    recipient_name: Text200 | None = None
    phone: Phone | None = None
    line1: Line | None = None
    line2: Annotated[str | None, Field(max_length=300)] = None
    landmark: Annotated[str | None, Field(max_length=200)] = None
    city: Annotated[str | None, Field(min_length=1, max_length=100)] = None
    state: Annotated[str | None, Field(max_length=100)] = None
    pincode: Pincode | None = None
    is_default: bool | None = None

    @model_validator(mode="after")
    def _no_null_where_a_value_is_needed(self) -> Self:
        for name in self.model_fields_set - {"line2", "landmark", "state"}:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


async def get_own_address(session: AsyncSession, user_id: UUID, address_id: UUID) -> Address | None:
    return await session.scalar(
        select(Address).where(Address.user_id == user_id, Address.id == address_id)
    )


async def _clear_default(session: AsyncSession, user_id: UUID) -> None:
    await session.execute(
        update(Address)
        .where(Address.user_id == user_id, Address.is_default)
        .values(is_default=False)
    )


@router.get("/me/addresses")
async def list_addresses(user: CurrentUser, session: Session) -> list[AddressOut]:
    """The default address first, then the newest."""
    rows = await session.scalars(
        select(Address)
        .where(Address.user_id == user.id)
        .order_by(Address.is_default.desc(), Address.id.desc())
    )
    return [AddressOut.model_validate(row) for row in rows]


@router.post("/me/addresses", status_code=201)
async def create_address(user: CurrentUser, data: AddressCreate, session: Session) -> AddressOut:
    count = await session.scalar(
        select(func.count()).select_from(Address).where(Address.user_id == user.id)
    )
    if (count or 0) >= MAX_ADDRESSES:
        raise AppError(
            409,
            "address.too_many",
            "Too many addresses",
            f"You can save {MAX_ADDRESSES} addresses. Delete one first.",
        )
    # The first address is the default without being asked.
    make_default = data.is_default or not count
    if make_default:
        await _clear_default(session, user.id)
    address = Address(user_id=user.id, **(data.model_dump() | {"is_default": make_default}))
    session.add(address)
    await session.flush()
    return AddressOut.model_validate(address)


@router.patch("/me/addresses/{address_id}")
async def update_address(
    user: CurrentUser, address_id: UUID, patch: AddressPatch, session: Session
) -> AddressOut:
    address = await get_own_address(session, user.id, address_id)
    if address is None:
        raise not_found("address")
    if patch.is_default:
        await _clear_default(session, user.id)
    for name in patch.model_fields_set:
        setattr(address, name, getattr(patch, name))
    await session.flush()
    return AddressOut.model_validate(address)


@router.delete("/me/addresses/{address_id}", status_code=204)
async def delete_address(user: CurrentUser, address_id: UUID, session: Session) -> None:
    """Past orders keep their own copy of the address, so nothing else changes."""
    address = await get_own_address(session, user.id, address_id)
    if address is None:
        raise not_found("address")
    await session.delete(address)
    await session.flush()

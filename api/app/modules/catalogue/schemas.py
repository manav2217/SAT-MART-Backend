"""Request and response shapes of the catalogue API."""

from decimal import Decimal
from typing import Annotated, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from app.modules.catalogue.models import ItemSource

# Largest amount accepted, in paise (about 10 crore rupees).
MAX_PAISE = 9_999_999_999

Name = Annotated[str, Field(min_length=1, max_length=200)]
ItemName = Annotated[str, Field(min_length=1, max_length=300)]
Paise = Annotated[int, Field(ge=0, le=MAX_PAISE)]
Stock = Annotated[Decimal, Field(gt=-1_000_000_000, lt=1_000_000_000, decimal_places=3)]
GstRate = Annotated[Decimal, Field(ge=0, le=100, decimal_places=2)]
ImagePath = Annotated[str, Field(min_length=1, max_length=300)]
SortOrder = Annotated[int, Field(ge=-100_000, le=100_000)]


class PatchModel(BaseModel):
    """A partial update: only the fields that were sent are changed.

    Fields named by `required_fields` may be left out, but not set to null.
    """

    @model_validator(mode="after")
    def _no_null_for_required(self) -> Self:
        for name in self.required_fields():
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self

    @classmethod
    def required_fields(cls) -> frozenset[str]:
        return frozenset()

    def changes(self) -> dict[str, object]:
        return {name: getattr(self, name) for name in self.model_fields_set}


# --- what customers see -----------------------------------------------------


class CategoryOut(BaseModel):
    id: UUID
    name: str
    image_url: str | None
    sort_order: int


class ItemOut(BaseModel):
    id: UUID
    name: str
    description: str | None
    category_id: UUID | None
    brand: str | None
    unit: str | None
    barcode: str | None
    mrp_paise: int
    price_paise: int
    in_stock: bool
    # How many are left, only when few are: the app shows "Only 3 left" and
    # stops the cart there. Null when there is plenty, or none. The exact stock
    # of a well-stocked item is the shop's business.
    low_stock_qty: Decimal | None = None
    is_featured: bool
    image_url: str | None


class ItemCount(BaseModel):
    count: int


class BannerOut(BaseModel):
    id: UUID
    title: str | None
    image_url: str
    category_id: UUID | None


# --- what staff see and send ------------------------------------------------


class AdminCategory(BaseModel):
    id: UUID
    external_id: str | None
    name: str
    image_path: str | None
    image_url: str | None
    sort_order: int
    is_active: bool


class CategoryCreate(BaseModel):
    name: Name
    image_path: ImagePath | None = None
    sort_order: SortOrder = 0
    is_active: bool = True


class CategoryPatch(PatchModel):
    name: Name | None = None
    image_path: ImagePath | None = None
    sort_order: SortOrder | None = None
    is_active: bool | None = None

    @classmethod
    def required_fields(cls) -> frozenset[str]:
        return frozenset({"name", "sort_order", "is_active"})


class AdminItem(BaseModel):
    id: UUID
    external_id: str | None
    source: ItemSource
    name: str
    description: str | None
    category_id: UUID | None
    brand: str | None
    unit: str | None
    barcode: str | None
    mrp_paise: int
    price_paise: int
    stock: Decimal
    gst_rate: Decimal
    image_path: str | None
    image_url: str | None
    is_active: bool
    is_featured: bool
    discontinued: bool


class ItemCreate(BaseModel):
    name: ItemName
    description: str | None = Field(default=None, max_length=5000)
    category_id: UUID | None = None
    brand: str | None = Field(default=None, max_length=200)
    unit: str | None = Field(default=None, max_length=50)
    barcode: str | None = Field(default=None, max_length=64)
    # Left out or 0 means "same as the selling price".
    mrp_paise: Paise = 0
    price_paise: Paise
    stock: Stock = Decimal(0)
    gst_rate: GstRate = Decimal(0)
    image_path: ImagePath | None = None
    is_active: bool = True
    is_featured: bool = False


class ItemPatch(PatchModel):
    name: ItemName | None = None
    description: str | None = Field(default=None, max_length=5000)
    category_id: UUID | None = None
    brand: str | None = Field(default=None, max_length=200)
    unit: str | None = Field(default=None, max_length=50)
    barcode: str | None = Field(default=None, max_length=64)
    mrp_paise: Paise | None = None
    price_paise: Paise | None = None
    stock: Stock | None = None
    gst_rate: GstRate | None = None
    image_path: ImagePath | None = None
    is_active: bool | None = None
    is_featured: bool | None = None

    @classmethod
    def required_fields(cls) -> frozenset[str]:
        return frozenset(
            {"name", "mrp_paise", "price_paise", "stock", "gst_rate", "is_active", "is_featured"}
        )


class AdminBanner(BaseModel):
    id: UUID
    title: str | None
    image_path: str
    image_url: str
    category_id: UUID | None
    sort_order: int
    is_active: bool


class BannerCreate(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    image_path: ImagePath
    category_id: UUID | None = None
    sort_order: SortOrder = 0
    is_active: bool = True


class BannerPatch(PatchModel):
    title: str | None = Field(default=None, max_length=200)
    image_path: ImagePath | None = None
    category_id: UUID | None = None
    sort_order: SortOrder | None = None
    is_active: bool | None = None

    @classmethod
    def required_fields(cls) -> frozenset[str]:
        return frozenset({"image_path", "sort_order", "is_active"})

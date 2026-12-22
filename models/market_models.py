from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing import List, Optional
from datetime import datetime
from utils.security_validation import (
    normalize_optional_text,
    normalize_text,
    validate_phone_number,
    validate_renderable_url,
)


class MarketProduct(BaseModel):
    model_config = ConfigDict(extra="ignore")
    product_id: str
    store_id: str
    name: str
    description: str
    price_usd: float
    category: str  # comida, supermercado, farmacia
    image_url: Optional[str] = None
    available: bool = True

    @field_validator("name", "description", "category", mode="before")
    @classmethod
    def sanitize_product_fields(cls, value):
        return normalize_text(
            value,
            field_name="Valor",
            empty_message="Valor inválido",
            invalid_chars_message="Texto contiene caracteres no permitidos",
        )

    @field_validator("image_url", mode="before")
    @classmethod
    def validate_image_url(cls, value):
        return validate_renderable_url(value, field_name="URL de imagen", none_if_blank=True)


class MarketStore(BaseModel):
    model_config = ConfigDict(extra="ignore")
    store_id: str
    name: str
    category: str
    address: str
    lat: float
    lng: float
    image_url: Optional[str] = None
    rating: float = 5.0
    is_active: bool = True

    @field_validator("name", "category", "address", mode="before")
    @classmethod
    def sanitize_store_fields(cls, value):
        return normalize_text(
            value,
            field_name="Valor",
            empty_message="Valor inválido",
            invalid_chars_message="Texto contiene caracteres no permitidos",
        )

    @field_validator("image_url", mode="before")
    @classmethod
    def validate_image_url(cls, value):
        return validate_renderable_url(value, field_name="URL de imagen", none_if_blank=True)


class CartItem(BaseModel):
    product_id: str
    quantity: int = Field(..., ge=1, le=100)


class OrderCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    store_id: str = Field(..., min_length=1, max_length=64)
    items: List[CartItem] = Field(..., min_length=1, max_length=100)
    delivery_lat: Optional[float] = Field(default=None, ge=-90, le=90)
    delivery_lng: Optional[float] = Field(default=None, ge=-180, le=180)
    delivery_address: str = Field(..., min_length=4, max_length=255)
    delivery_reference: Optional[str] = Field(default=None, max_length=255)
    payment_method: str = Field(default="pago_movil", max_length=32)
    notes: Optional[str] = Field(default=None, max_length=500)

    @field_validator("delivery_address")
    @classmethod
    def validate_delivery_address(cls, value: str) -> str:
        return normalize_text(
            value,
            field_name="Dirección de entrega",
            max_length=255,
            empty_message="Dirección de entrega inválida",
            invalid_chars_message="Dirección contiene caracteres no permitidos",
        )

    @field_validator("payment_method", mode="before")
    @classmethod
    def validate_payment_method(cls, value: str | None) -> str:
        method = (str(value or "pago_movil")).strip().lower()
        if method not in {"wallet", "pago_movil", "efectivo"}:
            return "pago_movil"
        return method


class Order(BaseModel):
    model_config = ConfigDict(extra="ignore")
    order_id: str
    user_id: str
    store_id: str
    driver_id: Optional[str] = None
    items: List[dict]
    total_usd: float
    delivery_fee: float = 2.0
    commission: float = 0.0
    status: str  # pending, preparing, in_transit, delivered, cancelled
    delivery_lat: float
    delivery_lng: float
    delivery_address: str
    created_at: datetime


class ComercialRegister(BaseModel):
    store_name: str = Field(..., min_length=2, max_length=150)
    category: str = Field(..., min_length=2, max_length=60)  # restaurante, farmacia, supermercado, encomiendas
    address: str = Field(..., min_length=5, max_length=255)
    phone: str = Field(..., min_length=7, max_length=20)
    description: Optional[str] = Field(default=None, max_length=500)
    logo_url: Optional[str] = Field(default=None, max_length=1024)

    @field_validator("store_name", "category", "address", "description", mode="before")
    @classmethod
    def sanitize_text_fields(cls, value):
        return normalize_optional_text(
            value,
            field_name="Valor",
            empty_message="Valor inválido",
            invalid_chars_message="Texto contiene caracteres no permitidos",
            none_if_blank=False,
        )

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        return validate_phone_number(value)

    @field_validator("logo_url", mode="before")
    @classmethod
    def validate_logo_url(cls, value):
        return validate_renderable_url(value, field_name="URL de logo", none_if_blank=True)


class ProductCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=150)
    description: Optional[str] = Field(default=None, max_length=500)
    price: float = Field(..., gt=0)
    category: str = Field(default="comida", min_length=2, max_length=60)
    image_url: Optional[str] = Field(default=None, max_length=1024)
    available: bool = True

    @field_validator("name", "category", mode="before")
    @classmethod
    def sanitize_required_text_fields(cls, value):
        return normalize_text(
            value,
            field_name="Valor",
            empty_message="Valor inválido",
            invalid_chars_message="Texto contiene caracteres no permitidos",
        )

    @field_validator("description", mode="before")
    @classmethod
    def sanitize_optional_description(cls, value):
        return normalize_optional_text(
            value,
            field_name="Descripción",
            max_length=500,
            invalid_chars_message="Texto contiene caracteres no permitidos",
        )

    @field_validator("image_url", mode="before")
    @classmethod
    def validate_image_url(cls, value):
        return validate_renderable_url(value, field_name="URL de imagen", none_if_blank=True)

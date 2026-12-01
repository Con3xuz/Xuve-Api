from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing import Optional, List
from datetime import datetime
from enum import Enum
from utils.security_validation import normalize_optional_text, normalize_text

class ServiceType(str, Enum):
    RIDE = "ride"
    DELIVERY = "delivery"
    GENERAL = "general"

class ServiceStatus(str, Enum):
    PENDING = "pending"
    MATCHING = "matching"
    ACCEPTED = "accepted"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"

class Location(BaseModel):
    latitude: float
    longitude: float
    address: Optional[str] = Field(default=None, max_length=255)

    @field_validator("address", mode="before")
    @classmethod
    def validate_address(cls, value: str | None) -> str | None:
        return normalize_optional_text(
            value,
            field_name="Dirección",
            max_length=255,
            invalid_chars_message="Dirección contiene caracteres no permitidos",
        )

class ServiceRequest(BaseModel):
    # F-A1: ``extra="forbid"`` — bloquea payloads con campos no declarados
    # (p.ej. ``override_fare`` o ``commission_bypass``). Cualquier intento
    # de extender el contrato debe pasar por el modelo, no por el wire.
    model_config = ConfigDict(extra="forbid")
    service_type: str = Field(..., min_length=1, max_length=64)  # movilidad, ruta_fija, carga_gas, market
    pickup_lat: Optional[float] = None
    pickup_lng: Optional[float] = None
    pickup_address: Optional[str] = Field(default=None, max_length=255)
    pickup_place_id: Optional[str] = Field(default=None, max_length=128)
    pickup_reference: Optional[str] = Field(default=None, max_length=255)
    pickup_pin_confirmed: bool = False
    dropoff_lat: Optional[float] = None
    dropoff_lng: Optional[float] = None
    dropoff_address: Optional[str] = Field(default=None, max_length=255)
    dropoff_place_id: Optional[str] = Field(default=None, max_length=128)
    dropoff_reference: Optional[str] = Field(default=None, max_length=255)
    dropoff_pin_confirmed: bool = False
    vehicle_preference: Optional[str] = Field(default=None, max_length=64)
    payment_method: Optional[str] = Field(default=None, max_length=32)  # efectivo, pago_movil, wallet
    estimated_fare: Optional[float] = None
    coverage_zone_id: Optional[str] = Field(default=None, max_length=64)
    route_distance_meters: Optional[int] = Field(default=None, ge=0)
    route_duration_seconds: Optional[int] = Field(default=None, ge=0)
    route_provider: Optional[str] = Field(default=None, max_length=64)
    route_id: Optional[str] = Field(default=None, max_length=64)
    notes: Optional[str] = Field(default=None, max_length=500)

    @field_validator("service_type", mode="before")
    @classmethod
    def validate_service_type(cls, value: str) -> str:
        return normalize_text(
            value,
            field_name="Tipo de servicio",
            max_length=64,
            invalid_chars_message="Tipo de servicio contiene caracteres no permitidos",
        )

    @field_validator(
        "pickup_address",
        "dropoff_address",
        "pickup_reference",
        "dropoff_reference",
        mode="before",
    )
    @classmethod
    def validate_address_fields(cls, value: str | None) -> str | None:
        return normalize_optional_text(
            value,
            field_name="Dirección",
            max_length=255,
            invalid_chars_message="Dirección contiene caracteres no permitidos",
        )

    @field_validator(
        "vehicle_preference",
        "payment_method",
        "route_id",
        "pickup_place_id",
        "dropoff_place_id",
        "coverage_zone_id",
        "route_provider",
        mode="before",
    )
    @classmethod
    def validate_short_text_fields(cls, value: str | None) -> str | None:
        return normalize_optional_text(
            value,
            field_name="Valor",
            max_length=64,
            invalid_chars_message="Texto contiene caracteres no permitidos",
        )

    @field_validator("notes", mode="before")
    @classmethod
    def validate_notes(cls, value: str | None) -> str | None:
        return normalize_optional_text(
            value,
            field_name="Notas",
            max_length=500,
            invalid_chars_message="Notas contienen caracteres no permitidos",
        )

class Service(BaseModel):
    model_config = ConfigDict(extra="ignore")
    service_id: str
    user_id: str
    driver_id: Optional[str] = None
    service_type: str
    status: str  # pending, accepted, in_progress, completed, cancelled
    pickup_lat: Optional[float] = None
    pickup_lng: Optional[float] = None
    dropoff_lat: Optional[float] = None
    dropoff_lng: Optional[float] = None
    pickup_address: Optional[str] = None
    dropoff_address: Optional[str] = None
    pickup_place_id: Optional[str] = None
    dropoff_place_id: Optional[str] = None
    pickup_reference: Optional[str] = None
    dropoff_reference: Optional[str] = None
    coverage_zone_id: Optional[str] = None
    route_distance_meters: Optional[int] = None
    route_duration_seconds: Optional[int] = None
    route_provider: Optional[str] = None
    pickup_pin_confirmed: Optional[bool] = None
    dropoff_pin_confirmed: Optional[bool] = None
    fare: float = 0.0
    commission: float = 0.0
    created_at: datetime

class ProviderAvailability(BaseModel):
    provider_id: str
    location: Location
    service_types: List[ServiceType]
    is_available: bool = True
    last_updated: datetime

class MatchResult(BaseModel):
    service_id: str
    provider_id: str
    distance_km: float
    estimated_time_min: int

class RatingCreate(BaseModel):
    service_id: str
    rating: int  # 1-5 stars
    comment: Optional[str] = Field(default=None, max_length=500)

    @field_validator("comment", mode="before")
    @classmethod
    def validate_comment(cls, value: str | None) -> str | None:
        return normalize_optional_text(
            value,
            field_name="Comentario",
            max_length=500,
            invalid_chars_message="Comentario contiene caracteres no permitidos",
        )


class Message(BaseModel):
    message_id: str
    service_id: str
    sender_id: str
    sender_name: str
    content: str
    message_type: str = "text"  # text, image, location
    created_at: datetime

    @field_validator("sender_name", mode="before")
    @classmethod
    def validate_sender_name(cls, value: str) -> str:
        return normalize_text(
            value,
            field_name="Nombre",
            max_length=120,
            invalid_chars_message="Nombre contiene caracteres no permitidos",
        )

    @field_validator("content", mode="before")
    @classmethod
    def validate_content(cls, value: str) -> str:
        return normalize_text(
            value,
            field_name="Mensaje",
            max_length=1000,
            collapse_whitespace=False,
            invalid_chars_message="Mensaje contiene caracteres no permitidos",
        )

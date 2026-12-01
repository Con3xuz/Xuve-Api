from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

from utils.security_validation import normalize_optional_text, normalize_text


class GeoAutocompleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input: str = Field(..., min_length=2, max_length=120)
    latitude: float | None = None
    longitude: float | None = None
    session_token: str | None = Field(default=None, max_length=64)

    @field_validator("input", mode="before")
    @classmethod
    def validate_input(cls, value: str) -> str:
        return normalize_text(
            value,
            field_name="Búsqueda",
            max_length=120,
            invalid_chars_message="La búsqueda contiene caracteres no permitidos",
        )

    @field_validator("session_token", mode="before")
    @classmethod
    def validate_session_token(cls, value: str | None) -> str | None:
        return normalize_optional_text(
            value,
            field_name="Session token",
            max_length=64,
            invalid_chars_message="Session token inválido",
        )


class GeoPlaceDetailsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    place_id: str = Field(..., min_length=2, max_length=128)
    session_token: str | None = Field(default=None, max_length=64)

    @field_validator("place_id", mode="before")
    @classmethod
    def validate_place_id(cls, value: str) -> str:
        return normalize_text(
            value,
            field_name="Place ID",
            max_length=128,
            invalid_chars_message="Place ID inválido",
        )

    @field_validator("session_token", mode="before")
    @classmethod
    def validate_session_token(cls, value: str | None) -> str | None:
        return normalize_optional_text(
            value,
            field_name="Session token",
            max_length=64,
            invalid_chars_message="Session token inválido",
        )


class GeoWaypointRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    latitude: float
    longitude: float
    place_id: str | None = Field(default=None, max_length=128)
    address: str | None = Field(default=None, max_length=255)

    @field_validator("place_id", mode="before")
    @classmethod
    def validate_place_id(cls, value: str | None) -> str | None:
        return normalize_optional_text(
            value,
            field_name="Place ID",
            max_length=128,
            invalid_chars_message="Place ID inválido",
        )

    @field_validator("address", mode="before")
    @classmethod
    def validate_address(cls, value: str | None) -> str | None:
        return normalize_optional_text(
            value,
            field_name="Dirección",
            max_length=255,
            invalid_chars_message="Dirección inválida",
        )


class GeoQuoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_type: str = Field(default="ride", min_length=1, max_length=64)
    origin: GeoWaypointRequest
    destination: GeoWaypointRequest

    @field_validator("service_type", mode="before")
    @classmethod
    def validate_service_type(cls, value: str) -> str:
        return normalize_text(
            value,
            field_name="Tipo de servicio",
            max_length=64,
            invalid_chars_message="Tipo de servicio inválido",
        )


class GeoCoverageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    latitude: float
    longitude: float

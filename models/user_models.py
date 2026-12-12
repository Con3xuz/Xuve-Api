import re
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator
from typing import Optional
from datetime import datetime
from utils.security_validation import (
    normalize_text,
    validate_phone_number,
    validate_renderable_url,
)

# ROLES DEL SISTEMA:
# user - Usuario/Cliente Final (también actúa como paciente)
# socio_conductor - Socio Conductor (Movilidad Urbana: carros, taxis, mototaxis)
# socio_repartidor - Socio Repartidor (Micromovilidad: bicicletas, monopatines, motos delivery)
# socio_comercial - Socio Comercial (Tiendas: restaurantes, farmacias, supermercados)
# rent_owner - Propietario Rent a Car
# carga_pesada - Operador Carga Pesada (Fletes, mudanzas, cisternas)
# line_admin - Administrador de Terminal/Línea Interurbana (B2B viajes programados)
# chofer_linea - Chofer afiliado a una Línea de Transporte Interurbana
# medico - Médico (recetas digitales enviadas a Farmabien)
# admin - Administrador

VALID_ROLES = [
    "user",
    "socio_conductor",
    "socio_repartidor",
    "socio_comercial",
    "rent_owner",
    "carga_pesada",
    "line_admin",
    "chofer_linea",
    "medico",
    "admin",
]

CONDUCTOR_VEHICLE_TYPES = ["carro_particular", "taxi_linea", "mototaxi"]
REPARTIDOR_VEHICLE_TYPES = ["bicicleta", "monopatín_electrico", "moto_delivery"]
CARGA_VEHICLE_TYPES = ["camion_350", "camion_750", "camion_cava", "cisterna"]
# Tipos de vehículos para Líneas de Transporte B2B
LINE_VEHICLE_TYPES = ["buseta", "van", "expreso", "minibus", "autobus"]
# Tipos de servicio de línea
LINE_SERVICE_TYPES = [
    "interurbano",
    "urbano",
]  # interurbano = terminales, urbano = rutas fijas QR


_PASSWORD_UPPERCASE = re.compile(r"[A-Z]")
_PASSWORD_DIGIT = re.compile(r"\d")
_PASSWORD_SPECIAL = re.compile(r"[!@#$%^&*()\-_=+\[\]{};:'\",.<>?/\\|`~]")


class UserCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    email: EmailStr
    password: str = Field(..., min_length=10, max_length=128)
    name: str = Field(..., min_length=2, max_length=120)
    phone: str = Field(..., min_length=7, max_length=20)
    role: Optional[str] = Field(default="cliente", max_length=32)
    cedula: Optional[str] = Field(default=None, max_length=20)
    pago_movil_bank: Optional[str] = Field(default=None, max_length=80)

    @field_validator("role")
    @classmethod
    def validate_self_register_role(cls, value: str | None) -> str:
        normalized = (value or "cliente").strip().lower()
        if normalized in {"conductor", "socio_conductor"}:
            return "conductor"
        return "cliente"

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return normalize_text(
            value,
            field_name="Nombre",
            max_length=120,
            empty_message="Nombre inválido",
            invalid_chars_message="Nombre contiene caracteres no permitidos",
        )

    @field_validator("password")
    @classmethod
    def validate_password_complexity(cls, value: str) -> str:
        if not _PASSWORD_UPPERCASE.search(value):
            raise ValueError("La contraseña debe contener al menos una letra mayúscula")
        if not _PASSWORD_DIGIT.search(value):
            raise ValueError("La contraseña debe contener al menos un número")
        if not _PASSWORD_SPECIAL.search(value):
            raise ValueError("La contraseña debe contener al menos un carácter especial")
        return value

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        return validate_phone_number(value)


class UserLogin(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)


class ForgotPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    token: str = Field(..., min_length=16, max_length=2048)
    new_password: str = Field(..., min_length=10, max_length=128)

    @field_validator("new_password")
    @classmethod
    def validate_new_password_complexity(cls, value: str) -> str:
        if not _PASSWORD_UPPERCASE.search(value):
            raise ValueError("La contraseña debe contener al menos una letra mayúscula")
        if not _PASSWORD_DIGIT.search(value):
            raise ValueError("La contraseña debe contener al menos un número")
        if not _PASSWORD_SPECIAL.search(value):
            raise ValueError("La contraseña debe contener al menos un carácter especial")
        return value



class UserProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: Optional[str] = Field(None, min_length=2, max_length=120)
    phone: Optional[str] = Field(None, min_length=7, max_length=20)
    picture: Optional[str] = Field(None, max_length=2048)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_text(
            value,
            field_name="Nombre",
            max_length=120,
            empty_message="Nombre inválido",
            invalid_chars_message="Nombre contiene caracteres no permitidos",
        )

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_phone_number(value)

    @field_validator("picture")
    @classmethod
    def validate_picture_url(cls, value: str | None) -> str | None:
        return validate_renderable_url(
            value,
            field_name="URL de foto",
            none_if_blank=True,
        )


class MFAVerifyRequest(BaseModel):
    otp: str = Field(..., min_length=6, max_length=6, pattern=r"^\d{6}$")


class GoogleSessionRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    session_id: str = Field(..., min_length=1, max_length=4096)


class RoleSwitchRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    role: str = Field(..., min_length=1, max_length=32)

    @field_validator("role")
    @classmethod
    def validate_target_role(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"cliente", "conductor"}:
            raise ValueError("Solo se permite cambiar entre cliente y conductor")
        return normalized


class User(BaseModel):
    model_config = ConfigDict(extra="ignore")
    user_id: str
    email: str
    name: str
    phone: Optional[str] = None
    picture: Optional[str] = None
    role: str = "user"
    sub_role: Optional[str] = None
    wallet_balance: float = 0.0
    wallet_held: float = 0.0
    status: str = "active"
    kyc_status: str = "pending"
    avg_rating: float = 5.0
    total_trips: int = 0
    created_at: datetime

    @model_validator(mode="before")
    @classmethod
    def strip_sensitive_fields(cls, values: dict) -> dict:
        if isinstance(values, dict):
            values.pop("password_hash", None)
            values.pop("hashed_password", None)
            values.pop("mfa_secret", None)
        return values


class KYCConductor(BaseModel):
    """KYC para Socio Conductor - Requiere todos los documentos"""

    cedula_url: str
    cedula_number: str
    license_url: str
    license_category: str
    medical_card_url: str
    medical_card_expiry: str
    circulation_card_url: str
    rcv_insurance_url: str
    rcv_expiry: str
    vehicle_photo_url: str


class KYCRepartidor(BaseModel):
    """KYC para Socio Repartidor - Documentos según vehículo"""

    cedula_url: str
    cedula_number: str
    frontal_photo_url: str
    license_url: Optional[str] = None
    circulation_card_url: Optional[str] = None


class SocioConductorRegister(BaseModel):
    """Registro de Socio Conductor (Movilidad Urbana)"""

    vehicle_type: str
    cedula_url: str
    cedula_number: str
    license_url: str
    license_category: str
    medical_card_url: str
    circulation_card_url: str
    rcv_insurance_url: str
    plate_number: str
    vehicle_brand: str
    vehicle_model: str
    vehicle_year: int
    vehicle_color: str
    vehicle_photo_url: str
    taxi_line_name: Optional[str] = None
    taxi_line_permit: Optional[str] = None


class SocioRepartidorRegister(BaseModel):
    """Registro de Socio Repartidor (Micromovilidad/Delivery)"""

    vehicle_type: str
    cedula_url: str
    cedula_number: str
    frontal_photo_url: str
    license_url: Optional[str] = None
    circulation_card_url: Optional[str] = None
    plate_number: Optional[str] = None
    vehicle_brand: Optional[str] = None
    vehicle_model: Optional[str] = None

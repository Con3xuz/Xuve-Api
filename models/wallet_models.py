import re
from datetime import datetime
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class TransactionType(str, Enum):
    """Tipos de transacción en la billetera (modelo P2P)"""

    RECHARGE = "RECHARGE"
    WITHDRAW = "WITHDRAW"
    HOLD = "HOLD"
    HOLD_RELEASE = "HOLD_RELEASE"
    HOLD_CHARGE = "HOLD_CHARGE"



_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]")
_REFERENCE_RE = re.compile(r"^[A-Za-z0-9@#\-_./\s]{4,80}$")
_PHONE_RE = re.compile(r"^[0-9+\-\s()]{7,20}$")
_CEDULA_RE = re.compile(r"^[A-Za-z]?-?[0-9]{5,11}$")


class WalletRecharge(BaseModel):
    # W-A10: ``extra="forbid"`` — el cliente no puede inyectar campos
    # adicionales (p.ej. ``provider_reference`` o ``status``) que pudieran
    # filtrarse a la lógica de aprobación.
    model_config = ConfigDict(extra="forbid")
    amount_bs: float = Field(..., gt=0)
    payment_method: Literal["pago_movil", "binance_pay", "zelle"]
    reference: str = Field(..., min_length=4, max_length=80)
    bank_name: Optional[str] = Field(default=None, max_length=80)
    phone: Optional[str] = Field(default=None, max_length=20)

    @field_validator("reference")
    @classmethod
    def validate_reference(cls, v: str) -> str:
        v = v.strip()
        if _CONTROL_CHARS_RE.search(v):
            raise ValueError("Referencia contiene caracteres no permitidos")
        if not _REFERENCE_RE.fullmatch(v):
            raise ValueError("Referencia inválida: solo se permiten alfanuméricos y #-_./")
        return v

    @field_validator("bank_name")
    @classmethod
    def validate_bank_name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        v = v.strip()
        if _CONTROL_CHARS_RE.search(v) or "<" in v or ">" in v:
            raise ValueError("Nombre de banco contiene caracteres no permitidos")
        return v or None

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        v = v.strip()
        if _CONTROL_CHARS_RE.search(v):
            raise ValueError("Teléfono contiene caracteres no permitidos")
        if not _PHONE_RE.fullmatch(v):
            raise ValueError("Formato de teléfono inválido")
        return v


class WalletWithdraw(BaseModel):
    model_config = ConfigDict(extra="ignore")
    amount_usd: float = Field(..., gt=0)
    bank_name: str = Field(..., min_length=2, max_length=80)
    phone: str = Field(..., min_length=7, max_length=20)
    cedula: str = Field(..., min_length=5, max_length=15)

    @field_validator("bank_name")
    @classmethod
    def validate_bank_name(cls, v: str) -> str:
        v = v.strip()
        if _CONTROL_CHARS_RE.search(v) or "<" in v or ">" in v:
            raise ValueError("Nombre de banco contiene caracteres no permitidos")
        return v

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, v: str) -> str:
        v = v.strip()
        if _CONTROL_CHARS_RE.search(v):
            raise ValueError("Teléfono contiene caracteres no permitidos")
        if not _PHONE_RE.fullmatch(v):
            raise ValueError("Formato de teléfono inválido")
        return v

    @field_validator("cedula")
    @classmethod
    def validate_cedula(cls, v: str) -> str:
        v = v.strip()
        if _CONTROL_CHARS_RE.search(v) or "<" in v or ">" in v:
            raise ValueError("Cédula contiene caracteres no permitidos")
        if not _CEDULA_RE.fullmatch(v):
            raise ValueError("Formato de cédula inválido (ej: V-12345678)")
        return v


class WalletHold(BaseModel):
    amount_usd: float
    reason: str  # rent_deposit, service_guarantee
    reference_id: str


class Transaction(BaseModel):
    model_config = ConfigDict(extra="ignore")
    transaction_id: str
    user_id: str
    amount_usd: float
    type: str  # Usar TransactionType enum values
    status: str  # pending, completed, failed
    reference: Optional[str] = None
    description: str
    created_at: datetime


class ExchangeRate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    rate_id: str
    usd_to_bs: float
    updated_at: datetime
    updated_by: str

from __future__ import annotations

import pytest
from pydantic import ValidationError

from application.services.communication_service import (
    CommunicationService,
    InvalidMessageError,
)
from application.services.kyc_service import KYCService, KYCServiceError
from models.kyc_models import KYCSubmitRequest
from models.market_models import OrderCreate, ProductCreate
from models.service_models import ServiceRequest
from models.user_models import UserCreate, UserProfileUpdate
from utils.security_validation import validate_renderable_url


def test_user_create_rejects_html_in_name() -> None:
    with pytest.raises(ValidationError):
        UserCreate(
            email="cliente@example.com",
            password="Password1!",
            name="<img src=x onerror=alert(1)>",
            phone="+58 412 123 4567",
        )


def test_user_profile_rejects_javascript_picture_url() -> None:
    with pytest.raises(ValidationError):
        UserProfileUpdate(picture="javascript:alert(1)")


def test_service_request_rejects_html_in_addresses_and_notes() -> None:
    with pytest.raises(ValidationError):
        ServiceRequest(
            service_type="movilidad",
            pickup_address="Plaza <script>alert(1)</script>",
            dropoff_address="Destino",
            notes="Sin notas",
        )

    with pytest.raises(ValidationError):
        ServiceRequest(
            service_type="movilidad",
            pickup_address="Plaza",
            dropoff_address="Destino",
            notes="<svg onload=alert(1)>",
        )


def test_service_request_normalizes_safe_text() -> None:
    payload = ServiceRequest(
        service_type=" movilidad ",
        pickup_address="  Plaza   Bolívar  ",
        dropoff_address="  Terminal  ",
        notes="  Cliente   espera afuera  ",
    )

    assert payload.service_type == "movilidad"
    assert payload.pickup_address == "Plaza Bolívar"
    assert payload.dropoff_address == "Terminal"
    assert payload.notes == "Cliente espera afuera"


def test_market_order_rejects_html_delivery_address() -> None:
    with pytest.raises(ValidationError):
        OrderCreate(
            store_id="store-1",
            items=[{"product_id": "product-1", "quantity": 1}],
            delivery_lat=8.59,
            delivery_lng=-71.14,
            delivery_address="<b>Casa</b>",
        )


def test_market_product_rejects_unsafe_image_url() -> None:
    with pytest.raises(ValidationError):
        ProductCreate(
            name="Producto",
            description="Descripción segura",
            price=1.5,
            category="comida",
            image_url="data:text/html,<script>alert(1)</script>",
        )


def test_renderable_url_allows_internal_paths_and_https() -> None:
    assert validate_renderable_url("/uploads/avatar.png") == "/uploads/avatar.png"
    assert validate_renderable_url("https://example.com/avatar.png") == "https://example.com/avatar.png"

def test_kyc_submit_accepts_pending_document_placeholders() -> None:
    safe_upload_url = "/api/uploads/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_1700000000.png"
    payload = KYCSubmitRequest(
        requested_role="cliente",
        personal_data={
            "cedula_number": "V-12345678",
            "cedula_front_url": "pending",
            "cedula_back_url": safe_upload_url,
            "selfie_url": "pending",
        },
    )

    assert payload.personal_data is not None
    assert payload.personal_data.cedula_front_url == "pending"
    assert payload.personal_data.cedula_back_url == safe_upload_url
    assert payload.personal_data.selfie_url == "pending"


@pytest.mark.parametrize(
    "document_url",
    [
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "/api/uploads/../secret.png",
        "/uploads/not-allowed.png",
        "https://example.com/%2e%2e/secret.png",
        "/api/uploads/<script>.png",
        "/api/uploads/plain.png",
    ],
)
def test_kyc_submit_rejects_unsafe_document_urls(document_url: str) -> None:
    with pytest.raises(ValidationError):
        KYCSubmitRequest(
            requested_role="cliente",
            personal_data={
                "cedula_number": "V-12345678",
                "cedula_front_url": document_url,
            },
        )


def test_kyc_document_extraction_rejects_explicit_unsafe_documents() -> None:
    with pytest.raises(KYCServiceError):
        KYCService._extract_documents(
            {
                "documents": [
                    {
                        "document_type": "<script>alert(1)</script>",
                        "document_url": "/api/uploads/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_1700000000.png",
                    }
                ]
            }
        )

    with pytest.raises(KYCServiceError):
        KYCService._extract_documents(
            {
                "documents": [
                    {
                        "document_type": "cedula",
                        "document_url": "javascript:alert(1)",
                    }
                ]
            }
        )


def test_chat_sanitizer_rejects_html_payload() -> None:
    with pytest.raises(InvalidMessageError):
        CommunicationService._sanitize_message_content("<script>alert(1)</script>")

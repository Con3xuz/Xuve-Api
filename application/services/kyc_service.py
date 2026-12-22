from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from api.canonical_contract import CANONICAL_ROLES, normalize_role_to_canonical_role

from infrastructure.models.kyc import KYCDocument, KYCRequest, KYCReview
from infrastructure.repositories.audit_log_repository import AuditLogRepository
from infrastructure.repositories.kyc_repository import KYCRepository
from utils.security_validation import normalize_text, validate_kyc_document_url

STATUS_INPUT_TO_DB = {
    "pendiente": "pendiente",
    "en_revision": "en_revision",
    "aprobado": "aprobado",
    "rechazado": "rechazado",
    "pending": "pendiente",
    "in_review": "en_revision",
    "approved": "aprobado",
    "rejected": "rechazado",
}

STATUS_DB_TO_API = {
    "pendiente": "pending",
    "en_revision": "in_review",
    "aprobado": "approved",
    "rechazado": "rejected",
}

KYC_ALLOWED_REQUESTED_ROLES = frozenset(
    {
        "cliente",
        "conductor",
        "repartidor",
        "comercio",
        "rent_owner",
        "carga_pesada",
        "line_admin",
        "chofer_linea",
        "medico",
    }
)

if not KYC_ALLOWED_REQUESTED_ROLES.issubset(CANONICAL_ROLES):
    raise RuntimeError("KYC_ALLOWED_REQUESTED_ROLES contains non-canonical roles")

# Sprint 3 — Strict per-role payload requirements. Keys are CANONICAL roles
# (post normalization). Each entry lists the sub-schema names that MUST be
# present in the submitted payload, and the minimum number of validated
# document URLs that must be extracted from those sub-schemas.
#
# Document counts assume the wizard submits real /api/uploads/ references for
# every required *_url field of the listed sub-schemas (see backend/models/
# kyc_models.py). The "pending" sentinel does NOT count toward the minimum:
# we want the user to actually upload files before sending the request to
# review.
_KYC_REQUIRED_SCHEMAS_BY_ROLE: dict[str, tuple[str, ...]] = {
    "conductor": ("personal_data", "driver_license", "vehicle_light"),
    "repartidor": ("personal_data", "driver_license", "vehicle_light"),
    "carga_pesada": ("personal_data", "driver_license", "medical_data", "vehicle_heavy"),
    "chofer_linea": ("personal_data", "driver_license", "medical_data", "vehicle_heavy"),
    "line_admin": ("personal_data", "company_data"),
    "comercio": ("personal_data", "store_data"),
    "rent_owner": ("personal_data", "rent_owner_data"),
    "medico": ("personal_data",),
    "cliente": ("personal_data",),
}

_KYC_MIN_DOCUMENTS_BY_ROLE: dict[str, int] = {
    "conductor": 5,       # cedula + license + circulation + rcv + vehicle photo
    "repartidor": 5,
    "carga_pesada": 6,    # adds medical certificate
    "chofer_linea": 6,
    "line_admin": 3,      # cedula + RIF + registro mercantil
    "comercio": 3,        # cedula + RIF + store exterior
    "rent_owner": 9,      # cedula + title + rcv + 6 photos (4 ext + 2 int)
    "medico": 1,
    "cliente": 1,
}


class KYCServiceError(Exception):
    """Base KYC service exception."""


class KYCRequestAlreadyExistsError(KYCServiceError):
    pass


class KYCRequestNotFoundError(KYCServiceError):
    pass


class InvalidKYCTransitionError(KYCServiceError):
    pass

class InvalidKYCDocumentError(KYCServiceError):
    pass


class KYCRoleAssignmentError(KYCServiceError):
    pass


class KYCService:
    def __init__(
        self,
        session: AsyncSession,
        kyc_repository: KYCRepository,
        audit_log_repository: AuditLogRepository | None = None,
    ):
        self.session = session
        self.kyc_repository = kyc_repository
        self.audit_log_repository = audit_log_repository or AuditLogRepository(session)

    async def submit_kyc_request(
        self,
        *,
        user_id: str,
        requested_role: str,
        payload: dict[str, Any],
        sub_role: str | None = None,
    ) -> dict[str, Any]:
        user_uuid = self._parse_uuid(user_id)
        if not requested_role or not str(requested_role).strip():
            raise KYCServiceError("requested_role es requerido")

        if not isinstance(payload, dict):
            raise KYCServiceError("payload KYC inválido")

        active_request = await self.kyc_repository.find_active_request_for_user(user_id=user_uuid)
        if active_request:
            raise KYCRequestAlreadyExistsError(
                "Ya existe una solicitud KYC pendiente o en revisión"
            )

        normalized_role = self._normalize_role(
            requested_role,
            allow_legacy_alias=False,
        )

        # Sprint 3 — Strict per-role schema enforcement. The Pydantic input
        # model only knows the *shape* of each sub-schema; the business rule
        # "a conductor MUST provide personal_data + driver_license +
        # vehicle_light" lives here. Reject early so we never persist an
        # unreviewable / partial KYC request.
        # Bicicleta / monopatín en rol repartidor no requieren placa ni licencia vial
        is_micromobility_courier = (
            normalized_role == "repartidor"
            and isinstance(sub_role, str)
            and sub_role.strip().lower() in {"bicicleta", "monopatin_electrico", "monopatín_electrico"}
        )
        if is_micromobility_courier:
            if not isinstance(payload.get("personal_data"), dict) or not payload.get("personal_data"):
                raise KYCServiceError(
                    "Faltan secciones obligatorias para el rol 'repartidor': personal_data"
                )
        else:
            self._enforce_required_schemas(normalized_role, payload)

        extracted_documents = self._extract_documents(payload)
        if is_micromobility_courier:
            real_docs = [doc for doc in extracted_documents if doc[1] != "pending"]
            if len(real_docs) < 1:
                raise InvalidKYCDocumentError(
                    "El rol 'repartidor' en bicicleta/monopatín requiere al menos 1 documento válido."
                )
        else:
            self._enforce_minimum_documents(normalized_role, extracted_documents)

        notes = self._build_notes(
            requested_role=normalized_role,
            requested_role_original=requested_role,
            sub_role=sub_role,
        )

        try:
            request = await self.kyc_repository.create_request(
                user_id=user_uuid,
                status="pendiente",
                submitted_at=datetime.now(timezone.utc),
                notes=notes,
            )
            documents: list[KYCDocument] = []
            for document_type, document_url in extracted_documents:
                documents.append(
                    await self.kyc_repository.create_document(
                        kyc_request_id=request.id,
                        document_type=document_type,
                        document_url=document_url,
                        status="pendiente",
                    )
                )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        return self._serialize_request(
            request=request,
            documents=documents,
            reviews=[],
        )

    @staticmethod
    def _enforce_required_schemas(
        normalized_role: str, payload: dict[str, Any]
    ) -> None:
        required = _KYC_REQUIRED_SCHEMAS_BY_ROLE.get(normalized_role)
        if required is None:
            raise KYCRoleAssignmentError(
                f"requested_role no soportado para validación KYC: {normalized_role}"
            )
        missing: list[str] = []
        for schema_name in required:
            value = payload.get(schema_name)
            if not isinstance(value, dict) or not value:
                missing.append(schema_name)
        if missing:
            raise KYCServiceError(
                f"Faltan secciones obligatorias para el rol '{normalized_role}': "
                + ", ".join(missing)
            )

    @staticmethod
    def _enforce_minimum_documents(
        normalized_role: str, documents: list[tuple[str, str]]
    ) -> None:
        minimum = _KYC_MIN_DOCUMENTS_BY_ROLE.get(normalized_role, 1)
        # The "pending" sentinel is permitted in the input model so the wizard
        # can save drafts, but it must NOT count as a real submitted document.
        real_docs = [doc for doc in documents if doc[1] != "pending"]
        if len(real_docs) < minimum:
            raise InvalidKYCDocumentError(
                f"El rol '{normalized_role}' requiere al menos {minimum} "
                f"documentos válidos; se recibieron {len(real_docs)}."
            )

    async def review_kyc_request(
        self,
        *,
        kyc_request_id: str,
        reviewer_user_id: str,
        decision: str,
        comments: str | None = None,
    ) -> dict[str, Any]:
        request_uuid = self._parse_uuid(kyc_request_id)
        reviewer_uuid = self._parse_uuid(reviewer_user_id)
        decision_db = self._status_to_db(decision)

        if decision_db not in {"en_revision", "aprobado", "rechazado"}:
            raise InvalidKYCTransitionError("Decisión inválida para revisión KYC")

        assigned_role: str | None = None
        try:
            request = await self.kyc_repository.get_request_by_id(
                kyc_request_id=request_uuid,
                for_update=True,
                include_documents=True,
                include_reviews=True,
            )
            if not request:
                raise KYCRequestNotFoundError("Solicitud KYC no encontrada")
            if request.status in {"aprobado", "rechazado"}:
                raise InvalidKYCTransitionError("La solicitud KYC ya fue procesada")

            await self.kyc_repository.create_review(
                kyc_request_id=request.id,
                reviewer_user_id=reviewer_uuid,
                decision=decision_db,
                comments=comments,
            )

            resolved_at = (
                datetime.now(timezone.utc)
                if decision_db in {"aprobado", "rechazado"}
                else None
            )
            await self.kyc_repository.update_request(
                request=request,
                status=decision_db,
                resolved_at=resolved_at,
            )

            await self.kyc_repository.update_documents_status(
                kyc_request_id=request.id,
                status=decision_db,
                rejection_reason=comments if decision_db == "rechazado" else None,
            )

            if decision_db == "aprobado":
                target_role = self._resolve_requested_role(request)
                role = await self.kyc_repository.get_role_by_name(name=target_role)
                if role is None:
                    role = await self.kyc_repository.create_role(
                        name=target_role,
                        description=f"Rol aprobadado por KYC: {target_role}",
                    )
                await self.kyc_repository.replace_user_roles(
                    user_id=request.user_id,
                    role_id=role.id,
                )
                assigned_role = role.name

            await self.audit_log_repository.create_log(
                actor_id=reviewer_uuid,
                action=f"kyc_review_{decision_db}",
                target_entity="kyc_request",
                target_id=request.id,
                details={
                    "kyc_request_id": str(request.id),
                    "request_user_id": str(request.user_id),
                    "decision": decision_db,
                    "comments": comments or "",
                    "assigned_role": assigned_role,
                },
            )

            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        refreshed = await self.kyc_repository.get_request_by_id(
            kyc_request_id=request_uuid,
            include_documents=True,
            include_reviews=True,
        )
        if not refreshed:
            raise KYCRequestNotFoundError("Solicitud KYC no encontrada")

        return {
            "kyc_request": self._serialize_request(
                request=refreshed,
                documents=refreshed.documents,
                reviews=refreshed.reviews,
            ),
            "assigned_role": assigned_role,
        }

    async def get_latest_request_for_user(self, *, user_id: str) -> dict[str, Any] | None:
        user_uuid = self._parse_uuid(user_id)
        request = await self.kyc_repository.get_latest_request_for_user(user_id=user_uuid)
        if not request:
            return None
        return self._serialize_request(
            request=request,
            documents=request.documents,
            reviews=request.reviews,
        )

    async def get_request_detail(self, *, kyc_request_id: str) -> dict[str, Any]:
        request_uuid = self._parse_uuid(kyc_request_id)
        request = await self.kyc_repository.get_request_by_id(kyc_request_id=request_uuid)
        if not request:
            raise KYCRequestNotFoundError("Solicitud KYC no encontrada")
        return self._serialize_request(
            request=request,
            documents=request.documents,
            reviews=request.reviews,
        )

    async def list_requests(
        self,
        *,
        status: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        statuses_db: list[str] | None = None
        if status and status != "all":
            statuses_db = [self._status_to_db(status)]

        requests = await self.kyc_repository.list_requests(statuses=statuses_db, limit=limit)
        serialized = [
            self._serialize_request(
                request=request,
                documents=request.documents,
                reviews=request.reviews,
            )
            for request in requests
        ]
        return {
            "requests": serialized,
            "total": len(serialized),
            "pending_count": len([r for r in serialized if r.get("status") == "pending"]),
            "approved_count": len([r for r in serialized if r.get("status") == "approved"]),
            "rejected_count": len([r for r in serialized if r.get("status") == "rejected"]),
        }

    def _resolve_requested_role(self, request: KYCRequest) -> str:
        metadata = self._load_notes(request.notes)
        requested_role = metadata.get("requested_role") or metadata.get(
            "requested_role_original"
        )
        if not requested_role:
            raise KYCRoleAssignmentError(
                "La solicitud KYC no contiene requested_role para asignar"
            )
        return self._normalize_role(
            str(requested_role),
            allow_legacy_alias=True,
        )

    def _serialize_request(
        self,
        *,
        request: KYCRequest,
        documents: list[KYCDocument] | None,
        reviews: list[KYCReview] | None,
    ) -> dict[str, Any]:
        safe_documents = documents or []
        safe_reviews = reviews or []
        metadata = self._load_notes(request.notes)
        rejection_reason = self._resolve_rejection_reason(safe_reviews)

        return {
            "kyc_id": str(request.id),
            "user_id": str(request.user_id),
            "status": STATUS_DB_TO_API.get(request.status, request.status),
            "status_db": request.status,
            "requested_role": metadata.get("requested_role_original")
            or metadata.get("requested_role"),
            "normalized_role": metadata.get("requested_role"),
            "sub_role": metadata.get("sub_role"),
            "submitted_at": request.submitted_at.isoformat() if request.submitted_at else None,
            "reviewed_at": request.resolved_at.isoformat() if request.resolved_at else None,
            "rejection_reason": rejection_reason,
            "documents": [self._serialize_document(document) for document in safe_documents],
            "reviews": [self._serialize_review(review) for review in safe_reviews],
            "created_at": request.created_at.isoformat() if request.created_at else None,
            "updated_at": request.updated_at.isoformat() if request.updated_at else None,
        }

    @staticmethod
    def _serialize_document(document: KYCDocument) -> dict[str, Any]:
        return {
            "document_id": str(document.id),
            "kyc_id": str(document.kyc_request_id),
            "document_type": document.document_type,
            "document_url": document.document_url,
            "status": STATUS_DB_TO_API.get(document.status, document.status),
            "status_db": document.status,
            "rejection_reason": document.rejection_reason,
            "created_at": document.created_at.isoformat() if document.created_at else None,
            "updated_at": document.updated_at.isoformat() if document.updated_at else None,
        }

    @staticmethod
    def _serialize_review(review: KYCReview) -> dict[str, Any]:
        return {
            "review_id": str(review.id),
            "kyc_id": str(review.kyc_request_id),
            "reviewer_user_id": str(review.reviewer_user_id),
            "decision": STATUS_DB_TO_API.get(review.decision, review.decision),
            "decision_db": review.decision,
            "comments": review.comments,
            "created_at": review.created_at.isoformat() if review.created_at else None,
            "updated_at": review.updated_at.isoformat() if review.updated_at else None,
        }

    @staticmethod
    def _resolve_rejection_reason(reviews: list[KYCReview]) -> str | None:
        for review in reversed(reviews):
            if review.decision == "rechazado" and review.comments:
                return review.comments
        return None

    @staticmethod
    def _status_to_db(raw_status: str) -> str:
        status = str(raw_status).strip().lower()
        if status not in STATUS_INPUT_TO_DB:
            raise KYCServiceError(f"Estado KYC inválido: {raw_status}")
        return STATUS_INPUT_TO_DB[status]

    @staticmethod
    def _normalize_role(raw_role: str, *, allow_legacy_alias: bool) -> str:
        normalized = str(raw_role).strip().lower()
        if not normalized:
            raise KYCRoleAssignmentError("requested_role inválido")

        canonical_role = normalize_role_to_canonical_role(
            normalized,
            logger=None,
            context="kyc.requested_role_input",
        )

        if not allow_legacy_alias and canonical_role != normalized:
            raise KYCRoleAssignmentError(
                "requested_role debe usar un identificador canónico"
            )
        if canonical_role not in KYC_ALLOWED_REQUESTED_ROLES:
            raise KYCRoleAssignmentError(f"requested_role inválido: {raw_role}")
        return canonical_role

    @staticmethod
    def _build_notes(
        *,
        requested_role: str,
        requested_role_original: str,
        sub_role: str | None,
    ) -> str:
        # Only store role metadata — full payload deliberately excluded to prevent PII in DB
        notes_payload = {
            "requested_role": requested_role,
            "requested_role_original": requested_role_original,
            "sub_role": sub_role,
        }
        return json.dumps(notes_payload, ensure_ascii=False)

    @staticmethod
    def _load_notes(notes: str | None) -> dict[str, Any]:
        if not notes:
            return {}
        try:
            data = json.loads(notes)
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {"raw_notes": notes}

    @staticmethod
    def _extract_documents(payload: dict[str, Any]) -> list[tuple[str, str]]:
        documents: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()

        def add_document(raw_doc_type: Any, raw_doc_url: Any) -> None:
            try:
                doc_type = normalize_text(
                    raw_doc_type,
                    field_name="Tipo de documento",
                    max_length=120,
                    invalid_chars_message="Tipo de documento contiene caracteres no permitidos",
                )
                doc_url = validate_kyc_document_url(
                    raw_doc_url,
                    field_name="URL del documento",
                )
            except ValueError as exc:
                raise InvalidKYCDocumentError(str(exc)) from exc
            if doc_url is None:
                return
            pair = (doc_type, doc_url)
            if pair not in seen:
                seen.add(pair)
                documents.append(pair)

        explicit_documents = payload.get("documents")
        if isinstance(explicit_documents, list):
            for item in explicit_documents:
                if not isinstance(item, dict):
                    continue
                doc_type = str(item.get("type") or item.get("document_type") or "").strip()
                doc_url = str(item.get("url") or item.get("document_url") or "").strip()
                if not doc_type or not doc_url:
                    continue
                add_document(doc_type, doc_url)

        def walk(value: Any, path: str = "") -> None:
            if isinstance(value, dict):
                for key, nested in value.items():
                    nested_path = f"{path}.{key}" if path else key
                    if (
                        isinstance(nested, str)
                        and nested.strip()
                        and key.lower().endswith("_url")
                    ):
                        doc_type = nested_path.replace(".", "_")
                        add_document(doc_type, nested)
                    else:
                        walk(nested, nested_path)
            elif isinstance(value, list):
                for index, nested in enumerate(value):
                    walk(nested, f"{path}[{index}]")

        walk(payload)
        return documents

    @staticmethod
    def _parse_uuid(raw_value: str) -> uuid.UUID:
        try:
            return uuid.UUID(str(raw_value))
        except (ValueError, TypeError) as exc:
            raise KYCServiceError("Identificador inválido") from exc

import asyncio
import logging
from collections import defaultdict
from datetime import datetime, timezone
import os
import re
import uuid

import anyio
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from infrastructure.database import get_async_session
from infrastructure.models.identity import User, UserUpload
from infrastructure.models.market import DeliveryAssignment, Order, Store
from infrastructure.models.mobility import Service
from utils.auth import get_current_user
from utils.observability import get_logger
from utils.rate_limiter import get_user_and_ip_rate_limit_key, limiter
from utils.security_validation import validate_renderable_url
from utils.signed_upload_url import (
    DEFAULT_TTL_SECONDS,
    sign_upload_url,
    verify_upload_signature,
)

_logger = get_logger(__name__)

# ── Per-IP quarantine rejection tracking ────────────────────────────────────
# Tracks timestamps of quarantine rejections per source IP (in-memory, single-worker).
# For multi-worker deployments replace with a Redis counter.
_QUARANTINE_REJECTION_THRESHOLD: int = int(
    os.getenv("QUARANTINE_REJECTION_THRESHOLD", "5")
)
_QUARANTINE_REJECTION_WINDOW_SECONDS: int = int(
    os.getenv("QUARANTINE_REJECTION_WINDOW_SECONDS", str(3600))
)
_quarantine_rejections: dict[str, list[float]] = defaultdict(list)
_quarantine_rejections_lock = asyncio.Lock()


async def _record_quarantine_rejection(client_ip: str, filename: str) -> None:
    """Record a quarantine rejection for client_ip.

    Prunes the sliding window, then logs CRITICAL if the rejection count
    for this IP reaches _QUARANTINE_REJECTION_THRESHOLD within the window.
    """
    now = datetime.now(timezone.utc).timestamp()
    window_cutoff = now - _QUARANTINE_REJECTION_WINDOW_SECONDS

    async with _quarantine_rejections_lock:
        timestamps = _quarantine_rejections[client_ip]
        timestamps[:] = [t for t in timestamps if t > window_cutoff]
        timestamps.append(now)
        count = len(timestamps)

    if count >= _QUARANTINE_REJECTION_THRESHOLD:
        _logger.critical(
            "security.quarantine.repeated_rejection_threshold_exceeded",
            extra={
                "extra_fields": {
                    "event": "security.quarantine.repeated_rejection_threshold_exceeded",
                    "client_ip": client_ip,
                    "rejection_count": count,
                    "threshold": _QUARANTINE_REJECTION_THRESHOLD,
                    "window_seconds": _QUARANTINE_REJECTION_WINDOW_SECONDS,
                    "filename": filename,
                }
            },
        )

# ── Configuración desde entorno ───────────────────────────────────────────────
_CLAMD_HOST: str = os.getenv("CLAMD_HOST", "")
_CLAMD_PORT: int = int(os.getenv("CLAMD_PORT", "3310"))
_AV_REQUIRED: bool = os.getenv("AV_REQUIRED", "false").lower() == "true"

_raw_upload_dir = os.getenv("UPLOAD_DIR", "uploads")
UPLOAD_DIR = os.path.abspath(_raw_upload_dir)
QUARANTINE_DIR = os.path.join(UPLOAD_DIR, "quarantine")
os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(QUARANTINE_DIR, exist_ok=True)

# ── Restricciones de seguridad ────────────────────────────────────────────────
MAX_FILE_SIZE = 5 * 1024 * 1024       # 5 MB por archivo
CHUNK_SIZE = 64 * 1024                # 64 KB por chunk (streaming)
MAX_FILES_PER_USER = 10               # máximo archivos por usuario
MAX_BYTES_PER_USER = 50 * 1024 * 1024 # 50 MB total por usuario
ACTIVE_DELIVERY_ASSIGNMENT_STATUSES = ("aceptado", "recogida", "entregada")

# Whitelist: extensión → (content-type, magic-bytes verificador).
# El content-type lo declaramos nosotros al servir; no confiamos en el cliente.
ALLOWED = {
    "jpg":  "image/jpeg",
    "jpeg": "image/jpeg",
    "png":  "image/png",
    "webp": "image/webp",
    "pdf":  "application/pdf",
}

STORED_UPLOAD_FILENAME_PATTERN = re.compile(
    r"^[a-f0-9]{32}_[0-9]{10,}\.(?:jpg|jpeg|png|webp|pdf)$"
)

# Magic bytes para cada tipo — leídos de los primeros 12 bytes del archivo real.
# No confiamos en la extensión ni en el Content-Type enviado por el cliente.
_MAGIC: dict[str, bytes | tuple] = {
    "jpeg": b"\xFF\xD8\xFF",
    "jpg":  b"\xFF\xD8\xFF",
    "png":  b"\x89PNG\r\n\x1a\n",
    # WEBP: bytes[0:4]=="RIFF" y bytes[8:12]=="WEBP"
    "webp": ("RIFF", "WEBP"),
    "pdf":  b"%PDF-",
}


def _av_scan(file_path: str) -> None:
    """Scan file_path with ClamAV via pyclamd.

    Behavior is controlled by two env vars:
      CLAMD_HOST  — hostname/IP of clamd (empty = AV disabled).
      AV_REQUIRED — if "true", raise HTTP 503 when AV is unavailable instead of allowing.

    Raises HTTP 400 if ClamAV reports the file as infected.
    Raises HTTP 503 if AV is required but unavailable/unconfigured.
    """
    if not _CLAMD_HOST:
        if _AV_REQUIRED:
            raise HTTPException(
                status_code=503,
                detail="Servicio AV no configurado. Establezca CLAMD_HOST.",
            )
        _logger.warning(
            "security.av.disabled",
            extra={"extra_fields": {"reason": "CLAMD_HOST not set", "file": file_path}},
        )
        return

    try:
        import pyclamd  # optional dependency — pip install pyclamd
    except ImportError:
        if _AV_REQUIRED:
            raise HTTPException(
                status_code=503,
                detail="pyclamd no instalado. Ejecute: pip install pyclamd",
            )
        _logger.warning(
            "security.av.pyclamd_missing",
            extra={"extra_fields": {"file": file_path}},
        )
        return

    try:
        cd = pyclamd.ClamdNetworkSocket(host=_CLAMD_HOST, port=_CLAMD_PORT)
        result = cd.scan_file(file_path)
    except pyclamd.ConnectionError as exc:
        if _AV_REQUIRED:
            raise HTTPException(
                status_code=503,
                detail=f"No se puede conectar al servicio ClamAV en {_CLAMD_HOST}:{_CLAMD_PORT}",
            ) from exc
        _logger.warning(
            "security.av.connection_failed",
            extra={"extra_fields": {"host": _CLAMD_HOST, "port": _CLAMD_PORT, "error": str(exc)}},
        )
        return

    if result is not None:
        # result = {file_path: ('FOUND', 'Virus.Name')} when infected
        threat = next(iter(result.values()), ("FOUND", "unknown"))[1]
        _logger.critical(
            "security.av.threat_detected",
            extra={"extra_fields": {"file": file_path, "threat": threat}},
        )
        raise HTTPException(
            status_code=400,
            detail="Archivo rechazado: contenido detectado como malicioso.",
        )


def _verify_magic(header: bytes, ext: str) -> bool:
    sig = _MAGIC.get(ext)
    if sig is None:
        return False
    if isinstance(sig, tuple):
        # WEBP: RIFF????WEBP
        return (
            len(header) >= 12
            and header[:4] == sig[0].encode()
            and header[8:12] == sig[1].encode()
        )
    return header[: len(sig)] == sig


def _validate_stored_upload_filename(filename: str) -> str:
    safe_name = os.path.basename(filename)
    if not safe_name or safe_name != filename:
        raise HTTPException(status_code=400, detail="Nombre de archivo inválido")
    if not STORED_UPLOAD_FILENAME_PATTERN.fullmatch(safe_name):
        raise HTTPException(status_code=400, detail="Nombre de archivo inválido")
    return safe_name


def _build_upload_url(filename: str) -> str:
    safe_name = _validate_stored_upload_filename(filename)
    safe_url = validate_renderable_url(
        f"/api/uploads/{safe_name}",
        field_name="URL de archivo",
    )
    if not isinstance(safe_url, str):
        raise HTTPException(status_code=400, detail="URL de archivo inválida")
    return safe_url

router = APIRouter(prefix="/upload", tags=["Upload"])
uploads_router = APIRouter(tags=["Uploads Static"])

def _parse_optional_uuid(raw_value: str | None, *, field_name: str) -> uuid.UUID | None:
    if raw_value is None or str(raw_value).strip() == "":
        return None
    try:
        return uuid.UUID(str(raw_value))
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=f"{field_name} inválido") from exc


async def _resolve_context_authorized_users(
    session: AsyncSession,
    *,
    service_uuid: uuid.UUID | None,
    order_uuid: uuid.UUID | None,
) -> set[uuid.UUID]:
    authorized_groups: list[set[uuid.UUID]] = []

    if service_uuid is not None:
        result = await session.execute(select(Service).where(Service.id == service_uuid))
        service = result.scalar_one_or_none()
        if service is None:
            raise HTTPException(status_code=404, detail="Servicio no encontrado")
        service_users: set[uuid.UUID] = {service.client_id}
        if service.assigned_driver_id is not None:
            service_users.add(service.assigned_driver_id)
        authorized_groups.append(service_users)

    if order_uuid is not None:
        result = await session.execute(select(Order).where(Order.id == order_uuid))
        order = result.scalar_one_or_none()
        if order is None:
            raise HTTPException(status_code=404, detail="Pedido no encontrado")
        order_users: set[uuid.UUID] = {order.client_id}
        store_result = await session.execute(select(Store).where(Store.id == order.store_id))
        store = store_result.scalar_one_or_none()
        if store is not None:
            order_users.add(store.owner_id)
        assignments_result = await session.execute(
            select(DeliveryAssignment.driver_id).where(
                DeliveryAssignment.order_id == order_uuid,
                DeliveryAssignment.status.in_(ACTIVE_DELIVERY_ASSIGNMENT_STATUSES),
            )
        )
        for driver_id in assignments_result.scalars():
            order_users.add(driver_id)
        authorized_groups.append(order_users)

    if not authorized_groups:
        return set()

    authorized_users = set(authorized_groups[0])
    for users in authorized_groups[1:]:
        authorized_users &= users
    return authorized_users


async def _verify_uploader_context_authorization(
    session: AsyncSession,
    *,
    uploader_user_id: uuid.UUID,
    service_uuid: uuid.UUID | None,
    order_uuid: uuid.UUID | None,
) -> None:
    if service_uuid is None and order_uuid is None:
        return
    authorized_users = await _resolve_context_authorized_users(
        session,
        service_uuid=service_uuid,
        order_uuid=order_uuid,
    )
    if uploader_user_id not in authorized_users:
        raise HTTPException(status_code=403, detail="No autorizado para este contexto de archivo")


async def _check_quota_with_incoming_bytes(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    incoming_bytes: int,
) -> None:
    """Reserva cuota de forma atómica bajo lock por usuario."""
    if incoming_bytes <= 0:
        raise HTTPException(status_code=400, detail="Tamaño de archivo inválido")

    user_result = await session.execute(
        select(User.id).where(User.id == user_id).with_for_update()
    )
    if user_result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")
    result = await session.execute(
        select(
            func.count(UserUpload.id),
            func.coalesce(func.sum(UserUpload.file_size), 0),
        ).where(UserUpload.user_id == user_id)
    )
    file_count, total_bytes = result.one()
    projected_files = int(file_count or 0) + 1
    projected_bytes = int(total_bytes or 0) + incoming_bytes

    if projected_files > MAX_FILES_PER_USER:
        raise HTTPException(
            status_code=429,
            detail=f"Cuota superada: máximo {MAX_FILES_PER_USER} archivos por usuario.",
        )
    if projected_bytes > MAX_BYTES_PER_USER:
        raise HTTPException(
            status_code=429,
            detail=f"Cuota superada: máximo {MAX_BYTES_PER_USER // (1024*1024)} MB por usuario.",
        )

@limiter.limit("10/minute", key_func=get_user_and_ip_rate_limit_key)
@router.post("/image")
async def upload_image(
    request: Request,
    file: UploadFile = File(...),
    service_id: str | None = Form(default=None),
    order_id: str | None = Form(default=None),
    user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_async_session),
):
    """
    Sube una imagen o PDF.
    - Valida magic bytes reales (no confía en Content-Type del cliente).
    - Límite: 5 MB por archivo, cuota 10 archivos / 50 MB por usuario.
    - Nombre de salida: UUID aleatorio (evita path traversal y RCE).
    """
    _ = request
    user_uuid = uuid.UUID(user["user_id"])
    service_uuid = _parse_optional_uuid(service_id, field_name="service_id")
    order_uuid = _parse_optional_uuid(order_id, field_name="order_id")

    # 1. Validar extensión
    if not file.filename or "." not in file.filename:
        raise HTTPException(status_code=400, detail="El archivo no tiene extensión válida")

    original_name = os.path.basename(file.filename)
    ext = original_name.rsplit(".", 1)[-1].lower()

    if ext not in ALLOWED:
        raise HTTPException(
            status_code=400,
            detail=f"Extensión no permitida. Permitidas: {', '.join(ALLOWED.keys())}",
        )

    # 2. Verificar magic bytes reales (lee primeros 12 bytes, luego rebobina)
    header = await file.read(12)
    if not _verify_magic(header, ext):
        raise HTTPException(
            status_code=400,
            detail=f"El contenido real del archivo no corresponde a la extensión '.{ext}'.",
        )
    await file.seek(0)
    # 3. Verificar autorización contextual exacta (si aplica)
    await _verify_uploader_context_authorization(
        session,
        uploader_user_id=user_uuid,
        service_uuid=service_uuid,
        order_uuid=order_uuid,
    )

    # 4. Generar nombre seguro (UUID + timestamp; sin nombre original)
    unique_filename = (
        f"{uuid.uuid4().hex}_{int(datetime.now(timezone.utc).timestamp())}.{ext}"
    )

    # 5. Resolver rutas y confirmar que quedan en sus directorios correctos
    quarantine_path = os.path.realpath(os.path.join(QUARANTINE_DIR, unique_filename))
    file_path = os.path.realpath(os.path.join(UPLOAD_DIR, unique_filename))
    if not quarantine_path.startswith(QUARANTINE_DIR + os.sep):
        raise HTTPException(status_code=400, detail="Ruta de cuarentena inválida")
    if not file_path.startswith(UPLOAD_DIR + os.sep) and file_path != UPLOAD_DIR:
        raise HTTPException(status_code=400, detail="Ruta de destino inválida")

    # 6. Escribir en CUARENTENA por chunks (64 KB) — archivo aislado del público
    total_bytes = 0
    try:
        async with await anyio.open_file(quarantine_path, "wb") as dest:
            while True:
                chunk = await file.read(CHUNK_SIZE)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > MAX_FILE_SIZE:
                    break
                await dest.write(chunk)
    except Exception:
        if os.path.isfile(quarantine_path):
            os.unlink(quarantine_path)
        raise

    if total_bytes > MAX_FILE_SIZE:
        if os.path.isfile(quarantine_path):
            os.unlink(quarantine_path)
        raise HTTPException(
            status_code=400,
            detail=f"Archivo demasiado grande. Máximo {MAX_FILE_SIZE // (1024*1024)} MB",
        )

    # 7. Verificación de integridad desde disco (belt-and-suspenders sobre el stream)
    try:
        async with await anyio.open_file(quarantine_path, "rb") as f:
            disk_header = await f.read(12)
    except Exception:
        if os.path.isfile(quarantine_path):
            os.unlink(quarantine_path)
        raise

    if not _verify_magic(disk_header, ext):
        os.unlink(quarantine_path)
        client_ip = request.client.host if request.client else "unknown"
        await _record_quarantine_rejection(client_ip, unique_filename)
        raise HTTPException(
            status_code=400,
            detail="Integridad del archivo fallida: los magic bytes en disco no coinciden.",
        )

    # 8. Escaneo de antivirus (placeholder — ver función _av_scan para integrar ClamAV)
    try:
        _av_scan(quarantine_path)
    except HTTPException:
        if os.path.isfile(quarantine_path):
            os.unlink(quarantine_path)
        client_ip = request.client.host if request.client else "unknown"
        await _record_quarantine_rejection(client_ip, unique_filename)
        raise

    # 9. Chequeo + reserva de cuota atómica y persistencia de contexto exacto
    record = UserUpload(
        id=uuid.uuid4(),
        user_id=user_uuid,
        service_id=service_uuid,
        order_id=order_uuid,
        filename=unique_filename,
        original_ext=ext,
        file_size=total_bytes,
    )
    try:
        await _check_quota_with_incoming_bytes(
            session,
            user_id=user_uuid,
            incoming_bytes=total_bytes,
        )
        session.add(record)
        await session.flush()
        # Mover desde cuarentena a carpeta pública solo si todo validó OK
        await anyio.to_thread.run_sync(os.replace, quarantine_path, file_path)
        await session.commit()
    except HTTPException:
        await session.rollback()
        if os.path.isfile(quarantine_path):
            os.unlink(quarantine_path)
        if os.path.isfile(file_path):
            os.unlink(file_path)
        raise
    except Exception:
        await session.rollback()
        if os.path.isfile(quarantine_path):
            os.unlink(quarantine_path)
        if os.path.isfile(file_path):
            os.unlink(file_path)
        raise

    signed_url = sign_upload_url(
        filename=unique_filename,
        user_id=str(user["user_id"]),
        ttl=DEFAULT_TTL_SECONDS,
    )
    return {
        "url": _build_upload_url(unique_filename),
        "signed_url": signed_url,
        "expires_in": DEFAULT_TTL_SECONDS,
        "filename": unique_filename,
        "content_type": ALLOWED[ext],
        "size": total_bytes,
    }

@limiter.limit("30/minute", key_func=get_user_and_ip_rate_limit_key)
@uploads_router.get("/uploads/{filename}")
async def get_uploaded_file(
    request: Request,
    filename: str,
    user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_async_session),
):
    """
    Sirve un archivo subido. Requiere JWT.
    Acceso permitido si:
      (a) el usuario es quien subió el archivo, o
      (b) ambos pertenecen al contexto exacto (service_id/order_id) del archivo.
    """
    # 1. Sanitizar nombre y patrón del archivo almacenado
    safe_name = _validate_stored_upload_filename(filename)
    ext = safe_name.rsplit(".", 1)[-1].lower()
    if ext not in ALLOWED:
        raise HTTPException(status_code=400, detail="Tipo de archivo no permitido")

    # 1.b PII-A1: si la request trae signed URL params, validarlos antes que
    # cualquier acceso a DB. URL caducada o firmada para otro usuario → 403,
    # incluso si el JWT es válido.
    sig = request.query_params.get("s")
    if sig is not None:
        sig_user = request.query_params.get("u", "")
        sig_expires = request.query_params.get("e")
        if not verify_upload_signature(
            filename=safe_name,
            user_id=sig_user,
            expires=sig_expires,
            signature=sig,
        ):
            raise HTTPException(status_code=403, detail="URL firmada inválida o expirada")
        if sig_user != str(user["user_id"]):
            raise HTTPException(status_code=403, detail="URL firmada para otro usuario")

    # 2. Buscar registro en DB
    result = await session.execute(
        select(UserUpload).where(UserUpload.filename == safe_name)
    )
    record = result.scalar_one_or_none()
    if record is None:
        raise HTTPException(status_code=404, detail="Archivo no encontrado")

    current_uuid = uuid.UUID(user["user_id"])
    owner_uuid = record.user_id

    # 3. Verificar autorización (el propietario, administradores, o participantes del servicio/pedido)
    is_admin_viewer = user.get("role") in {"admin", "admin_ops", "admin_kyc"}
    if current_uuid != owner_uuid and not is_admin_viewer:
        if record.service_id is None and record.order_id is None:
            raise HTTPException(status_code=403, detail="Acceso denegado")
        authorized_users = await _resolve_context_authorized_users(
            session,
            service_uuid=record.service_id,
            order_uuid=record.order_id,
        )
        if current_uuid not in authorized_users or owner_uuid not in authorized_users:
            raise HTTPException(status_code=403, detail="Acceso denegado")

    # 4. Resolver ruta real y confirmar que vive dentro de UPLOAD_DIR
    file_path = os.path.realpath(os.path.join(UPLOAD_DIR, safe_name))
    if not file_path.startswith(UPLOAD_DIR + os.sep):
        raise HTTPException(status_code=400, detail="Acceso denegado")

    if not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail="Archivo no encontrado en disco")

    return FileResponse(file_path, media_type=ALLOWED[ext])

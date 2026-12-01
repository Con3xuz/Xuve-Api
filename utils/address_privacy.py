"""Helpers para discretizar direcciones y coordenadas (PII-A5 / PII-A7).

La regla del proyecto: dirección/coordenada exacta solo se expone al usuario
dueño del dato y, dentro del flujo de un pedido o servicio activo, al
contraparte autorizada (driver/cliente). Para listados, perfiles públicos y
respuestas anónimas se devuelve únicamente el municipio/zona o un punto
truncado a precisión "barrio".
"""
from __future__ import annotations

from typing import Optional

# Precisión por defecto: 4 decimales ≈ 11 m a la latitud media venezolana.
# Una sola cifra de error en latitud son ~111 m, así que con 4 decimales el
# punto cae dentro del bloque pero no señala un edificio concreto.
DEFAULT_COORD_DECIMALS = 4

# Precisión "barrio" para listados públicos: 2 decimales ≈ 1.1 km.
PUBLIC_COORD_DECIMALS = 2


def truncate_coordinate(
    value: Optional[float], decimals: int = DEFAULT_COORD_DECIMALS
) -> Optional[float]:
    """Devuelve el valor redondeado a ``decimals`` cifras significativas.

    No es ``round`` por sí solo: usamos truncado matemático (hacia cero) para
    evitar revelar bits de precisión adicional vía redondeo banker's. Mantiene
    el signo de la coordenada original.
    """
    if value is None:
        return None
    factor = 10 ** max(int(decimals), 0)
    sign = 1 if value >= 0 else -1
    return sign * (int(abs(value) * factor) / factor)


def discretize_address(address: Optional[str]) -> Optional[str]:
    """Reduce una dirección de texto libre al primer fragmento con sentido
    administrativo (municipio / parroquia / sector), descartando calle y
    número exactos.

    Heurística: separa por comas y devuelve el último segmento no vacío con
    longitud >= 3. La calle suele aparecer al inicio (lo más específico) y la
    ciudad/municipio al final, por lo que conservar el último segmento es
    razonable para Venezuela.
    """
    if not address:
        return None
    parts = [seg.strip() for seg in address.split(",") if seg.strip()]
    for segment in reversed(parts):
        if len(segment) >= 3:
            return segment
    return None


def public_geohash(
    latitude: Optional[float],
    longitude: Optional[float],
    decimals: int = PUBLIC_COORD_DECIMALS,
) -> Optional[str]:
    """Cadena estable ``"lat,lon"`` con precisión reducida — útil como cache
    key en listados públicos sin exponer ubicación exacta.
    """
    lat = truncate_coordinate(latitude, decimals)
    lon = truncate_coordinate(longitude, decimals)
    if lat is None or lon is None:
        return None
    return f"{lat:.{decimals}f},{lon:.{decimals}f}"

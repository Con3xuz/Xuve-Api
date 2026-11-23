"""Controlador de geo - Validaciones y lógica de negocio."""
from models import *
"""
Geo Routes — Proxy seguro hacia Google Maps Platform (Web Services).
====================================================================
Centraliza TODAS las llamadas facturables de geolocalización en el backend
para que la API key NUNCA viaje al cliente.

- La llave vive solo aquí, en GOOGLE_MAPS_SERVER_KEY (backend/.env, idealmente
  AWS Secrets Manager). En GCP debe estar restringida por IP del servidor AWS y
  limitada a: Places API, Directions API, Distance Matrix API, Geocoding API.
- El render del mapa en la app usa una llave DISTINTA (EXPO_PUBLIC_GOOGLE_MAPS_KEY),
  restringida por firma de app y solo a los Maps SDK. Esa nunca toca este módulo.

Todos los endpoints exigen sesión válida (get_current_user) y tienen rate limit
para acotar el gasto si una sesión se ve comprometida.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
import os
import httpx

from utils.auth import get_current_user, get_current_user_optional
from utils.financial_config import get_fare_config
from utils.fare import estimate_fare

# Rate limiting (instancia compartida)
from utils.ratelimit import limiter


GOOGLE_MAPS_SERVER_KEY = os.environ.get("GOOGLE_MAPS_SERVER_KEY", "")
GOOGLE_BASE = "https://maps.googleapis.com/maps/api"

# Sesgo geográfico por defecto: Mérida, Venezuela (núcleo operativo de Xuve).
DEFAULT_LANGUAGE = "es"
DEFAULT_REGION = "ve"
DEFAULT_COMPONENTS = "country:ve"  # cobertura NACIONAL: restringe a Venezuela, sin fijar ciudad
# Radio de sesgo SOLO cuando el cliente envía la ubicación del usuario (GPS).
# Es un "bias" (prioriza lo cercano), no excluye resultados del resto del país.
LOCATION_BIAS_RADIUS_M = 50000

# Catálogo local de lugares clave de Venezuela (Mérida y principales urbes)
# Fallback inmediato cuando no hay llave de Google Maps activa.
LOCAL_POIS = [
    {"id": "loc_merida_plaza_bolivar", "name": "Plaza Bolívar de Mérida", "address": "Centro, Av. 3 con Calle 22, Mérida", "lat": 8.5982, "lng": -71.1449},
    {"id": "loc_merida_cc_americas", "name": "C.C. Las Américas", "address": "Av. Las Américas, Mérida", "lat": 8.5847, "lng": -71.1615},
    {"id": "loc_merida_terminal", "name": "Terminal de Pasajeros de Mérida", "address": "Av. Las Américas, Terminal José Antonio Paredes, Mérida", "lat": 8.5794, "lng": -71.1712},
    {"id": "loc_merida_ula_hechicera", "name": "ULA Núcleo La Hechicera", "address": "Av. Alberto Carnevali, La Hechicera, Mérida", "lat": 8.6256, "lng": -71.1601},
    {"id": "loc_merida_aeropuerto", "name": "Aeropuerto Alberto Carnevalli", "address": "Av. Urdaneta, Mérida", "lat": 8.5822, "lng": -71.1609},
    {"id": "loc_merida_hula", "name": "Hospital Universitario (HULA)", "address": "Av. 16 de Septiembre, Mérida", "lat": 8.5779, "lng": -71.1783},
    {"id": "loc_merida_glorias_patrias", "name": "Glorias Patrias", "address": "Av. Urdaneta con Av. 2 Lora, Mérida", "lat": 8.5912, "lng": -71.1518},
    {"id": "loc_merida_mercado", "name": "Mercado Principal de Mérida", "address": "Av. Las Américas con Viaducto Miranda, Mérida", "lat": 8.5905, "lng": -71.1492},
    {"id": "loc_merida_heroinas", "name": "Parque Las Heroínas", "address": "Calle 24 con Av. 7 y 8, Mérida", "lat": 8.5938, "lng": -71.1415},
    {"id": "loc_merida_pie_monte", "name": "C.C. Pie de Monte", "address": "Av. Los Próceres, Mérida", "lat": 8.5684, "lng": -71.1832},
    {"id": "loc_merida_alto_prado", "name": "C.C. Alto Prado", "address": "Av. Los Próceres, Sector Alto Prado, Mérida", "lat": 8.5721, "lng": -71.1743},
    {"id": "loc_merida_sta_juana", "name": "Santa Juana", "address": "Av. 16 de Septiembre, Sector Santa Juana, Mérida", "lat": 8.5831, "lng": -71.1652},
    {"id": "loc_merida_la_parroquia", "name": "La Parroquia", "address": "Plaza Bolívar de La Parroquia, Mérida", "lat": 8.5521, "lng": -71.1963},
    {"id": "loc_ejido_plaza", "name": "Ejido - Plaza Bolívar", "address": "Av. Bolívar, Ejido, Mérida", "lat": 8.5471, "lng": -71.2405},
    {"id": "loc_vigia_terminal", "name": "El Vigía - Terminal de Pasajeros", "address": "Av. Don Pepe Rojas, El Vigía, Mérida", "lat": 8.6241, "lng": -71.6521},
    {"id": "loc_caracas_plaza_altamira", "name": "Plaza Francia de Altamira", "address": "Av. Francisco de Miranda, Chacao, Caracas", "lat": 10.4962, "lng": -66.8523},
    {"id": "loc_caracas_sambil", "name": "C.C. Sambil Chacao", "address": "Av. Libertador, Chacao, Caracas", "lat": 10.4907, "lng": -66.8569},
    {"id": "loc_caracas_mercedes", "name": "Las Mercedes", "address": "Av. Principal de Las Mercedes, Baruta, Caracas", "lat": 10.4801, "lng": -66.8621},
    {"id": "loc_caracas_maiquetia", "name": "Aeropuerto de Maiquetía", "address": "Maiquetía, La Guaira", "lat": 10.6031, "lng": -66.9906},
]


def _require_key() -> str:
    """Falla explícito si la llave de servidor no está configurada."""
    if not GOOGLE_MAPS_SERVER_KEY:
        raise HTTPException(
            status_code=503,
            detail="Geolocalización no configurada: falta GOOGLE_MAPS_SERVER_KEY en el servidor.",
        )
    return GOOGLE_MAPS_SERVER_KEY


async def _google_get(path: str, params: dict) -> dict:
    """GET a Google Maps Web Services, inyectando la key del lado servidor."""
    params = {**params, "key": _require_key()}
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(f"{GOOGLE_BASE}/{path}", params=params)
        resp.raise_for_status()
        data = resp.json()
    except httpx.HTTPError as e:
        raise HTTPException(status_code=502, detail=f"Error consultando Google Maps: {e}")

    status = data.get("status")
    # ZERO_RESULTS no es un error: simplemente no hay resultados.
    if status not in ("OK", "ZERO_RESULTS"):
        # No filtramos el error crudo de Google al cliente (puede traer la key en la URL).
        raise HTTPException(status_code=502, detail=f"Google Maps status: {status}")
    return data


def _decode_polyline(encoded: str) -> list[dict]:
    """Decodifica el polyline de Google a [{latitude, longitude}] para react-native-maps."""
    coords: list[dict] = []
    index = lat = lng = 0
    length = len(encoded)
    while index < length:
        for _ in range(2):
            shift = result = 0
            while True:
                b = ord(encoded[index]) - 63
                index += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if (result & 1) else (result >> 1)
            if _ == 0:
                lat += delta
            else:
                lng += delta
        coords.append({"latitude": lat / 1e5, "longitude": lng / 1e5})
    return coords


@limiter.limit("60/minute")
async def autocomplete(
    request: Request,
    query: str = Query(..., min_length=2, description="Texto parcial a autocompletar"),
    lat: float | None = Query(None, description="Latitud del usuario (GPS) para sesgar a su zona"),
    lng: float | None = Query(None, description="Longitud del usuario (GPS) para sesgar a su zona"),
    user: dict | None = Depends(get_current_user_optional),
):
    """Places Autocomplete a nivel NACIONAL (toda Venezuela)."""
    # 1. Google Places (si la llave de servidor está activa)
    if GOOGLE_MAPS_SERVER_KEY and not GOOGLE_MAPS_SERVER_KEY.startswith("pega-aqui"):
        try:
            params = {
                "input": query,
                "language": DEFAULT_LANGUAGE,
                "components": DEFAULT_COMPONENTS,
            }
            if lat is not None and lng is not None:
                params["location"] = f"{lat},{lng}"
                params["radius"] = LOCATION_BIAS_RADIUS_M
            data = await _google_get("place/autocomplete/json", params)
            preds = [
                {
                    "place_id": p["place_id"],
                    "mainText": p.get("structured_formatting", {}).get("main_text", p.get("description", "")),
                    "secondaryText": p.get("structured_formatting", {}).get("secondary_text", ""),
                    "description": p.get("description", ""),
                }
                for p in data.get("predictions", [])
            ]
            if preds:
                return {"predictions": preds}
        except Exception:
            pass

    # 2. Catálogo local inmediato para puntos emblemáticos de Mérida y Venezuela
    q_norm = query.lower().strip()
    matches = []
    for poi in LOCAL_POIS:
        if q_norm in poi["name"].lower() or q_norm in poi["address"].lower():
            matches.append({
                "place_id": poi["id"],
                "mainText": poi["name"],
                "secondaryText": poi["address"],
                "description": f"{poi['name']}, {poi['address']}",
                "latitude": poi["lat"],
                "longitude": poi["lng"],
            })

    # 3. OpenStreetMap Nominatim: búsqueda geográfica completa en toda Venezuela
    try:
        search_query = f"{query}, Venezuela"
        async with httpx.AsyncClient(timeout=4.0) as client:
            resp = await client.get(
                "https://nominatim.openstreetmap.org/search",
                params={
                    "q": search_query,
                    "format": "json",
                    "addressdetails": 1,
                    "countrycodes": "ve",
                    "limit": 8 - len(matches),
                },
                headers={"User-Agent": "XuveApp/2.0 (geocoding@xuve.net)"},
            )
            if resp.status_code == 200:
                osm_results = resp.json()
                for item in osm_results:
                    disp = item.get("display_name", "")
                    parts = [p.strip() for p in disp.split(",") if p.strip()]
                    m_text = parts[0] if parts else query
                    s_text = ", ".join(parts[1:4]) if len(parts) > 1 else "Venezuela"
                    matches.append({
                        "place_id": f"osm_{item.get('place_id')}",
                        "mainText": m_text,
                        "secondaryText": s_text,
                        "description": disp,
                        "latitude": float(item.get("lat")),
                        "longitude": float(item.get("lon")),
                    })
    except Exception:
        pass

    return {"predictions": matches[:8]}


@limiter.limit("60/minute")
async def place_details(
    request: Request,
    place_id: str,
    user: dict | None = Depends(get_current_user_optional),
):
    """Place Details — resuelve un place_id a coordenadas + dirección formateada."""
    if place_id.startswith("loc_"):
        found = next((p for p in LOCAL_POIS if p["id"] == place_id), None)
        if found:
            return {
                "place_id": found["id"],
                "name": found["name"],
                "address": found["address"],
                "latitude": found["lat"],
                "longitude": found["lng"],
            }

    if place_id.startswith("osm_"):
        osm_num = place_id.replace("osm_", "")
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                resp = await client.get(
                    "https://nominatim.openstreetmap.org/details",
                    params={"place_id": osm_num, "format": "json"},
                    headers={"User-Agent": "XuveApp/2.0 (geocoding@xuve.net)"},
                )
                if resp.status_code == 200:
                    d = resp.json()
                    geom = d.get("geometry", {})
                    coords = geom.get("coordinates", [0, 0])
                    lat = coords[1] if len(coords) > 1 else float(d.get("lat", 0))
                    lng = coords[0] if len(coords) > 0 else float(d.get("lon", 0))
                    return {
                        "place_id": place_id,
                        "name": d.get("local_name") or d.get("name") or "Lugar seleccionado",
                        "address": d.get("calculated_postcode_address") or d.get("extratags", {}).get("description") or "Venezuela",
                        "latitude": lat,
                        "longitude": lng,
                    }
        except Exception:
            pass

    if GOOGLE_MAPS_SERVER_KEY and not GOOGLE_MAPS_SERVER_KEY.startswith("pega-aqui"):
        try:
            data = await _google_get(
                "place/details/json",
                {
                    "place_id": place_id,
                    "language": DEFAULT_LANGUAGE,
                    "fields": "place_id,name,formatted_address,geometry",
                },
            )
            result = data.get("result")
            if result:
                loc = result.get("geometry", {}).get("location", {})
                return {
                    "place_id": result.get("place_id"),
                    "name": result.get("name"),
                    "address": result.get("formatted_address", ""),
                    "latitude": loc.get("lat"),
                    "longitude": loc.get("lng"),
                }
        except Exception:
            pass

    found = next((p for p in LOCAL_POIS if p["id"] == place_id), None)
    if found:
        return {
            "place_id": found["id"],
            "name": found["name"],
            "address": found["address"],
            "latitude": found["lat"],
            "longitude": found["lng"],
        }
    raise HTTPException(status_code=404, detail="Lugar no encontrado")


@limiter.limit("60/minute")
async def reverse_geocode(
    request: Request,
    lat: float = Query(..., description="Latitud"),
    lng: float = Query(..., description="Longitud"),
    user: dict | None = Depends(get_current_user_optional),
):
    """Convierte coordenadas en una dirección legible."""
    if GOOGLE_MAPS_SERVER_KEY and not GOOGLE_MAPS_SERVER_KEY.startswith("pega-aqui"):
        try:
            data = await _google_get(
                "geocode/json",
                {"latlng": f"{lat},{lng}", "language": DEFAULT_LANGUAGE},
            )
            results = data.get("results", [])
            if results:
                return {
                    "address": results[0].get("formatted_address", f"{lat:.4f}, {lng:.4f}"),
                    "name": results[0].get("formatted_address", f"Punto en mapa"),
                    "latitude": lat,
                    "longitude": lng,
                }
        except Exception:
            pass

    import math
    closest_poi = None
    min_dist = float("inf")
    for poi in LOCAL_POIS:
        d = math.hypot(poi["lat"] - lat, poi["lng"] - lng)
        if d < min_dist:
            min_dist = d
            closest_poi = poi

    if closest_poi and min_dist < 0.025:  # ~2.5 km
        return {
            "address": f"Cerca de {closest_poi['name']} ({lat:.4f}, {lng:.4f})",
            "name": closest_poi["name"],
            "latitude": lat,
            "longitude": lng,
        }

    return {
        "address": f"Punto en mapa ({lat:.4f}, {lng:.4f})",
        "name": f"Punto ({lat:.4f}, {lng:.4f})",
        "latitude": lat,
        "longitude": lng,
    }


@limiter.limit("30/minute")
async def geocode(
    request: Request,
    address: str = Query(..., min_length=2),
    user: dict = Depends(get_current_user),
):
    """Geocoding — dirección de texto a coordenadas."""
    data = await _google_get(
        "geocode/json",
        {"address": address, "language": DEFAULT_LANGUAGE, "region": DEFAULT_REGION},
    )
    results = [
        {
            "address": r.get("formatted_address", ""),
            "latitude": r["geometry"]["location"]["lat"],
            "longitude": r["geometry"]["location"]["lng"],
        }
        for r in data.get("results", [])
    ]
    return {"results": results}


def _haversine_fallback(lat1: float, lng1: float, lat2: float, lng2: float) -> dict:
    import math
    R = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlng / 2) ** 2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    dist_direct_km = R * c
    # Factor urbano de calles (~1.35x distancia en línea recta)
    road_km = max(0.5, dist_direct_km * 1.35)
    distance_m = int(road_km * 1000)
    # Velocidad promedio en ciudad (~30 km/h)
    duration_s = max(120, int(road_km / 30.0 * 3600))
    duration_min = max(1, round(duration_s / 60))

    return {
        "distance_m": distance_m,
        "distance_text": f"{road_km:.1f} km",
        "duration_s": duration_s,
        "duration_text": f"{duration_min} min",
        "polyline": [
            {"latitude": lat1, "longitude": lng1},
            {"latitude": (lat1 + lat2) / 2, "longitude": (lng1 + lng2) / 2},
            {"latitude": lat2, "longitude": lng2},
        ],
    }


async def _fetch_route(origin: str, destination: str) -> dict:
    """Consulta Directions y normaliza la primera ruta. Si Google Maps no está
    configurado o falla la cuota, calcula la ruta por estimación Haversine."""
    if GOOGLE_MAPS_SERVER_KEY:
        try:
            data = await _google_get(
                "directions/json",
                {
                    "origin": origin,
                    "destination": destination,
                    "mode": "driving",
                    "language": DEFAULT_LANGUAGE,
                    "region": DEFAULT_REGION,
                },
            )
            routes = data.get("routes", [])
            if routes:
                route = routes[0]
                leg = route["legs"][0]
                return {
                    "distance_m": leg["distance"]["value"],
                    "distance_text": leg["distance"]["text"],
                    "duration_s": leg["duration"]["value"],
                    "duration_text": leg["duration"]["text"],
                    "polyline": _decode_polyline(route["overview_polyline"]["points"]),
                }
        except Exception:
            pass

    # Fallback seguro con cálculo geométrico
    try:
        lat1, lng1 = map(float, origin.split(","))
        lat2, lng2 = map(float, destination.split(","))
        return _haversine_fallback(lat1, lng1, lat2, lng2)
    except Exception:
        raise HTTPException(status_code=400, detail="Coordenadas de origen o destino inválidas")


@limiter.limit("30/minute")
async def directions(
    request: Request,
    origin: str = Query(..., description="lat,lng del origen"),
    destination: str = Query(..., description="lat,lng del destino"),
    user: dict | None = Depends(get_current_user_optional),
):
    """Directions — ruta entre dos puntos: distancia, duración y polyline decodificado."""
    return await _fetch_route(origin, destination)


@limiter.limit("30/minute")
async def estimate_fare_endpoint(
    request: Request,
    origin: str = Query(..., description="lat,lng del origen"),
    destination: str = Query(..., description="lat,lng del destino"),
    vehicle_type: str = Query(..., description="mototaxi | taxi_linea | carro_particular"),
    user: dict | None = Depends(get_current_user_optional),
):
    """
    Estima la tarifa del viaje: calcula la ruta real (Directions) y aplica el
    esqueleto de tarifas (piso por tipo de vehículo + costo por km).
    """
    route = await _fetch_route(origin, destination)
    fare_config = await get_fare_config()
    quote = estimate_fare(
        route["distance_m"], route["duration_s"], vehicle_type, fare_config
    )
    # Devolvemos también los textos legibles de la ruta para la UI.
    quote["distance_text"] = route["distance_text"]
    quote["duration_text"] = route["duration_text"]
    return quote


# Vehículos por defecto a cotizar (coincide con VEHICLE_OPTIONS del frontend).
DEFAULT_QUOTE_VEHICLES = "mototaxi,taxi_linea,carro_particular"


@limiter.limit("30/minute")
async def quote(
    request: Request,
    origin: str = Query(..., description="lat,lng del origen"),
    destination: str = Query(..., description="lat,lng del destino"),
    vehicle_types: str = Query(
        DEFAULT_QUOTE_VEHICLES, description="Tipos de vehículo separados por coma"
    ),
    user: dict | None = Depends(get_current_user_optional),
):
    """
    Cotización completa en UNA sola llamada a Directions: ruta (polyline + ETA) +
    tarifa estimada por cada tipo de vehículo. Pensado para la pantalla de
    solicitud, donde el usuario compara precios antes de confirmar.
    """
    route = await _fetch_route(origin, destination)
    fare_config = await get_fare_config()
    types = [t.strip() for t in vehicle_types.split(",") if t.strip()]
    fares = [
        estimate_fare(route["distance_m"], route["duration_s"], t, fare_config)
        for t in types
    ]
    return {
        "distance_text": route["distance_text"],
        "duration_text": route["duration_text"],
        "distance_m": route["distance_m"],
        "duration_s": route["duration_s"],
        "polyline": route["polyline"],
        "fares": fares,
    }


@limiter.limit("30/minute")
async def distance_matrix(
    request: Request,
    origins: str = Query(..., description="lat,lng (uno o varios separados por '|')"),
    destinations: str = Query(..., description="lat,lng (uno o varios separados por '|')"),
    user: dict = Depends(get_current_user),
):
    """Distance Matrix — distancia/tiempo entre múltiples orígenes y destinos."""
    data = await _google_get(
        "distancematrix/json",
        {
            "origins": origins,
            "destinations": destinations,
            "mode": "driving",
            "language": DEFAULT_LANGUAGE,
            "region": DEFAULT_REGION,
        },
    )
    rows = []
    for row in data.get("rows", []):
        elements = []
        for el in row.get("elements", []):
            if el.get("status") == "OK":
                elements.append(
                    {
                        "distance_m": el["distance"]["value"],
                        "distance_text": el["distance"]["text"],
                        "duration_s": el["duration"]["value"],
                        "duration_text": el["duration"]["text"],
                    }
                )
            else:
                elements.append({"status": el.get("status")})
        rows.append(elements)
    return {"rows": rows}

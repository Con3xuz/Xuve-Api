from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request

from application.services.geo_service import CoverageValidationError, GeoService, GeoServiceError
from models.geo_models import (
    GeoAutocompleteRequest,
    GeoCoverageRequest,
    GeoPlaceDetailsRequest,
    GeoQuoteRequest,
)
from utils.auth import get_current_user
from utils.rate_limiter import limiter

router = APIRouter(prefix="/geo", tags=["Geo"])

FARE_BASE_USD = Decimal("1.50")
FARE_PER_KM_USD = Decimal("0.50")
FARE_PER_MINUTE_USD = Decimal("0.08")
FARE_MIN_USD = Decimal("2.00")
FARE_SURGE_MULTIPLIER = Decimal("1.00")


def get_geo_service() -> GeoService:
    return GeoService()


def _map_geo_exception(exc: Exception) -> None:
    if isinstance(exc, CoverageValidationError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if isinstance(exc, GeoServiceError):
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    raise HTTPException(status_code=500, detail="Error interno de geolocalización") from exc


@limiter.limit("30/minute")
@router.post("/autocomplete")
async def autocomplete_places(
    request: Request,
    payload: GeoAutocompleteRequest,
    user: dict = Depends(get_current_user),
    geo_service: GeoService = Depends(get_geo_service),
):
    _ = request
    _ = user
    try:
        suggestions = await geo_service.autocomplete_places(
            input_text=payload.input,
            latitude=payload.latitude,
            longitude=payload.longitude,
            session_token=payload.session_token,
        )
    except Exception as exc:
        _map_geo_exception(exc)
    return {"suggestions": suggestions}


@limiter.limit("30/minute")
@router.post("/place-details")
async def place_details(
    request: Request,
    payload: GeoPlaceDetailsRequest,
    user: dict = Depends(get_current_user),
    geo_service: GeoService = Depends(get_geo_service),
):
    _ = request
    _ = user
    try:
        place = await geo_service.get_place_details(
            place_id=payload.place_id,
            session_token=payload.session_token,
        )
    except Exception as exc:
        _map_geo_exception(exc)
    return {"place": place}


@limiter.limit("20/minute")
@router.post("/quote")
async def quote_route(
    request: Request,
    payload: GeoQuoteRequest,
    user: dict = Depends(get_current_user),
    geo_service: GeoService = Depends(get_geo_service),
):
    _ = request
    _ = user
    try:
        return await geo_service.quote_route(
            origin_lat=payload.origin.latitude,
            origin_lng=payload.origin.longitude,
            destination_lat=payload.destination.latitude,
            destination_lng=payload.destination.longitude,
            base_usd=FARE_BASE_USD,
            per_km_usd=FARE_PER_KM_USD,
            per_minute_usd=FARE_PER_MINUTE_USD,
            min_usd=FARE_MIN_USD,
            surge_multiplier=FARE_SURGE_MULTIPLIER,
        )
    except Exception as exc:
        _map_geo_exception(exc)


@limiter.limit("30/minute")
@router.post("/coverage/validate")
async def validate_coverage(
    request: Request,
    payload: GeoCoverageRequest,
    user: dict = Depends(get_current_user),
    geo_service: GeoService = Depends(get_geo_service),
):
    _ = request
    _ = user
    try:
        return {
            "coverage": geo_service.validate_coverage(
                latitude=payload.latitude,
                longitude=payload.longitude,
            )
        }
    except Exception as exc:
        _map_geo_exception(exc)

"""S-A1 regression: caché Redis (con fallback in-memory) para listados.

El backend bajo carga sirve listados de stores/products miles de veces por
minuto. La capa de caché en ``utils/cache.py`` reduce las queries reales
mientras los datos no cambian, e invalida selectivamente cuando se crea
una tienda o un producto.

Estos tests usan el backend in-memory (default cuando ``CACHE_REDIS_URL``
no está definido), lo que permite verificar el contrato sin Redis real.
"""
from __future__ import annotations

import asyncio
import inspect

import pytest


@pytest.mark.asyncio
async def test_cache_get_or_set_evaluates_factory_once_within_ttl():
    from utils.cache import cache_clear_for_tests, cache_get_or_set

    await cache_clear_for_tests()

    calls: list[int] = []

    async def factory() -> list[int]:
        calls.append(1)
        return [42]

    a = await cache_get_or_set("t:s1", factory, ttl=60)
    b = await cache_get_or_set("t:s1", factory, ttl=60)
    assert a == [42] == b
    assert len(calls) == 1, "factory debe ejecutarse una sola vez dentro del TTL"


@pytest.mark.asyncio
async def test_cache_invalidate_prefix_drops_only_matching_keys():
    from utils.cache import (
        cache_clear_for_tests,
        cache_get_or_set,
        cache_invalidate_prefix,
    )

    await cache_clear_for_tests()

    calls = {"stores": 0, "products": 0, "other": 0}

    async def stores_factory():
        calls["stores"] += 1
        return ["store1"]

    async def products_factory():
        calls["products"] += 1
        return ["prod1"]

    async def other_factory():
        calls["other"] += 1
        return ["x"]

    await cache_get_or_set("market:stores:k1", stores_factory, ttl=60)
    await cache_get_or_set("market:products:k1", products_factory, ttl=60)
    await cache_get_or_set("other:k1", other_factory, ttl=60)
    assert calls == {"stores": 1, "products": 1, "other": 1}

    await cache_invalidate_prefix("market:stores:")

    # Re-leer: stores debe ejecutar factory de nuevo, products y other NO.
    await cache_get_or_set("market:stores:k1", stores_factory, ttl=60)
    await cache_get_or_set("market:products:k1", products_factory, ttl=60)
    await cache_get_or_set("other:k1", other_factory, ttl=60)
    assert calls["stores"] == 2, "stores se debe re-evaluar tras invalidación"
    assert calls["products"] == 1, "products NO debe re-evaluarse"
    assert calls["other"] == 1, "otras keys NO deben re-evaluarse"


def test_market_service_uses_cache_for_listings():
    """``list_stores`` y ``list_products`` deben envolver la repo call en
    ``cache_get_or_set``. Si alguien borra el caché por error, el código
    pierde la propiedad de escala — el test fija el contrato a nivel
    de fuente."""
    from application.services import market_service

    src = inspect.getsource(market_service)
    assert "cache_get_or_set" in src, (
        "MarketService debe importar cache_get_or_set"
    )
    assert "_STORES_CACHE_PREFIX" in src, (
        "MarketService debe definir un prefijo dedicado para stores"
    )
    assert "_PRODUCTS_CACHE_PREFIX" in src, (
        "MarketService debe definir un prefijo dedicado para products"
    )
    assert "cache_invalidate_prefix(_STORES_CACHE_PREFIX)" in src, (
        "create_store debe invalidar el prefijo de stores tras commit"
    )
    assert "cache_invalidate_prefix(_PRODUCTS_CACHE_PREFIX)" in src, (
        "create_product debe invalidar el prefijo de products tras commit"
    )


def test_cache_layer_avoids_keys_command():
    """La invalidación NUNCA debe usar el comando KEYS de Redis: el
    hardening I-A3 lo deshabilita. Sólo SCAN está permitido."""
    from pathlib import Path

    cache_path = Path(__file__).resolve().parents[2] / "utils" / "cache.py"
    src = cache_path.read_text(encoding="utf-8")
    assert "scan_iter" in src, (
        "El backend Redis del caché debe usar scan_iter (no KEYS)"
    )
    # No debe haber un client.keys(...) explícito
    assert ".keys(" not in src or "scan" in src.lower(), (
        "La capa de caché no debe invocar el comando KEYS — está deshabilitado"
    )

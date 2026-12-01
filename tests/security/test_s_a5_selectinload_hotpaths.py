"""S-A5 regression: hot paths usan selectinload para evitar N+1.

Cuando ``list_orders_for_client`` y similares devuelven 50 pedidos y el
serializador accede a ``order.items``, sin ``selectinload`` SQLAlchemy
emitiría 50 SELECT extra. Bajo carga eso colapsa el pool de conexiones.

Este test bloquea regresiones a nivel de fuente: si alguien borra el
``options(selectinload(Order.items))`` el suite falla y obliga a
restaurarlo.
"""
from __future__ import annotations

import inspect


def test_market_repository_uses_selectinload_for_orders():
    from infrastructure.repositories import market_repository

    src = inspect.getsource(market_repository)

    expected_calls = (
        "list_orders_for_client",
        "list_orders_for_store",
        "list_pending_delivery_orders",
        "get_order_by_id",
    )
    for fn_name in expected_calls:
        assert fn_name in src, f"market_repository debe definir {fn_name}"

    # Cada una de estas funciones debe pasar por selectinload(Order.items).
    # Validamos buscando en cada bloque de código.
    for fn_name in expected_calls:
        fn = getattr(market_repository.MarketRepository, fn_name)
        body = inspect.getsource(fn)
        assert "selectinload(Order.items)" in body, (
            f"{fn_name} debe usar selectinload(Order.items) — sin ello "
            "se dispara N+1 al serializar los items del pedido"
        )


def test_selectinload_imported_in_market_repository():
    from infrastructure.repositories import market_repository

    src = inspect.getsource(market_repository)
    assert "from sqlalchemy.orm import selectinload" in src, (
        "market_repository debe importar selectinload explícitamente"
    )

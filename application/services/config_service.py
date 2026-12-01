import json
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from infrastructure.models.system_config import SystemConfiguration


class ConfigServiceError(Exception):
    pass


class ConfigService:
    """
    Caché L1 en memoria con invalidación distribuida por versión DB.

    Estrategia de tres niveles:
    - Hot path  (<5 s desde última validación): 0 queries DB.
    - Check path (5 s – 5 min): 1 query ligera (solo updated_at). Si el
      timestamp no cambió, extiende la validación sin tocar el valor.
      Si cambió, recarga el valor completo.
    - Stale path (>5 min): refresh completo incondicional.

    Como todos los workers comparten PostgreSQL como fuente de verdad,
    cualquier cambio escrito por un worker es detectado por los demás en
    ≤5 segundos, sin necesidad de Redis ni pub/sub.
    """

    _cache: Dict[str, Tuple[Any, datetime, datetime]] = {}
    # key → (value, last_validated_at, db_updated_at)

    _CACHE_VERSION_CHECK_SECS: int = 5
    _CACHE_MAX_STALE_SECS: int = 300

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_config_value(self, key: str, default: Any = None) -> Any:
        now = datetime.now(timezone.utc)

        if key in self._cache:
            value, last_validated, db_updated_at = self._cache[key]
            age = (now - last_validated).total_seconds()

            if age < self._CACHE_VERSION_CHECK_SECS:
                return value

            if age < self._CACHE_MAX_STALE_SECS:
                current_updated_at = await self._fetch_updated_at(key)
                if current_updated_at is not None and current_updated_at <= db_updated_at:
                    self._cache[key] = (value, now, db_updated_at)
                    return value

        record = await self._fetch_record(key)
        if record is None:
            return default

        parsed = self._parse_value(record.value)
        self._cache[key] = (parsed, now, record.updated_at)
        return parsed

    async def set_config_value(
        self,
        key: str,
        value: Any,
        description: Optional[str] = None,
    ) -> SystemConfiguration:
        if isinstance(value, (dict, list, bool, int, float)):
            str_value = json.dumps(value)
        else:
            str_value = str(value)

        stmt = (
            select(SystemConfiguration)
            .where(SystemConfiguration.key == key)
            .with_for_update()
        )
        result = await self.session.execute(stmt)
        record = result.scalar_one_or_none()

        if record:
            record.value = str_value
            if description is not None:
                record.description = description
        else:
            record = SystemConfiguration(
                key=key,
                value=str_value,
                description=description,
            )
            self.session.add(record)

        await self.session.commit()
        await self.session.refresh(record)

        now = datetime.now(timezone.utc)
        self._cache[key] = (value, now, record.updated_at)

        return record

    async def get_exchange_rate(self) -> float:
        rate = await self.get_config_value("EXCHANGE_RATE_USD_TO_BS", default=50.0)
        try:
            return float(rate)
        except (ValueError, TypeError):
            return 50.0

    async def update_exchange_rate(self, new_rate: float) -> float:
        await self.set_config_value(
            key="EXCHANGE_RATE_USD_TO_BS",
            value=float(new_rate),
            description="Tasa de Cambio Oficial (USD a Bs)",
        )
        return float(new_rate)

    async def _fetch_updated_at(self, key: str) -> Optional[datetime]:
        stmt = select(SystemConfiguration.updated_at).where(
            SystemConfiguration.key == key
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def _fetch_record(self, key: str) -> Optional[SystemConfiguration]:
        stmt = select(SystemConfiguration).where(SystemConfiguration.key == key)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    @staticmethod
    def _parse_value(raw: str) -> Any:
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw

"""Подготовка базы к первому запуску: создать, загрузить НСИ, применить миграции.

Пустая база повторяет историю рабочей БД, в три шага:
1. миграции до SEED_REVISION — seed_master_data.py работает текущими ORM-моделями и
   ждёт колонки work_centers.deleted_at (7ec42cfa9136) и
   machine_financial_profiles.market_reference (1b83ea7945c2);
2. исходные НСИ (scripts/seed_master_data.py): материалы, операции, коэффициенты,
   сверления, вспомогательные операции, корзины инструмента, базовые рабочие центры.
   Сид перезаписывает эти таблицы целиком, поэтому выполняется только для пустой базы;
3. остальные миграции — дополняют сид (отрезка SAW_CUT, паспорта, коэффициенты).
Для существующей базы выполняются только миграции.

Запуск из backend/: python -m scripts.bootstrap_database (вызывается start.ps1).
"""

import asyncio
import re
from decimal import Decimal
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from scripts.seed_master_data import main as seed_master_data

MAINTENANCE_DATABASE = "postgres"
ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"
SEED_REVISION = "1b83ea7945c2"

# Дефолты проходного Ø токарных станков из миграции b8e4d2f70a91: та обновляет
# строки сида, поэтому в рабочей БД применялась после сида, а здесь сид идёт позже.
TURNING_LIMIT_DEFAULTS = {
    "TURN_CNC_01": Decimal("320.0"),
    "TURN_MANUAL_01": Decimal("250.0"),
}


async def ensure_database() -> tuple[str, bool]:
    """Возвращает имя базы и признак «миграции ещё не применялись»."""
    url = make_url(settings.database_url)
    if url.get_backend_name() != "postgresql":
        raise SystemExit(
            f"bootstrap supports PostgreSQL only, got {url.get_backend_name()}"
        )
    name = url.database or ""
    if not re.fullmatch(r"\w+", name):
        raise SystemExit(f"unsupported database name in APP_DATABASE_URL: {name!r}")
    maintenance = create_async_engine(
        url.set(database=MAINTENANCE_DATABASE), isolation_level="AUTOCOMMIT"
    )
    try:
        async with maintenance.connect() as connection:
            exists = await connection.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": name},
            )
            if not exists:
                await connection.execute(text(f'CREATE DATABASE "{name}"'))
                print(f"database {name} created")
                return name, True
    finally:
        await maintenance.dispose()
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            migrated = await connection.scalar(
                text("SELECT to_regclass('public.alembic_version')")
            )
    finally:
        await engine.dispose()
    return name, migrated is None


async def apply_turning_limit_defaults() -> None:
    """Повторяет для строк сида дефолты миграции b8e4d2f70a91 (она идёт до сида)."""
    engine = create_async_engine(settings.database_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            for code, diameter in TURNING_LIMIT_DEFAULTS.items():
                await connection.execute(
                    text(
                        "UPDATE work_centers SET max_turning_diameter_mm = :diameter "
                        "WHERE code = :code AND max_turning_diameter_mm IS NULL"
                    ),
                    {"diameter": diameter, "code": code},
                )
    finally:
        await engine.dispose()


def main() -> None:
    name, fresh = asyncio.run(ensure_database())
    config = Config(str(ALEMBIC_INI))
    if not fresh:
        command.upgrade(config, "head")
        return
    print(f"database {name} is empty: loading base reference data")
    command.upgrade(config, SEED_REVISION)
    asyncio.run(seed_master_data())
    asyncio.run(apply_turning_limit_defaults())
    command.upgrade(config, "head")
    print(f"database {name} initialized at head")


if __name__ == "__main__":
    main()

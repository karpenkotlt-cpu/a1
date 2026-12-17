"""P1 (План улучшений, 4.2): кеш НСИ — прозрачность и инвалидация.

Кеш не должен менять результаты расчёта (тесты master_data + расчётные
golden-тесты гоняются в одном процессе и после PATCH значений видят новые
цифры) и должен реально кешировать (повторная сборка ставок без SQL)."""

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.models.audit import NsiAuditLog
from app.db.models.base import Base
from app.repositories.uow import UnitOfWork
from app.services import nsi_cache
from tests.conftest import ADMIN_EMAIL, MANAGER_EMAIL, PASSWORD

MATERIAL = {
    "iso_group": "P",
    "k_mach_rough": "1.00",
    "k_mach_finish": "1.00",
    "density_g_cm3": "7.85",
    "cost_per_kg": "120.50",
}
TEMPLATE = {
    "type": "T4_PLATE",
    "dimensions": {"length": 200.0, "width": 100.0, "height": 40.0},
}


def _login(client: TestClient) -> str:
    response = client.post(
        "/api/v1/auth/login",
        json={"email": MANAGER_EMAIL, "password": PASSWORD},
    )
    assert response.status_code == 200
    return str(response.json()["access_token"])


def _calc(client: TestClient, token: str) -> dict:
    response = client.post(
        "/api/v1/calculate/25d-feature",
        json={
            "project_id": "123e4567-e89b-12d3-a456-426614174000",
            "material": MATERIAL,
            "base_template": TEMPLATE,
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    return response.json()


def _coefficients(client: TestClient, token: str) -> list[dict]:
    response = client.get(
        "/api/v1/coefficients",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    return response.json()


def test_nsi_cache_same_result_on_repeat(client: TestClient) -> None:
    """Повторный расчёт в одном процессе — тот же результат (кеш попал)."""
    token = _login(client)
    first = _calc(client, token)
    second = _calc(client, token)
    assert first["price_per_part"] == second["price_per_part"]
    assert first["machine_time_min"] == second["machine_time_min"]


def test_nsi_cache_invalidated_by_update(client: TestClient) -> None:
    """PATCH коэффициента → bump версии → расчёт видит новое значение."""
    token = _login(client)
    admin_token = str(
        client.post(
            "/api/v1/auth/login",
            json={"email": ADMIN_EMAIL, "password": PASSWORD},
        ).json()["access_token"]
    )
    coefficients = _coefficients(client, admin_token)
    it7 = next(c for c in coefficients if c["code"] == "IT7")
    assert it7["multiplier"] == "2.600"

    # Прогрев кеша расчётом с допуском IT7 (feature с tolerance)
    _warm = client.post(
        "/api/v1/calculate/25d-feature",
        json={
            "project_id": "123e4567-e89b-12d3-a456-426614174000",
            "material": MATERIAL,
            "base_template": TEMPLATE,
            "features": [
                {
                    "type": "HOLE_ARRAY",
                    "count": 2,
                    "diameter": 8.0,
                    "depth": 10.0,
                    "tolerance": "IT7",
                }
            ],
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert _warm.status_code == 200
    before = _warm.json()["machine_time_min"]

    patch = client.patch(
        f"/api/v1/coefficients/{it7['id']}",
        json={"multiplier": "3.500"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert patch.status_code == 200

    after = _calc_with_it7 = client.post(
        "/api/v1/calculate/25d-feature",
        json={
            "project_id": "123e4567-e89b-12d3-a456-426614174000",
            "material": MATERIAL,
            "base_template": TEMPLATE,
            "features": [
                {
                    "type": "HOLE_ARRAY",
                    "count": 2,
                    "diameter": 8.0,
                    "depth": 10.0,
                    "tolerance": "IT7",
                }
            ],
        },
        headers={"Authorization": f"Bearer {token}"},
    ).json()["machine_time_min"]
    assert after > before  # KIT вырос 2.6 → 3.5: чистовое время увеличилось

    # Возврат значения (гигиена фикстуры)
    client.patch(
        f"/api/v1/coefficients/{it7['id']}",
        json={"multiplier": "2.600"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )


def test_shared_revision_refreshes_independent_database_connections(
    tmp_path: Path,
) -> None:
    async def verify() -> None:
        db = f"sqlite+aiosqlite:///{(tmp_path / 'nsi.db').as_posix()}"
        writer = create_async_engine(db)
        reader = create_async_engine(db)
        try:
            async with writer.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with (
                async_sessionmaker(writer)() as write,
                async_sessionmaker(reader)() as read,
            ):
                read_uow = UnitOfWork(read)
                write_uow = UnitOfWork(write)
                first = await read_uow.nsi_revision()
                assert first == 0

                async def old_value() -> str:
                    return "old"

                async def new_value() -> str:
                    return "new"

                key = ("cross-worker",)
                with nsi_cache.nsi_cache_scope(read.get_bind(), first):
                    assert await nsi_cache.nsi_cached_async(key, old_value) == "old"
                with nsi_cache.nsi_cache_scope(read.get_bind(), first):
                    assert await nsi_cache.nsi_cached_async(key, new_value) == "old"
                await write_uow.commit_nsi()
                second = await read_uow.nsi_revision()
                assert second == first + 1
                with nsi_cache.nsi_cache_scope(read.get_bind(), second):
                    assert await nsi_cache.nsi_cached_async(key, new_value) == "new"
                write.add_all(
                    [
                        NsiAuditLog(id=1, entity="rollback-test"),
                        NsiAuditLog(id=1, entity="rollback-test"),
                    ]
                )
                with pytest.raises(IntegrityError):
                    await write_uow.commit_nsi()
                await write.rollback()
                assert await read_uow.nsi_revision() == second
        finally:
            await reader.dispose()
            await writer.dispose()

    asyncio.run(verify())

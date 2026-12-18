from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import get_current_user, get_uow, require_roles
from app.db.models import User
from app.domain.dto.material import (
    MaterialCreate,
    MaterialRead,
    MaterialUpdate,
    RoundAssortmentRead,
    RoundAssortmentWrite,
)
from app.domain.dto.procurement import StockProcurementTermsDTO
from app.domain.enums import UserRole
from app.repositories.uow import UnitOfWork
from app.services.adem90_bindings_service import AdemBindingService
from app.services.material_service import (
    AssortmentConflictError,
    MaterialAlreadyExistsError,
    MaterialService,
)

router = APIRouter(prefix="/materials", tags=["materials"])


@router.get("")
async def list_materials(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> list[MaterialRead]:
    service = MaterialService(uow)
    materials = list(await service.list_all())
    await _attach_adem(uow, materials)
    return materials


@router.get("/{material_id}")
async def get_material(
    material_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> MaterialRead:
    material = await MaterialService(uow).get(material_id)
    if material is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Материал не найден"
        )
    await _attach_adem(uow, [material])
    return material


async def _attach_adem(uow: UnitOfWork, materials: list[MaterialRead]) -> None:
    """Источник ADEM показывается только в справочнике, не в расчётных вызовах."""
    if not materials:
        return
    rows = [await uow.materials.get(item.id) for item in materials]
    sources = await AdemBindingService(uow).material_sources(
        [row for row in rows if row is not None]
    )
    for item in materials:
        item.adem = sources.get(item.id)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_material(
    payload: MaterialCreate,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> MaterialRead:
    try:
        return await MaterialService(uow).create(payload)
    except MaterialAlreadyExistsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Материал с такой маркой уже существует",
        ) from exc


@router.patch("/{material_id}")
async def update_material(
    material_id: int,
    payload: MaterialUpdate,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> MaterialRead:
    try:
        material = await MaterialService(uow).update(material_id, payload)
    except MaterialAlreadyExistsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Материал с такой маркой уже существует",
        ) from exc
    if material is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Материал не найден"
        )
    return material


@router.delete("/{material_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_material(
    material_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> None:
    deleted = await MaterialService(uow).delete(material_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Материал не найден"
        )


@router.get("/{material_id}/round-assortment")
async def list_round_assortment(
    material_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> list[RoundAssortmentRead]:
    rows = await MaterialService(uow).round_assortment(material_id)
    if rows is None:
        raise HTTPException(status_code=404, detail="Материал не найден.")
    return rows


async def _save_round_assortment(
    material_id: int,
    payload: RoundAssortmentWrite,
    uow: UnitOfWork,
    row_id: int | None = None,
) -> RoundAssortmentRead:
    try:
        row = await MaterialService(uow).save_round_assortment(
            material_id, payload, row_id
        )
    except AssortmentConflictError as exc:
        raise HTTPException(
            status_code=409, detail="У материала уже есть круг такого диаметра."
        ) from exc
    if row is None:
        raise HTTPException(
            status_code=404, detail="Материал или позиция сортамента не найдены."
        )
    return row


@router.post("/{material_id}/round-assortment", status_code=201)
async def create_round_assortment(
    material_id: int,
    payload: RoundAssortmentWrite,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> RoundAssortmentRead:
    return await _save_round_assortment(material_id, payload, uow)


@router.patch("/{material_id}/round-assortment/{row_id}")
async def update_round_assortment(
    material_id: int,
    row_id: int,
    payload: RoundAssortmentWrite,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> RoundAssortmentRead:
    return await _save_round_assortment(material_id, payload, uow, row_id)


@router.delete("/{material_id}/round-assortment/{row_id}", status_code=204)
async def delete_round_assortment(
    material_id: int,
    row_id: int,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> None:
    if not await MaterialService(uow).delete_round_assortment(material_id, row_id):
        raise HTTPException(status_code=404, detail="Позиция сортамента не найдена.")


@router.put("/{material_id}/round-assortment/{row_id}/procurement")
async def save_stock_procurement(
    material_id: int,
    row_id: int,
    payload: StockProcurementTermsDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> RoundAssortmentRead:
    row = await MaterialService(uow).save_stock_procurement(
        material_id, row_id, payload
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Позиция сортамента не найдена.")
    return row

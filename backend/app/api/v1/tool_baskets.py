from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import get_current_user, get_uow, require_roles
from app.db.models import User
from app.domain.dto.tool_basket import (
    ToolBasketReadDTO,
    ToolBasketUpdateDTO,
)
from app.domain.dto.tool_registry import ToolRegistryBudgetDTO, ToolRegistryItemDTO
from app.domain.enums import UserRole
from app.repositories.uow import UnitOfWork
from app.services.tool_basket_service import ToolBasketService
from app.services.tool_registry_service import ToolRegistryService

router = APIRouter(prefix="/tool-baskets", tags=["tool-baskets"])
registry_router = APIRouter(prefix="/tool-registry", tags=["tool-registry"])


@registry_router.get("")
async def list_tool_registry(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> list[ToolRegistryItemDTO]:
    return await ToolRegistryService(uow).list_all()


@registry_router.put("/{item_id}/budget")
async def update_tool_registry_budget(
    item_id: int,
    payload: ToolRegistryBudgetDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> ToolRegistryItemDTO:
    try:
        item = await ToolRegistryService(uow).update_budget(item_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="Позиция реестра не найдена")
    return item


@router.get("")
async def list_tool_baskets(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(get_current_user)],
) -> list[ToolBasketReadDTO]:
    return list(await ToolBasketService(uow).list_all())


@router.patch("/{basket_id}")
async def update_tool_basket(
    basket_id: int,
    payload: ToolBasketUpdateDTO,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
) -> ToolBasketReadDTO:
    basket = await ToolBasketService(uow).update(basket_id, payload)
    if basket is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Корзина не найдена",
        )
    return basket

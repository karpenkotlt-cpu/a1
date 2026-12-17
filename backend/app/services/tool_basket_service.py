from collections.abc import Sequence

from app.domain.dto.tool_basket import (
    ToolBasketReadDTO,
    ToolBasketUpdateDTO,
)
from app.repositories.uow import UnitOfWork
from app.services.nsi_audit import log_nsi_change


class ToolBasketService:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def list_all(self) -> Sequence[ToolBasketReadDTO]:
        baskets = await self._uow.tool_baskets.list_all()
        return [ToolBasketReadDTO.model_validate(basket) for basket in baskets]

    async def update(
        self, basket_id: int, dto: ToolBasketUpdateDTO
    ) -> ToolBasketReadDTO | None:
        basket = await self._uow.tool_baskets.get(basket_id)
        if basket is None:
            return None
        data = dto.model_dump(exclude_unset=True)
        if dto.items is not None:
            data["items"] = [item.model_dump(mode="json") for item in dto.items]
        for field, value in data.items():
            setattr(basket, field, value)
        log_nsi_change(self._uow.session, "tool_basket", basket_id, data)
        await self._uow.commit_nsi()
        await self._uow.session.refresh(basket)
        return ToolBasketReadDTO.model_validate(basket)

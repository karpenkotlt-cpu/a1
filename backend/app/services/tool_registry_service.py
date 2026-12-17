from uuid import UUID

from sqlalchemy import select

from app.db.models import ToolRegistryItem
from app.domain.dto.tool_registry import ToolRegistryBudgetDTO, ToolRegistryItemDTO
from app.repositories.uow import UnitOfWork
from app.services.nsi_audit import log_nsi_change


class ToolRegistryService:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    @staticmethod
    def _dto(row: ToolRegistryItem) -> ToolRegistryItemDTO:
        return ToolRegistryItemDTO.model_validate(
            {**row.data, "id": row.id, "item_id": UUID(int=row.id)}
        )

    async def list_all(self) -> list[ToolRegistryItemDTO]:
        rows = await self._uow.session.scalars(
            select(ToolRegistryItem).order_by(ToolRegistryItem.id)
        )
        return [self._dto(row) for row in rows]

    async def update_budget(
        self, item_id: int, budget: ToolRegistryBudgetDTO
    ) -> ToolRegistryItemDTO | None:
        row = await self._uow.session.scalar(
            select(ToolRegistryItem)
            .where(ToolRegistryItem.id == item_id)
            .with_for_update()
        )
        if row is None:
            return None
        current = self._dto(row)
        if budget.regrind_count and current.regrind_notes.startswith("Нет"):
            raise ValueError("Для этой позиции восстановление не предусмотрено.")
        values = budget.model_dump(mode="json")
        row.data = {**row.data, **values}
        updated = self._dto(row)
        log_nsi_change(self._uow.session, "tool_registry_item", row.id, values)
        await self._uow.commit_nsi()
        return updated

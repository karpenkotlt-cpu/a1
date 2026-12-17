from sqlalchemy import select

from app.db.models.cost_policy import CostPolicy, ShaftCostNorms
from app.domain.dto.separate_cost import (
    CostPolicyDTO,
    CostPolicyVersionDTO,
    ShaftCostNormsDTO,
    ShaftCostNormsVersionDTO,
)
from app.domain.dto.tool_registry import TOOL_REGISTRY_CODE
from app.repositories.uow import UnitOfWork
from app.services.nsi_audit import log_nsi_change
from app.services.tool_registry_service import ToolRegistryService


class CostPolicyService:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def list_policies(self) -> list[CostPolicyVersionDTO]:
        rows = await self._uow.session.scalars(
            select(CostPolicy).order_by(CostPolicy.id.desc())
        )
        return [self._policy(row) for row in rows]

    async def get_policy(self, version: int | None) -> CostPolicyVersionDTO | None:
        if version is None:
            row = await self._uow.session.scalar(
                select(CostPolicy).order_by(CostPolicy.id.desc()).limit(1)
            )
        else:
            row = await self._uow.session.get(CostPolicy, version)
        return None if row is None else self._policy(row)

    async def publish_policy(self, policy: CostPolicyDTO) -> CostPolicyVersionDTO:
        row = CostPolicy(settings=policy.model_dump(mode="json"))
        self._uow.session.add(row)
        await self._uow.session.flush()
        log_nsi_change(self._uow.session, "cost_policy", row.id, row.settings)
        await self._uow.commit_nsi()
        return self._policy(row)

    async def get_norms(self, route_key: str) -> ShaftCostNormsVersionDTO | None:
        row = await self._uow.session.scalar(
            select(ShaftCostNorms)
            .where(ShaftCostNorms.route_key == route_key)
            .order_by(ShaftCostNorms.id.desc())
            .limit(1)
        )
        return None if row is None else self._norms(row)

    async def publish_norms(self, norms: ShaftCostNormsDTO) -> ShaftCostNormsVersionDTO:
        registry_uses = {
            use.item_id
            for step in norms.steps.values()
            if step.tool_basket_code == TOOL_REGISTRY_CODE
            for use in step.tool_items or []
        }
        if registry_uses:
            entries = await ToolRegistryService(self._uow).list_all()
            available = {entry.item_id for entry in entries if not entry.blocked_reason}
            if registry_uses - available:
                raise ValueError("Выберите доступные для списания позиции реестра.")
        row = ShaftCostNorms(
            route_key=norms.route_key, settings=norms.model_dump(mode="json")
        )
        self._uow.session.add(row)
        await self._uow.session.flush()
        log_nsi_change(self._uow.session, "shaft_cost_norms", row.id, row.settings)
        await self._uow.commit_nsi()
        return self._norms(row)

    @staticmethod
    def _policy(row: CostPolicy) -> CostPolicyVersionDTO:
        return CostPolicyVersionDTO.model_validate({**row.settings, "version": row.id})

    @staticmethod
    def _norms(row: ShaftCostNorms) -> ShaftCostNormsVersionDTO:
        return ShaftCostNormsVersionDTO.model_validate(
            {**row.settings, "version": row.id}
        )

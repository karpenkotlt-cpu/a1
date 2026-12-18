from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.adem90.passports import MACHINE_KINDS, ResolvedLimit
from app.db.models import (
    CooperationService,
    MachineFinancialProfile,
    NsiAuditLog,
    Operation,
    OperationPerformanceRate,
    ShopCapacityLoad,
    ToolBasket,
    WorkCenter,
)
from app.db.models.enums import OperationType
from app.domain.dto.master_data import (
    AuxiliaryOperationReadDTO,
    AuxiliaryOperationUpdateDTO,
    CapacityLoadCreateDTO,
    CapacityLoadReadDTO,
    CapacityLoadUpdateDTO,
    CoefficientReadDTO,
    CoefficientUpdateDTO,
    CooperationServiceCreateDTO,
    CooperationServiceReadDTO,
    CooperationServiceUpdateDTO,
    DrillingRateReadDTO,
    DrillingRateUpdateDTO,
    EquipmentMarketReferenceDTO,
    MeshOperationCreateDTO,
    NsiAuditRowDTO,
    OperationRateReadDTO,
    OperationRateUpdateDTO,
    OperationReadDTO,
    OperationUpdateDTO,
    WorkCenterCreateDTO,
    WorkCenterReadDTO,
    WorkCenterUpdateDTO,
)
from app.domain.dto.route import ProcessCapability
from app.domain.dto.separate_cost import SplitCenterProfileDTO
from app.domain.engine.route_resources import CenterCapability
from app.repositories.uow import UnitOfWork
from app.services.adem90_bindings_service import AdemBindingService, center_limits
from app.services.nsi_audit import log_nsi_change
from app.services.tool_registry_service import ToolRegistryService

_NULLABLE_CENTER_FIELDS = {
    "equipment_type",
    "specifications",
    "data_reliability",
    "workspace_x_mm",
    "workspace_y_mm",
    "workspace_z_mm",
    "max_turning_diameter_mm",
    "spindle_power_kw",
    "max_rpm",
}
_FINANCIAL_CENTER_FIELDS = ("machine_cost", "machine_rate_per_min")


def _as_int(value: Decimal | None) -> int | None:
    return int(round(float(value))) if value is not None else None


def _workspace_mm(
    limits: Mapping[str, ResolvedLimit],
) -> tuple[float, float, float] | None:
    x, y, z = (
        limits[name].value
        for name in ("workspace_x_mm", "workspace_y_mm", "workspace_z_mm")
    )
    if x is None or y is None or z is None:
        return None
    return float(x), float(y), float(z)


def _limit_sources(limits: Mapping[str, ResolvedLimit]) -> dict[str, str]:
    """Основание ограничения — только для значений, взятых из паспорта ADEM."""
    return {
        name: limit.source
        for name, limit in limits.items()
        if limit.source is not None and limit.source != "project"
    }


_MESH_OPERATIONS = {
    "SAW_CUT": ("Отрезка заготовки", OperationType.SAWING),
    "DRILL_CNC": ("Сверление", OperationType.DRILLING),
    "KEYWAY_CUT": ("Обработка шпоночного паза", OperationType.MILLING),
    "GEAR_HOBBING": ("Зубонарезание", OperationType.MILLING),
}


class MasterDataService:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def list_operations(self) -> Sequence[OperationReadDTO]:
        operations = await self._uow.operations.list_with_rates()
        return [self._operation_to_dto(op) for op in operations]

    async def create_mesh_operation(
        self, dto: MeshOperationCreateDTO
    ) -> OperationReadDTO | None:
        rate = await self._uow.work_centers.get_rate_for_group(dto.work_center_group)
        if rate is None or rate <= 0:
            raise ValueError(
                "Укажите группу активных рабочих центров со ставкой минуты."
            )
        name, kind = _MESH_OPERATIONS[dto.code]
        operation = Operation(
            code=dto.code,
            name=name,
            operation_type=kind,
            work_center_group=dto.work_center_group,
            setup_time_base_min=dto.setup_time_base_min,
            performance_rates=[
                OperationPerformanceRate(
                    material_iso_group="P",
                    q_rough_cm3_min=dto.q_rough_cm3_min,
                    s_finish_dm2_min=dto.s_finish_dm2_min,
                )
            ],
        )
        basket = await self._uow.tool_baskets.get_for_operation(dto.code)
        if basket is None:
            self._uow.session.add(
                ToolBasket(
                    operation_group=dto.code,
                    material_iso_group="P",
                    tool_set_cost=dto.tool_set_cost,
                    tool_life_min=dto.tool_life_min,
                )
            )
        self._uow.session.add(operation)
        try:
            await self._uow.session.flush()
            log_nsi_change(
                self._uow.session,
                "operation",
                operation.id,
                dto.model_dump(mode="json"),
            )
            await self._uow.commit_nsi()
        except IntegrityError:
            await self._uow.session.rollback()
            return None
        return self._operation_to_dto(operation)

    async def update_operation(
        self, operation_id: int, dto: OperationUpdateDTO
    ) -> OperationReadDTO | None:
        operation = await self._uow.operations.get(operation_id)
        if operation is None:
            return None
        data = dto.model_dump(exclude_unset=True)
        for field, value in data.items():
            setattr(operation, field, value)
        log_nsi_change(self._uow.session, "operation", operation_id, data)
        await self._uow.commit_nsi()
        # Повторный fetch с selectinload: rates не загружены после get(),
        # а ленивая загрузка в async-сессии невозможна.
        refreshed = await self._uow.operations.list_with_rates()
        target = next((op for op in refreshed if op.id == operation_id), None)
        return None if target is None else self._operation_to_dto(target)

    @staticmethod
    def _operation_to_dto(op: Operation) -> OperationReadDTO:
        # DTO строится явно: ORM-атрибут performance_rates != имени поля DTO,
        # from_attributes молча подставил бы default [].
        return OperationReadDTO(
            id=op.id,
            code=op.code,
            name=op.name,
            operation_type=op.operation_type.value,
            work_center_group=op.work_center_group,
            min_tool_diameter_mm=op.min_tool_diameter_mm,
            setup_time_base_min=op.setup_time_base_min,
            rates=[
                OperationRateReadDTO.model_validate(rate)
                for rate in op.performance_rates
            ],
        )

    async def update_operation_rate(
        self, rate_id: int, dto: OperationRateUpdateDTO
    ) -> OperationRateReadDTO | None:
        rate = await self._uow.operation_rates.get(rate_id)
        if rate is None:
            return None
        data = dto.model_dump(exclude_unset=True)
        for field, value in data.items():
            setattr(rate, field, value)
        log_nsi_change(self._uow.session, "operation_rate", rate_id, data)
        await self._uow.commit_nsi()
        await self._uow.session.refresh(rate)
        return OperationRateReadDTO.model_validate(rate)

    async def list_work_centers(self) -> Sequence[WorkCenterReadDTO]:
        centers = await self._uow.work_centers.list_with_profiles()
        # Происхождение из пакета ADEM показывается только в справочнике:
        # расчётные вызовы этот метод не используют.
        sources = await AdemBindingService(self._uow).center_sources(list(centers))
        result = []
        for center in centers:
            dto = self._center_to_dto(center)
            dto.adem = sources.get(center.id)
            result.append(dto)
        return result

    async def create_work_center(
        self, dto: WorkCenterCreateDTO
    ) -> WorkCenterReadDTO | None:
        data = dto.model_dump(exclude_none=True)
        financial = {
            field: data.pop(field)
            for field in _FINANCIAL_CENTER_FIELDS
            if field in data
        }
        data.setdefault("group_code", dto.machine_type.value)
        center = WorkCenter(
            **data,
            financial_profile=(
                MachineFinancialProfile(**financial) if financial else None
            ),
        )
        self._uow.session.add(center)
        try:
            await self._uow.session.flush()
            log_nsi_change(
                self._uow.session,
                "work_center",
                center.id,
                dto.model_dump(mode="json", exclude_none=True),
            )
            await self._uow.commit_nsi()
        except IntegrityError:
            await self._uow.session.rollback()
            return None
        return self._center_to_dto(center)

    async def update_work_center(
        self, center_id: int, dto: WorkCenterUpdateDTO
    ) -> WorkCenterReadDTO | None:
        center = await self._uow.work_centers.lock_catalog_center(center_id)
        if center is None:
            return None
        data = dto.model_dump(exclude_unset=True)
        if "split_cost_profile" in data:
            data.pop("split_cost_profile")
            center.split_cost_profile = (
                dto.split_cost_profile.model_dump(mode="json")
                if dto.split_cost_profile is not None
                else None
            )
        for field in _FINANCIAL_CENTER_FIELDS:
            if field not in data:
                continue
            value = data.pop(field)
            if center.financial_profile is None:
                if value is None:
                    continue
                center.financial_profile = MachineFinancialProfile()
            setattr(center.financial_profile, field, value or Decimal(0))
        for field, value in data.items():
            if value is not None or field in _NULLABLE_CENTER_FIELDS:
                setattr(center, field, value)
        log_nsi_change(
            self._uow.session,
            "work_center",
            center_id,
            dto.model_dump(exclude_unset=True),
        )
        await self._uow.commit_nsi()
        return self._center_to_dto(center)

    async def delete_work_center(self, center_id: int) -> bool:
        center = await self._uow.work_centers.lock_catalog_center(center_id)
        if center is None:
            return False
        center.is_active = False
        center.deleted_at = datetime.now(UTC)
        log_nsi_change(
            self._uow.session,
            "work_center",
            center_id,
            {"action": "delete", "code": center.code, "deleted_at": center.deleted_at},
        )
        await self._uow.commit_nsi()
        return True

    @staticmethod
    def _center_to_dto(center: WorkCenter) -> WorkCenterReadDTO:
        profile = center.financial_profile
        return WorkCenterReadDTO(
            id=center.id,
            code=center.code,
            name=center.name,
            machine_type=center.machine_type.value,
            group_code=center.group_code,
            is_active=center.is_active,
            machine_rate_per_min=(
                (profile.machine_rate_per_min or None) if profile else None
            ),
            machine_cost=(profile.machine_cost or None) if profile else None,
            operator_rate_per_hour=(
                profile.operator_rate_per_hour if profile else None
            ),
            market_reference=(
                EquipmentMarketReferenceDTO.model_validate(profile.market_reference)
                if profile is not None and profile.market_reference is not None
                else None
            ),
            equipment_type=center.equipment_type,
            specifications=center.specifications,
            data_reliability=center.data_reliability,
            max_turning_diameter_mm=center.max_turning_diameter_mm,
            spindle_power_kw=center.spindle_power_kw,
            max_rpm=center.max_rpm,
            workspace_x_mm=center.workspace_x_mm,
            workspace_y_mm=center.workspace_y_mm,
            workspace_z_mm=center.workspace_z_mm,
            route_capabilities=[
                ProcessCapability.model_validate(item)
                for item in center.route_capabilities or []
            ],
            split_cost_profile=(
                SplitCenterProfileDTO.model_validate(center.split_cost_profile)
                if center.split_cost_profile is not None
                else None
            ),
        )

    async def route_capabilities(self) -> list[CenterCapability]:
        rows = await self._uow.work_centers.list_with_profiles()
        entries = await ToolRegistryService(self._uow).list_all()
        registry = {entry.id: entry for entry in entries}
        active = [center for center in rows if center.is_active]
        # Паспорт модели ADEM заполняет пустые поля карточки станка; значение,
        # подтверждённое для конкретного станка, всегда важнее.
        passports = await AdemBindingService(self._uow).center_passports(
            center.id for center in active
        )
        capabilities: list[CenterCapability] = []
        for center in active:
            limits = center_limits(center, passports.get(center.id))
            diameter = limits["max_turning_diameter_mm"].value
            bound_turning = (
                center.id in passports
                and MACHINE_KINDS.get(str(center.machine_type)) == "turning"
            )
            for item in center.route_capabilities or []:
                capabilities.append(
                    CenterCapability(
                        center.code,
                        center.name,
                        ProcessCapability.model_validate(item),
                        center.group_code,
                        max_rpm=_as_int(limits["max_rpm"].value),
                        rate_per_min=(
                            center.financial_profile.machine_rate_per_min or None
                            if center.financial_profile is not None
                            else None
                        ),
                        workspace_mm=_workspace_mm(limits),
                        axes={"MILLING_3AXIS": 3, "MILLING_5AXIS": 5}.get(
                            center.machine_type
                        ),
                        max_turning_diameter_mm=(
                            float(diameter) if diameter is not None else None
                        ),
                        registry=registry,
                        sources=_limit_sources(limits),
                        required_missing=(
                            ("max_turning_diameter_mm",)
                            if bound_turning and diameter is None
                            else ()
                        ),
                    )
                )
        return capabilities

    async def equipment_warnings_for_plan(
        self,
        *,
        part_family: str,
        stock_diameter_mm: float | None,
        stock_length_mm: float | None,
    ) -> list[str]:
        """Габаритные лимиты оборудования для маршрута («честность», Этап 3).

        Информационные предупреждения: заготовка больше проходного Ø
        токарной группы / рабочей зоны по длине; тяжёлый патрон Ø>=200 —
        ограничение оборотов (аудит, Часть II.5). Смета не меняется.
        """
        warnings: list[str] = []
        if part_family != "rod" or not stock_diameter_mm:
            return warnings
        result = await self._uow.session.execute(
            select(WorkCenter).where(WorkCenter.is_active.is_(True))
        )
        centers = list(result.scalars())
        turning = [
            c for c in centers if c.group_code.startswith("TURNING") and c.is_active
        ]
        limits = [float(c.max_turning_diameter_mm or 0.0) for c in turning]
        limits = [d for d in limits if d > 0.0]
        if not limits:
            return warnings
        max_d = max(limits)
        if stock_diameter_mm > max_d:
            warnings.append(
                f"Заготовка Ø{stock_diameter_mm:.0f} превышает проходной диаметр "
                f"токарной группы (макс {max_d:.0f} мм): назначение станка "
                "требует проверки патрона/надстройки"
            )
        if stock_diameter_mm >= 200.0:
            warnings.append(
                f"Тяжёлая заготовка Ø{stock_diameter_mm:.0f}: ограничить обороты "
                "патрона (кулачки — центробежная сила), см. max_rpm станка"
            )
        if stock_length_mm:
            zs = [float(c.workspace_z_mm or 0.0) for c in turning]
            zs = [z for z in zs if z > 0.0]
            if zs and stock_length_mm > max(zs):
                warnings.append(
                    f"Длина заготовки {stock_length_mm:.0f} мм превышает рабочую "
                    f"зону токарной группы по Z (макс {max(zs):.0f} мм)"
                )
        return warnings

    async def list_coefficients(
        self,
    ) -> Sequence[CoefficientReadDTO]:
        coefficients = await self._uow.coefficients.list_all()
        return [CoefficientReadDTO.model_validate(coef) for coef in coefficients]

    async def update_coefficient(
        self, coefficient_id: int, dto: CoefficientUpdateDTO
    ) -> CoefficientReadDTO | None:
        coefficient = await self._uow.coefficients.get(coefficient_id)
        if coefficient is None:
            return None
        data = dto.model_dump(exclude_unset=True)
        for field, value in data.items():
            setattr(coefficient, field, value)
        log_nsi_change(self._uow.session, "coefficient", coefficient_id, data)
        await self._uow.commit_nsi()
        await self._uow.session.refresh(coefficient)
        return CoefficientReadDTO.model_validate(coefficient)

    async def list_auxiliary_operations(
        self,
    ) -> Sequence[AuxiliaryOperationReadDTO]:
        operations = await self._uow.auxiliary_operations.list_all_ordered()
        return [AuxiliaryOperationReadDTO.model_validate(op) for op in operations]

    async def update_auxiliary_operation(
        self, operation_id: int, dto: AuxiliaryOperationUpdateDTO
    ) -> AuxiliaryOperationReadDTO | None:
        operation = await self._uow.auxiliary_operations.get(operation_id)
        if operation is None:
            return None
        data = dto.model_dump(exclude_unset=True)
        for field, value in data.items():
            setattr(operation, field, value)
        log_nsi_change(self._uow.session, "auxiliary_operation", operation_id, data)
        await self._uow.commit_nsi()
        await self._uow.session.refresh(operation)
        return AuxiliaryOperationReadDTO.model_validate(operation)

    async def list_drilling_rates(self) -> Sequence[DrillingRateReadDTO]:
        rates = await self._uow.drilling_rates.list_ordered()
        return [DrillingRateReadDTO.model_validate(rate) for rate in rates]

    async def update_drilling_rate(
        self, rate_id: int, dto: DrillingRateUpdateDTO
    ) -> DrillingRateReadDTO | None:
        rate = await self._uow.drilling_rates.get(rate_id)
        if rate is None:
            return None
        data = dto.model_dump(exclude_unset=True)
        for field, value in data.items():
            setattr(rate, field, value)
        log_nsi_change(self._uow.session, "drilling_rate", rate_id, data)
        await self._uow.commit_nsi()
        await self._uow.session.refresh(rate)
        return DrillingRateReadDTO.model_validate(rate)

    async def list_cooperation_services(
        self,
    ) -> Sequence[CooperationServiceReadDTO]:
        services = await self._uow.cooperation_services.list_ordered()
        return [CooperationServiceReadDTO.model_validate(s) for s in services]

    async def create_cooperation_service(
        self, dto: CooperationServiceCreateDTO
    ) -> CooperationServiceReadDTO:
        service = CooperationService(**dto.model_dump())
        self._uow.session.add(service)
        log_nsi_change(self._uow.session, "cooperation_service", None, dto.model_dump())
        await self._uow.commit_nsi()
        await self._uow.session.refresh(service)
        return CooperationServiceReadDTO.model_validate(service)

    async def update_cooperation_service(
        self, service_id: int, dto: CooperationServiceUpdateDTO
    ) -> CooperationServiceReadDTO | None:
        service = await self._uow.cooperation_services.get(service_id)
        if service is None:
            return None
        data = dto.model_dump(exclude_unset=True)
        for field, value in data.items():
            setattr(service, field, value)
        log_nsi_change(self._uow.session, "cooperation_service", service_id, data)
        await self._uow.commit_nsi()
        await self._uow.session.refresh(service)
        return CooperationServiceReadDTO.model_validate(service)

    async def delete_cooperation_service(self, service_id: int) -> bool:
        service = await self._uow.cooperation_services.get(service_id)
        if service is None:
            return False
        await self._uow.cooperation_services.delete(service)
        log_nsi_change(
            self._uow.session, "cooperation_service", service_id, {"deleted": True}
        )
        await self._uow.commit_nsi()
        return True

    @staticmethod
    def _capacity_to_dto(row: ShopCapacityLoad) -> CapacityLoadReadDTO:
        # utilization считаем в Python: SQLite NUMERIC-affinity даёт
        # целочисленное деление в GENERATED-колонке (30% → 0); PG — корректен.
        utilization = (
            float(row.scheduled_minutes) / float(row.total_fund_minutes) * 100.0
            if row.total_fund_minutes not in (None, 0)
            else None
        )
        return CapacityLoadReadDTO(
            id=row.id,
            work_center_group=row.work_center_group,
            horizon_days=row.horizon_days,
            total_fund_minutes=row.total_fund_minutes,
            scheduled_minutes=row.scheduled_minutes,
            utilization_percent=utilization,
        )

    async def _capacity_refreshed(self, row_id: int) -> CapacityLoadReadDTO | None:
        rows = await self._uow.capacity_loads.list_ordered()
        target = next((row for row in rows if row.id == row_id), None)
        return None if target is None else self._capacity_to_dto(target)

    async def list_capacity_loads(self) -> Sequence[CapacityLoadReadDTO]:
        rows = await self._uow.capacity_loads.list_ordered()
        return [self._capacity_to_dto(row) for row in rows]

    async def create_capacity_load(
        self, dto: CapacityLoadCreateDTO
    ) -> CapacityLoadReadDTO | None:
        existing = await self._uow.capacity_loads.get_by_group(dto.work_center_group)
        if existing is not None:
            return None  # 409: группа уже заведена
        row = ShopCapacityLoad(**dto.model_dump())
        self._uow.session.add(row)
        try:
            await self._uow.session.flush()
            log_nsi_change(self._uow.session, "capacity_load", row.id, dto.model_dump())
            await self._uow.commit_nsi()
        except IntegrityError:
            await self._uow.session.rollback()
            return None
        refreshed = await self._capacity_refreshed(row.id)
        assert refreshed is not None
        return refreshed

    async def list_audit(self, limit: int = 50) -> Sequence[NsiAuditRowDTO]:
        """Последние изменения НСИ: кто/когда/что (журнал Этапа 4)."""
        result = await self._uow.session.execute(
            select(NsiAuditLog).order_by(NsiAuditLog.created_at.desc()).limit(limit)
        )
        return [NsiAuditRowDTO.model_validate(row) for row in result.scalars()]

    async def update_capacity_load(
        self, row_id: int, dto: CapacityLoadUpdateDTO
    ) -> CapacityLoadReadDTO | None:
        row = await self._uow.capacity_loads.get(row_id)
        if row is None:
            return None
        data = dto.model_dump(exclude_none=True)
        for field, value in data.items():
            setattr(row, field, value)
        log_nsi_change(self._uow.session, "capacity_load", row_id, data)
        await self._uow.commit_nsi()
        return await self._capacity_refreshed(row_id)

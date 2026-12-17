from collections.abc import Sequence

from sqlalchemy.exc import IntegrityError

from app.db.models import Material, MaterialAssortment, MaterialMachinability
from app.db.models.enums import MaterialProfile
from app.domain.dto.material import (
    MaterialCreate,
    MaterialRead,
    MaterialUpdate,
    RoundAssortmentRead,
    RoundAssortmentWrite,
)
from app.domain.dto.procurement import StockProcurementTermsDTO
from app.repositories.uow import UnitOfWork
from app.services.nsi_audit import log_nsi_change


class MaterialAlreadyExistsError(Exception):
    pass


class AssortmentConflictError(Exception):
    pass


def _to_read(material: Material) -> MaterialRead:
    dto = MaterialRead.model_validate(material)
    mach: MaterialMachinability
    for mach in material.machinability_overrides:
        if mach.operation_group == "ALL":
            dto.k_mach_finish = mach.k_finish_factor
            dto.tool_wear = mach.tool_wear_factor
            break
    return dto


class MaterialService:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def list_all(self) -> Sequence[MaterialRead]:
        materials = await self._uow.materials.list_all()
        return [_to_read(material) for material in materials]

    async def get(self, material_id: int) -> MaterialRead | None:
        material = await self._uow.materials.get_with_machinability(material_id)
        return None if material is None else _to_read(material)

    async def create(self, dto: MaterialCreate) -> MaterialRead:
        if await self._uow.materials.get_by_grade(dto.grade) is not None:
            raise MaterialAlreadyExistsError(dto.grade)
        material = Material(**dto.model_dump())
        self._uow.materials.add(material)
        await self._uow.session.flush()
        log_nsi_change(self._uow.session, "material", material.id, dto.model_dump())
        await self._uow.commit_nsi()
        fetched = await self._uow.materials.get_with_machinability(material.id)
        assert fetched is not None
        return _to_read(fetched)

    async def update(
        self, material_id: int, dto: MaterialUpdate
    ) -> MaterialRead | None:
        material = await self._uow.materials.get(material_id)
        if material is None:
            return None
        data = dto.model_dump(exclude_unset=True)
        if "grade" in data and data["grade"] != material.grade:
            existing = await self._uow.materials.get_by_grade(str(data["grade"]))
            if existing is not None and existing.id != material.id:
                raise MaterialAlreadyExistsError(str(data["grade"]))
        for field, value in data.items():
            setattr(material, field, value)
        log_nsi_change(self._uow.session, "material", material.id, data)
        await self._uow.commit_nsi()
        fetched = await self._uow.materials.get_with_machinability(material_id)
        assert fetched is not None
        return _to_read(fetched)

    async def delete(self, material_id: int) -> bool:
        material = await self._uow.materials.get(material_id)
        if material is None:
            return False
        log_nsi_change(
            self._uow.session,
            "material",
            material.id,
            {"deleted": True, "grade": material.grade},
        )
        await self._uow.materials.delete(material)
        await self._uow.commit_nsi()
        return True

    async def round_assortment(
        self, material_id: int
    ) -> list[RoundAssortmentRead] | None:
        if await self._uow.materials.get(material_id) is None:
            return None
        rows = await self._uow.materials.list_round_assortment(material_id)
        return [RoundAssortmentRead.model_validate(row) for row in rows]

    async def save_round_assortment(
        self, material_id: int, dto: RoundAssortmentWrite, row_id: int | None = None
    ) -> RoundAssortmentRead | None:
        row: MaterialAssortment
        if row_id is None:
            if await self._uow.materials.get(material_id) is None:
                return None
            row = MaterialAssortment(
                material_id=material_id, profile=MaterialProfile.ROD
            )
            self._uow.session.add(row)
        else:
            existing = await self._uow.materials.get_round_assortment(
                material_id, row_id
            )
            if existing is None:
                return None
            row = existing
        row.size_mm = dto.size_mm
        row.standard = dto.standard
        try:
            await self._uow.session.flush()
            log_nsi_change(
                self._uow.session,
                "material_assortment",
                row.id,
                {"material_id": material_id, **dto.model_dump()},
            )
            await self._uow.commit_nsi()
        except IntegrityError as exc:
            raise AssortmentConflictError from exc
        return RoundAssortmentRead.model_validate(row)

    async def delete_round_assortment(self, material_id: int, row_id: int) -> bool:
        row = await self._uow.materials.get_round_assortment(material_id, row_id)
        if row is None:
            return False
        log_nsi_change(
            self._uow.session,
            "material_assortment",
            row.id,
            {"material_id": material_id, "deleted": True},
        )
        await self._uow.session.delete(row)
        await self._uow.commit_nsi()
        return True

    async def save_stock_procurement(
        self, material_id: int, row_id: int, terms: StockProcurementTermsDTO
    ) -> RoundAssortmentRead | None:
        row = await self._uow.materials.get_round_assortment(material_id, row_id)
        if row is None:
            return None
        row.procurement = (
            terms.model_dump(mode="json") if terms.bars or terms.cut_pieces else None
        )
        log_nsi_change(
            self._uow.session,
            "stock_procurement",
            row.id,
            {"material_id": material_id, "procurement": row.procurement},
        )
        await self._uow.commit_nsi()
        return RoundAssortmentRead.model_validate(row)

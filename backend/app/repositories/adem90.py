from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import Any

from sqlalchemy import delete, select

from app.db.models import AdemBinding, AdemPackage, AdemRow, AdemTable
from app.db.models.enums import AdemPackageStatus
from app.repositories.base import Repository


class AdemPackageRepository(Repository[AdemPackage]):
    model = AdemPackage

    async def list_ordered(self) -> Sequence[AdemPackage]:
        result = await self.session.execute(
            select(AdemPackage).order_by(AdemPackage.id.desc())
        )
        return result.scalars().all()

    async def get_by_version(self, version: str) -> AdemPackage | None:
        return await self.session.scalar(
            select(AdemPackage).where(AdemPackage.version == version)
        )

    async def current(self) -> AdemPackage | None:
        return await self.session.scalar(
            select(AdemPackage).where(AdemPackage.status == AdemPackageStatus.PUBLISHED)
        )


class AdemTableRepository(Repository[AdemTable]):
    model = AdemTable

    async def list_for_package(self, package_id: int) -> Sequence[AdemTable]:
        result = await self.session.execute(
            select(AdemTable)
            .where(AdemTable.package_id == package_id)
            .order_by(AdemTable.source_path, AdemTable.position)
        )
        return result.scalars().all()

    async def delete_for_package(self, package_id: int) -> None:
        # Явное удаление вместо каскада: в SQLite внешние ключи без CASCADE.
        table_ids = select(AdemTable.id).where(AdemTable.package_id == package_id)
        await self.session.execute(
            delete(AdemRow).where(AdemRow.table_id.in_(table_ids))
        )
        await self.session.execute(
            delete(AdemTable).where(AdemTable.package_id == package_id)
        )

    async def rows(
        self, table_id: int, *, offset: int = 0, limit: int = 100
    ) -> Sequence[AdemRow]:
        result = await self.session.execute(
            select(AdemRow)
            .where(AdemRow.table_id == table_id)
            .order_by(AdemRow.row_no)
            .offset(offset)
            .limit(limit)
        )
        return result.scalars().all()

    async def named(
        self, package_id: int, source: str, names: Iterable[str] | None = None
    ) -> Sequence[AdemTable]:
        """Таблицы версии по источнику; без ``names`` — все таблицы источника."""
        stmt = select(AdemTable).where(
            AdemTable.package_id == package_id, AdemTable.source_path == source
        )
        if names is not None:
            wanted = [name.casefold() for name in names]
            if not wanted:
                return []
            tables = [
                table
                for table in (
                    await self.session.scalars(stmt.order_by(AdemTable.position))
                ).all()
                if table.name.casefold() in wanted
            ]
            return tables
        return (await self.session.scalars(stmt.order_by(AdemTable.position))).all()

    async def dict_rows(
        self, table_ids: Iterable[int]
    ) -> dict[int, list[dict[str, Any]]]:
        """Строки таблиц пакета словарями «колонка → значение»."""
        ids = list(table_ids)
        if not ids:
            return {}
        result = await self.session.execute(
            select(AdemRow.table_id, AdemRow.data)
            .where(AdemRow.table_id.in_(ids))
            .order_by(AdemRow.table_id, AdemRow.row_no)
        )
        grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for table_id, data in result.all():
            grouped[table_id].append(dict(data))
        return dict(grouped)


class AdemBindingRepository(Repository[AdemBinding]):
    model = AdemBinding

    async def list_all(
        self, entity: str | None = None, entity_id: int | None = None
    ) -> Sequence[AdemBinding]:
        stmt = select(AdemBinding).order_by(AdemBinding.id)
        if entity is not None:
            stmt = stmt.where(AdemBinding.entity == entity)
        if entity_id is not None:
            stmt = stmt.where(AdemBinding.entity_id == entity_id)
        return (await self.session.scalars(stmt)).all()

    async def for_entities(
        self, entity: str, ids: Iterable[int]
    ) -> dict[int, list[AdemBinding]]:
        wanted = list(ids)
        if not wanted:
            return {}
        result = await self.session.scalars(
            select(AdemBinding)
            .where(AdemBinding.entity == entity, AdemBinding.entity_id.in_(wanted))
            .order_by(AdemBinding.id)
        )
        grouped: dict[int, list[AdemBinding]] = defaultdict(list)
        for binding in result.all():
            grouped[binding.entity_id].append(binding)
        return dict(grouped)

    async def bound_targets(
        self, table_name: str, keys: Iterable[int]
    ) -> dict[int, list[AdemBinding]]:
        wanted = list(keys)
        if not wanted:
            return {}
        result = await self.session.scalars(
            select(AdemBinding)
            .where(
                AdemBinding.table_name == table_name, AdemBinding.row_key.in_(wanted)
            )
            .order_by(AdemBinding.id)
        )
        grouped: dict[int, list[AdemBinding]] = defaultdict(list)
        for binding in result.all():
            grouped[binding.row_key].append(binding)
        return dict(grouped)

    async def find(
        self, entity: str, entity_id: int, table_name: str, row_key: int
    ) -> AdemBinding | None:
        return await self.session.scalar(
            select(AdemBinding).where(
                AdemBinding.entity == entity,
                AdemBinding.entity_id == entity_id,
                AdemBinding.table_name == table_name,
                AdemBinding.row_key == row_key,
            )
        )

    async def delete_for(self, entity: str, entity_id: int) -> None:
        await self.session.execute(
            delete(AdemBinding).where(
                AdemBinding.entity == entity, AdemBinding.entity_id == entity_id
            )
        )

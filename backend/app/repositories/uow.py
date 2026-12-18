from typing import Self

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.audit import NsiAuditLog, NsiRevision
from app.repositories.adem90 import (
    AdemBindingRepository,
    AdemPackageRepository,
    AdemTableRepository,
)
from app.repositories.drawings import DrawingRepository
from app.repositories.master_data import (
    AuxiliaryOperationRepository,
    CapacityLoadRepository,
    CoefficientRepository,
    CooperationServiceRepository,
    DrillingRateRepository,
    OperationRateRepository,
    OperationRepository,
    ToolBasketRepository,
    WorkCenterRepository,
)
from app.repositories.materials import MaterialRepository
from app.repositories.quotes import QuoteFeedbackRepository, QuoteRepository
from app.repositories.resource_calendar import ResourceCalendarRepository
from app.repositories.users import UserRepository


class UnitOfWork:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.users = UserRepository(session)
        self.materials = MaterialRepository(session)
        self.operations = OperationRepository(session)
        self.operation_rates = OperationRateRepository(session)
        self.drilling_rates = DrillingRateRepository(session)
        self.coefficients = CoefficientRepository(session)
        self.cooperation_services = CooperationServiceRepository(session)
        self.capacity_loads = CapacityLoadRepository(session)
        self.resource_calendar = ResourceCalendarRepository(session)
        self.work_centers = WorkCenterRepository(session)
        self.quotes = QuoteRepository(session)
        self.quote_feedback = QuoteFeedbackRepository(session)
        self.drawings = DrawingRepository(session)
        self.auxiliary_operations = AuxiliaryOperationRepository(session)
        self.tool_baskets = ToolBasketRepository(session)
        self.adem_packages = AdemPackageRepository(session)
        self.adem_tables = AdemTableRepository(session)
        self.adem_bindings = AdemBindingRepository(session)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        if exc_type is not None:
            await self.session.rollback()

    async def commit(self) -> None:
        await self.session.commit()

    async def nsi_revision(self, *, lock: bool = False) -> int:
        statement = select(NsiRevision.revision).where(NsiRevision.id == 1)
        if lock:
            if self.session.get_bind().dialect.name == "sqlite":
                await self.session.execute(
                    update(NsiRevision)
                    .where(NsiRevision.id == 1)
                    .values(revision=NsiRevision.revision)
                )
            else:
                statement = statement.with_for_update(read=True)
        return (await self.session.scalar(statement)) or 0

    async def commit_nsi(self) -> None:
        insert = (
            sqlite_insert
            if self.session.get_bind().dialect.name == "sqlite"
            else pg_insert
        )
        statement = (
            insert(NsiRevision)
            .values(id=1, revision=1)
            .on_conflict_do_update(
                index_elements=[NsiRevision.id],
                set_={"revision": NsiRevision.revision + 1},
            )
            .returning(NsiRevision.revision)
        )
        with self.session.no_autoflush:
            revision = (await self.session.execute(statement)).scalar_one()
        for row in self.session.new:
            if isinstance(row, NsiAuditLog):
                row.revision = revision
        await self.commit()

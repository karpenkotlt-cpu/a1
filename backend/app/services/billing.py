from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import BillingTrialUsage, User
from app.domain.dto.billing import BillingAccountDTO, BillingPlanDTO
from app.domain.dto.separate_cost import CalculationMode

_ESTIMATE_FEATURES = (
    "Интегральный расчёт",
    "Журнал и отчёты КП",
    "Печать и выгрузка XLSX",
)

TRIAL_PLAN = BillingPlanDTO(
    code="trial",
    name="Пробный",
    price_kopecks=0,
    period_days=None,
    quote_limit=5,
    features=_ESTIMATE_FEATURES,
)

BILLING_PLANS = (
    TRIAL_PLAN,
    BillingPlanDTO(
        code="estimate",
        name="Расчёт",
        price_kopecks=149_000,
        period_days=30,
        quote_limit=50,
        features=_ESTIMATE_FEATURES,
    ),
    BillingPlanDTO(
        code="production",
        name="Производство",
        price_kopecks=399_000,
        period_days=30,
        quote_limit=150,
        features=(
            *_ESTIMATE_FEATURES,
            "Раздельный расчёт поддерживаемых деталей",
            "Подбор и раскрой заготовок",
            "Поимённый учёт инструмента",
            "Календарный план и бронирование по роли",
        ),
    ),
)


class BillingAccessError(Exception):
    pass


def require_production_access(user: User) -> None:
    if user.id in settings.billing_pilot_user_ids:
        raise BillingAccessError("Действие доступно на тарифе «Производство».")


def check_calculation_mode(user: User, mode: CalculationMode) -> None:
    if mode == "separate":
        require_production_access(user)


async def read_billing_account(session: AsyncSession, user: User) -> BillingAccountDTO:
    if user.id not in settings.billing_pilot_user_ids:
        return BillingAccountDTO()
    usage = await session.get(BillingTrialUsage, user.id)
    return BillingAccountDTO(
        plan_code=TRIAL_PLAN.code, quotes_used=usage.quotes_used if usage else 0
    )


async def record_new_quote(session: AsyncSession, user: User) -> None:
    if user.id not in settings.billing_pilot_user_ids:
        return
    dialect = session.get_bind().dialect.name
    insert = sqlite_insert if dialect == "sqlite" else postgres_insert
    usage = BillingTrialUsage
    statement = (
        insert(usage)
        .values(user_id=user.id, quotes_used=1)
        .on_conflict_do_update(
            index_elements=[usage.user_id],
            set_={"quotes_used": usage.quotes_used + 1},
            where=usage.quotes_used < TRIAL_PLAN.quote_limit,
        )
        .returning(usage.quotes_used)
    )
    if await session.scalar(statement) is None:
        raise BillingAccessError("Лимит новых КП на пробном тарифе исчерпан.")

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.domain.dto.calculation import (
    CalculateRequestDTO,
    CalculationResultDTO,
)
from app.domain.dto.drawing import DrawingReadDTO
from app.domain.dto.recommendation import ReportSection
from app.domain.dto.route import RouteDeclarations
from app.domain.dto.separate_cost import CalculationMode

QuoteStatus = Literal["draft", "final"]
QuoteFeedbackStatus = Literal["new", "in_progress", "closed"]


class BaselineSnapshotDTO(BaseModel):
    """Зафиксированный базовый вариант «что-если» (План улучшений 1.2 / P2).

    Хранится как снапшот (request + result на момент фиксации): сервер
    его НЕ пересчитывает — дельты считает фронт против текущего расчёта.
    """

    name: str = Field(min_length=1, max_length=200)
    request: CalculateRequestDTO
    result: CalculationResultDTO
    created_at: datetime


class QuoteDecisionInputDTO(BaseModel):
    target_price_per_unit: Decimal | None = Field(
        default=None, ge=0, max_digits=12, decimal_places=2
    )
    margin_pct: Decimal = Field(
        default=Decimal("25.00"), ge=0, le=200, decimal_places=2
    )


VerdictCode = Literal["GO", "ATTENTION", "NO_GO"]


class QuoteDecisionDTO(BaseModel):
    code: VerdictCode
    title: str
    reasons: list[str]
    production_cost_per_unit: Decimal | None


class QuoteCreateDTO(QuoteDecisionInputDTO):
    name: str = Field(min_length=1, max_length=200)
    material_id: int | None = None
    request: CalculateRequestDTO
    baseline: BaselineSnapshotDTO | None = None
    status: QuoteStatus = "draft"
    expected_calculation_version: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$"
    )
    route_declarations: RouteDeclarations | None = None
    drawing_id: UUID | None = None
    expected_drawing_requirements_version: UUID | None = None


class QuoteReadDTO(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    project_id: str
    batch_size: int
    material_id: int | None
    price_per_part: Decimal | None
    batch_total_price: Decimal | None
    author_email: str
    created_at: datetime
    status: QuoteStatus = "final"
    calculation_mode: CalculationMode = "integral"
    target_price_per_unit: Decimal | None = None
    margin_pct: Decimal = Decimal("25.00")


class QuoteDetailDTO(QuoteReadDTO):
    request: CalculateRequestDTO
    result: CalculationResultDTO
    decision: QuoteDecisionDTO
    baseline: BaselineSnapshotDTO | None = None
    route_declarations: RouteDeclarations | None = None
    drawing: DrawingReadDTO | None = None
    report_version: str
    # Слепок ставок на момент расчёта (Этап 3): цифры документа не
    # «плывут» после обновления справочников /rates
    rates_snapshot: dict[str, object] | None = None


class QuoteReplayDTO(BaseModel):
    status: Literal["matches", "mismatch", "unavailable"]
    nsi_revision: int | None = None
    price_per_part: Decimal | None = None
    batch_total_price: Decimal | None = None
    production_cycle_working_days: float | None = None


class QuoteRecalculationDTO(BaseModel):
    request: CalculateRequestDTO
    result: CalculationResultDTO
    decision: QuoteDecisionDTO


class QuoteFeedbackCreateDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    submission_id: UUID
    report_version: str = Field(pattern=r"^[0-9a-f]{64}$")
    section: ReportSection
    message: str = Field(min_length=1, max_length=2000)


class QuoteFeedbackReplyDTO(BaseModel):
    message: str
    author_email: str
    created_at: datetime


class QuoteFeedbackReadDTO(BaseModel):
    id: int
    quote_id: int
    report_version: str
    section: ReportSection
    message: str
    author_email: str
    created_at: datetime
    status: QuoteFeedbackStatus
    review_version: int
    reply: QuoteFeedbackReplyDTO | None = None


class QuoteFeedbackReviewDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    expected_review_version: int = Field(ge=0)
    status: QuoteFeedbackStatus
    reply: str | None = Field(default=None, min_length=1, max_length=2000)


class SupportFeedbackDTO(QuoteFeedbackReadDTO):
    quote_name: str


TURNED_TEMPLATES = {"T1_STEPPED_SHAFT", "T2_BUSHING", "T3_FLANGE"}


class AnalogueQueryDTO(BaseModel):
    """Поиск аналогов: тот же шаблон, близкий габарит, та же ISO-группа.

    Токарные (T1-T3) задаются (d_max, length), коробки (T4/T5) —
    (length, width, height); макс. отклонение по любой оси ≤ tolerance.
    """

    template_type: str
    iso_group: str | None = None
    d_max_mm: float | None = Field(default=None, gt=0)
    length_mm: float | None = Field(default=None, gt=0)
    width_mm: float | None = Field(default=None, gt=0)
    height_mm: float | None = Field(default=None, gt=0)
    tolerance_percent: float = Field(default=35.0, gt=0, le=200)
    limit: int = Field(default=5, ge=1, le=20)


class AnalogueRowDTO(BaseModel):
    quote_id: int
    name: str
    batch_size: int
    price_per_part: Decimal
    author_email: str
    created_at: datetime
    deviation_percent: float

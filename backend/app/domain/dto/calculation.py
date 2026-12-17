from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.domain.dto.capacity import DEFAULT_CAPACITY_HORIZON_DAYS, BatchCapacityDTO
from app.domain.dto.procurement import (
    StockProcurementReportDTO,
    StockPurchaseSelectionDTO,
)
from app.domain.dto.recognition import PartRecognitionResult, StepHoleReview
from app.domain.dto.recommendation import RecommendationDTO
from app.domain.dto.route import (
    ResourceCandidate,
    RoundStockDTO,
    RouteDeclarations,
    ShaftRouteEditDTO,
    SteppedShaftReportDTO,
)
from app.domain.dto.separate_cost import CalculationMode, SeparateCostReportDTO
from app.domain.dto.step_residual import StepResidualApproval, StepResidualReview
from app.domain.dto.stock import StockComparisonDTO
from app.domain.dto.time_norms import SpecialToolBasisDTO, TimeSourceDTO
from app.domain.dto.tool_access import StepToolAccessPlan, ToolAccessReport
from app.domain.engine.feature_validate import validate_primitive
from app.domain.machining_norms import MACHINING_NORMS_V1
from app.domain.setup_reference import SetupReference, SetupReferenceReport

DEFAULT_MODEL_ALLOWANCE_MM = MACHINING_NORMS_V1.model_allowance_mm
PlateSideMm = Annotated[float, Field(gt=0.0, le=100_000.0)]


class MaterialInputDTO(BaseModel):
    iso_group: str = Field(pattern=r"^[PMKNSH]$")
    k_mach_rough: Decimal = Field(gt=0)
    k_mach_finish: Decimal = Field(gt=0)
    density_g_cm3: Decimal = Field(gt=0)
    cost_per_kg: Decimal = Field(ge=0)
    scrap_price_per_kg: Decimal = Field(default=Decimal("0.00"), ge=0)
    tool_wear: Decimal = Field(default=Decimal("1.00"), gt=0)


class StepDTO(BaseModel):
    diameter: float = Field(gt=0)
    length: float = Field(gt=0)


class T1Dimensions(BaseModel):
    steps: list[StepDTO] = Field(min_length=1)


class T2Dimensions(BaseModel):
    outer_steps: list[StepDTO] = Field(min_length=1)
    inner_steps: list[StepDTO] = Field(default_factory=list)


class T3Dimensions(BaseModel):
    outer_diameter: float = Field(gt=0)
    thickness: float = Field(gt=0)
    center_hole_diameter: float = Field(default=0.0, ge=0)


class T4Dimensions(BaseModel):
    length: float = Field(gt=0)
    width: float = Field(gt=0)
    height: float = Field(gt=0)


class T5Dimensions(BaseModel):
    length: float = Field(gt=0)
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    removal_ratio: float = Field(gt=0, le=0.95)


class T1Template(BaseModel):
    type: Literal["T1_STEPPED_SHAFT"]
    dimensions: T1Dimensions


class T2Template(BaseModel):
    type: Literal["T2_BUSHING"]
    dimensions: T2Dimensions


class T3Template(BaseModel):
    type: Literal["T3_FLANGE"]
    dimensions: T3Dimensions


class T4Template(BaseModel):
    type: Literal["T4_PLATE"]
    dimensions: T4Dimensions


class T5Template(BaseModel):
    type: Literal["T5_HOUSING"]
    dimensions: T5Dimensions


BaseTemplate = Annotated[
    T1Template | T2Template | T3Template | T4Template | T5Template,
    Field(discriminator="type"),
]


class HoleArrayFeature(BaseModel):
    type: Literal["HOLE_ARRAY"]
    count: int = Field(ge=1)
    diameter: float = Field(gt=0)
    depth: float = Field(gt=0)
    is_through: bool = False
    tolerance: str = Field(default="IT11", pattern=r"^IT\d{1,2}(-\d{1,2})?$")
    thread: str | None = None
    counterbore_diameter: float | None = Field(default=None, gt=0)
    counterbore_depth: float | None = Field(default=None, gt=0)
    drill_type: Literal["CARBIDE", "HSS"] = "CARBIDE"


class RectPocketFeature(BaseModel):
    type: Literal["RECT_POCKET"]
    count: int = Field(ge=1)
    length: float = Field(gt=0)
    width: float = Field(gt=0)
    depth: float = Field(gt=0)
    tool_diameter: float = Field(default=10.0, gt=0)
    tolerance: str = Field(default="IT11", pattern=r"^IT\d{1,2}(-\d{1,2})?$")


class CsgFeatureDTO(BaseModel):
    """CSG-модификатор (MODEL-режим): физический вырез геометрии из модели.

    primitive — строгий whitelist (cylinder/cube с числовыми аргументами);
    размещение и массив — отдельные поля; конвейер сам оборачивает примитив
    в translate()/rotate()/for() при генерации SCAD-скрипта стадии.

    declare:
    - "CUT" — вырезается из загруженной сетки (доработка/изменение геометрии),
      дельта = точный intersection-объём;
    - "EXISTING" — фича УЖЕ в геометрии модели (модель = финальная деталь):
      клик объявляет переход, объём считается аналитически от примитива и
      исключается из базового съёма (изготовление полного цикла).
    """

    type: Literal["CSG_FEATURE"]
    feature_id: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=200)
    declare: Literal["CUT", "EXISTING"] = "CUT"
    process_type: Literal[
        "DRILL_HOLE", "MILL_POCKET", "MILL_SLOT", "MILL_FACE", "BORE_H7"
    ]
    primitive: str = Field(min_length=1, max_length=500)
    translate_xyz: tuple[float, float, float] = (0.0, 0.0, 0.0)
    rotate_xyz: tuple[float, float, float] = (0.0, 0.0, 0.0)
    pattern_count: int = Field(default=1, ge=1, le=64)
    pattern_kind: Literal["ANGULAR", "LINEAR_X", "LINEAR_Y"] = "ANGULAR"
    pattern_step_mm: float = Field(default=0.0, ge=0, le=2000.0)
    tool_diameter_mm: float = Field(default=10.0, gt=0, le=500.0)
    tolerance: str = Field(default="IT11", pattern=r"^IT\d{1,2}(-\d{1,2})?$")
    thread: str | None = Field(
        default=None, pattern=r"^[Mm]\d{1,3}(?:[xX]\d{1,2}(?:\.\d+)?)?$"
    )
    drill_type: Literal["CARBIDE", "HSS"] = "CARBIDE"

    @field_validator("primitive")
    @classmethod
    def _validate_primitive(cls, value: str) -> str:
        # ValueError из whitelist → pydantic ValidationError → 422 API
        return validate_primitive(value)

    @model_validator(mode="after")
    def _validate_pattern(self) -> "CsgFeatureDTO":
        linear = self.pattern_kind in ("LINEAR_X", "LINEAR_Y")
        if linear and self.pattern_count > 1 and self.pattern_step_mm <= 0:
            raise ValueError("линейный массив требует pattern_step_mm > 0")
        return self


class SurfaceTagDTO(BaseModel):
    """Тег поверхности: геометрия уже в модели, назначается только точность
    (чистовой проход с KIT-коэффициентом на указанную площадь)."""

    type: Literal["SURFACE_TAG"]
    feature_id: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=200)
    surface_kind: Literal["BORE", "FACE", "OUTER"] = "OUTER"
    manual_area_dm2: float = Field(gt=0, le=100.0)
    tolerance: str = Field(default="IT11", pattern=r"^IT\d{1,2}(-\d{1,2})?$")


class ProfileZoneDTO(BaseModel):
    """Профильная зона (зубья/шлицы/сложный контур): без примитива,
    тарифицируется площадью и (опц.) объёмом по выбранной операции
    из справочника (operation_code). Площадь исключается из a_outer,
    объём (если указан) — из базового съёма."""

    type: Literal["PROFILE_ZONE"]
    feature_id: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=200)
    area_dm2: float = Field(gt=0, le=1000.0)
    volume_cm3: float | None = Field(default=None, gt=0, le=100_000.0)
    operation_code: str = Field(min_length=1, max_length=40)
    tolerance: str = Field(default="IT11", pattern=r"^IT\d{1,2}(-\d{1,2})?$")


Feature = Annotated[
    HoleArrayFeature
    | RectPocketFeature
    | CsgFeatureDTO
    | SurfaceTagDTO
    | ProfileZoneDTO,
    Field(discriminator="type"),
]


class TemplateElementMatchDTO(BaseModel):
    """Сопоставление шаблонного элемента с геометрией модели.

    Шаблонные отверстия и карманы не имеют координат, поэтому в расчёте по
    модели элемент относится к детали, только если в сетке есть полость с
    объявленным размером. Элемент вне модели исключается из расчёта.
    """

    kind: Literal["HOLE_ARRAY", "RECT_POCKET"]
    label: str
    declared_count: int = Field(ge=1)
    found_count: int = Field(ge=0)
    status: Literal["matched", "partial", "outside_model"]
    note: str = ""


BlankShape = Literal["AUTO", "ROUND", "PLATE"]


class CalculateRequestDTO(BaseModel):
    project_id: UUID
    batch_size: int = Field(default=1, ge=1)
    capacity_horizon_days: int = Field(
        default=DEFAULT_CAPACITY_HORIZON_DAYS, ge=1, le=365
    )
    material: MaterialInputDTO
    material_id: int | None = Field(default=None, ge=1)
    material_override_reason: (
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
        ]
        | None
    ) = None
    stock_assortment_id: int | None = Field(default=None, ge=1)
    stock_purchase: StockPurchaseSelectionDTO | None = None
    # TEMPLATE-режим: обязателен. MODEL-режим (M2): None + источник модели.
    base_template: BaseTemplate | None = None
    features: list[Feature] = Field(default_factory=list)
    margin_percent: Decimal = Field(default=Decimal("0.00"), ge=0, le=200)
    special_tool_cost: Decimal = Field(default=Decimal("0.00"), ge=0)
    special_tool_basis: SpecialToolBasisDTO | None = None
    cooperation: list["CooperationLineDTO"] = Field(default_factory=list)
    # Код OpenSCAD: при наличии геометрия берётся из STL-сетки (GeometryOverride),
    # аналитика TEMPLATE-режима остаётся фолбэком. Старые снапшоты валидны.
    scad_code: str | None = Field(default=None, max_length=100_000)
    # --- MODEL-режим (план «замены шаблонов на модели», фаза M1) ---
    blank_strategy: Literal["BAR_OR_PLATE", "CASTING_FORGING", "REWORK_ONLY"] = (
        "BAR_OR_PLATE"
    )
    allowance_mm: float = Field(default=DEFAULT_MODEL_ALLOWANCE_MM, gt=0.0, le=20.0)
    blank_shape: BlankShape | None = None
    plate_dimensions_mm: tuple[PlateSideMm, PlateSideMm, PlateSideMm] | None = None
    model_stl_id: UUID | None = None
    step_hole_review: StepHoleReview | None = None
    step_residual_approval: StepResidualApproval | None = None
    step_tool_access: StepToolAccessPlan | None = None
    setup_reference: SetupReference | None = None
    route_declarations: RouteDeclarations | None = None
    # Этап 2: шероховатость ответственной поверхности (Ra, мкм). Ra <= 1.6 —
    # повышающий коэффициент чистового прохода (справочник ROUGHNESS/DEFAULT)
    surface_roughness_ra: float | None = Field(default=None, gt=0.0, le=25.0)
    shaft_route_edit: ShaftRouteEditDTO | None = None
    calculation_mode: CalculationMode = "integral"
    cost_policy_version: int | None = Field(default=None, ge=1)

    @property
    def uses_mesh_stock(self) -> bool:
        return (
            (
                self.blank_shape is not None
                or self.base_template is not None
                and not isinstance(self.base_template, T1Template)
            )
            and self.blank_strategy == "BAR_OR_PLATE"
            and bool(self.scad_code or self.model_stl_id)
            and self.calculation_mode == "integral"
            and self.shaft_route_edit is None
        )

    @model_validator(mode="after")
    def _validate_geometry_source(self) -> "CalculateRequestDTO":
        has_template = self.base_template is not None
        has_model_source = self.scad_code is not None or self.model_stl_id is not None
        simple_shaft = (
            isinstance(self.base_template, T1Template)
            and bool(self.scad_code)
            and not self.features
            and self.blank_strategy == "BAR_OR_PLATE"
            and self.blank_shape != "PLATE"
            and not (self.route_declarations and self.route_declarations.gear)
        )
        if self.calculation_mode == "separate" and not simple_shaft:
            raise ValueError(
                "Раздельный расчёт доступен для простого ступенчатого вала "
                "из круга OpenSCAD."
            )
        if self.shaft_route_edit is not None and not simple_shaft:
            raise ValueError(
                "Правки маршрута доступны для ступенчатого вала из круга OpenSCAD."
            )
        if self.stock_assortment_id is not None and (
            self.material_id is None or not (simple_shaft or self.uses_mesh_stock)
        ):
            raise ValueError(
                "Для выбора круга из НСИ укажите материал и модель из проката."
            )
        if self.stock_assortment_id is not None and self.blank_shape == "PLATE":
            raise ValueError("Для выбора круга из НСИ задайте круглую заготовку.")
        if self.plate_dimensions_mm is not None and (
            self.model_stl_id is None
            or self.blank_shape != "PLATE"
            or not self.uses_mesh_stock
        ):
            raise ValueError(
                "Явные размеры заготовки доступны для плиты из проката "
                "в расчёте по загруженной модели."
            )
        if self.step_hole_review is not None and (
            self.model_stl_id is None or not self.uses_mesh_stock
        ):
            raise ValueError(
                "Подтвердить способ обработки отверстий можно в расчёте по STEP."
            )
        if self.setup_reference is not None and self.model_stl_id is None:
            raise ValueError("Для сверки с картой наладки загрузите модель STEP.")
        if self.step_residual_approval is not None and self.model_stl_id is None:
            raise ValueError(
                "Подтверждение остатка относится к загруженной модели STEP."
            )
        if self.step_tool_access is not None and (
            self.model_stl_id is None or self.base_template is not None
        ):
            raise ValueError("Для проверки доступа нужен расчёт по модели STEP.")
        if self.scad_code and self.model_stl_id is not None:
            raise ValueError("Для расчёта выберите один источник геометрии.")
        if self.stock_purchase is not None and (
            self.calculation_mode != "separate" or self.stock_assortment_id is None
        ):
            raise ValueError(
                "Выберите круг из НСИ и раздельный режим для расчёта закупки."
            )
        if self.model_stl_id is not None and has_template:
            raise ValueError(
                "model_stl_id несовместим с base_template: MODEL-режим "
                "работает без шаблона"
            )
        if not has_template and not has_model_source:
            raise ValueError(
                "Укажите base_template либо источник модели "
                "(scad_code или model_stl_id)"
            )
        has_model_features = any(
            feature.type in ("CSG_FEATURE", "SURFACE_TAG", "PROFILE_ZONE")
            for feature in self.features
        )
        if has_model_features and (
            self.base_template is not None or not has_model_source
        ):
            raise ValueError(
                "CSG_FEATURE/SURFACE_TAG/PROFILE_ZONE работают только в "
                "MODEL-режиме: уберите base_template и передайте источник "
                "модели (scad_code или model_stl_id)"
            )
        if self.base_template is None:
            template_features = any(
                feature.type in ("HOLE_ARRAY", "RECT_POCKET")
                for feature in self.features
            )
            if template_features:
                raise ValueError(
                    "HOLE_ARRAY/RECT_POCKET работают только с base_template; "
                    "в MODEL-режиме используйте CSG_FEATURE/SURFACE_TAG "
                    "(движок шаблонных фич их не считает)"
                )
            if self.blank_strategy == "REWORK_ONLY":
                existing = any(
                    feature.type == "CSG_FEATURE" and feature.declare == "EXISTING"
                    for feature in self.features
                )
                if existing:
                    raise ValueError(
                        "declare=EXISTING несовместим с REWORK_ONLY: модель "
                        "доработки не изготавливается с заготовки — объявите "
                        "фичу как CUT или смените стратегию"
                    )
        return self


class CooperationLineDTO(BaseModel):
    """Выбранная услуга кооперации; qty_override заменяет авто-количество."""

    service_id: int
    qty_override: Decimal | None = Field(
        default=None, ge=0, max_digits=12, decimal_places=3
    )


class CalculationTimeLineDTO(BaseModel):
    title: str
    minutes: float
    basis: float | None = None
    basis_unit: str | None = None
    effective_rate: float | None = None
    time_source: TimeSourceDTO | None = None
    phase: Literal["cutting", "auxiliary"] | None = None


class CalculationChargeDTO(BaseModel):
    title: str
    amount: Decimal
    basis: float | None = None
    basis_unit: str | None = None
    rate: Decimal | None = None
    rate_unit: str | None = None
    source: str | None = None


class OperationBreakdownDTO(BaseModel):
    code: str
    name: str
    machine_time_min: float
    setup_time_min: float
    execution: Literal["machine", "manual"] = "machine"
    charged_minutes_per_part: Decimal | None = None
    reinstallation_time_min: float | None = None
    setup_time_source: TimeSourceDTO | None = None
    machine_rate_per_min: Decimal | None
    cost: Decimal
    tool_cost: Decimal = Decimal("0.00")
    pending_reason: str | None = None
    phase: Literal["main", "rough", "finish", "inner"] | None = None
    time_lines: list[CalculationTimeLineDTO] | None = None
    charges: list[CalculationChargeDTO] | None = None
    route_step_ids: list[str] | None = None
    priced_center_codes: list[str] | None = None


class CooperationBreakdownDTO(BaseModel):
    name: str
    unit: str
    qty: Decimal
    unit_price: Decimal
    cost: Decimal


class CalculationSelectionDTO(BaseModel):
    rules_version: int = 1
    geometry_source: Literal["template", "scad", "stl", "step"]
    geometry_method: Literal["template", "scad_override", "model"]
    template_type: str | None = None
    calculation_mode: CalculationMode
    stock_strategy: Literal["BAR_OR_PLATE", "CASTING_FORGING", "REWORK_ONLY"]
    stock_shape: Literal["ROUND", "PLATE"] | None = None
    detected_morphology: str | None = None
    operation_codes: list[str] = Field(default_factory=list)
    reason: str
    review_reasons: list[str] = Field(default_factory=list)


class MachiningMassBalanceDTO(BaseModel):
    purchased_kg: float
    customer_part_kg: float
    before_machining_kg: float
    finished_part_kg: float
    saw_kerf_kg: float
    chips_kg: float
    reusable_offcut_kg: float = 0.0
    scrap_offcut_kg: float = 0.0
    other_offcut_kg: float = 0.0


class BatchPriceDTO(BaseModel):
    """Ступень лестницы тиражей: цена с учётом амортизации Tпз и MOQ."""

    batch_size: int
    price_per_part: Decimal | None
    batch_total_price: Decimal | None
    calculation_selection: CalculationSelectionDTO | None = None


class RouteLedgerRowDTO(BaseModel):
    step_id: str
    operation_code: str
    title: str
    setup_number: int | None = None
    removed_mm3: float | None = None
    finish_area_mm2: float | None = None
    face_ranges: tuple[tuple[int, int], ...] = ()
    resource: ResourceCandidate | None = None
    time_status: Literal["confirmed", "grouped", "estimated", "missing"]
    norm_source: str | None = None
    minutes_per_part: Decimal | None = None
    setup_minutes_per_batch: Decimal | None = None
    time_source: TimeSourceDTO | None = None
    setup_time_source: TimeSourceDTO | None = None
    operator_minutes_per_batch: Decimal | None = None
    operation_indices: list[int] = Field(default_factory=list)
    cost_line_indices: list[int] = Field(default_factory=list)
    review_reason: str | None = None


class RouteLedgerDTO(BaseModel):
    rows: list[RouteLedgerRowDTO]
    unallocated_mm3: float | None = None


class CalculationReportDTO(BaseModel):
    model_config = ConfigDict(extra="allow")

    schema_version: int = Field(ge=1)
    stepped_shaft: SteppedShaftReportDTO | None = None
    separate_cost: SeparateCostReportDTO | None = None
    stock_comparison: StockComparisonDTO | None = None
    capacity_load: BatchCapacityDTO | None = None
    stock_procurement: StockProcurementReportDTO | None = None
    mesh_route: dict[str, object] | None = None
    recognition: PartRecognitionResult | None = None
    step_residual_review: StepResidualReview | None = None
    step_tool_access: ToolAccessReport | None = None
    setup_reference: SetupReferenceReport | None = None
    route_ledger: RouteLedgerDTO | None = None
    recommendations: list[RecommendationDTO] = Field(default_factory=list)


class CalculationResultDTO(BaseModel):
    material_charges: list[CalculationChargeDTO] | None = None
    production_cost_per_part: Decimal | None = None
    production_cost_batch: Decimal | None = None
    v_net_cm3: float
    v_gross_cm3: float
    v_removed_cm3: float
    m_net_kg: float
    m_gross_kg: float
    material_cost: Decimal | None
    machine_time_min: float
    setup_time_min: float
    price_per_part: Decimal | None
    batch_total_price: Decimal | None
    tool_cost: Decimal | None = Decimal("0.00")
    cooperation_cost: Decimal = Decimal("0.00")
    operations: list[OperationBreakdownDTO] = Field(default_factory=list)
    cooperations: list[CooperationBreakdownDTO] = Field(default_factory=list)
    margin_multiplier: float = 1.0
    capacity_utilization_percent: float | None = None
    bottleneck_group: str | None = None
    floor_price_per_part: Decimal | None = None
    # --- Этап 1 (ТЭО/Go-No-Go): заготовка по сортаменту ГОСТ и КИМ ---
    standard_stock_diameter_mm: float | None = None
    blank_length_mm: float | None = None
    round_stock: RoundStockDTO | None = None
    stock_box_mm: tuple[float, float, float] | None = None
    blank_weight_kg: float | None = None
    net_weight_kg: float | None = None
    chip_weight_kg: float | None = None
    mass_balance: MachiningMassBalanceDTO | None = None
    kim: float | None = None
    # --- Этап 2 (ТЭО): установы, ПЗВ и вспомогательное время ---
    machine_time_per_unit_min: float | None = None
    setup_time_total_min: float | None = None
    setup_cost_share_per_unit: Decimal | None = None
    aux_setup_time_per_unit_min: float = 0.0
    setup_count: int = 1
    # --- Этап 3 (ТЭО): APS-календарь и светофор мощности ---
    production_cycle_working_days: float | None = None
    inter_operation_hours: float = 0.0
    cooperation_lead_days: float = 0.0
    capacity_zone: str | None = None
    capacity_zone_title: str | None = None
    # Слепок ставок/коэффициентов на момент расчёта — «заморозка» цифр
    # для документа совещания (не меняется при обновлении справочников)
    rates_snapshot: dict[str, object] | None = None
    # --- MODEL-режим (Фаза M2): аддитивно, старые ответы не меняются ---
    required_setups_count: int = 1
    requires_5axis: bool = False
    detected_morphology: str | None = None
    # P0 («План улучшений», 2.2): предупреждения движка — например, диаметр
    # сверления вне диапазонов drilling_bands (время фичи = 0, а не молча)
    warnings: list[str] = Field(default_factory=list)
    missing_normatives: list[str] = Field(default_factory=list)
    # Шаблонные элементы, сопоставленные с геометрией модели: вне модели —
    # исключены из расчёта с пометкой. В расчёте без таких элементов — None.
    template_elements: list[TemplateElementMatchDTO] | None = None
    calculation_version: str | None = None
    calculation_selection: CalculationSelectionDTO | None = None
    report: CalculationReportDTO | None = None


class SandboxOverrideDTO(BaseModel):
    """P4 «Песочница норматива» (/rates): подмена ОДНОГО норматива при
    расчёте эталонной детали — влияние видно до сохранения в НСИ.

    Подмена применяется к собранным ставкам внутри одного запроса;
    БД и кеш НСИ не затрагиваются.
    """

    kind: Literal["Q_ROUGH", "S_FINISH", "MACHINE_RATE", "KIT", "DRILL_FEED"]
    value: Decimal = Field(gt=0)
    """Норматив какой операции подменяется (Q/S/ставка)."""
    operation_code: str | None = None
    """Тип сверла, чья подача подменяется (DRILL_FEED)."""
    drill_type: Literal["CARBIDE", "HSS"] | None = None

    @model_validator(mode="after")
    def _check_targets(self) -> "SandboxOverrideDTO":
        if (
            self.kind in {"Q_ROUGH", "S_FINISH", "MACHINE_RATE"}
            and not self.operation_code
        ):
            raise ValueError(
                "Для Q/S/ставки укажите operation_code операции справочника"
            )
        if self.kind == "DRILL_FEED" and self.drill_type is None:
            raise ValueError("Для подачи сверления укажите drill_type")
        return self


class SandboxRequestDTO(BaseModel):
    """Эталонная деталь + подменяемый норматив (без записи в НСИ)."""

    request: CalculateRequestDTO
    override: SandboxOverrideDTO

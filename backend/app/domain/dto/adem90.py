from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.dto.time_norms import TrajectorySegmentDTO

Resolution = Literal["project", "adem", "manual"]


class AdemFindingDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    entity: str
    field: str
    status: str
    kind: str
    project_id: int
    project_name: str
    project_value: str | None
    project_unit: str | None
    adem_value: str | None
    adem_unit: str | None
    adem_source: str
    note: str | None
    resolution: Resolution | None = None
    decided_value: str | None = None
    decision_note: str | None = None
    decided_by: str | None = None


class AdemPackageSummaryDTO(BaseModel):
    id: int
    version: str
    status: str
    is_current: bool
    source_build: str
    content_sha256: str
    table_count: int
    row_count: int
    nsi_revision: int | None
    created_at: datetime
    published_at: datetime | None
    conflicts_total: int
    conflicts_open: int


class AdemPackageDTO(AdemPackageSummaryDTO):
    report: dict[str, Any]
    findings: list[AdemFindingDTO]


class AdemImportResultDTO(BaseModel):
    unchanged: bool
    package: AdemPackageDTO


class AdemDecisionDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    resolution: Resolution
    value: str | None = Field(default=None, max_length=200)
    note: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _manual_needs_value(self) -> "AdemDecisionDTO":
        if self.resolution == "manual" and not self.value:
            raise ValueError("Для решения «manual» нужно значение")
        return self


class AdemTableDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    source_path: str
    table_name: str
    position: int
    row_count: int
    key_columns: list[str]
    columns: list[dict[str, Any]]


class AdemRowsDTO(BaseModel):
    table: AdemTableDTO
    offset: int
    limit: int
    rows: list[dict[str, Any]]


AdemEntity = Literal["material", "work_center", "tool", "assortment"]


class AdemFormFieldDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    key: str
    control: str
    reference: int | None = None
    default: str | None = None
    hint: str | None = None
    # Путь к полю паспорта ADEM, с которым связана переменная формы.
    adem_path: str | None = None


class AdemPassportFormDTO(BaseModel):
    kind: str
    title: str
    source: str
    fields: list[AdemFormFieldDTO]


class AdemCandidateDTO(BaseModel):
    """Кандидат привязки: строка опубликованного пакета с техническими полями."""

    source_path: str
    table_name: str
    row_key: int
    title: str
    kind: str | None = None
    score: int = 0
    fields: dict[str, Any] = Field(default_factory=dict)
    bound: bool = False
    type: str | None = None
    dimensions: dict[str, str] | None = None


class AdemBindingDTO(BaseModel):
    id: int
    entity: AdemEntity
    entity_id: int
    package_version: str | None
    source_path: str
    table_name: str
    row_key: int
    title: str
    fields: dict[str, Any]
    confirmed_by_id: int | None = None
    confirmed_at: datetime | None = None


class AdemBindingCreateDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    entity: AdemEntity
    entity_id: int = Field(ge=1)
    source_path: str = Field(min_length=1, max_length=400)
    table_name: str = Field(min_length=1, max_length=200)
    row_key: int


class AdemBoundObjectDTO(BaseModel):
    entity: AdemEntity
    entity_id: int
    code: str
    name: str


class AdemPassportDTO(BaseModel):
    kind: str
    source_path: str
    table_name: str
    row_key: int
    model: str
    group: str | None = None
    fields: dict[str, Any]
    bound_to: list[AdemBoundObjectDTO] = Field(default_factory=list)


class AdemSourceDTO(BaseModel):
    """Происхождение карточки НСИ: привязки, отличия и предложения из ADEM."""

    package_version: str
    published_at: datetime | None = None
    bindings: list[AdemBindingDTO] = Field(default_factory=list)
    differences: list[dict[str, Any]] = Field(default_factory=list)
    suggestions: list[AdemCandidateDTO] = Field(default_factory=list)
    form: AdemPassportFormDTO | None = None


class AdemAssortmentDTO(BaseModel):
    material_id: int
    marks: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    coverage: Literal["no_package", "no_binding", "ok"]


# ---- контрольные случаи этапа 3: заготовка и токарный переход --------------


class AdemBlankCaseRequestDTO(BaseModel):
    """Входы сценария Service_zagatovka.ini (00000341–00000343)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    part_diameter_mm: Decimal = Field(gt=0, le=260, max_digits=8, decimal_places=3)
    part_length_mm: Decimal = Field(gt=0, le=2000, max_digits=8, decimal_places=3)
    bar_length_mm: Decimal | None = Field(
        default=None, gt=0, le=12000, max_digits=8, decimal_places=3
    )
    density_g_cm3: Decimal | None = Field(
        default=None, gt=0, le=30, max_digits=6, decimal_places=3
    )
    material_id: int | None = Field(default=None, ge=1)
    # Точность проката: 0 — повышенная, 1 — обычная.
    tip_prokat: Literal[0, 1] = 1
    # Установка: 0 — в центрах, 1 — в патроне.
    ust: Literal[0, 1] = 0
    # Метод резки: 0 — дисковая пила, 1 — рез на токарном станке и т.д.
    tip_rez: int = Field(default=0, ge=0, le=8)
    # Вид сортамента: 0 — прутковый, 1 — профильный.
    vid_sort: Literal[0, 1] = 0
    shlif: bool = False
    tip_shlif: Literal[0, 1] = 0


class AdemBlankResultDTO(BaseModel):
    """Расчёт заготовки и материальное нормирование ADEM (кг)."""

    model_config = ConfigDict(extra="forbid")

    allowance_mm: Decimal
    min_diameter_mm: Decimal
    sorted_diameter_mm: Decimal
    end_allowance_mm: Decimal
    length_mm: Decimal
    length_tolerance_mm: Decimal | None
    cut_width_mm: Decimal
    clamp_allowance_mm: Decimal
    pieces_per_bar: int | None
    pieces_per_bar_no_clamp: int | None
    total_remainder_mm: Decimal | None
    free_remainder_mm: Decimal | None
    section_area_cm2: Decimal
    blank_mass_kg: Decimal | None
    norm_with_remainder_kg: Decimal | None
    norm_without_remainder_kg: Decimal | None
    sources: dict[str, str]


class AdemProjectBlankDTO(BaseModel):
    """Штатный расчёт проекта: select_round_stock + деление прутка."""

    model_config = ConfigDict(extra="forbid")

    diameter_mm: Decimal
    after_saw_length_mm: Decimal
    purchase_length_mm: Decimal
    saw_kerf_mm: Decimal
    facing_allowance_mm: Decimal
    pieces_per_bar: int | None
    blank_mass_kg: Decimal | None
    source: str


class AdemDifferenceDTO(BaseModel):
    """Одна строка сравнения расчётов проекта и ADEM."""

    field: str
    project: str | None = None
    adem: str | None = None
    note: str


class AdemBlankCaseDTO(BaseModel):
    """Контрольный случай «заготовка из круглого проката»."""

    model_config = ConfigDict(extra="forbid")

    package_version: str
    density_g_cm3: Decimal
    material: dict[str, Any] | None = None
    adem: AdemBlankResultDTO
    project: AdemProjectBlankDTO
    comparison: list[AdemDifferenceDTO]


class AdemTurningCaseRequestDTO(BaseModel):
    """Входы контрольного случая токарного перехода."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    d_mm: Decimal = Field(gt=0, le=2000, max_digits=8, decimal_places=3)
    d_end_mm: Decimal = Field(gt=0, max_digits=8, decimal_places=3)
    length_mm: Decimal = Field(gt=0, le=20000, max_digits=8, decimal_places=3)
    passes: int = Field(default=1, ge=1, le=100)
    material_id: int | None = Field(default=None, ge=1)
    machine_model: str | None = Field(default=None, max_length=60)
    work_center_id: int | None = Field(default=None, ge=1)
    method: Literal["compare", "standard"] = "compare"
    operation: str = Field(default="черновое наружное точение", max_length=60)
    suboperation: str = Field(default="наружная", max_length=60)
    plate_material: str = Field(default="Т15К6", max_length=30)
    plate_type: Literal["Тв.сплав", "Быстрорез"] = "Тв.сплав"
    main_angle_deg: Decimal = Field(
        default=Decimal("90"), gt=0, le=180, max_digits=6, decimal_places=2
    )
    minor_angle_deg: Decimal = Field(
        default=Decimal("10"), gt=0, le=180, max_digits=6, decimal_places=2
    )
    tool_life_min: Decimal = Field(
        default=Decimal("60"), gt=0, le=2000, max_digits=8, decimal_places=3
    )
    overrun_mm: Decimal = Field(
        default=Decimal("2"), ge=0, le=100, max_digits=6, decimal_places=2
    )
    work_type: str = Field(default="без удара (1)", max_length=60)
    blank_kind: str = Field(default="без корки (1)", max_length=60)
    clamping: str = Field(default="в центрах", max_length=60)
    rigidity: str = Field(default="высокая (1)", max_length=60)

    @model_validator(mode="after")
    def _end_below_start(self) -> "AdemTurningCaseRequestDTO":
        if self.d_end_mm >= self.d_mm:
            raise ValueError("Конечный диаметр должен быть меньше начального.")
        return self


class AdemTabularCorrectionDTO(BaseModel):
    """Одна поправка табличного подбора (poprav_koef_turn_*)."""

    name: str
    value: Decimal
    source: str


class AdemTabularModeDTO(BaseModel):
    """Табличный метод: строка rerez_turn, поправки и режим до/после паспорта."""

    model_config = ConfigDict(extra="forbid")

    group_id: int
    group_title: str
    row_kod_id: int
    row_d_mm: Decimal
    koeff: Decimal
    corrections: list[AdemTabularCorrectionDTO]
    recommended_so_mm: Decimal
    recommended_v_m_min: Decimal
    recommended_n_rpm: Decimal
    accepted_so_mm: Decimal | None
    accepted_n_rpm: Decimal | None
    accepted_v_m_min: Decimal | None
    notes: list[str]


class AdemStandardModeDTO(BaseModel):
    """Стандартный расчёт: подача, скорость, обороты, мощность и To."""

    model_config = ConfigDict(extra="forbid")

    depth_mm: Decimal
    feed_table_mm: Decimal
    feed_correction: Decimal
    feed_accepted_mm: Decimal
    speed_formula: str
    cv: Decimal
    xv: Decimal
    yv: Decimal
    mv: Decimal
    kmv: Decimal
    kpv: Decimal
    kiv: Decimal
    kfiv: Decimal
    v_calculated_m_min: Decimal
    n_requested_rpm: Decimal
    n_accepted_rpm: Decimal
    v_accepted_m_min: Decimal
    power_force_kgf: Decimal
    power_required_kw: Decimal
    power_spindle_kw: Decimal | None
    power_ok: bool
    power_note: str
    approach_mm: Decimal
    overrun_mm: Decimal
    path_length_mm: Decimal
    to_min: Decimal
    sources: dict[str, str]


class AdemTurningMaterialDTO(BaseModel):
    """Материал и выбранная для табличного подбора группа режимов."""

    model_config = ConfigDict(extra="forbid")

    marka: str
    group: str
    matmain_group_id: int
    strength_mpa: Decimal | None = None
    hardness_hb: Decimal | None = None
    machinability: Decimal | None = None
    table_group_id: int | None = None
    table_group_match: Literal["exact", "mapped"] | None = None
    source: str


class AdemTurningMachineDTO(BaseModel):
    """Паспорт станка: ряды подач и оборотов, мощность, КПД."""

    model_config = ConfigDict(extra="forbid")

    model: str
    source: str
    rpm_stepped: bool
    rpm_values: list[Decimal]
    feed_stepped: bool
    feed_values: list[Decimal]
    power_kw: Decimal | None
    efficiency: Decimal | None


class AdemProjectModeDTO(BaseModel):
    """Проверка режима штатным расчётом проекта (без дискретных рядов)."""

    model_config = ConfigDict(extra="forbid")

    n_rpm: Decimal
    s_mm_per_rev: Decimal
    v_m_min: Decimal
    max_rpm: Decimal | None
    note: str


class AdemTurningCaseDTO(BaseModel):
    """Контрольный случай «токарный переход»: два метода и сравнение."""

    model_config = ConfigDict(extra="forbid")

    package_version: str
    material: AdemTurningMaterialDTO
    machine: AdemTurningMachineDTO
    tabular: AdemTabularModeDTO | None
    standard: AdemStandardModeDTO
    project: AdemProjectModeDTO
    comparison: list[AdemDifferenceDTO]


Positive = Annotated[Decimal, Field(gt=0)]
Nonnegative = Annotated[Decimal, Field(ge=0)]


class AdemMachineRequestDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    machine_model: str | None = Field(default=None, min_length=1)
    work_center_id: int | None = Field(default=None, gt=0)
    project_time_min: Nonnegative | None = None


class AdemCuttingRequestDTO(AdemMachineRequestDTO):
    # Группа выбирается из справочника режимов для конкретного перехода.
    # Номера групп MATMAIN и rerez_tabl имеют разный смысл.
    group_id: int | None = Field(default=None, gt=0)
    tool_material: str = Field(min_length=1)
    tool_life_min: Positive
    diameter_mm: Positive
    work_travel_mm: Positive | None = None
    passes: int = Field(default=1, gt=0)
    hardness_hb: Positive | None = None
    hardness_hrc: Positive | None = None
    strength_mpa: Positive | None = None
    machinability: Positive | None = None

    @model_validator(mode="after")
    def one_material_characteristic(self) -> "AdemCuttingRequestDTO":
        if (
            sum(
                v is not None
                for v in (self.hardness_hb, self.hardness_hrc, self.strength_mpa)
            )
            > 1
        ):
            raise ValueError("Укажите одну характеристику для поправки на материал.")
        return self


class AdemSteelCuttingConditionsDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    steel_grade: str = Field(min_length=1)
    strength_mpa: Positive
    coolant: bool


AdemBlankSurface = Literal["clean", "rolled", "forged", "cast", "rough_cast"]


class AdemStandardDrillingDTO(AdemSteelCuttingConditionsDTO):
    hardness_hb: Positive | None = None
    hole_depth_mm: Positive
    hole_type: Literal["through", "blind"]
    point_angle_deg: Decimal | None = Field(
        default=None, gt=0, lt=180, max_digits=6, decimal_places=3
    )
    tolerance_grade: int = Field(ge=5, le=18)
    rigidity: Literal["high", "normal", "low"] | None = None
    tool_type: Literal["hss", "carbide"]
    sharpening: Literal["standard", "single", "without_web_thinning"] = "standard"
    initial_diameter_mm: Positive | None = None
    blank_surface: AdemBlankSurface | None = None


class AdemDrillingRequestDTO(AdemCuttingRequestDTO):
    kind: Literal["drilling"]
    operation: Literal["drill", "countersink", "ream"] = "drill"
    standard_conditions: AdemStandardDrillingDTO | None = None

    @model_validator(mode="after")
    def drilling_input(self) -> "AdemDrillingRequestDTO":
        conditions = self.standard_conditions
        if conditions is None:
            if self.group_id is None or self.work_travel_mm is None:
                raise ValueError("Для табличного режима укажите группу и рабочий ход.")
            return self
        if self.work_travel_mm is not None:
            raise ValueError(
                "В стандартном расчёте ход определяется по глубине и типу отверстия."
            )
        if conditions.hole_type == "through" and conditions.point_angle_deg is None:
            raise ValueError("Для сквозного отверстия укажите угол инструмента 2φ.")
        if self.operation == "drill":
            if conditions.hardness_hb is None or conditions.rigidity is None:
                raise ValueError("Для сверления укажите твёрдость HB и жёсткость.")
            if (
                conditions.initial_diameter_mm is not None
                or conditions.blank_surface is not None
            ):
                raise ValueError(
                    "Исходный диаметр и поверхность задаются при обработке отверстия."
                )
        else:
            initial = conditions.initial_diameter_mm
            if initial is None or initial >= self.diameter_mm:
                raise ValueError("Исходный диаметр должен быть меньше конечного.")
            if self.operation == "countersink" and conditions.blank_surface is None:
                raise ValueError("Для зенкерования укажите поверхность заготовки.")
            if self.operation == "ream" and conditions.tolerance_grade < 7:
                raise ValueError("Таблица подач для развёртывания начинается с IT7.")
            if self.operation == "ream" and conditions.blank_surface is not None:
                raise ValueError("Поверхность заготовки указывается при зенкеровании.")
        return self


class AdemStandardMillingDTO(AdemSteelCuttingConditionsDTO):
    surface: Literal["plane", "slot"]
    blank_surface: AdemBlankSurface


class AdemMillingRequestDTO(AdemCuttingRequestDTO):
    kind: Literal["milling"]
    depth_mm: Positive
    width_mm: Positive
    teeth: int = Field(gt=0)
    feed_axis: Literal["longitudinal", "cross", "vertical"] = "longitudinal"
    spindle: Literal["horizontal", "vertical"] | None = None
    standard_conditions: AdemStandardMillingDTO | None = None

    @model_validator(mode="after")
    def milling_input(self) -> "AdemMillingRequestDTO":
        if self.work_travel_mm is None:
            raise ValueError("Укажите рабочий ход фрезы с учётом врезания и перебега.")
        if self.standard_conditions is None and self.group_id is None:
            raise ValueError("Для табличного режима укажите группу материала ADEM.")
        return self


class AdemGrindingConditionsDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    grindability_group: int = Field(ge=1, le=5)
    hardness_hrc: Nonnegative | None = None
    tolerance_grade: int = Field(ge=5, le=14)
    roughness_ra_um: Positive
    inspection_method: Literal[1, 2, 3]
    surface_type: Literal[1, 2, 3, 4, 5, 6]
    wheel_hardness: str = Field(min_length=1)

    @model_validator(mode="after")
    def steel_hardness(self) -> "AdemGrindingConditionsDTO":
        if self.grindability_group in (1, 2) and self.hardness_hrc is None:
            raise ValueError("Для группы шлифуемости 1 или 2 укажите твёрдость HRC.")
        return self


class AdemGrindingRequestDTO(AdemMachineRequestDTO):
    kind: Literal["grinding"]
    operation: Literal["plunge", "longitudinal"] = "plunge"
    part_diameter_mm: Positive
    ground_width_mm: Positive | None = None
    ground_length_mm: Positive | None = None
    radial_stock_mm: Positive | None = None
    wheel_diameter_mm: Positive
    wheel_width_mm: Positive | None = None
    # Подтверждённая паспортом и маркировкой круга предельная скорость.
    wheel_limit_m_s: Positive
    wheel_rpm: Positive
    plunge_feed_mm_min: Positive | None = None
    longitudinal_feed_mm_min: Positive | None = None
    cross_feed_mm_per_stroke: Positive | None = None
    standard_conditions: AdemGrindingConditionsDTO | None = None

    @model_validator(mode="after")
    def grinding_method(self) -> "AdemGrindingRequestDTO":
        if self.operation == "longitudinal":
            if self.ground_length_mm is None:
                raise ValueError("Укажите длину шлифуемой поверхности.")
            if self.ground_width_mm is not None or self.plunge_feed_mm_min is not None:
                raise ValueError("Выберите параметры продольного шлифования.")
            if self.standard_conditions is None:
                if None in (
                    self.radial_stock_mm,
                    self.longitudinal_feed_mm_min,
                    self.cross_feed_mm_per_stroke,
                ):
                    raise ValueError(
                        "Укажите радиальный припуск, продольную и поперечную подачу."
                    )
            elif (
                self.wheel_width_mm is None
                or self.standard_conditions.surface_type > 4
                or self.longitudinal_feed_mm_min is not None
                or self.cross_feed_mm_per_stroke is not None
            ):
                raise ValueError(
                    "Для стандартного расчёта укажите ширину круга, форму 1–4 "
                    "и оставьте подачи для расчёта по таблицам ADEM."
                )
            return self
        if self.ground_width_mm is None:
            raise ValueError("Укажите ширину врезного шлифования.")
        if any(
            value is not None
            for value in (
                self.ground_length_mm,
                self.wheel_width_mm,
                self.longitudinal_feed_mm_min,
                self.cross_feed_mm_per_stroke,
            )
        ):
            raise ValueError("Выберите параметры врезного шлифования.")
        if self.standard_conditions is None:
            if self.plunge_feed_mm_min is None or self.radial_stock_mm is None:
                raise ValueError(
                    "Для подтверждённого режима укажите радиальный припуск и подачу."
                )
        elif self.plunge_feed_mm_min is not None:
            raise ValueError(
                "В стандартном расчёте подача определяется по таблицам ADEM."
            )
        return self


AdemMachiningRequestDTO = Annotated[
    AdemDrillingRequestDTO | AdemMillingRequestDTO | AdemGrindingRequestDTO,
    Field(discriminator="kind"),
]


class AdemCuttingGroupDTO(BaseModel):
    id: int
    title: str


class AdemMachiningOptionsDTO(BaseModel):
    package_version: str
    models: list[str]
    groups: list[AdemCuttingGroupDTO]
    standard_available: bool
    standard_hole_finishing_available: bool = False
    standard_longitudinal_grinding_available: bool = False


class AdemModeValuesDTO(BaseModel):
    rpm: Decimal
    speed: Decimal
    speed_unit: Literal["m/min", "m/s"]
    feed: Decimal
    feed_unit: Literal["mm/min"]
    feed_mm_per_rev: Decimal | None = None
    feed_mm_per_tooth: Decimal | None = None
    workpiece_rpm: Decimal | None = None
    cross_feed_mm_per_stroke: Decimal | None = None


class AdemMachiningCaseDTO(BaseModel):
    package_version: str
    kind: Literal["drilling", "milling", "grinding"]
    operation: (
        Literal["drill", "countersink", "ream", "plunge", "longitudinal"] | None
    ) = None
    method: Literal["tabular", "standard", "confirmed"]
    machine_model: str
    recommended: AdemModeValuesDTO
    accepted: AdemModeValuesDTO
    depth_mm: Decimal | None = None
    width_mm: Decimal | None = None
    passes: int
    to_min: Decimal
    work_travel_mm: Decimal | None = None
    approach_mm: Decimal | None = None
    overrun_mm: Decimal | None = None
    power_required_kw: Decimal | None = None
    spindle_power_kw: Decimal | None = None
    formula: str
    corrections: list[AdemTabularCorrectionDTO] = Field(default_factory=list)
    sources: dict[str, str]
    notes: list[str] = Field(default_factory=list)
    project_time_min: Decimal | None
    delta_min: Decimal | None


class AdemNormChoiceDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row_id: int = Field(gt=0)
    count: int = Field(default=1, gt=0)


class AdemInstallationChoiceDTO(AdemNormChoiceDTO):
    part_mass_kg: Positive


class AdemMicrometerChoiceDTO(AdemNormChoiceDTO):
    measured_length_mm: Positive
    lever: bool = False


AdemTimeKind = Literal["turning", "milling", "drilling", "grinding"]
AdemNormKind = Literal["installation", "measurement", "action", "setup", "preparation"]


class AdemTimeMachineRequestDTO(AdemMachineRequestDTO):
    kind: AdemTimeKind = "turning"
    confirmed_machine_size_mm: Positive | None = None


class AdemTimeOptionsRequestDTO(AdemTimeMachineRequestDTO):
    simultaneous_parts: int = Field(default=1, gt=0)
    part_mass_kg: Positive | None = None
    measured_length_mm: Positive | None = None
    lever: bool = False


class AdemTimeCaseRequestDTO(AdemTimeMachineRequestDTO):
    batch_size: int = Field(gt=0)
    simultaneous_parts: int = Field(default=1, gt=0)
    piece_factor: Positive = Decimal(1)
    operation_cutting_min: Positive | None = None
    cutting_passes: list[TrajectorySegmentDTO] = Field(
        default_factory=list, max_length=1000
    )
    installation: AdemInstallationChoiceDTO | None = None
    measurements: list[AdemMicrometerChoiceDTO] = Field(
        default_factory=list, max_length=100
    )
    actions: list[AdemNormChoiceDTO] = Field(default_factory=list, max_length=100)
    setup: list[AdemNormChoiceDTO] = Field(default_factory=list, max_length=100)
    preparation: list[AdemNormChoiceDTO] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def validate_time_basis(self) -> "AdemTimeCaseRequestDTO":
        if (self.operation_cutting_min is not None) == bool(self.cutting_passes):
            raise ValueError(
                "Укажите либо основное время операции, либо рабочие проходы."
            )
        if any(segment.kind == "rapid" for segment in self.cutting_passes):
            raise ValueError("Быстрые ходы не входят в основное время по 00000007.alg.")
        if (
            self.simultaneous_parts > self.batch_size
            or self.batch_size % self.simultaneous_parts
        ):
            raise ValueError(
                "Для этого расчёта партия должна состоять из полных циклов обработки."
            )
        return self


class AdemNormLineDTO(BaseModel):
    kind: AdemNormKind
    label: str
    basis: Literal["cycle", "batch"]
    unit_minutes: Decimal
    count: int
    minutes: Decimal
    source: str


class AdemNormOptionDTO(BaseModel):
    row_id: int
    label: str
    unit_minutes: Decimal


class AdemTimeOptionsDTO(BaseModel):
    package_version: str
    machine_model: str
    machine_size_mm: Decimal
    machine_size_source: str
    norms: dict[AdemNormKind, list[AdemNormOptionDTO]]


class AdemTimeCaseDTO(BaseModel):
    package_version: str
    machine_model: str
    kind: AdemTimeKind
    machine_size_mm: Decimal
    lines: list[AdemNormLineDTO]
    batch_size: int
    simultaneous_parts: int
    to_min_per_part: Decimal
    tv_factor: Decimal
    tv_min_per_part: Decimal
    operational_min_per_part: Decimal
    service_and_rest_percent: Decimal
    service_and_rest_min_per_part: Decimal
    piece_factor: Decimal
    piece_min_per_part: Decimal
    setup_min_per_batch: Decimal
    preparation_min_per_batch: Decimal
    tpz_min_per_batch: Decimal
    piece_calculation_min_per_part: Decimal
    total_min_per_batch: Decimal
    project_time_min: Decimal | None
    delta_min_per_part: Decimal | None
    sources: dict[str, str]


class AdemProfileCutRequestDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: Literal["round", "square", "round_tube", "square_tube"]
    outer_mm: Positive
    wall_mm: Positive | None = None
    blank_length_mm: Positive
    cut_width_mm: Positive
    clamp_allowance_mm: Nonnegative
    bar_lengths_mm: list[Positive] = Field(min_length=1, max_length=30)
    density_g_cm3: Positive | None = None
    linear_kg_m: Positive | None = None

    @model_validator(mode="after")
    def validate_profile(self) -> "AdemProfileCutRequestDTO":
        if self.profile.endswith("_tube"):
            if self.wall_mm is None or self.wall_mm * 2 >= self.outer_mm:
                raise ValueError(
                    "Удвоенная толщина стенки трубы должна быть меньше "
                    "наружного размера."
                )
        elif self.wall_mm is not None:
            raise ValueError("Толщина стенки задаётся для трубы.")
        if self.density_g_cm3 is None and self.linear_kg_m is None:
            raise ValueError("Укажите плотность или погонную массу проката.")
        if len(set(self.bar_lengths_mm)) != len(self.bar_lengths_mm):
            raise ValueError("Длины прутков должны различаться.")
        return self


class AdemProfileCutVariantDTO(BaseModel):
    bar_length_mm: Decimal
    pieces_per_bar: int
    total_remainder_mm: Decimal
    free_remainder_mm: Decimal | None
    norm_with_remainder_kg: Decimal | None


class AdemProfileCutDTO(BaseModel):
    package_version: str
    section_area_mm2: Decimal
    mass_method: Literal["linear", "density"]
    blank_mass_kg: Decimal
    density_blank_mass_kg: Decimal | None
    mass_difference_kg: Decimal | None
    norm_without_remainder_kg: Decimal
    variants: list[AdemProfileCutVariantDTO]
    sources: dict[str, str]

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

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

    part_diameter_mm: Decimal = Field(
        gt=0, le=260, max_digits=8, decimal_places=3
    )
    part_length_mm: Decimal = Field(
        gt=0, le=2000, max_digits=8, decimal_places=3
    )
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
            raise ValueError(
                "Конечный диаметр должен быть меньше начального."
            )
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
    machinability: Decimal | None = None
    table_group_id: int
    table_group_match: Literal["exact", "mapped"]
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
    tabular: AdemTabularModeDTO
    standard: AdemStandardModeDTO
    project: AdemProjectModeDTO
    comparison: list[AdemDifferenceDTO]

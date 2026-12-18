from datetime import datetime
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

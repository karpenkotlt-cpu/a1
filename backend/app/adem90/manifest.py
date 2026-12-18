"""Манифест версии пакета ADEM: состав, контрольные суммы, расчётные группы."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MANIFEST_NAME = "manifest.json"
NORMALIZED_DIR = "normalized"
SOURCE_DIR = "source"
SOURCE_INDEX = "source/index.jsonl"
GroupStatus = Literal[
    "awaiting_transfer", "transferring", "verified", "needs_input", "unavailable"
]


class NormalizedTableDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    rows: int = Field(ge=0)


class NormalizedFileDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(ge=0)
    rows: int = Field(ge=0)
    tables: list[NormalizedTableDef]
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    sources: list[str] = Field(min_length=1)
    # database — выгрузка MDB (tables и rows заполнены); form — нормализованная
    # форма (rows = число полей, tables пусто); table — нормализованный
    # текстовый справочник ADEM (rows = число строк, tables пусто)
    kind: Literal["database", "form", "table"] = "database"
    title: str = ""


class SourceSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index: str
    files: int = Field(ge=0)
    bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    databases: int = Field(ge=0)
    included: list[str]
    excluded: dict[str, str]
    skipped_suffixes: list[str]


class GroupDef(BaseModel):
    """Расчётная группа: точки входа в исходниках и состояние переноса."""

    model_config = ConfigDict(extra="forbid")

    code: str
    title: str
    entries: list[str]
    status: GroupStatus


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["adem90.manifest/1"] = "adem90.manifest/1"
    version: str = Field(min_length=1)
    created_on: date
    source_build: str
    source_root: str
    source: SourceSummary
    normalized: list[NormalizedFileDef]
    required_normalized: list[str]
    groups: list[GroupDef]
    controls: list[str]
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @property
    def rows(self) -> int:
        return sum(entry.rows for entry in self.normalized if entry.kind == "database")

    @property
    def tables(self) -> int:
        return sum(
            len(entry.tables) for entry in self.normalized if entry.kind == "database"
        )

    @property
    def forms(self) -> list[NormalizedFileDef]:
        return [entry for entry in self.normalized if entry.kind == "form"]

"""Карта наладки CAM (HTML, формат ``setup-sections-v1``) как эталон расчёта.

Разбирает карту на установы, переходы и инструмент, собирает эталон для сверки
с расчётным маршрутом (``SetupReference``) и сопоставляет время карты с КП.

    python -m scripts.setup_card card.html --json card.json
    python -m scripts.setup_card card.html --setup-reference ref.json \
        --step-sha256 <SHA-256 STEP>
    python -m scripts.setup_card card.json --compare quote.json --report report.md
"""

import argparse
import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from html.parser import HTMLParser
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, model_validator

CARD_FORMAT = "setup-sections-v1"
_SKIP = frozenset({"script", "style", "noscript", "template"})
_GRIP = "\u22ee\u22ee"
_COPY_SUFFIX = re.compile(r"(?:_COPY(?:_\d+)?|_\d+)$")
_ORDINAL = re.compile(r"^(?P<ordinal>\d+)_(?P<body>.+)$")
_SETUP = re.compile(r"U\d+")
_TOOL = re.compile(
    r"^(?P<prefix>[A-Z_]*?)(?P<number>\d+(?:\.\d+)?)(?:R(?P<radius>\d+(?:\.\d+)?))?$"
)
_TOOL_KINDS = {
    "MILL": "end",
    "BALL": "ball",
    "S": "drill",
    "SPOT": "spot",
    "CHAMFER": "chamfer",
    "SIMOXCHAMFER": "chamfer",
    "THREAD": "thread",
}
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")

ToolKind = Literal["end", "ball", "drill", "spot", "chamfer", "thread", "unknown"]
NonNegative = Annotated[float, Field(ge=0)]
Strict = ConfigDict(extra="forbid", str_strip_whitespace=True)

FAMILY_TITLES = {
    "face_milling": "Торцевание плоскостей",
    "cavity_roughing": "Черновая выборка",
    "wall_finishing": "Чистовая обработка стенок",
    "surface_3d": "3D-поверхности",
    "spot_drilling": "Центровка отверстий",
    "drilling": "Сверление",
    "hole_milling": "Фрезерование отверстий",
    "thread_milling": "Резьбофрезерование",
    "deburring": "Снятие кромок",
    "review": "Неподтверждённые поверхности",
    "other": "Прочее",
}
# Время этих семейств пропорционально объёму или площади зоны маршрута.
VOLUME_FAMILIES = frozenset({"face_milling", "cavity_roughing"})
AREA_FAMILIES = frozenset({"wall_finishing", "surface_3d"})
_ROUTE_FAMILIES = {
    "profile_milling": "cavity_roughing",
    "open_milling": "cavity_roughing",
    "wall_milling": "wall_finishing",
    "surface_milling": "surface_3d",
    "drilling": "drilling",
    "hole_milling": "hole_milling",
    "review": "review",
}


def cam_family(template: str) -> str:
    """Семейство операций CAM по имени шаблона NX без порядкового номера."""
    name = template.upper()
    if "DEBURR" in name or "CHAMFER" in name:
        return "deburring"
    if name.startswith("SPOT") or "CENTER_DRILL" in name:
        return "spot_drilling"
    if "THREAD" in name or name.startswith("TAP"):
        return "thread_milling"
    if name.startswith("HOLE_MILL") or name.startswith("HELICAL"):
        return "hole_milling"
    if name.startswith("DRILL") or "PECK" in name or "BREAK_CHIP" in name:
        return "drilling"
    if name.startswith("FACE_MILL") or name in {"FACING", "PLANAR_FACE"}:
        return "face_milling"
    if not name.startswith("PLANAR_MILL") and any(
        key in name for key in ("ZLEVEL", "PROFIL", "WALL", "STEEP", "CORNER")
    ):
        return "wall_finishing"
    if any(
        key in name
        for key in (
            "CURVE",
            "FLOW",
            "STREAM",
            "CONTOUR_SURFACE",
            "SEQUENTIAL",
            "MORPH",
            "SURFACE",
            "BLEND",
        )
    ):
        return "surface_3d"
    if any(
        key in name
        for key in (
            "CAVITY",
            "POCKET",
            "PLANAR",
            "ADAPTIVE",
            "TRENDING",
            "PLUNGE",
            "MILL",
        )
    ):
        return "cavity_roughing"
    return "other"


def operation_template(name: str) -> str:
    """Имя шаблона NX: без порядкового номера и суффиксов копий."""
    match = _ORDINAL.match(name.strip())
    body = match.group("body") if match else name.strip()
    # Суффиксы вида _COPY, _COPY_2 и _1 отличают копии операции; корень
    # шаблона содержит подчёркивание, поэтому имя из одного слова не трогаем.
    while "_" in body and (suffix := _COPY_SUFFIX.search(body)):
        body = body[: suffix.start()]
    return body


def route_family(step: Mapping[str, Any]) -> str:
    """Семейство перехода расчётного маршрута."""
    code = str(step.get("operation_code") or "")
    if code == "face_milling":
        # Открытую плоскость с запасом места торцует только крупная фреза,
        # остальные плоскости в CAM снимаются выборкой.
        requirements = step.get("requirements") or {}
        return (
            "face_milling"
            if requirements.get("min_tool_diameter_mm")
            else "cavity_roughing"
        )
    return _ROUTE_FAMILIES.get(code, "other")


def _seconds(text: str) -> int | None:
    parts = [int(value) for value in text.strip().split(":") if value.strip().isdigit()]
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + part
    return seconds or None


def _number(text: str | None) -> float | None:
    match = _NUMBER.search(text or "")
    return float(match.group()) if match else None


class CardSource(BaseModel):
    model_config = Strict

    file_name: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class CardTool(BaseModel):
    model_config = Strict

    number: int = Field(ge=1)
    name: str = Field(min_length=1)
    cutcom: str | None = None
    kind: ToolKind = "unknown"
    diameter_mm: PositiveFloat | None = None
    corner_radius_mm: NonNegative | None = None
    pitch_mm: PositiveFloat | None = None

    @model_validator(mode="before")
    @classmethod
    def describe(cls, value: object) -> object:
        if not isinstance(value, Mapping) or value.get("kind"):
            return value
        data = dict(value)
        match = _TOOL.match(str(data.get("name") or ""))
        if match:
            kind = _TOOL_KINDS.get(match.group("prefix"), "unknown")
            number = float(match.group("number"))
            data["kind"] = kind
            if kind == "thread":
                data["pitch_mm"] = number
            elif kind != "unknown":
                data["diameter_mm"] = number
            if match.group("radius"):
                radius = match.group("radius")
                data["corner_radius_mm"] = (
                    float(radius) / 10
                    if len(radius) > 1 and radius[0] == "0"
                    else float(radius)
                )
        return data


class CardOperation(BaseModel):
    model_config = Strict

    id: str = Field(pattern=r"^[^/]+/\d+$")
    ordinal: int = Field(ge=1)
    name: str = Field(min_length=1)
    z_min_mm: float | None = None
    tool_number: int | None = Field(default=None, ge=1)
    tool_name: str | None = None
    cutcom: str | None = None
    time_s: int = Field(ge=1)
    feed_mm_min: PositiveFloat | None = None
    rpm: PositiveFloat | None = None
    stock_wall_mm: NonNegative | None = None
    stock_floor_mm: NonNegative | None = None
    tool_change: bool = False
    tag: str | None = None

    @property
    def template(self) -> str:
        return operation_template(self.name)

    @property
    def family(self) -> str:
        return cam_family(self.template)

    @property
    def time_min(self) -> float:
        return self.time_s / 60


class CardSetup(BaseModel):
    model_config = Strict

    id: str = Field(pattern=r"^U\d+$")
    label: str = Field(min_length=1)
    time_s: int = Field(ge=0)
    tool_names: list[str] = Field(default_factory=list)
    operations: list[CardOperation] = Field(min_length=1)
    datum: dict[str, str | None] = Field(default_factory=dict)

    @model_validator(mode="after")
    def operation_ids(self) -> "CardSetup":
        for operation in self.operations:
            if operation.id != f"{self.id}/{operation.ordinal:02d}":
                raise ValueError(f"Переход {operation.id} вне установа {self.id}.")
        return self


class SetupCard(BaseModel):
    model_config = Strict

    schema_version: Literal[1] = 1
    format: str = CARD_FORMAT
    source: CardSource | None = None
    designation: str = Field(min_length=1)
    date: str | None = None
    stock_lwh_mm: tuple[PositiveFloat, PositiveFloat, PositiveFloat]
    tools: list[CardTool] = Field(min_length=1)
    setups: list[CardSetup] = Field(min_length=1)

    @model_validator(mode="after")
    def known_tools(self) -> "SetupCard":
        catalog = {(tool.number, tool.name) for tool in self.tools}
        for setup in self.setups:
            for operation in setup.operations:
                if (operation.tool_number, operation.tool_name) not in catalog:
                    raise ValueError(
                        f"У перехода {operation.id} инструмент "
                        f"T{operation.tool_number} {operation.tool_name} "
                        "отсутствует в каталоге карты."
                    )
            unknown = set(setup.tool_names) - {tool.name for tool in self.tools}
            if unknown:
                raise ValueError(
                    f"В установе {setup.id} неизвестный инструмент: {unknown}."
                )
        return self

    @property
    def total_time_s(self) -> int:
        return sum(
            operation.time_s for setup in self.setups for operation in setup.operations
        )


class _Draft:
    def __init__(self, index: int) -> None:
        self.index = index
        self.id = ""
        self.label = ""
        self.time_s = 0
        self.datum: dict[str, str | None] = {}
        self.tools: list[tuple[int, str, str | None]] = []
        self.operations: list[dict[str, Any]] = []


class _CardParser(HTMLParser):
    """Читает секции ``.setup-document`` без встроенной модели и кода редактора."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, dict[str, str]]] = []
        self.skip = 0
        self.in_body = False
        self.catalog: list[tuple[int, str, str | None]] = []
        self.designation = ""
        self.date: str | None = None
        self.stock: tuple[float, float, float] | None = None
        self.drafts: list[_Draft] = []
        self._draft: _Draft | None = None
        self._table = ""
        self._row: dict[str, Any] | None = None
        self._cell: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key: value or "" for key, value in attrs}
        if tag == "body":
            self.in_body = True
        if not self.in_body:
            return
        if tag in _SKIP:
            self.skip += 1
            return
        if self.skip:
            return
        self.stack.append((tag, attributes))
        classes = attributes.get("class", "").split()
        if tag == "section" and "setup-document" in classes and self._draft is None:
            self._draft = _Draft(len(self.drafts) + 1)
            # Идентификатор СКС и имя папки CAM записаны в самой секции.
            try:
                identity = json.loads(
                    attributes.get("data-nx-setup-identity") or "null"
                )
            except ValueError:
                identity = None
            if isinstance(identity, dict):
                self._draft.id = str(identity.get("mcs") or "")
                folder = identity.get("folder")
                if isinstance(folder, list) and folder:
                    self._draft.label = str(folder[-1])
        elif tag == "table":
            self._table = " ".join(classes)
        elif tag == "tr":
            self._row = {
                "kind": attributes.get("data-kind", ""),
                "tag": attributes.get("data-operation-tag") or None,
                "cells": {},
            }
        elif tag in ("td", "th") and self._row is not None:
            self._cell = {
                "text": [],
                "column": attributes.get("data-column-id")
                or attributes.get("data-tool-column-id", ""),
            }
        elif (
            tag == "input"
            and self._cell is not None
            and "datum-input" in attributes.get("class", "").split()
        ):
            self._cell["text"].append(attributes.get("value", ""))

    def handle_endtag(self, tag: str) -> None:
        if not self.in_body:
            return
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        index = next(
            (i for i in range(len(self.stack) - 1, -1, -1) if self.stack[i][0] == tag),
            None,
        )
        if index is None:
            return
        opening = self.stack[index][1]
        del self.stack[index:]
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            text = " ".join("".join(self._cell["text"]).split()).removeprefix(_GRIP)
            key = self._cell["column"] or str(len(self._row["cells"]))
            self._row["cells"][key] = text
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self._finish_row(self._row)
            self._row = None
        elif tag == "table":
            self._table = ""
        elif tag == "section" and "setup-document" in opening.get("class", "").split():
            if self._draft is not None and self._draft.operations:
                self.drafts.append(self._draft)
            self._draft = None

    def handle_data(self, data: str) -> None:
        if self.skip or not self.in_body or self._cell is None:
            return
        self._cell["text"].append(data)

    def _finish_row(self, row: dict[str, Any]) -> None:
        cells: dict[str, str] = row["cells"]
        if "metadata" in self._table:
            self._metadata(cells)
        elif row["kind"] == "tool" and "catalog-table" in self._table:
            tool = self._tool(cells)
            if tool and tool not in self.catalog:
                self.catalog.append(tool)
        elif (
            row["kind"] == "tool" and "tools" in self._table and self._draft is not None
        ):
            tool = self._tool(cells)
            if tool:
                self._draft.tools.append(tool)
        elif "ops" in self._table and self._draft is not None:
            self._operation(row)

    def _metadata(self, cells: dict[str, str]) -> None:
        values = list(cells.values())
        for key, value in zip(values[::2], values[1::2], strict=False):
            label = key.strip().rstrip(":").upper()
            if label == "ДЕТАЛЬ" and not self.designation:
                self.designation = value.strip()
            elif label == "ДАТА" and self.date is None:
                self.date = value.strip() or None
            elif label == "ЗАГОТОВКА" and self.stock is None:
                sizes = [float(item) for item in _NUMBER.findall(value)]
                if len(sizes) == 3:
                    self.stock = (sizes[0], sizes[1], sizes[2])
            elif self._draft is not None and label in {"X", "Y", "Z"}:
                self._draft.datum[label] = value.strip() or None
        for value in values:
            setup = _SETUP.fullmatch(value.strip())
            if setup and self._draft is not None:
                self._draft.id = setup.group()
                return

    @staticmethod
    def _tool(cells: dict[str, str]) -> tuple[int, str, str | None] | None:
        number = _number(cells.get("number"))
        name = cells.get("name", "").strip()
        if number is None or number < 1 or not name:
            return None
        return int(number), name, cells.get("cutcom") or None

    def _operation(self, row: dict[str, Any]) -> None:
        assert self._draft is not None
        cells = row["cells"]
        name = cells.get("name", "").strip()
        time_s = _seconds(cells.get("time", ""))
        if time_s is None:
            return
        if row["kind"] == "group":
            self._draft.time_s = time_s
            self._draft.label = self._draft.label or name
            return
        match = _ORDINAL.match(name)
        tool_number = _number(cells.get("number"))
        setup = _SETUP.fullmatch(cells.get("mcs", "").strip())
        if setup:
            self._draft.id = self._draft.id or setup.group()
        self._draft.operations.append(
            {
                "ordinal": (
                    int(match.group("ordinal"))
                    if match
                    else len(self._draft.operations) + 1
                ),
                "name": name,
                "z_min_mm": _number(cells.get("zmin")),
                "tool_number": int(tool_number) if tool_number else None,
                "tool_name": cells.get("tool") or None,
                "cutcom": cells.get("cutcom") or None,
                "time_s": time_s,
                "feed_mm_min": _number(cells.get("feed")),
                "rpm": _number(cells.get("speed")),
                "stock_wall_mm": _number(cells.get("stock")),
                "stock_floor_mm": _number(cells.get("floor_stock")),
                "tag": row["tag"],
            }
        )


def parse_card(html: str, *, source: CardSource | None = None) -> SetupCard:
    """Собирает эталон из текста карты наладки."""
    parser = _CardParser()
    parser.feed(html)
    if parser.stock is None:
        raise ValueError("В карте не найден размер заготовки «Д×Ш×В».")
    if not parser.drafts:
        raise ValueError("В карте не найдено ни одного установа с переходами.")
    setups = []
    for draft in parser.drafts:
        setup_id = draft.id or f"U{draft.index}"
        previous: int | None = None
        operations = []
        for item in draft.operations:
            tool_change = item["tool_number"] != previous
            previous = item["tool_number"]
            operations.append(
                CardOperation(
                    id=f"{setup_id}/{item['ordinal']:02d}",
                    tool_change=tool_change,
                    **item,
                )
            )
        setups.append(
            CardSetup(
                id=setup_id,
                label=draft.label or setup_id,
                time_s=draft.time_s
                or sum(operation.time_s for operation in operations),
                tool_names=sorted({name for _, name, _ in draft.tools}),
                operations=operations,
                datum=draft.datum,
            )
        )
    catalog = parser.catalog or [
        tool for draft in parser.drafts for tool in draft.tools
    ]
    return SetupCard(
        source=source,
        designation=parser.designation or "Без обозначения",
        date=parser.date,
        stock_lwh_mm=parser.stock,
        tools=[
            CardTool(number=number, name=name, cutcom=cutcom)
            for number, name, cutcom in catalog
        ],
        setups=setups,
    )


def load_card(path: Path) -> SetupCard:
    """Читает эталон из разобранного JSON или исходного HTML."""
    raw = path.read_bytes()
    if path.suffix.lower() == ".json":
        return SetupCard.model_validate_json(raw)
    digest = hashlib.sha256(raw).hexdigest()
    return parse_card(
        raw.decode("utf-8"), source=CardSource(file_name=path.name, sha256=digest)
    )


def to_setup_reference(
    card: SetupCard,
    *,
    step_sha256: str,
    occurrence_id: str | None = None,
    geometry_links: Iterable[Mapping[str, Any]] = (),
    manual_links: Iterable[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Эталон сверки маршрута по схеме ``SetupReference`` версии 1."""
    return {
        "schema_version": 1,
        "purpose": "route_reference",
        "part": {
            "designation": card.designation,
            "step_sha256": step_sha256,
            "occurrence_id": occurrence_id,
        },
        "source": card.source.model_dump() if card.source else None,
        "stock": {"length_width_height_mm": list(card.stock_lwh_mm)},
        "setups": [
            {
                "operations": [
                    {"id": operation.id, "cam_name": operation.name}
                    for operation in setup.operations
                ]
            }
            for setup in card.setups
        ],
        "geometry_links": [dict(link) for link in geometry_links],
        "manual_links": [dict(link) for link in manual_links],
    }


def _step_minutes(result: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Время резания по идентификатору перехода маршрута.

    Групповая норма не делится между переходами: такие переходы помечены
    ``grouped`` и не входят в время семейства.
    """
    minutes: dict[str, dict[str, Any]] = {}
    separate = (result.get("report") or {}).get("separate_cost")
    if separate:
        for row in separate.get("time") or []:
            cutting = row.get("cutting_minutes_per_part")
            if row.get("step_id") and not row.get("is_setup"):
                minutes[row["step_id"]] = {
                    "cutting_min": float(cutting) if cutting is not None else None,
                    "grouped": False,
                    "norm_source": None,
                }
        return minutes
    for operation in result.get("operations") or []:
        if operation.get("execution") != "machine":
            continue
        cutting = sum(
            float(line["minutes"])
            for line in operation.get("time_lines") or []
            if line.get("phase") == "cutting"
        )
        ids = operation.get("route_step_ids") or []
        for step_id in ids:
            minutes[step_id] = {
                "cutting_min": cutting if len(ids) == 1 else None,
                "grouped": len(ids) != 1,
                "norm_source": operation.get("code"),
            }
    return minutes


def _rounded(value: float | None, digits: int = 2) -> float | None:
    return round(value, digits) if value is not None else None


def _family_row() -> dict[str, Any]:
    return {
        "steps": 0,
        "operations": 0,
        "time_min": 0.0,
        "removed_cm3": 0.0,
        "area_dm2": 0.0,
    }


def compare_card(card: SetupCard, quote: Mapping[str, Any]) -> dict[str, Any]:
    """Сопоставляет время и инструмент карты с сохранённым расчётом КП."""
    result = quote["result"]
    report = result.get("report") or {}
    route = report.get("mesh_route") or {}
    steps = route.get("features") or []
    minutes = _step_minutes(result)
    recognition = report.get("recognition") or {}
    balance = route.get("chip_volume_balance") or {}
    reference = report.get("setup_reference") or {}
    comparison = reference.get("comparison") or {}

    card_families: dict[str, dict[str, Any]] = {}
    templates: dict[str, dict[str, Any]] = {}
    card_tools: dict[str, dict[str, Any]] = {}
    for setup in card.setups:
        for operation in setup.operations:
            row = card_families.setdefault(operation.family, _family_row())
            row["operations"] += 1
            row["time_min"] += operation.time_min
            templates.setdefault(
                operation.template, {"family": operation.family, "count": 0}
            )["count"] += 1
            tool = card_tools.setdefault(
                operation.tool_name or "—", {"operations": 0, "time_min": 0.0}
            )
            tool["operations"] += 1
            tool["time_min"] += operation.time_min

    route_families: dict[str, dict[str, Any]] = {}
    route_tools: dict[tuple[str, str], dict[str, Any]] = {}
    centers: dict[str, dict[str, Any]] = {}
    unassigned: Counter[str] = Counter()
    for step in steps:
        family = route_family(step)
        row = route_families.setdefault(family, _family_row())
        row["steps"] += 1
        row["removed_cm3"] += float(step.get("volume_mm3") or 0) / 1000
        row["area_dm2"] += float(step.get("finish_area_mm2") or 0) / 10000
        timing = minutes.get(step.get("feature_id") or "")
        if timing and not timing["grouped"] and timing["cutting_min"] is not None:
            row["time_min"] += timing["cutting_min"]
        resources = step.get("resources") or {}
        candidates = resources.get("candidates") or []
        if resources.get("status") != "compatible" or not candidates:
            unassigned[resources.get("status") or "none"] += 1
            continue
        candidate = candidates[0]
        key = (candidate.get("center_code") or "", candidate.get("selected_tool") or "")
        tool = route_tools.setdefault(key, {"steps": 0, "families": Counter()})
        tool["steps"] += 1
        tool["families"][family] += 1
        center = centers.setdefault(
            key[0], {"name": candidate.get("center_name"), "steps": 0, "rate": None}
        )
        center["steps"] += 1
        center["rate"] = candidate.get("machine_rate_per_min") or center["rate"]

    families = []
    # Семейства идут в порядке техпроцесса, а не по алфавиту.
    for family in FAMILY_TITLES:
        if family not in card_families and family not in route_families:
            continue
        cam, calc = card_families.get(family), route_families.get(family)
        card_min = cam["time_min"] if cam else 0.0
        implied = None
        if card_min and calc:
            if family in VOLUME_FAMILIES:
                implied = calc["removed_cm3"] / card_min
            elif family in AREA_FAMILIES:
                implied = calc["area_dm2"] / card_min
        families.append(
            {
                "family": family,
                "title": FAMILY_TITLES[family],
                "card_operations": cam["operations"] if cam else 0,
                "card_time_min": _rounded(card_min),
                "route_steps": calc["steps"] if calc else 0,
                "route_removed_cm3": _rounded(calc["removed_cm3"]) if calc else 0.0,
                "route_area_dm2": _rounded(calc["area_dm2"]) if calc else 0.0,
                "route_time_min": _rounded(calc["time_min"]) if calc else 0.0,
                "implied_rate": _rounded(implied),
                "implied_unit": (
                    "см³/мин"
                    if family in VOLUME_FAMILIES
                    else "дм²/мин" if family in AREA_FAMILIES else None
                ),
            }
        )

    return {
        "designation": card.designation,
        "quote": {"id": quote.get("id"), "name": quote.get("name")},
        "stock": {
            "card_lwh_mm": list(card.stock_lwh_mm),
            "quote_plate_mm": (quote.get("request") or {}).get("plate_dimensions_mm"),
            "quote_box_mm": result.get("stock_box_mm"),
        },
        "totals": {
            "card_setups": len(card.setups),
            "card_operations": sum(len(setup.operations) for setup in card.setups),
            "card_cycle_min": _rounded(card.total_time_s / 60),
            "route_setups": len(recognition.get("setups") or []),
            "route_steps": len(steps),
            "route_cutting_min": _rounded(
                sum(
                    timing["cutting_min"]
                    for timing in minutes.values()
                    if not timing["grouped"] and timing["cutting_min"] is not None
                )
            ),
            "route_machine_min": result.get("machine_time_min"),
            "route_setup_min": result.get("setup_time_min"),
            "removed_cm3": _rounded(
                float(balance.get("exact_removed_mm3") or 0) / 1000
            ),
            "residual_cm3": _rounded(float(balance.get("residual_mm3") or 0) / 1000),
            "price_per_part": result.get("price_per_part"),
        },
        "setups": {
            "card": [
                {
                    "id": setup.id,
                    "label": setup.label,
                    "operations": len(setup.operations),
                    "time_min": _rounded(
                        sum(operation.time_min for operation in setup.operations)
                    ),
                    "tools": setup.tool_names,
                    "datum": setup.datum,
                }
                for setup in card.setups
            ],
            "route": [
                {
                    "id": setup.get("setup_id"),
                    "operations": len(setup.get("operations") or []),
                }
                for setup in recognition.get("setups") or []
            ],
        },
        "templates": templates,
        "families": families,
        "tools": {
            "card": [
                {
                    **tool.model_dump(exclude_none=True),
                    **{
                        key: _rounded(value) if key == "time_min" else value
                        for key, value in card_tools.get(
                            tool.name, {"operations": 0, "time_min": 0.0}
                        ).items()
                    },
                }
                for tool in sorted(
                    card.tools, key=lambda item: (item.number, item.name)
                )
            ],
            "route": [
                {
                    "center": center,
                    "tool": tool,
                    "steps": row["steps"],
                    "families": dict(row["families"]),
                }
                for (center, tool), row in sorted(route_tools.items())
            ],
        },
        "equipment": {
            "route": centers,
            "steps_without_resource": dict(sorted(unassigned.items())),
            "card_machine": None,
        },
        "reference": {
            "status": reference.get("status"),
            "setup_counts": comparison.get("setup_counts"),
            "operation_counts": comparison.get("operation_counts"),
            "unlinked": len(comparison.get("unlinked_sheet_operations") or []),
        },
    }


def _row(*cells: object) -> str:
    return (
        "| " + " | ".join("—" if cell is None else str(cell) for cell in cells) + " |"
    )


def render_markdown(report: Mapping[str, Any]) -> str:
    totals, stock = report["totals"], report["stock"]
    plate = stock["quote_plate_mm"] or stock["quote_box_mm"] or []
    lines = [
        f"# Эталон «{report['designation']}» против расчёта",
        "",
        "| Показатель | Карта наладки | Расчёт |",
        "|---|---|---|",
        _row(
            "Заготовка Д×Ш×В, мм",
            " × ".join(f"{size:g}" for size in stock["card_lwh_mm"]),
            " × ".join(f"{size:g}" for size in plate),
        ),
        _row("Установы", totals["card_setups"], totals["route_setups"]),
        _row("Переходы", totals["card_operations"], totals["route_steps"]),
        _row(
            "Время, мин",
            f"{totals['card_cycle_min']} (цикл)",
            f"{totals['route_cutting_min']} (резание) · "
            f"{totals['route_machine_min']} (станок)",
        ),
        _row(
            "Съём / остаток, см³",
            "—",
            f"{totals['removed_cm3']} / {totals['residual_cm3']}",
        ),
        _row("Цена за деталь", "—", totals["price_per_part"]),
        "",
        "## Семейства операций",
        "",
        "| Семейство | Переходов карты | Время карты, мин | Переходов расчёта | "
        "Съём, см³ | Площадь, дм² | Резание, мин | На минуту карты |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in report["families"]:
        rate = None
        if row["implied_rate"] is not None:
            rate = f"{row['implied_rate']} {row['implied_unit']}"
        lines.append(
            _row(
                row["title"],
                row["card_operations"],
                row["card_time_min"],
                row["route_steps"],
                row["route_removed_cm3"],
                row["route_area_dm2"],
                row["route_time_min"],
                rate,
            )
        )
    lines += [
        "",
        "## Установы карты",
        "",
        "| Установ | Переходов | Инструментов | Время, мин |",
        "|---|---|---|---|",
    ]
    lines += [
        _row(
            setup["label"], setup["operations"], len(setup["tools"]), setup["time_min"]
        )
        for setup in report["setups"]["card"]
    ]
    lines += [
        "",
        "## Инструмент по карте",
        "",
        "| T | Инструмент | Тип | Ø, мм | R, мм | Переходов | Время, мин |",
        "|---|---|---|---|---|---|---|",
    ]
    for tool in report["tools"]["card"]:
        lines.append(
            _row(
                tool["number"],
                tool["name"],
                tool["kind"],
                tool.get("diameter_mm"),
                tool.get("corner_radius_mm"),
                tool.get("operations", 0),
                tool.get("time_min", 0.0),
            )
        )
    lines += ["", "## Назначенный ресурс в расчёте", ""]
    if report["tools"]["route"]:
        lines += [
            "| Станок | Инструмент | Переходов | Семейства |",
            "|---|---|---|---|",
        ]
        lines += [
            _row(row["center"], row["tool"], row["steps"], row["families"])
            for row in report["tools"]["route"]
        ]
    else:
        lines.append("Ни один переход не получил совместимый ресурс.")
    if report["equipment"]["steps_without_resource"]:
        lines += [
            "",
            "Переходы без назначенного ресурса: "
            + json.dumps(
                report["equipment"]["steps_without_resource"], ensure_ascii=False
            )
            + ".",
        ]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("card", type=Path, help="HTML карты или разобранный JSON")
    parser.add_argument("--json", type=Path, help="записать разобранную карту")
    parser.add_argument("--setup-reference", type=Path, help="записать эталон сверки")
    parser.add_argument(
        "--step-sha256", help="SHA-256 исходника STEP для эталона сверки"
    )
    parser.add_argument(
        "--links", type=Path, help="JSON с occurrence_id, geometry_links и manual_links"
    )
    parser.add_argument(
        "--compare", type=Path, help="JSON сохранённого КП (GET /quotes/{id})"
    )
    parser.add_argument(
        "--report", type=Path, help="записать отчёт сопоставления (.json или .md)"
    )
    args = parser.parse_args()
    card = load_card(args.card)
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(card.model_dump_json(indent=2) + "\n", encoding="utf-8")
    if args.setup_reference is not None:
        if not args.step_sha256:
            parser.error("--setup-reference требует --step-sha256.")
        links: dict[str, Any] = {"geometry_links": [], "manual_links": []}
        if args.links is not None:
            links |= json.loads(args.links.read_text(encoding="utf-8"))
        reference = to_setup_reference(
            card,
            step_sha256=args.step_sha256,
            occurrence_id=links.get("occurrence_id"),
            geometry_links=links["geometry_links"],
            manual_links=links["manual_links"],
        )
        args.setup_reference.parent.mkdir(parents=True, exist_ok=True)
        args.setup_reference.write_text(
            json.dumps(reference, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    if args.compare is not None:
        if args.report is None:
            parser.error("--compare требует --report.")
        report = compare_card(
            card, json.loads(args.compare.read_text(encoding="utf-8"))
        )
        text = (
            render_markdown(report)
            if args.report.suffix.lower() == ".md"
            else json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        )
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(text, encoding="utf-8")
    print(
        json.dumps(
            {
                "designation": card.designation,
                "setups": len(card.setups),
                "operations": sum(len(setup.operations) for setup in card.setups),
                "cycle_min": round(card.total_time_s / 60, 2),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()

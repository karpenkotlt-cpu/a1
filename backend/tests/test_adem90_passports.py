"""Паспорта четырёх групп ADEM и их действие в подборе оборудования."""

from decimal import Decimal

import pytest

from app.adem90.compare import with_tables
from app.adem90.materials import (
    build_material,
    material_fields,
    round_assortment,
    tool_candidates,
)
from app.adem90.passports import (
    FORM_LINKS,
    MACHINE_KINDS,
    PASSPORT_TABLES,
    build_passport,
    passport_fields,
    resolve_limits,
)
from app.domain.dto.route import ProcessCapability
from app.domain.engine.process_planner import OperationRequirements
from app.domain.engine.route_resources import CenterCapability, assess_operation
from tests.adem90_fixtures import (
    ASSORTMENT,
    DRILLING_ROW,
    GRINDING_ROW,
    MAIN_DUMP,
    MILLING_ROW,
    STEPLESS_ROW,
    TURNING_ROW,
)
from tests.test_adem90 import _row_dicts

LIMITS = (
    "max_turning_diameter_mm",
    "max_rpm",
    "spindle_power_kw",
    "workspace_x_mm",
    "workspace_y_mm",
    "workspace_z_mm",
)
GROUP_OF = {
    "turning": "TURNING_CNC",
    "milling": "MILLING_3AXIS",
    "drilling": "DRILLING",
    "grinding": "GRINDING",
}


def _sources(fields: dict) -> dict[str, str]:
    limits = resolve_limits(dict.fromkeys(LIMITS), fields)
    return {name: limit.source for name, limit in limits.items() if limit.source}


def _capability(process: str, tool: str) -> ProcessCapability:
    return ProcessCapability(
        process=process,
        workholding="патрон",
        max_part_diameter_mm=900,
        max_part_length_mm=2100,
        tools=[{"name": tool}],
    )


@pytest.mark.parametrize(
    ("kind", "row", "power", "rpm_max"),
    [
        ("turning", TURNING_ROW, "10", "1600"),
        ("milling", MILLING_ROW, "7.5", "40"),
        ("drilling", DRILLING_ROW, "4", "1600"),
        ("grinding", GRINDING_ROW, "7.5", "1285"),
    ],
)
def test_passport_is_built_for_four_groups(kind, row, power, rpm_max):
    passport = build_passport(kind, row)
    fields = passport_fields(passport)
    assert (
        passport.source_label == f"ADEM · {PASSPORT_TABLES[kind]} · {row['MODEL_TIP']}"
    )
    assert fields["power_kw"]["value"] == power
    assert fields["rpm"]["max"] == rpm_max
    assert MACHINE_KINDS[GROUP_OF[kind]] == kind
    assert FORM_LINKS[kind]


def test_passport_keeps_group_specific_limits():
    turning = passport_fields(build_passport("turning", TURNING_ROW))
    assert turning["max_part_diameter_mm"]["value"] == "400"
    assert turning["max_part_diameter_support_mm"]["value"] == "220"
    assert turning["rpm"]["stepped"] is True and len(turning["rpm"]["steps"]) == 21
    milling = passport_fields(build_passport("milling", MILLING_ROW))
    assert milling["workspace_mm"]["x"]["value"] == "800"
    assert milling["feeds"]["vertical"]["max"] == "5.3"
    drilling = passport_fields(build_passport("drilling", DRILLING_ROW))
    assert drilling["max_drill_mm"]["value"] == "35"
    grinding = passport_fields(build_passport("grinding", GRINDING_ROW))
    assert grinding["max_part_diameter_mm"]["value"] == "280"
    feed = grinding["feeds"]["longitudinal"]
    assert feed["stepped"] is False and (feed["min"], feed["max"]) == ("0.1", "5")


def test_stepless_passport_falls_back_to_bound_columns():
    fields = passport_fields(build_passport("turning", STEPLESS_ROW))
    assert fields["rpm"]["stepped"] is False
    assert (fields["rpm"]["min"], fields["rpm"]["max"]) == ("20", "2500")
    assert fields["feeds"]["longitudinal"]["max"] == "2"


def test_resolve_limits_prefers_confirmed_center_then_adem():
    limits = resolve_limits(
        {**dict.fromkeys(LIMITS), "max_rpm": Decimal(1200)},
        passport_fields(build_passport("turning", TURNING_ROW)),
    )
    assert limits["max_turning_diameter_mm"].value == Decimal(400)
    source = "ADEM · OBORPTOK · 16К20"
    assert limits["max_turning_diameter_mm"].source == source
    assert (limits["max_rpm"].value, limits["max_rpm"].source) == (
        Decimal(1200),
        "project",
    )
    assert limits["spindle_power_kw"].value == Decimal(10)
    assert limits["workspace_z_mm"].value == Decimal(2000)
    assert resolve_limits(dict.fromkeys(LIMITS), {})["max_rpm"].value is None


def test_engine_assigns_and_rejects_with_passport_source():
    fields = passport_fields(build_passport("turning", TURNING_ROW))
    lathe = CenterCapability(
        "TURN_16K20",
        "Токарный универсальный 16К20",
        _capability("turning", "Проходной резец"),
        "TURNING_MANUAL",
        max_rpm=1600,
        max_turning_diameter_mm=400.0,
        sources=_sources(fields),
    )
    assigned = assess_operation(OperationRequirements("turning", 380, 200), [lathe])
    assert assigned.status == "compatible"
    assert assigned.candidates[0].center_code == "TURN_16K20"
    rejected = assess_operation(OperationRequirements("turning", 450, 200), [lathe])
    assert rejected.status == "incompatible"
    assert "Ограничение: ADEM · OBORPTOK · 16К20." in rejected.reason

    mill_fields = passport_fields(build_passport("milling", MILLING_ROW))
    mill = CenterCapability(
        "MILL_6T12",
        "Вертикально-фрезерный 6Т12",
        _capability("milling", "Концевая фреза"),
        "MILLING",
        workspace_mm=(800.0, 400.0, 400.0),
        sources=_sources(mill_fields),
    )
    fits = OperationRequirements("milling", 300, 200, stock_size_mm=(300, 200, 100))
    assert assess_operation(fits, [mill]).status == "compatible"
    over = OperationRequirements("milling", 300, 200, stock_size_mm=(1500, 700, 450))
    rejected = assess_operation(over, [mill])
    assert rejected.status == "incompatible"
    assert "Ограничение: ADEM · OBORPFREZ · 6Т12." in rejected.reason


def test_engine_requires_data_when_bound_passport_lacks_critical_field():
    capability = _capability("turning", "Проходной резец")
    empty = CenterCapability(
        "TURN_X",
        "Токарный без диаметра",
        capability,
        "TURNING",
        required_missing=("max_turning_diameter_mm",),
    )
    result = assess_operation(OperationRequirements("turning", 120, 100), [empty])
    assert result.status == "needs_data"
    assert "Паспорт станка TURN_X не заполнен" in result.reason
    unbound = CenterCapability("TURN_Y", "Токарный без привязки", capability, "TURNING")
    plain = assess_operation(OperationRequirements("turning", 120, 100), [unbound])
    assert plain.status == "compatible"


def test_material_card_assortment_and_tool_candidates_from_rows():
    common = with_tables({t.name: _row_dicts(t) for t in ASSORTMENT.tables})
    rows = [row for row in common["matmain"] if row["KOD_ID"] == 10]
    card = material_fields(build_material(rows, common))
    assert card["marka"] == "45" and card["standards"] == ["ГОСТ 1050-88"]
    assert card["density_g_cm3"]["value"] == "7.8"
    assert card["strength"]["value"] == "598" and card["hardness"] is None
    assert card["iso_group"] is None
    sizes = round_assortment(common)
    assert [item["diameter_mm"] for item in sizes] == ["8", "50", "80"]
    fifty = next(item for item in sizes if item["diameter_mm"] == "50")
    assert (fifty["rows"], fifty["standards"]) == (2, ["ГОСТ 2590-2006"])
    main = with_tables({t.name: _row_dicts(t) for t in MAIN_DUMP.tables})
    candidates = tool_candidates(
        main, designation="Сверло 2301-0100 Ø29", diameter=Decimal("29")
    )
    assert [(c["designation"], c["score"]) for c in candidates] == [("2301-0100", 3)]

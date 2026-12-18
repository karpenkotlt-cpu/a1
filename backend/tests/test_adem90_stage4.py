from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.adem90.compare import with_tables
from app.adem90.machining import (
    MachiningDataError,
    cutting_table_names,
    plunge_grinding_case,
    tabular_cutting_case,
)
from app.adem90.machining_standard import standard_drilling, standard_milling
from app.adem90.mdb import DatabaseDump, TableDump
from app.adem90.passports import PASSPORT_SOURCE, MachinePassport, build_passport
from app.adem90.profile_cut import profile_cut_case
from app.adem90.time_norms import SOURCE, TABLES, turning_time_case
from app.adem90.turning import REREZ_TABL_SOURCE, standard_turning_mode
from app.db.models import Material
from app.domain.dto.adem90 import (
    AdemDrillingRequestDTO,
    AdemGrindingConditionsDTO,
    AdemGrindingRequestDTO,
    AdemMillingRequestDTO,
    AdemNormChoiceDTO,
    AdemProfileCutRequestDTO,
    AdemStandardDrillingDTO,
    AdemStandardMillingDTO,
    AdemTimeCaseRequestDTO,
)
from app.domain.dto.procurement import StockLengthOfferDTO, StockProcurementTermsDTO
from app.domain.engine.geometry import RoundStock
from app.domain.engine.stock_procurement import plan_stock_procurement
from app.services.adem90_calc_service import AdemCalcService
from tests.conftest import ADMIN_EMAIL
from tests.test_adem90 import _login, _table
from tests.test_adem90_calc import (
    _calc_dumps,
    _import_calc_package,
    _passport_series_16k20,
    _real_ref_tables,
    _real_rows,
)


def _passport(kind: str, table: str, model: str) -> MachinePassport:
    row = next(
        row
        for row in _real_rows(PASSPORT_SOURCE, [table])[table]
        if row["MODEL_TIP"] == model
    )
    return build_passport(kind, row)


def test_drilling_rerez_row_194_uses_32_mm_min() -> None:
    request = AdemDrillingRequestDTO(
        kind="drilling",
        group_id=22,
        tool_material="Р9М4К8",
        tool_life_min=60,
        diameter_mm=5,
        work_travel_mm=16,
        project_time_min=Decimal("0.2"),
    )
    tables = with_tables(
        _real_rows(REREZ_TABL_SOURCE, list(cutting_table_names("drilling")))
    )
    passport = _passport("drilling", "OBORPDRIL", "2М112")
    result = tabular_cutting_case(request, tables, passport, "reference")
    assert result.accepted.rpm == 800
    assert result.accepted.feed_mm_per_rev == Decimal("0.04")
    assert result.to_min == Decimal("0.5")
    assert result.delta_min == Decimal("0.3")
    assert "KOD_ID 194" in result.sources["mode"]
    with pytest.raises(MachiningDataError, match="паспортный предел"):
        tabular_cutting_case(
            request.model_copy(update={"diameter_mm": Decimal(13)}),
            tables,
            passport,
            "reference",
        )


def test_milling_does_not_scale_minute_feed_with_tool_life() -> None:
    request = AdemMillingRequestDTO(
        kind="milling",
        group_id=22,
        tool_material="Р9М4К8",
        tool_life_min=120,
        diameter_mm=6,
        depth_mm=1,
        width_mm=2,
        teeth=4,
        work_travel_mm=80,
        passes=2,
    )
    tables = with_tables(
        _real_rows(REREZ_TABL_SOURCE, list(cutting_table_names("milling")))
    )
    passport = _passport("milling", "OBORPFREZ", "6Р12")
    result = tabular_cutting_case(request, tables, passport, "reference")
    assert result.recommended.rpm == 560
    assert result.accepted.rpm == 500
    assert result.accepted.feed == 80
    assert result.accepted.feed_mm_per_tooth == Decimal(80) / (500 * 4)
    assert result.to_min == 2
    assert "KOD_ID 1" in result.sources["mode"]
    variable = build_passport(
        "milling",
        dict(passport.raw, NSHP_VER="бесступенчатая", DOWNSHPV="100", UPSHPV="600"),
    )
    vertical = tabular_cutting_case(
        request.model_copy(update={"spindle": "vertical"}),
        tables,
        variable,
        "reference",
    )
    assert vertical.accepted.rpm == 560
    assert "DOWNSHPV, UPSHPV" in vertical.sources["rpm"]
    with pytest.raises(MachiningDataError, match="нет строки"):
        tabular_cutting_case(
            request.model_copy(update={"width_mm": Decimal(100)}),
            tables,
            passport,
            "reference",
        )


def test_standard_drilling_uses_table_25a_and_passport_feed_per_rev() -> None:
    request = AdemDrillingRequestDTO(
        kind="drilling",
        tool_material="Р18",
        tool_life_min=25,
        diameter_mm=10,
        passes=2,
        standard_conditions=AdemStandardDrillingDTO(
            steel_grade="45",
            strength_mpa=598,
            coolant=True,
            hardness_hb=200,
            hole_depth_mm=20,
            hole_type="through",
            point_angle_deg=118,
            tolerance_grade=12,
            rigidity="high",
            tool_type="hss",
        ),
    )
    ref = _real_ref_tables()
    result = standard_drilling(
        request, ref, _passport("drilling", "OBORPDRIL", "2А125"), "control"
    )
    assert result.recommended.feed_mm_per_rev == Decimal("0.225")
    assert result.accepted.feed_mm_per_rev == Decimal("0.22")
    assert result.accepted.rpm == 960
    assert result.accepted.feed == Decimal("211.2")
    assert result.work_travel_mm == pytest.approx(
        Decimal("29.0043"), abs=Decimal("0.0001")
    )
    assert result.to_min == pytest.approx(Decimal("0.274662"), abs=Decimal("0.000001"))
    assert result.power_required_kw == pytest.approx(
        Decimal("1.21679"), abs=Decimal("0.00001")
    )
    assert "строка 11" in result.sources["feed_recommendation"]
    with pytest.raises(MachiningDataError, match="Мощности шпинделя недостаточно"):
        standard_drilling(
            request, ref, _passport("drilling", "OBORPDRIL", "2М112"), "control"
        )
    assert request.standard_conditions is not None
    deep = request.model_copy(
        update={
            "standard_conditions": request.standard_conditions.model_copy(
                update={"hole_depth_mm": Decimal(101)}
            ),
        }
    )
    with pytest.raises(MachiningDataError, match="свыше 10 диаметров"):
        standard_drilling(
            deep, ref, _passport("drilling", "OBORPDRIL", "2А125"), "control"
        )


@pytest.mark.parametrize(
    ("surface", "width", "tabular_feed", "actual_feed", "sheet"),
    [("plane", 12, "0.065", 400, "35_L16"), ("slot", 16, "0.055", 315, "161_L7")],
)
def test_standard_end_milling_applies_table_and_uses_actual_minute_feed(
    surface,
    width,
    tabular_feed,
    actual_feed,
    sheet,
) -> None:
    request = AdemMillingRequestDTO(
        kind="milling",
        tool_material="Р18",
        tool_life_min=60,
        diameter_mm=16,
        depth_mm=2,
        width_mm=width,
        teeth=4,
        passes=2,
        work_travel_mm=80,
        standard_conditions=AdemStandardMillingDTO(
            steel_grade="45",
            strength_mpa=598,
            coolant=True,
            surface=surface,
            blank_surface="clean",
        ),
    )
    result = standard_milling(
        request,
        _real_ref_tables(),
        _passport("milling", "OBORPFREZ", "6Р12"),
        "control",
    )
    assert result.recommended.feed_mm_per_tooth == pytest.approx(Decimal(tabular_feed))
    assert result.accepted.rpm == 1600
    assert result.accepted.feed == actual_feed
    assert result.to_min == Decimal(160) / actual_feed
    assert sheet in result.sources["feed_recommendation"]
    assert result.power_required_kw is not None and 0 < result.power_required_kw < 6


@pytest.mark.parametrize(
    ("group", "speed_no", "cv", "reference_hb"),
    [("Чугун серый", 16, 243, 190), ("Чугун ковкий", 17, 215, 150)],
)
def test_standard_cast_iron_turning_uses_hardness(
    group: str,
    speed_no: int,
    cv: int,
    reference_hb: int,
) -> None:
    refs = _real_ref_tables()
    rpm, feed = _passport_series_16k20()
    txt = "GMD/ALG/REREZ/txt"
    result = standard_turning_mode(
        diameter_mm=Decimal(53),
        end_diameter_mm=Decimal(50),
        length_mm=Decimal(100),
        passes=1,
        material_group=group,
        strength_mpa=None,
        hardness_hb=Decimal(210),
        tool_type="Тв.сплав",
        tool_material="ВК8",
        tool_life_min=Decimal(60),
        main_angle_deg=Decimal(90),
        overrun_mm=Decimal(2),
        work_type="без удара (1)",
        blank_kind="без корки (1)",
        clamping="в центрах",
        s_lines=refs[f"{txt}/rerezS2.txt"].lines,
        v_lines=refs[f"{txt}/rerezV{speed_no}.txt"].lines,
        kiv_lines=refs[f"{txt}/rerezV7.txt"].lines,
        kfiv_lines=refs[f"{txt}/rerezV8.txt"].lines,
        p_lines=refs[f"{txt}/rerezP{speed_no}.txt"].lines,
        kfip_lines=refs[f"{txt}/rerezP8.txt"].lines,
        clamping_lines=refs[f"{txt}/rerez10.txt"].lines,
        feed_series=feed,
        rpm_series=rpm,
        power_kw=Decimal(10),
        efficiency=Decimal("0.75"),
    )
    assert result.feed_table_mm == Decimal("0.9")
    assert result.feed_accepted_mm == Decimal("0.8")
    assert result.cv == cv
    assert result.kmv == (Decimal(reference_hb) / 210) ** Decimal("1.25")
    assert result.to_min == 102 / (result.feed_accepted_mm * result.n_accepted_rpm)
    assert f"rerezP{speed_no}.txt" in result.sources["power_force_kgf"]


def test_plunge_grinding_uses_wheel_speed_and_radial_stock() -> None:
    request = AdemGrindingRequestDTO(
        kind="grinding",
        part_diameter_mm=50,
        ground_width_mm=30,
        radial_stock_mm=Decimal("0.2"),
        wheel_diameter_mm=600,
        wheel_limit_m_s=40,
        wheel_rpm=1112,
        plunge_feed_mm_min=Decimal("0.4"),
    )
    passport = _passport("grinding", "OBORPSHLIF", "3М131")
    result = plunge_grinding_case(request, passport, "reference")
    assert result.accepted.speed == pytest.approx(
        Decimal("34.935"), abs=Decimal("0.001")
    )
    assert result.to_min == Decimal("0.5")
    with pytest.raises(MachiningDataError, match="Неизвестная единица"):
        plunge_grinding_case(
            request,
            build_passport("grinding", dict(passport.raw, EDSKR_POP_VREZ="?")),
            "reference",
        )


def test_standard_plunge_grinding_applies_adem_corrections() -> None:
    request = AdemGrindingRequestDTO(
        kind="grinding",
        part_diameter_mm=50,
        ground_width_mm=30,
        wheel_diameter_mm=600,
        wheel_limit_m_s=40,
        wheel_rpm=1112,
        standard_conditions=AdemGrindingConditionsDTO(
            grindability_group=1,
            hardness_hrc=25,
            tolerance_grade=7,
            roughness_ra_um=Decimal("1.25"),
            inspection_method=2,
            surface_type=1,
            wheel_hardness="СТ1",
        ),
    )
    passport = _passport("grinding", "OBORPSHLIF", "3М131")
    result = plunge_grinding_case(request, passport, "reference", _real_ref_tables())
    assert result.depth_mm == Decimal("0.25")
    assert result.accepted.workpiece_rpm == 60
    assert result.accepted.feed == Decimal("0.748")
    assert result.to_min == Decimal("0.25") / Decimal("0.748")
    assert [factor.value for factor in result.corrections] == [
        1,
        1,
        1,
        1,
        Decimal("0.85"),
    ]


@pytest.mark.parametrize(("batch", "factor"), [(10, "1.40"), (16, "1.32")])
def test_adem_time_case_sums_piece_time_and_setup_on_distinct_bases(
    batch, factor
) -> None:
    request = AdemTimeCaseRequestDTO(
        batch_size=batch,
        operation_cutting_min=3,
        actions=[AdemNormChoiceDTO(row_id=i) for i in [4, 5, 7]],
        setup=[AdemNormChoiceDTO(row_id=1)],
        preparation=[AdemNormChoiceDTO(row_id=1)],
    )
    tables = with_tables(_real_rows(SOURCE, list(TABLES)))
    result = turning_time_case(
        request, tables, _passport("turning", "OBORPTOK", "16К20"), "reference"
    )
    piece = (3 + Decimal("0.52") * Decimal(factor)) * Decimal("1.08")
    assert result.piece_min_per_part == piece
    assert result.tpz_min_per_batch == 8
    assert result.piece_calculation_min_per_part == piece + Decimal(8) / batch
    assert result.total_min_per_batch == piece * batch + 8


def test_tube_stock_balances_clamp_cut_and_free_remainder() -> None:
    request = AdemProfileCutRequestDTO(
        profile="square_tube",
        outer_mm=50,
        wall_mm=5,
        blank_length_mm=107,
        cut_width_mm=Decimal("4.5"),
        clamp_allowance_mm=60,
        bar_lengths_mm=[50, 2000],
        density_g_cm3=Decimal("7.8"),
        linear_kg_m=7,
    )
    result = profile_cut_case(request, "reference")
    short, usable = result.variants
    assert short.pieces_per_bar == 0
    assert short.free_remainder_mm == 0
    assert result.section_area_mm2 == 900
    assert result.blank_mass_kg == Decimal("0.749")
    assert result.density_blank_mass_kg == Decimal("0.75114")
    assert usable.pieces_per_bar == 17
    assert usable.total_remainder_mm == Decimal("104.5")
    assert usable.free_remainder_mm == Decimal("44.5")


def test_procurement_clamp_is_counted_once_per_bar() -> None:
    report = plan_stock_procurement(
        RoundStock(
            diameter_mm=50, part_length_mm=100, facing_allowance_mm=7, assortment_id=1
        ),
        StockProcurementTermsDTO(
            saw_kerf_mm=Decimal("4.5"),
            clamp_allowance_mm=60,
            reusable_from_mm=50,
            bars=[StockLengthOfferDTO(length_mm=2000)],
        ),
        None,
        batch_size=17,
        density=Decimal("7.8"),
        material_rate=Decimal(100),
        round_money=lambda value: value.quantize(Decimal("0.01")),
    )
    [variant] = report.variants
    [pattern] = variant.patterns
    assert variant.quantity == 1
    assert pattern.pieces_per_bar == 17
    assert pattern.offcut_per_bar_mm == Decimal("104.5")
    assert pattern.free_offcut_per_bar_mm == Decimal("44.5")
    assert pattern.offcut_use == "scrap"
    assert variant.reusable_credit == 0
    assert variant.scrap_offcut_kg == variant.offcut_kg


def _control_tables(source: str, names: list[str]) -> tuple[TableDump, ...]:
    return tuple(
        _table(
            name,
            [(column, "VARIANT") for column in rows[0]],
            [next(iter(rows[0]))],
            [list(row.values()) for row in rows],
        )
        for name, rows in _real_rows(source, names).items()
    )


def test_stage4_api_reads_the_published_package(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = _login(client, ADMIN_EMAIL)
    dumps = _calc_dumps()
    dumps[PASSPORT_SOURCE] = replace(
        dumps[PASSPORT_SOURCE],
        tables=dumps[PASSPORT_SOURCE].tables
        + _control_tables(
            PASSPORT_SOURCE,
            ["OBORPDRIL", "OBORPSHLIF", "OBORPFREZ"],
        ),
    )
    dumps[REREZ_TABL_SOURCE] = replace(
        dumps[REREZ_TABL_SOURCE],
        tables=dumps[REREZ_TABL_SOURCE].tables
        + _control_tables(
            REREZ_TABL_SOURCE,
            list(cutting_table_names("drilling")),
        ),
    )
    dumps[SOURCE] = DatabaseDump("b" * 64, 200, _control_tables(SOURCE, list(TABLES)))
    _import_calc_package(client, headers, tmp_path, monkeypatch, dumps)

    options = client.get(
        "/api/v1/adem90/calc/machining/options",
        headers=headers,
        params={"kind": "drilling"},
    )
    assert options.status_code == 200, options.text
    assert "2М112" in options.json()["models"]
    assert 22 in {group["id"] for group in options.json()["groups"]}
    assert options.json()["standard_available"]

    drilling = client.post(
        "/api/v1/adem90/calc/machining",
        headers=headers,
        json={
            "kind": "drilling",
            "machine_model": "2М112",
            "group_id": "22",
            "tool_material": "Р9М4К8",
            "tool_life_min": "60",
            "diameter_mm": "5",
            "work_travel_mm": "16",
        },
    )
    assert drilling.status_code == 200, drilling.text
    assert Decimal(drilling.json()["to_min"]) == Decimal("0.5")
    assert drilling.json()["package_version"] == "calc1"

    standard = client.post(
        "/api/v1/adem90/calc/machining",
        headers=headers,
        json={
            "kind": "milling",
            "machine_model": "6Р12",
            "tool_material": "Р18",
            "tool_life_min": "60",
            "diameter_mm": "16",
            "depth_mm": "2",
            "width_mm": "12",
            "work_travel_mm": "80",
            "teeth": 4,
            "passes": 2,
            "standard_conditions": {
                "steel_grade": "45",
                "strength_mpa": "598",
                "coolant": "true",
                "surface": "plane",
                "blank_surface": "clean",
            },
        },
    )
    assert standard.status_code == 200, standard.text
    assert standard.json()["method"] == "standard"
    assert Decimal(standard.json()["to_min"]) == Decimal("0.4")

    grinding = client.post(
        "/api/v1/adem90/calc/machining",
        headers=headers,
        json={
            "kind": "grinding",
            "machine_model": "3М131",
            "part_diameter_mm": "50",
            "ground_width_mm": "30",
            "wheel_diameter_mm": "600",
            "wheel_limit_m_s": "40",
            "wheel_rpm": "1112",
            "standard_conditions": {
                "grindability_group": 1,
                "hardness_hrc": 25,
                "tolerance_grade": 7,
                "roughness_ra_um": 1.25,
                "inspection_method": 2,
                "surface_type": 1,
                "wheel_hardness": "СТ1",
            },
        },
    )
    assert grinding.status_code == 200, grinding.text
    assert grinding.json()["method"] == "standard"
    assert Decimal(grinding.json()["accepted"]["feed"]) == Decimal("0.748")

    time = client.post(
        "/api/v1/adem90/calc/time",
        headers=headers,
        json={
            "machine_model": "16К20",
            "batch_size": 10,
            "operation_cutting_min": 3,
            "installation": {"row_id": 1, "part_mass_kg": "0.5"},
            "measurements": [{"row_id": 1, "measured_length_mm": 50, "count": 2}],
            "setup": [{"row_id": 1}],
            "preparation": [{"row_id": 1}],
        },
    )
    assert time.status_code == 200, time.text
    result = time.json()
    assert Decimal(result["lines"][0]["minutes"]) == Decimal("0.1")
    assert Decimal(result["lines"][1]["minutes"]) == Decimal("0.18")
    assert Decimal(result["tpz_min_per_batch"]) == 8

    profile = client.post(
        "/api/v1/adem90/calc/profile-cut",
        headers=headers,
        json={
            "profile": "square",
            "outer_mm": 50,
            "blank_length_mm": 107,
            "cut_width_mm": "4.5",
            "clamp_allowance_mm": 60,
            "bar_lengths_mm": [2000],
            "density_g_cm3": "7.8",
        },
    )
    assert profile.status_code == 200, profile.text
    assert profile.json()["variants"][0]["pieces_per_bar"] == 17

    async def cast_iron_material(service: AdemCalcService, material_id: int):
        return Material(grade="СЧ20"), {
            "KOD_ID": 404,
            "GRUPPA": "Чугун серый",
            "GRUPPA_MAT": 33,
            "TVERDOST": 210,
            "EDTVERDOST": "HB",
        }

    monkeypatch.setattr(AdemCalcService, "_material_row", cast_iron_material)
    cast_iron = client.post(
        "/api/v1/adem90/calc/turning",
        headers=headers,
        json={
            "method": "standard",
            "machine_model": "16К20",
            "material_id": 1,
            "d_mm": "53",
            "d_end_mm": "50",
            "length_mm": "100",
            "plate_material": "ВК8",
        },
    )
    assert cast_iron.status_code == 200, cast_iron.text
    assert cast_iron.json()["tabular"] is None
    assert Decimal(cast_iron.json()["material"]["hardness_hb"]) == 210
    assert Decimal(cast_iron.json()["standard"]["cv"]) == 243

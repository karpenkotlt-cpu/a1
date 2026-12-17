"""Фаза M2 (план «замены шаблонов на модели»): чистое ядро feature_pipeline,
ветка calculate_model и Delta-конвейер (интеграция — только при наличии
бинарника OpenSCAD; иначе skipif, см. контракт тестов Фаз A–C).
"""

import math
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.domain.dto.calculation import CalculateRequestDTO, CsgFeatureDTO
from app.domain.engine import feature_pipeline
from app.domain.engine.costing import (
    DrillingBand,
    FeatureCostingEngine,
    MasterDataRates,
    ModelCostingInputs,
    OperationRates,
)
from app.domain.engine.feature_pipeline import FeatureCut, StockMetrics
from app.services import model_pipeline, scad_compiler
from tests.conftest import MANAGER_EMAIL, PASSWORD

MATERIAL = {
    "iso_group": "P",
    "k_mach_rough": "1.00",
    "k_mach_finish": "1.00",
    "density_g_cm3": "7.85",
    "cost_per_kg": "120.50",
    "scrap_price_per_kg": "15.00",
}


def _login(client: TestClient) -> str:
    response = client.post(
        "/api/v1/auth/login",
        json={"email": MANAGER_EMAIL, "password": PASSWORD},
    )
    assert response.status_code == 200
    return str(response.json()["access_token"])


# --- морфология -----------------------------------------------------------------


def test_morphology_rod_is_rotational() -> None:
    # Вал Ø20×100: сечение-круг (CV≈0.006) → токарная
    assert (
        feature_pipeline.detect_morphology((615752.0, 615752.0, 15700.0), 0.006)
        == feature_pipeline.MORPHOLOGY_TURNING
    )


def test_morphology_prismatic_plate() -> None:
    # Пластина 200×100×10: оси симметрии нет → сечения нет → MILLING
    assert (
        feature_pipeline.detect_morphology((1683333.0, 6683333.0, 8350000.0))
        == feature_pipeline.MORPHOLOGY_MILLING
    )


def test_morphology_square_prism_is_milling() -> None:
    """Квадратный бокс: Ix=Iy (инерция соврала бы), но CV сечения 0.197."""
    assert (
        feature_pipeline.detect_morphology((1.0, 1.0, 0.4), 0.197)
        == feature_pipeline.MORPHOLOGY_MILLING
    )
    # Гексагон (CV 0.094) — тоже корпусная
    assert (
        feature_pipeline.detect_morphology((1.0, 1.0, 0.8), 0.094)
        == feature_pipeline.MORPHOLOGY_MILLING
    )


def test_morphology_inertia_fallback_when_no_section() -> None:
    # Сечение не построилось (None): fallback на моменты инерции
    assert (
        feature_pipeline.detect_morphology((615752.0, 615752.0, 15700.0))
        == feature_pipeline.MORPHOLOGY_TURNING
    )
    assert (
        feature_pipeline.detect_morphology((1683333.0, 6683333.0, 8350000.0), None)
        == feature_pipeline.MORPHOLOGY_MILLING
    )


def test_morphology_degenerate_mesh_falls_back_to_milling() -> None:
    assert feature_pipeline.detect_morphology((0.0, 0.0, 0.0)) == (
        feature_pipeline.MORPHOLOGY_MILLING
    )


# --- заготовка ------------------------------------------------------------------


def test_stock_bar_around_prismatic() -> None:
    stock = feature_pipeline.stock_metrics(
        "BAR_OR_PLATE",
        v_base_mm3=200.0 * 100.0 * 40.0,
        v_final_mm3=200.0 * 100.0 * 40.0 - 5000.0,
        a_base_mm2=1000.0,
        extents_mm=(200.0, 100.0, 40.0),
        allowance_mm=3.0,
        rotational=False,
    )
    assert stock.v_gross_mm3 == pytest.approx(206.0 * 106.0 * 46.0)
    # Дельта 1 — только база: объём фич (5000) НЕ включается двойным счётом
    assert stock.v_removed_base_mm3 == pytest.approx(
        206.0 * 106.0 * 46.0 - 200.0 * 100.0 * 40.0
    )


def test_stock_bar_rotational_uses_gost_row() -> None:
    """Этап 1: тело вращения — круг стандартного ряда ГОСТ (Ø 20 + 2·2.5
    = 25 ровно в ряду) и длина с резом пилы SAW_KERF_MM."""
    from app.domain.engine.geometry import SAW_KERF_MM

    stock = feature_pipeline.stock_metrics(
        "BAR_OR_PLATE",
        v_base_mm3=math.pi / 4 * 20.0**2 * 100.0,
        v_final_mm3=math.pi / 4 * 20.0**2 * 100.0,
        a_base_mm2=1.0,
        extents_mm=(20.0, 20.0, 100.0),
        allowance_mm=2.5,
        rotational=True,
    )
    assert stock.stock_diameter_mm == 25.0
    assert stock.blank_length_mm == pytest.approx(100.0 + 5.0 + SAW_KERF_MM)
    expected = math.pi / 4 * 25.0**2 * (100.0 + 5.0 + SAW_KERF_MM)
    assert stock.v_gross_mm3 == pytest.approx(expected)


def test_stock_bar_rotational_rounds_up_to_gost() -> None:
    """Требуемый Ø 41 (40 + допуск) → ближайший ряд 45, не 40."""
    stock = feature_pipeline.stock_metrics(
        "BAR_OR_PLATE",
        v_base_mm3=math.pi / 4 * 40.0**2 * 90.0,
        v_final_mm3=math.pi / 4 * 40.0**2 * 90.0,
        a_base_mm2=1.0,
        extents_mm=(40.0, 40.0, 90.0),
        allowance_mm=0.5,
        rotational=True,
    )
    assert stock.stock_diameter_mm == 45.0


def test_stock_bar_rotational_lying_rod() -> None:
    """Инцидент «вал внутри круга»: лежачий вал (ось X, Y≈Z) — заготовка
    Ø из поперечной пары × длина вдоль оси (пруток), а не диск
    Ø=max(x,y)=длине вала."""
    from app.domain.engine.geometry import SAW_KERF_MM

    stock = feature_pipeline.stock_metrics(
        "BAR_OR_PLATE",
        v_base_mm3=math.pi / 4 * 40.0**2 * 304.0,
        v_final_mm3=math.pi / 4 * 40.0**2 * 304.0,
        a_base_mm2=1.0,
        extents_mm=(304.0, 40.0, 40.0),
        allowance_mm=2.5,
        rotational=True,
    )
    assert stock.stock_diameter_mm == 45.0
    assert stock.blank_length_mm == pytest.approx(304.0 + 5.0 + SAW_KERF_MM)
    expected = math.pi / 4 * 45.0**2 * (304.0 + 5.0 + SAW_KERF_MM)
    assert stock.v_gross_mm3 == pytest.approx(expected)


def test_stock_casting_removes_skin_only() -> None:
    v_base = 100000.0
    a_base = 25000.0
    stock = feature_pipeline.stock_metrics(
        "CASTING_FORGING",
        v_base_mm3=v_base,
        v_final_mm3=90000.0,
        a_base_mm2=a_base,
        extents_mm=(10.0, 10.0, 10.0),
        allowance_mm=3.0,
        rotational=False,
    )
    assert stock.v_removed_base_mm3 == pytest.approx(a_base * 3.0)
    assert stock.v_gross_mm3 == pytest.approx(v_base + a_base * 3.0)


def test_stock_rework_uses_customer_part_as_input() -> None:
    stock = feature_pipeline.stock_metrics(
        "REWORK_ONLY",
        v_base_mm3=50000.0,
        v_final_mm3=48000.0,
        a_base_mm2=1000.0,
        extents_mm=(1.0, 1.0, 1.0),
        allowance_mm=3.0,
        rotational=False,
    )
    assert stock.v_gross_mm3 == 50000.0
    assert stock.v_removed_base_mm3 == 0.0


# --- векторы подхода и установы ---------------------------------------------------


def test_approach_vector_top_and_side() -> None:
    assert feature_pipeline.approach_vector((0.0, 0.0, 0.0)) == (0.0, 0.0, 1.0)
    # Поворот на 90° вокруг X: ось инструмента уходит в -Y
    assert feature_pipeline.approach_vector((90.0, 0.0, 0.0)) == (0.0, -1.0, 0.0)


def test_approach_vector_matches_openscad_convention() -> None:
    """Составной угол: эмпирика OpenSCAD (тест-игла rotate([30,50,0]))
    дала ось ≈ (0.663, −0.5, 0.557) = Ry·Rx·ẑ — формула должна совпадать.
    Старая формула источника (Rx·Ry: 0.766, −0.321, 0.557) — неверна."""
    vector = feature_pipeline.approach_vector((30.0, 50.0, 0.0))
    assert vector == pytest.approx((0.66, -0.5, 0.56), abs=1e-9)
    # rz не влияет (вращение вокруг собственной оси инструмента)
    assert feature_pipeline.approach_vector((30.0, 0.0, 90.0)) == (0.50, 0.0, 0.87)


def test_setup_analysis_two_directions_two_setups() -> None:
    top = CsgFeatureDTO.model_validate(
        {
            "type": "CSG_FEATURE",
            "feature_id": "a",
            "process_type": "DRILL_HOLE",
            "primitive": "cylinder(h=10, d=8)",
        }
    )
    side = top.model_copy(update={"rotate_xyz": (90.0, 0.0, 0.0)})
    # Фича сверху совпадает с базовым установом → 1; сбоку → +1
    assert feature_pipeline.setup_analysis((top,)).required_setups_count == 1
    plan = feature_pipeline.setup_analysis((top, side))
    assert plan.required_setups_count == 2
    assert plan.requires_5axis is False


def test_setup_analysis_angled_feature_requires_5axis() -> None:
    angled = CsgFeatureDTO.model_validate(
        {
            "type": "CSG_FEATURE",
            "feature_id": "a",
            "process_type": "MILL_POCKET",
            "primitive": "cube([10, 10, 5])",
            "rotate_xyz": (45.0, 0.0, 0.0),
        }
    )
    plan = feature_pipeline.setup_analysis((angled,))
    assert plan.required_setups_count == 2  # базовый + наклонный
    assert plan.requires_5axis is True


def test_axial_bore_detection() -> None:
    axial = CsgFeatureDTO.model_validate(
        {
            "type": "CSG_FEATURE",
            "feature_id": "b",
            "process_type": "DRILL_HOLE",
            "primitive": "cylinder(h=30, d=20)",
            "translate_xyz": [0.0, 0.0, 0.0],
        }
    )
    off_axis = axial.model_copy(update={"translate_xyz": (30.0, 0.0, 0.0)})
    assert feature_pipeline.axial_bore_present((axial,), ())
    assert not feature_pipeline.axial_bore_present((off_axis,), ())
    assert feature_pipeline.model_operation_codes(
        feature_pipeline.MORPHOLOGY_TURNING, True
    ) == ("TURN_CNC_EXT", "TURN_CNC_INT")
    assert feature_pipeline.model_operation_codes(
        feature_pipeline.MORPHOLOGY_MILLING, False
    ) == ("MILL_CNC_FACE", None)


# --- calculate_model: costing без бинарника ---------------------------------------


def _rates() -> MasterDataRates:
    main = OperationRates(
        code="MILL_CNC_FACE",
        name="Фрезерная ЧПУ",
        q_rough_cm3_min=38.0,
        s_finish_dm2_min=6.5,
        setup_time_min=45.0,
        machine_rate_per_min=Decimal("20.0000"),
    )
    return MasterDataRates(
        main=main,
        kit_multiplier=1.0,
        drilling_bands=(
            DrillingBand(
                diameter_from_mm=6.0,
                diameter_to_mm=10.5,
                carbide_feed_mm_min=380.0,
                hss_feed_mm_min=95.0,
            ),
        ),
        setup_5axis_multiplier=1.5,
    )


def _model_request(**overrides: object) -> CalculateRequestDTO:
    payload: dict[str, object] = {
        "project_id": "123e4567-e89b-12d3-a456-426614174000",
        "batch_size": 10,
        "material": MATERIAL,
        "scad_code": "cube([100, 100, 20]);",
        "blank_strategy": "BAR_OR_PLATE",
        "allowance_mm": 3.0,
    }
    payload.update(overrides)
    return CalculateRequestDTO.model_validate(payload)


def _inputs(**overrides: object) -> ModelCostingInputs:
    base_v = 100.0 * 100.0 * 20.0
    base_a = 2.0 * (100 * 100 + 100 * 20 + 100 * 20)
    hole_v = math.pi / 4 * 8.0**2 * 20.0
    hole_a = math.pi * 8.0 * 20.0
    values: dict[str, object] = {
        "v_base_mm3": base_v,
        "a_base_mm2": base_a,
        "v_final_mm3": base_v - hole_v,
        "a_final_mm2": base_a + hole_a,  # стенка отверстия добавила площадь
        "stock": StockMetrics(
            v_gross_mm3=106.0 * 106.0 * 26.0,
            v_removed_base_mm3=106.0 * 106.0 * 26.0 - base_v,
        ),
        "cuts": {"hole-1": FeatureCut(v_cut_mm3=hole_v, a_cut_mm2=hole_a)},
        "a_inner_mm2": hole_a,
        "morphology": feature_pipeline.MORPHOLOGY_MILLING,
        "setups": 1,
        "requires_5axis": False,
    }
    values.update(overrides)
    return ModelCostingInputs(**values)  # type: ignore[arg-type]


def test_calculate_model_basic_math() -> None:
    request = _model_request()
    result = FeatureCostingEngine.calculate_model(request, _rates(), _inputs())
    # v_gross/v_net из замеров конвейера
    assert result.v_gross_cm3 == pytest.approx(106.0 * 106.0 * 26.0 / 1000.0, rel=1e-3)
    assert result.v_net_cm3 == pytest.approx(
        (100.0 * 100.0 * 20.0 - math.pi / 4 * 64 * 20) / 1000.0, rel=1e-3
    )
    # Дельта 1 (база) + Дельта 2 (фича)
    assert result.v_removed_cm3 == pytest.approx(
        (106.0 * 106.0 * 26.0 - 100.0 * 100.0 * 20.0) / 1000.0
        + math.pi / 4 * 64 * 20 / 1000.0,
        rel=1e-3,
    )
    assert result.detected_morphology == feature_pipeline.MORPHOLOGY_MILLING
    assert result.required_setups_count == 1
    assert result.requires_5axis is False
    assert Decimal(result.price_per_part) > 0


def test_calculate_model_rework_zero_material_and_no_base_shaping() -> None:
    request = _model_request(blank_strategy="REWORK_ONLY")
    inputs = _inputs(
        stock=StockMetrics(
            v_gross_mm3=100.0 * 100.0 * 20.0 - math.pi / 4 * 64 * 20,
            v_removed_base_mm3=0.0,
        ),
    )
    result = FeatureCostingEngine.calculate_model(request, _rates(), inputs)
    assert result.material_cost == Decimal("0.00")
    # Только фичи + вспомогательные: машинное время резко меньше BAR
    bar_result = FeatureCostingEngine.calculate_model(
        _model_request(), _rates(), _inputs()
    )
    assert result.machine_time_min < bar_result.machine_time_min
    # Время не нулевое: чистовой проход внутренних стенок остаётся
    assert result.machine_time_min > 0


def test_calculate_model_setups_and_5axis_increase_setup_time() -> None:
    request = _model_request()
    flat = FeatureCostingEngine.calculate_model(
        request, _rates(), _inputs(setups=1, requires_5axis=False)
    )
    angled = FeatureCostingEngine.calculate_model(
        request, _rates(), _inputs(setups=2, requires_5axis=True)
    )
    # 2 установа × 1.5 = 3 × Tпз против 1 × Tпз
    assert angled.setup_time_min == pytest.approx(flat.setup_time_min * 3.0)
    assert angled.price_per_part > flat.price_per_part


def test_calculate_model_drill_feature_time_from_exact_volume() -> None:
    request = _model_request(
        features=[
            {
                "type": "CSG_FEATURE",
                "feature_id": "hole-1",
                "process_type": "DRILL_HOLE",
                "primitive": "cylinder(h=30, d=8)",
                "tool_diameter_mm": 8.0,
                "pattern_count": 1,
            }
        ]
    )
    result = FeatureCostingEngine.calculate_model(request, _rates(), _inputs())
    # Глубина из дельты = 20 мм (сквозное в пластине 20) + врезание 2 мм,
    # подача 380 мм/мин: T ≈ 22/380 мин — сверление тарифицировано
    expected_drill = (20.0 + 2.0) / 380.0
    bar_no_feature = FeatureCostingEngine.calculate_model(
        _model_request(), _rates(), _inputs(cuts={})
    )
    drill_delta = result.machine_time_min - bar_no_feature.machine_time_min
    assert drill_delta == pytest.approx(expected_drill * 1.08, rel=0.05)


def test_calculate_model_surface_tag_adds_finish_time() -> None:
    request_no_tag = _model_request()
    request_tag = _model_request(
        features=[
            {
                "type": "SURFACE_TAG",
                "feature_id": "tag-1",
                "surface_kind": "FACE",
                "manual_area_dm2": 2.0,
                "tolerance": "IT7",
            }
        ]
    )
    result_no_tag = FeatureCostingEngine.calculate_model(
        request_no_tag, _rates(), _inputs()
    )
    result_tag = FeatureCostingEngine.calculate_model(request_tag, _rates(), _inputs())
    # 2 дм² / 6.5 дм²/мин ≈ 0.308 мин × α=1.08
    assert result_tag.machine_time_min - result_no_tag.machine_time_min == (
        pytest.approx(2.0 / 6.5 * 1.08, rel=0.05)
    )


# --- SCAD-генерация блоков фич -----------------------------------------------------


def test_feature_scad_block_variants() -> None:
    single = CsgFeatureDTO.model_validate(
        {
            "type": "CSG_FEATURE",
            "feature_id": "a",
            "process_type": "DRILL_HOLE",
            "primitive": "cylinder(h=10, d=8)",
            "translate_xyz": [5.0, 0.0, 1.0],
            "rotate_xyz": [0.0, 90.0, 0.0],
        }
    )
    assert model_pipeline.feature_scad_block(single) == (
        "translate([5.0, 0.0, 1.0]) rotate([0.0, 90.0, 0.0]) cylinder(h=10, d=8);"
    )
    circle = single.model_copy(update={"pattern_count": 4})
    assert "for (i=[0:3]) rotate([0, 0, i*90.0])" in model_pipeline.feature_scad_block(
        circle
    )
    line = single.model_copy(
        update={"pattern_count": 3, "pattern_kind": "LINEAR_X", "pattern_step_mm": 15.0}
    )
    assert (
        "for (i=[0:2]) translate([15.0*i, 0, 0])"
        in model_pipeline.feature_scad_block(line)
    )


def test_intersection_script_contains_no_file_io() -> None:
    script = model_pipeline.intersection_script(
        "cube([10,10,10]);", "translate([0,0,0]) cylinder(h=5, d=3);"
    )
    assert "intersection()" in script
    assert "import(" not in script


# --- M6: declare=EXISTING (готовая модель = финальная деталь) --------------------


def test_analytic_cut_volumes() -> None:
    cylinder = feature_pipeline.analytic_cut("cylinder(h=20, d=8)", 1)
    assert cylinder.v_cut_mm3 == pytest.approx(math.pi / 4 * 64 * 20)
    assert cylinder.a_cut_mm2 == pytest.approx(math.pi * 8 * 20)
    cone = feature_pipeline.analytic_cut("cylinder(h=10, d1=8, d2=12)", 1)
    assert cone.v_cut_mm3 == pytest.approx(math.pi * 10 * (64 + 96 + 144) / 12)
    radius = feature_pipeline.analytic_cut("cylinder(h=10, r=5)", 1)
    assert radius.v_cut_mm3 == pytest.approx(math.pi / 4 * 100 * 10)
    cube = feature_pipeline.analytic_cut("cube([25, 15, 6])", 3)
    assert cube.v_cut_mm3 == pytest.approx(25 * 15 * 6 * 3)
    assert cube.a_cut_mm2 == pytest.approx(2 * (25 + 15) * 6 * 3)


def test_existing_feature_rejected_in_rework() -> None:
    with pytest.raises(ValidationError):
        _model_request(
            blank_strategy="REWORK_ONLY",
            features=[
                {
                    "type": "CSG_FEATURE",
                    "feature_id": "h1",
                    "process_type": "DRILL_HOLE",
                    "primitive": "cylinder(h=20, d=8)",
                    "declare": "EXISTING",
                }
            ],
        )


def test_calculate_model_existing_no_double_count() -> None:
    """Готовая деталь с отверстием (полный цикл): v_removed = V_blank − V_stl
    ровно один раз — базовый съём исключает объявленный объём, фича добавляет
    его своим переходом (сверление по подаче)."""

    stl_v = 100.0 * 100.0 * 20.0 - math.pi / 4 * 64 * 20  # сетка уже с дыркой
    hole = feature_pipeline.analytic_cut("cylinder(h=20, d=8)", 1)
    v_gross = 106.0 * 106.0 * 26.0
    inputs = _inputs(
        v_base_mm3=100.0 * 100.0 * 20.0,  # без дырки (effective для stock)
        v_final_mm3=stl_v,
        a_final_mm2=100_000.0 + math.pi * 8 * 20,
        stock=StockMetrics(
            v_gross_mm3=v_gross,
            v_removed_base_mm3=v_gross - (stl_v + hole.v_cut_mm3),
        ),
        cuts={"hole-1": hole},
        a_inner_mm2=math.pi * 8 * 20,
    )
    request = _model_request(
        features=[
            {
                "type": "CSG_FEATURE",
                "feature_id": "hole-1",
                "process_type": "DRILL_HOLE",
                "primitive": "cylinder(h=20, d=8)",
                "declare": "EXISTING",
                "tool_diameter_mm": 8.0,
            }
        ]
    )
    result = FeatureCostingEngine.calculate_model(request, _rates(), inputs)
    # Итого съём = заготовка − готовая деталь, без двойного счёта
    assert result.v_removed_cm3 == pytest.approx((v_gross - stl_v) / 1000.0, rel=1e-3)
    assert result.v_net_cm3 == pytest.approx(stl_v / 1000.0, rel=1e-3)
    # Сверление тарифицировано: (20 + 2)/380 мин ≈ 0.058 × α
    from dataclasses import replace as dc_replace

    bare = FeatureCostingEngine.calculate_model(
        _model_request(), _rates(), dc_replace(inputs, cuts={})
    )
    assert result.machine_time_min > bare.machine_time_min


def test_calculate_model_profile_zone_priced_by_operation() -> None:
    """Зубья: PROFILE_ZONE по операции MILL_CNC_FACE. Площадь зоны ПЕРЕНОСИТСЯ
    с главной чистовой (не дублируется — операции с одинаковой S), объём
    добавляется своим черновым; наладка зоны — один раз."""
    from dataclasses import replace

    from app.domain.engine.costing import ZoneRate

    zone_rates = (
        ZoneRate(
            code="MILL_CNC_FACE",
            name="Фрезерная ЧПУ",
            q_rough_cm3_min=38.0,
            s_finish_dm2_min=6.5,
            setup_time_min=45.0,
            machine_rate_per_min=Decimal("20.0000"),
        ),
    )
    rates_with_zone = replace(_rates(), zones=zone_rates)

    zone_area_dm2 = 1.0  # меньше a_outer дефолтной фикстуры (2.8 дм²)
    zone_volume_cm3 = 20.0
    inputs = _inputs(
        stock=StockMetrics(
            v_gross_mm3=106.0 * 106.0 * 26.0,
            v_removed_base_mm3=(
                106.0 * 106.0 * 26.0 - 100.0 * 100.0 * 20.0 - zone_volume_cm3 * 1000
            ),
        ),
    )
    no_zone = FeatureCostingEngine.calculate_model(
        _model_request(), rates_with_zone, inputs
    )
    with_zone = FeatureCostingEngine.calculate_model(
        _model_request(
            features=[
                {
                    "type": "PROFILE_ZONE",
                    "feature_id": "teeth",
                    "name": "Зубья m=2, z=30",
                    "area_dm2": zone_area_dm2,
                    "volume_cm3": zone_volume_cm3,
                    "operation_code": "MILL_CNC_FACE",
                    "tolerance": "IT8-9",
                }
            ]
        ),
        rates_with_zone,
        inputs,
    )
    # Строка операции зоны: чистовая площадь + черновой объём (× α)
    zone_time_total = (zone_area_dm2 / 6.5 + zone_volume_cm3 / 38.0) * 1.08
    zone_ops = [op for op in with_zone.operations if op.code == "MILL_CNC_FACE"]
    assert len(zone_ops) == 2  # главная + зона
    assert zone_ops[1].machine_time_min == pytest.approx(zone_time_total, abs=1e-3)
    # Итоговое машинное время: площадь перенесена (S зоны = S главной),
    # добавился только черновой объём зоны (±0.002 — округление DTO до 3 зн.)
    assert with_zone.machine_time_min - no_zone.machine_time_min == (
        pytest.approx(zone_volume_cm3 / 38.0 * 1.08, abs=2e-3)
    )
    # Наладка зоны добавлена один раз
    assert with_zone.setup_time_min - no_zone.setup_time_min == 45.0
    # Физический съём зависит от исходного и готового тела. Без зоны часть
    # заявленного объёма не распределена и требует рассмотрения.
    assert with_zone.v_removed_cm3 == no_zone.v_removed_cm3
    assert any("балансом" in reason for reason in no_zone.missing_normatives)


def test_api_existing_full_cycle_ready_model(client: TestClient) -> None:
    """Готовая модель С отверстием (difference в SCAD) + declare=EXISTING:
    полный цикл — v_removed = V_blank − V_stl(с дыркой), время сверления есть."""
    if not _openscad_available():
        pytest.skip("OpenSCAD недоступен — интеграционный тест пропущен")
    token = _login(client)
    payload = {
        "project_id": "123e4567-e89b-12d3-a456-426614174000",
        "batch_size": 10,
        "material": MATERIAL,
        "scad_code": (
            "difference(){ cube([100, 100, 20]); "
            "translate([50, 50, -1]) cylinder(h=22, d=8, $fn=48); }"
        ),
        "blank_strategy": "BAR_OR_PLATE",
        "allowance_mm": 3.0,
        "features": [
            {
                "type": "CSG_FEATURE",
                "feature_id": "hole-1",
                "name": "Отв. Ø8 сквозное",
                "process_type": "DRILL_HOLE",
                "primitive": "cylinder(h=20, d=8)",
                "translate_xyz": [50.0, 50.0, 0.0],
                "declare": "EXISTING",
                "tool_diameter_mm": 8.0,
            }
        ],
    }
    response = client.post(
        "/api/v1/calculate/25d-feature",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    v_stl = 100.0 * 100.0 * 20.0 - math.pi / 4 * 64 * 20
    v_blank = 106.0 * 106.0 * 26.0
    assert body["v_net_cm3"] == pytest.approx(v_stl / 1000.0, rel=0.01)
    assert body["v_removed_cm3"] == pytest.approx((v_blank - v_stl) / 1000.0, rel=0.01)
    assert body["detected_morphology"] == "PRISMATIC_MILLING"


def test_api_profile_zone_unknown_operation_422(client: TestClient) -> None:
    token = _login(client)
    payload = {
        "project_id": "123e4567-e89b-12d3-a456-426614174000",
        "batch_size": 5,
        "material": MATERIAL,
        "scad_code": "cylinder(h=50, d=40);",
        "features": [
            {
                "type": "PROFILE_ZONE",
                "feature_id": "teeth",
                "area_dm2": 3.0,
                "operation_code": "GEAR_HOBBING",
                "tolerance": "IT8-9",
            }
        ],
    }
    response = client.post(
        "/api/v1/calculate/25d-feature",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 422
    assert "GEAR_HOBBING" in response.json()["detail"]


# --- интеграция: реальный бинарник OpenSCAD ---------------------------------------


def _openscad_available() -> bool:
    return scad_compiler.is_available()


def test_inclined_rotational_model_requires_review(client: TestClient) -> None:
    if not _openscad_available():
        pytest.skip("OpenSCAD недоступен")
    response = client.post(
        "/api/v1/calculate/25d-feature",
        headers={"Authorization": f"Bearer {_login(client)}"},
        json={
            "project_id": "123e4567-e89b-12d3-a456-426614174000",
            "material": MATERIAL,
            "scad_code": "rotate([0, 30, 0]) cylinder(d=20, h=90, $fn=96);",
        },
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["price_per_part"] is None
    assert any(
        "Ось вращения наклонена" in note for note in result["missing_normatives"]
    )


def test_model_overlapping_cuts_balance_and_external_drill_has_no_time(
    client: TestClient,
) -> None:
    if not _openscad_available():
        pytest.skip("OpenSCAD недоступен")
    headers = {"Authorization": f"Bearer {_login(client)}"}
    first = {
        "type": "CSG_FEATURE",
        "feature_id": "first",
        "process_type": "MILL_POCKET",
        "primitive": "cube([3,3,4])",
        "translate_xyz": [2, 2, 8],
    }
    second = {**first, "feature_id": "second", "translate_xyz": [4, 2, 8]}
    external = {
        "type": "CSG_FEATURE",
        "feature_id": "outside",
        "process_type": "DRILL_HOLE",
        "primitive": "cylinder(h=10, d=8)",
        "tool_diameter_mm": 8,
        "translate_xyz": [100, 0, 0],
    }
    request = {
        "project_id": "123e4567-e89b-12d3-a456-426614174000",
        "material": MATERIAL,
        "scad_code": "cube(10);",
        "blank_strategy": "REWORK_ONLY",
        "features": [first, second],
    }
    path = "/api/v1/calculate/25d-feature"
    without_external = client.post(path, json=request, headers=headers)
    with_external = client.post(
        path, json={**request, "features": [first, second, external]}, headers=headers
    )
    assert without_external.status_code == with_external.status_code == 200, (
        with_external.text
    )
    result = with_external.json()
    assert result["v_gross_cm3"] == 1.0
    assert result["v_net_cm3"] == pytest.approx(0.970)
    assert result["v_removed_cm3"] == pytest.approx(0.030)
    assert result["chip_weight_kg"] == pytest.approx(30 * 7.85 / 1e6, abs=1e-6)
    assert result["material_cost"] == "0.00"
    assert result["machine_time_min"] == without_external.json()["machine_time_min"]
    assert any("outside" in message for message in result["warnings"])
    rows = {row["step_id"]: row for row in result["report"]["route_ledger"]["rows"]}
    assert rows["first"]["removed_mm3"] == pytest.approx(18)
    assert rows["second"]["removed_mm3"] == pytest.approx(12)
    assert Decimal(rows["outside"]["minutes_per_part"]) == 0
    assert not rows["outside"]["operation_indices"]
    invalid = client.post(
        path, json={**request, "features": [first, first]}, headers=headers
    )
    assert invalid.status_code == 422
    assert "feature_id" in invalid.json()["detail"]


def test_pipeline_tilted_face_hole_convention() -> None:
    """Регрессия конвенции rotate: OpenSCAD применяет Rz·Ry·Rx (эмпирика
    тест-игл). Отверстие перпендикулярно пластине, наклонённой на 45°:
    rotate([0,45,0]), translate = точка − нормаль·h (фронтовый anglesFromNormal
    инвертирует ту же формулу). Сквозное Ø8 в толщине 10: V = π/4·64·10."""
    if not _openscad_available():
        pytest.skip("OpenSCAD недоступен — интеграционный тест пропущен")
    import asyncio

    sin45, cos45 = math.sin(math.radians(45)), math.cos(math.radians(45))
    # Центр верхней грани (50, 30, 10) после Ry(45)
    px, py, pz = cos45 * 50 + sin45 * 10, 30.0, -sin45 * 50 + cos45 * 10
    nx, ny, nz = sin45, 0.0, cos45
    h = 10.0 + 4.0  # сквозное с запасом: intersection отсечёт «в воздухе»

    request = _model_request(
        blank_strategy="REWORK_ONLY",
        features=[
            {
                "type": "CSG_FEATURE",
                "feature_id": "tilt-hole",
                "process_type": "DRILL_HOLE",
                "primitive": f"cylinder(h={h}, d=8)",
                "translate_xyz": [px - nx * h, py - ny * h, pz - nz * h],
                "rotate_xyz": [0.0, 45.0, 0.0],
                "tool_diameter_mm": 8.0,
            }
        ],
    )
    request = request.model_copy(
        update={"scad_code": "rotate([0, 45, 0]) cube([100, 60, 10]);"}
    )
    result = asyncio.run(model_pipeline.run_pipeline(request))
    expected = math.pi / 4 * 8.0**2 * 10.0
    assert result.cuts["tilt-hole"].v_cut_mm3 == pytest.approx(expected, rel=0.01)


def test_pipeline_cut_volume_matches_analytic() -> None:
    if not _openscad_available():
        pytest.skip("OpenSCAD недоступен — интеграционный тест пропущен")
    import asyncio

    request = _model_request(
        features=[
            {
                "type": "CSG_FEATURE",
                "feature_id": "hole-1",
                "process_type": "DRILL_HOLE",
                "primitive": "cylinder(h=40, d=8)",
                # Сквозное отверстие в центре пластины: ось через (50, 50),
                # цилиндр z∈[-10..30] полностью накрывает толщину 0..20
                "translate_xyz": [50.0, 50.0, -10.0],
            }
        ]
    )
    result = asyncio.run(model_pipeline.run_pipeline(request))
    expected = math.pi / 4 * 8.0**2 * 20.0  # сквозное отверстие в пластине 20 мм
    assert result.cuts["hole-1"].v_cut_mm3 == pytest.approx(expected, rel=0.01)
    assert result.final.volume_mm3 == pytest.approx(
        100.0 * 100.0 * 20.0 - expected, rel=0.01
    )


def test_api_model_calculate_full_cycle(client: TestClient) -> None:
    """MODEL-запрос через API: морфология, установы, цена."""
    if not _openscad_available():
        pytest.skip("OpenSCAD недоступен — интеграционный тест пропущен")
    token = _login(client)
    payload = {
        "project_id": "123e4567-e89b-12d3-a456-426614174000",
        "batch_size": 10,
        "material": MATERIAL,
        "scad_code": "cylinder(h=100, d=20);",
        "blank_strategy": "BAR_OR_PLATE",
        "features": [
            {
                "type": "CSG_FEATURE",
                "feature_id": "cross-hole",
                "name": "Поперечное отв. Ø8",
                "process_type": "DRILL_HOLE",
                "primitive": "cylinder(h=40, d=8)",
                "translate_xyz": [0.0, 0.0, 50.0],
                "rotate_xyz": [90.0, 0.0, 0.0],
                "tool_diameter_mm": 8.0,
            }
        ],
    }
    response = client.post(
        "/api/v1/calculate/25d-feature",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["detected_morphology"] == "ROTATIONAL_TURNING"
    assert body["required_setups_count"] == 2  # торец + бок
    assert body["requires_5axis"] is False
    assert Decimal(body["price_per_part"]) > 0
    # Главная операция — токарная (морфология), не фрезерная
    assert body["operations"][0]["code"] == "TURN_CNC_EXT"


def test_api_model_ladder_compiles_once(client: TestClient) -> None:
    """Лестница тиражей: LRU miss == 1 на все прогоны (контракт Фаз A–C)."""
    if not _openscad_available():
        pytest.skip("OpenSCAD недоступен — интеграционный тест пропущен")
    token = _login(client)
    payload = {
        "project_id": "123e4567-e89b-12d3-a456-426614174000",
        "batch_size": 10,
        "material": MATERIAL,
        "scad_code": "cube([80, 80, 15]);",
    }
    compile_calls_before = scad_compiler._compile_cached.cache_info().misses
    response = client.post(
        "/api/v1/calculate/25d-feature/ladder",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200, response.text
    misses = scad_compiler._compile_cached.cache_info().misses - compile_calls_before
    assert misses == 1
    assert len(response.json()) >= 6

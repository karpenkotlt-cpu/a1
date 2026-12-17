import math
from dataclasses import replace
from decimal import Decimal

import pytest

from app.domain.dto.calculation import (
    CalculateRequestDTO,
    HoleArrayFeature,
    MaterialInputDTO,
    RectPocketFeature,
    StepDTO,
    T2Dimensions,
    T2Template,
    T5Dimensions,
    T5Template,
)
from app.domain.engine.costing import (
    AuxiliaryRate,
    DrillingBand,
    FeatureCostingEngine,
    MasterDataRates,
    OperationRates,
    ToolBasketRate,
    peck_drilling_factor,
)

BANDS = (
    DrillingBand(3.0, 5.5, 280.0),
    DrillingBand(6.0, 10.5, 380.0),
    DrillingBand(11.0, 16.0, 340.0),
    DrillingBand(16.5, 26.0, 240.0),
    DrillingBand(27.0, 45.0, 160.0),
)


def _request(margin: str = "0.00") -> CalculateRequestDTO:
    return CalculateRequestDTO(
        project_id="123e4567-e89b-12d3-a456-426614174000",
        batch_size=20,
        material=MaterialInputDTO(
            iso_group="P",
            k_mach_rough=Decimal("1.00"),
            k_mach_finish=Decimal("1.00"),
            density_g_cm3=Decimal("7.85"),
            cost_per_kg=Decimal("120.50"),
            scrap_price_per_kg=Decimal("15.00"),
        ),
        base_template=T2Template(
            type="T2_BUSHING",
            dimensions=T2Dimensions(
                outer_steps=[
                    StepDTO(diameter=160.0, length=20.0),
                    StepDTO(diameter=100.0, length=60.0),
                ],
                inner_steps=[
                    StepDTO(diameter=72.0, length=35.0),
                    StepDTO(diameter=60.0, length=45.0),
                ],
            ),
        ),
        features=[
            HoleArrayFeature(
                type="HOLE_ARRAY",
                count=6,
                diameter=11.0,
                depth=20.0,
                is_through=True,
            ),
            HoleArrayFeature(
                type="HOLE_ARRAY",
                count=4,
                diameter=6.0,
                depth=15.0,
                thread="M6",
            ),
        ],
        margin_percent=Decimal(margin),
    )


def _rates() -> MasterDataRates:
    return MasterDataRates(
        main=OperationRates(
            code="TURN_CNC_EXT",
            name="Токарная ЧПУ: наружное точение",
            q_rough_cm3_min=48.0,
            s_finish_dm2_min=3.8,
            setup_time_min=40.0,
            machine_rate_per_min=Decimal("30.0000"),
        ),
        inner=OperationRates(
            code="TURN_CNC_INT",
            name="Токарная ЧПУ: внутренняя расточка",
            q_rough_cm3_min=22.0,
            s_finish_dm2_min=2.2,
            setup_time_min=45.0,
            machine_rate_per_min=Decimal("30.0000"),
        ),
        kit_multiplier=1.0,
        drilling_bands=BANDS,
    )


V_OUTER = math.pi / 4 * (160**2 * 20 + 100**2 * 60)
V_INNER = math.pi / 4 * (72**2 * 35 + 60**2 * 45)
V_HOLES = 6 * math.pi / 4 * 11**2 * 20 + 4 * math.pi / 4 * 6**2 * 15
V_NET = V_OUTER - V_INNER - V_HOLES
# Этап 1: заготовка — стандартный прокат ГОСТ (Ømax 160 + припуск 4 = 164
# → ближайший ряд 180; длина 80 + рез пилы 4 + торцовка 2 = 86)
STOCK_D = 180.0
BLANK_L = 86.0
V_GROSS = math.pi / 4 * STOCK_D**2 * BLANK_L
V_REMOVED = V_GROSS - V_NET
A_OUTER_DM2 = (
    math.pi * (160 * 20 + 100 * 60) + math.pi / 4 * (160**2 + 100**2)
) / 10000.0
A_INNER_DM2 = math.pi * (72 * 35 + 60 * 45) / 10000.0
T_ROUGH = (V_REMOVED - V_HOLES) / 1000 / 48.0
T_DRILL = 6 * 22.0 / 340.0 + 4 * 17.0 / 380.0
MAIN_TIME = (T_ROUGH + A_OUTER_DM2 / 3.8 + T_DRILL) * 1.08
INNER_TIME = (A_INNER_DM2 / 2.2) * 1.08
MACHINE_TIME = MAIN_TIME + INNER_TIME
M_NET = V_NET * 7.85 / 1_000_000
M_GROSS = V_GROSS * 7.85 / 1_000_000
KIM = round(M_NET / M_GROSS, 3)
MATERIAL_COST = M_GROSS * 120.50 - (M_GROSS - M_NET) * 0.7 * 15.0
MACHINE_COST = MACHINE_TIME * 30.0 + (40.0 + 45.0) / 20 * 30.0
PRICE = MATERIAL_COST + MACHINE_COST
FLOOR_MACHINE = (T_ROUGH + A_OUTER_DM2 / 3.8 + T_DRILL) * 30.0 + (
    A_INNER_DM2 / 2.2
) * 30.0
FLOOR = MATERIAL_COST + FLOOR_MACHINE


def test_t2_geometry_volumes() -> None:
    result = FeatureCostingEngine.calculate(_request(), _rates())
    assert result.v_net_cm3 == pytest.approx(V_NET / 1000, abs=0.01)
    assert result.v_gross_cm3 == pytest.approx(V_GROSS / 1000, abs=0.01)
    assert result.v_removed_cm3 == pytest.approx(V_REMOVED / 1000, abs=0.02)


def test_t2_gost_stock_and_kim() -> None:
    """Этап 1: заготовка из стандартного ряда ГОСТ + материальный баланс.

    Ømax 160 → 160 + 4 (обдирка) = 164 → ближайший ряд 180 (170 в ряде
    нет); длина 80 + рез пилы 4 + торцовка 2 = 86. КИМ = m_net/m_blank ≤ 1.
    """
    result = FeatureCostingEngine.calculate(_request(), _rates())
    assert result.standard_stock_diameter_mm == STOCK_D
    assert result.blank_length_mm == BLANK_L
    assert result.blank_weight_kg == pytest.approx(M_GROSS, abs=0.01)
    assert result.net_weight_kg == pytest.approx(M_NET, abs=0.01)
    assert result.chip_weight_kg == pytest.approx(M_GROSS - M_NET, abs=0.01)
    assert result.kim == KIM
    assert 0.0 < result.kim < 1.0


def test_standard_stock_diameter_rounding() -> None:
    """Подбор проката: вверх до ближайшего диаметра ряда ГОСТ."""
    from app.domain.engine.geometry import standard_stock_diameter_mm

    assert standard_stock_diameter_mm(9.0) == 10.0
    assert standard_stock_diameter_mm(25.0) == 25.0  # точное попадание в ряд
    assert standard_stock_diameter_mm(25.1) == 28.0
    assert standard_stock_diameter_mm(164.0) == 180.0  # 170 в ряде ГОСТ нет
    assert standard_stock_diameter_mm(251.0) == 251.0  # за рядом — ceil


def test_box_blank_has_no_round_stock() -> None:
    """Коробчатые шаблоны (T4/T5): заготовка-плита, диаметра проката нет,
    но материальный баланс и КИМ считаются."""
    result = FeatureCostingEngine.calculate(_t5_request(), _milling_rates())
    assert result.standard_stock_diameter_mm is None
    assert result.blank_length_mm is None
    assert result.blank_weight_kg == pytest.approx(
        T5_V_GROSS * 7.85 / 1_000_000, abs=0.02
    )
    assert result.chip_weight_kg == pytest.approx(
        result.blank_weight_kg - result.net_weight_kg, abs=0.01
    )
    assert result.kim is not None and 0.0 < result.kim < 1.0


def test_t2_masses() -> None:
    result = FeatureCostingEngine.calculate(_request(), _rates())
    assert result.m_net_kg == pytest.approx(M_NET, abs=0.01)
    assert result.m_gross_kg == pytest.approx(M_GROSS, abs=0.01)


def test_t2_machine_time() -> None:
    result = FeatureCostingEngine.calculate(_request(), _rates())
    assert result.machine_time_min == pytest.approx(MACHINE_TIME, abs=0.02)
    assert result.setup_time_min == 85.0
    assert result.operations[2].code == "TURN_CNC_INT"
    assert result.operations[2].machine_time_min == pytest.approx(INNER_TIME, abs=0.02)


def test_t2_phase_split_rough_finish() -> None:
    """Этап 2: КИМ T2 ≈ 0.27 < 0.60 (и перепад ступеней 60 > 30 мм) —
    главная токарная операция делится на черновую и чистовую фазы;
    сумма времён фаз = машинному времени без разделения."""
    result = FeatureCostingEngine.calculate(_request(), _rates())
    assert len(result.operations) == 3
    rough, finish = result.operations[0], result.operations[1]
    assert "черновая" in rough.name
    assert "чистовая" in finish.name
    assert rough.machine_time_min == pytest.approx((T_ROUGH + T_DRILL) * 1.08, abs=0.02)
    assert finish.machine_time_min == pytest.approx(A_OUTER_DM2 / 3.8 * 1.08, abs=0.02)
    assert rough.machine_time_min + finish.machine_time_min == pytest.approx(
        MAIN_TIME, abs=0.03
    )
    # Наладка относится к черновой фазе (первая установка)
    assert rough.setup_time_min == 40.0
    assert finish.setup_time_min == 0.0
    assert result.material_charges
    assert sum(line.amount for line in result.material_charges) == result.material_cost
    for operation in result.operations:
        assert operation.charges
        assert sum(line.amount for line in operation.charges) == (
            operation.cost + operation.tool_cost
        )
        assert operation.time_lines
        assert sum(line.minutes for line in operation.time_lines) == pytest.approx(
            operation.machine_time_min, abs=0.0005
        )


def test_setup_and_pwv_split_fields() -> None:
    """Этап 2: разделение ПЗВ и машинного времени в ответе."""
    result = FeatureCostingEngine.calculate(_request(), _rates())
    assert result.setup_count == 1  # T2 — один токарный установ
    assert result.aux_setup_time_per_unit_min == 0.0
    assert result.setup_time_total_min == 85.0
    assert result.machine_time_per_unit_min == pytest.approx(
        result.machine_time_min, abs=0.001
    )
    # ПЗВ на партию: 40×30 + 45×30 = 2550 ₽; на деталь при N=20 → 127.50
    assert result.setup_cost_share_per_unit == Decimal("127.50")


def test_milling_feature_adds_setup() -> None:
    """Шпоночный паз (RECT_POCKET) на втулке → установ на фрезерном центре."""
    request = _request().model_copy(
        update={
            "features": [
                *_request().features,
                RectPocketFeature(
                    type="RECT_POCKET",
                    count=1,
                    length=30.0,
                    width=8.0,
                    depth=4.0,
                ),
            ]
        }
    )
    result = FeatureCostingEngine.calculate(request, _rates())
    assert result.setup_count == 2
    assert result.aux_setup_time_per_unit_min == 15.0
    assert result.setup_time_total_min == pytest.approx(40.0 * 2 + 45.0)
    # (40×2×30 + 45×30) / 20 = 187.50 ₽/деталь
    assert result.setup_cost_share_per_unit == Decimal("187.50")


def test_peck_drilling_factor_bands() -> None:
    assert peck_drilling_factor(12.0, 6.0) == (1.0, None)  # L/D = 2
    assert peck_drilling_factor(27.0, 6.0) == (1.35, None)  # L/D = 4.5
    factor, risk = peck_drilling_factor(33.0, 6.0)  # L/D = 5.5
    assert factor == 1.75
    assert risk is not None and "L/D > 5" in risk


def _hole_request(depth: float) -> CalculateRequestDTO:
    return _request().model_copy(
        update={
            "features": [
                HoleArrayFeature(type="HOLE_ARRAY", count=1, diameter=6.0, depth=depth)
            ]
        }
    )


def test_deep_drilling_penalty_in_time() -> None:
    """Глубокое сверление реально удлиняет машинное время и даёт риск."""
    feed = 380.0  # диапазон Ø6–10.5, карбид
    shallow = FeatureCostingEngine.calculate(_hole_request(10.0), _rates())
    medium = FeatureCostingEngine.calculate(_hole_request(25.0), _rates())
    critical = FeatureCostingEngine.calculate(_hole_request(31.0), _rates())

    # Объём отверстия принадлежит сверлению. Глубина меняет только этот проход.
    def _expected(depth: float, k_deep: float) -> float:
        drill_delta = (depth + 2.0) / feed * k_deep - 12.0 / feed
        return drill_delta * 1.08

    assert medium.machine_time_min - shallow.machine_time_min == pytest.approx(
        _expected(25.0, 1.35), abs=0.01
    )
    assert critical.machine_time_min - shallow.machine_time_min == (
        pytest.approx(_expected(31.0, 1.75), abs=0.01)
    )
    assert any("L/D > 5" in warning for warning in critical.warnings)
    assert not any("L/D" in warning for warning in medium.warnings)
    assert not any("L/D" in warning for warning in shallow.warnings)


def test_ra_finish_multiplier() -> None:
    """Ra <= 1.6 — чистовые проходы (наружный + внутренний) дорожают;
    Ra > 1.6 и отсутствие Ra — без изменений."""
    rates = replace(_rates(), finish_ra_multiplier=1.3)
    base = FeatureCostingEngine.calculate(_request(), rates)
    coarse = FeatureCostingEngine.calculate(
        _request().model_copy(update={"surface_roughness_ra": 3.2}), rates
    )
    fine = FeatureCostingEngine.calculate(
        _request().model_copy(update={"surface_roughness_ra": 1.6}), rates
    )
    assert coarse.machine_time_min == pytest.approx(base.machine_time_min, abs=0.01)
    assert fine.machine_time_min - base.machine_time_min == pytest.approx(
        (A_OUTER_DM2 / 3.8 + A_INNER_DM2 / 2.2) * 0.3 * 1.08, abs=0.03
    )


def test_t2_price_without_margin() -> None:
    result = FeatureCostingEngine.calculate(_request(), _rates())
    assert float(result.material_cost) == pytest.approx(MATERIAL_COST, abs=0.02)
    assert float(result.price_per_part) == pytest.approx(PRICE, abs=0.02)
    assert float(result.batch_total_price) == pytest.approx(PRICE * 20, abs=0.1)


def test_t2_floor_price_variable_costs() -> None:
    """Пол цены = переменные издержки: основное время без α и Tпз,
    материал, кооперация, труд, инструмент. Не зависит от партии и всегда
    ниже полной цены (в полной цене есть α, Tпз/N и маржа)."""
    result = FeatureCostingEngine.calculate(_request(), _rates())
    assert result.floor_price_per_part is not None
    assert float(result.floor_price_per_part) == pytest.approx(FLOOR, abs=0.02)

    single = FeatureCostingEngine.calculate(
        _request().model_copy(update={"batch_size": 1}), _rates()
    )
    assert single.floor_price_per_part == result.floor_price_per_part
    assert float(result.floor_price_per_part) < float(result.price_per_part)

    priced = FeatureCostingEngine.calculate(
        _request().model_copy(update={"margin_percent": Decimal("35.00")}),
        _rates(),
    )
    assert float(priced.floor_price_per_part) < float(priced.price_per_part)


def test_t2_price_with_margin() -> None:
    result = FeatureCostingEngine.calculate(_request(margin="35.00"), _rates())
    assert float(result.price_per_part) == pytest.approx(PRICE * 1.35, abs=0.02)


def _t5_request(counterbore: bool = False) -> CalculateRequestDTO:
    return CalculateRequestDTO(
        project_id="123e4567-e89b-12d3-a456-426614174000",
        batch_size=10,
        material=MaterialInputDTO(
            iso_group="P",
            k_mach_rough=Decimal("1.00"),
            k_mach_finish=Decimal("1.00"),
            density_g_cm3=Decimal("7.85"),
            cost_per_kg=Decimal("120.50"),
            scrap_price_per_kg=Decimal("15.00"),
        ),
        base_template=T5Template(
            type="T5_HOUSING",
            dimensions=T5Dimensions(
                length=200.0,
                width=100.0,
                height=60.0,
                removal_ratio=0.6,
            ),
        ),
        features=[
            HoleArrayFeature(
                type="HOLE_ARRAY",
                count=4,
                diameter=11.0,
                depth=20.0,
                counterbore_diameter=18.0 if counterbore else None,
                counterbore_depth=5.0 if counterbore else None,
            )
        ],
        margin_percent=Decimal("0.00"),
    )


def _milling_rates() -> MasterDataRates:
    return MasterDataRates(
        main=OperationRates(
            code="MILL_CNC_FACE",
            name="Фрезерная ЧПУ: торцевание",
            q_rough_cm3_min=38.0,
            s_finish_dm2_min=6.5,
            setup_time_min=45.0,
            machine_rate_per_min=Decimal("20.0000"),
        ),
        kit_multiplier=1.0,
        drilling_bands=BANDS,
    )


T5_V_BASE = 200 * 100 * 60 * 0.4
T5_V_HOLES = 4 * math.pi / 4 * 11**2 * 20
T5_CB_EXTRA = 4 * math.pi / 4 * (18**2 - 11**2) * 5
T5_V_GROSS = 204.0 * 104.0 * 64.0
T5_A_SURF_DM2 = 2 * (200 * 100 + 200 * 60 + 100 * 60) / 10000
T5_MACHINE_TIME = (
    (T5_V_GROSS - T5_V_BASE) / 1000 / 38.0 + T5_A_SURF_DM2 / 6.5 + 4 * 22.0 / 340.0
) * 1.08


def test_t5_geometry_and_time() -> None:
    result = FeatureCostingEngine.calculate(_t5_request(), _milling_rates())
    assert result.v_net_cm3 == pytest.approx((T5_V_BASE - T5_V_HOLES) / 1000, abs=0.01)
    assert result.v_gross_cm3 == pytest.approx(T5_V_GROSS / 1000, abs=0.01)
    assert result.machine_time_min == pytest.approx(T5_MACHINE_TIME, abs=0.02)
    assert result.setup_time_min == 45.0
    assert len(result.operations) == 1
    assert result.operations[0].code == "MILL_CNC_FACE"


def test_counterbore_adds_volume() -> None:
    plain = FeatureCostingEngine.calculate(_t5_request(), _milling_rates())
    cored = FeatureCostingEngine.calculate(
        _t5_request(counterbore=True), _milling_rates()
    )
    assert plain.v_net_cm3 - cored.v_net_cm3 == pytest.approx(
        T5_CB_EXTRA / 1000, abs=0.01
    )


def test_auxiliary_operations_added() -> None:
    aux = (
        AuxiliaryRate("FITTING", "Слесарная", 3.0, Decimal("1.2000")),
        AuxiliaryRate("QC", "ОТК", 2.5, Decimal("1.2000")),
    )
    base = _rates()
    with_aux = MasterDataRates(
        main=base.main,
        inner=base.inner,
        kit_multiplier=base.kit_multiplier,
        drilling_bands=base.drilling_bands,
        auxiliary=aux,
    )
    plain = FeatureCostingEngine.calculate(_request(), base)
    extended = FeatureCostingEngine.calculate(_request(), with_aux)

    aux_cost = 3.0 * 1.2 + 2.5 * 1.2
    assert float(extended.price_per_part) == pytest.approx(
        float(plain.price_per_part) + aux_cost, abs=0.02
    )
    # T2 с фазами: черновая + чистовая + расточка + 2 вспомогательные
    assert len(extended.operations) == 5
    assert {op.code for op in extended.operations} == {
        "TURN_CNC_EXT",
        "TURN_CNC_INT",
        "FITTING",
        "QC",
    }
    fitting = next(op for op in extended.operations if op.code == "FITTING")
    assert fitting.machine_time_min == 3.0
    assert fitting.cost == Decimal("3.60")


def test_tool_cost_model() -> None:
    base = _rates()
    bands = (
        DrillingBand(11.0, 16.0, 340.0, 80.0),
        DrillingBand(6.0, 10.5, 380.0, 95.0),
    )
    rates = MasterDataRates(
        main=base.main,
        inner=base.inner,
        kit_multiplier=base.kit_multiplier,
        drilling_bands=bands,
        main_basket=ToolBasketRate("TURN_CNC_EXT", Decimal("4500.00"), 55.0, False),
        inner_basket=ToolBasketRate("TURN_CNC_INT", Decimal("5200.00"), 50.0, False),
        drill_baskets=(
            ToolBasketRate("DRILL_CARBIDE", Decimal("4900.00"), 50.0, True, 11.0, 16.0),
            ToolBasketRate("DRILL_HSS", Decimal("280.00"), 25.0, False, 6.0, 10.5),
        ),
    )
    request = _request()
    request.features[1].drill_type = "HSS"
    plain_request = _request()
    plain_request.features[1].drill_type = "HSS"

    plain_rates = MasterDataRates(
        main=base.main,
        inner=base.inner,
        kit_multiplier=base.kit_multiplier,
        drilling_bands=bands,
    )
    plain = FeatureCostingEngine.calculate(plain_request, plain_rates)
    result = FeatureCostingEngine.calculate(request, rates)

    tool_main = (T_ROUGH + A_OUTER_DM2 / 3.8) * (4500.0 / 55.0) * 1.05
    tool_inner = (A_INNER_DM2 / 2.2) * (5200.0 / 50.0) * 1.05
    t_carb = 6 * 22.0 / 340.0
    tool_carb = t_carb * (4900.0 * 2.2 / (50.0 * 3)) * 1.05
    t_hss = 4 * 17.0 / 95.0
    tool_hss = t_hss * (280.0 / 25.0) * 1.05
    expected = tool_main + tool_inner + tool_carb + tool_hss

    assert float(result.tool_cost) == pytest.approx(expected, abs=0.03)
    assert float(result.price_per_part) == pytest.approx(
        float(plain.price_per_part) + expected, abs=0.03
    )
    # Инструмент главной операции разнесён по фазам пропорционально времени
    main_rows = [op for op in result.operations if op.code == "TURN_CNC_EXT"]
    assert len(main_rows) == 2  # черновая + чистовая
    rough_share = T_ROUGH / (T_ROUGH + A_OUTER_DM2 / 3.8)
    assert sum(float(op.tool_cost) for op in main_rows) == pytest.approx(
        tool_main + tool_carb + tool_hss, abs=0.03
    )
    assert float(main_rows[0].tool_cost) == pytest.approx(
        tool_main * rough_share + tool_carb + tool_hss, abs=0.03
    )
    inner_op = next(op for op in result.operations if op.code == "TURN_CNC_INT")
    assert float(inner_op.tool_cost) == pytest.approx(tool_inner, abs=0.03)


def test_special_tool_cost_charged_to_batch() -> None:
    base = _rates()
    request = _request()
    request.special_tool_cost = Decimal("10000.00")
    plain = FeatureCostingEngine.calculate(_request(), base)
    result = FeatureCostingEngine.calculate(request, base)
    assert float(result.price_per_part) == pytest.approx(
        float(plain.price_per_part) + 10000.0 / 20, abs=0.02
    )

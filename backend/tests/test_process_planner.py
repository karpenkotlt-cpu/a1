"""Определение этапов обработки по «голому» STL (process_planner).

Синтетические меши собираются вручную из веерных/боковых треугольников —
анализатору важны только нормали и вершины (ватертность не требуется).
Родственные живые тесты компиляции — test_scad*.py (skipif без бинарника).
"""

import math
import pathlib
import struct
import time

import pytest

from app.domain.engine import process_planner as pp

SEG = 64
REAL_WHEEL_STL = pathlib.Path(__file__).resolve().parents[2] / "Безымянный.stl"


def _ring(radius: float, z: float, center=(0.0, 0.0)):
    return [
        (
            center[0] + radius * math.cos(2 * math.pi * i / SEG),
            center[1] + radius * math.sin(2 * math.pi * i / SEG),
            z,
        )
        for i in range(SEG)
    ]


def cylinder_outer(r: float, z0: float, z1: float):
    """Боковая стенка наружного цилиндра (нормали от оси)."""
    lower, upper = _ring(r, z0), _ring(r, z1)
    triangles = []
    for i in range(SEG):
        j = (i + 1) % SEG
        phi = 2 * math.pi * (i + 0.5) / SEG
        normal = (math.cos(phi), math.sin(phi), 0.0)
        triangles.append((normal, (lower[i], lower[j], upper[j])))
        triangles.append((normal, (lower[i], upper[j], upper[i])))
    return triangles


def cylinder_bore(r: float, z0: float, z1: float):
    """Осевое отверстие: нормали стенки направлены К оси."""
    return [
        ((-normal[0], -normal[1], -normal[2]), verts)
        for normal, verts in cylinder_outer(r, z0, z1)
    ]


def disk(r: float, z: float, nz: float, center=(0.0, 0.0)):
    """Торцевой диск-веер: нормаль строго вдоль Z."""
    ring = _ring(r, z, center)
    origin = (center[0], center[1], z)
    return [
        ((0.0, 0.0, nz), (origin, ring[i], ring[(i + 1) % SEG])) for i in range(SEG)
    ]


def frustum(r_bottom: float, r_top: float, z0: float, z1: float, center=(0.0, 0.0)):
    """Коническая стенка (фаска/конус): нормаль наклонена в плоскости
    (радиус, ось Z); сужение кверху => нормаль наружу-вниз."""
    lower, upper = _ring(r_bottom, z0, center), _ring(r_top, z1, center)
    slope = (r_bottom - r_top) / (z1 - z0)
    length = math.sqrt(1.0 + slope * slope)
    triangles = []
    for i in range(SEG):
        j = (i + 1) % SEG
        phi = 2 * math.pi * (i + 0.5) / SEG
        normal = (
            math.cos(phi) / length,
            math.sin(phi) / length,
            -slope / length,
        )
        triangles.append((normal, (lower[i], lower[j], upper[j])))
        triangles.append((normal, (lower[i], upper[j], upper[i])))
    return triangles


def box(lx: float, ly: float, lz: float, origin=(0.0, 0.0, 0.0)):
    """Замкнутая коробка из 12 треугольников с точными нормалями."""
    x0, y0, z0 = origin
    x1, y1, z1 = x0 + lx, y0 + ly, z0 + lz
    corners = {
        "a": (x0, y0, z0),
        "b": (x1, y0, z0),
        "c": (x1, y1, z0),
        "d": (x0, y1, z0),
        "e": (x0, y0, z1),
        "f": (x1, y0, z1),
        "g": (x1, y1, z1),
        "h": (x0, y1, z1),
    }
    faces = [
        ((0.0, 0.0, -1.0), ("a", "c", "b"), ("a", "d", "c")),
        ((0.0, 0.0, 1.0), ("e", "f", "g"), ("e", "g", "h")),
        ((0.0, -1.0, 0.0), ("a", "b", "f"), ("a", "f", "e")),
        ((1.0, 0.0, 0.0), ("b", "c", "g"), ("b", "g", "f")),
        ((0.0, 1.0, 0.0), ("d", "h", "g"), ("d", "g", "c")),
        ((-1.0, 0.0, 0.0), ("a", "e", "h"), ("a", "h", "d")),
    ]
    return [
        (normal, (corners[p1], corners[p2], corners[p3]))
        for normal, trio1, trio2 in faces
        for p1, p2, p3 in (trio1, trio2)
    ]


def _stepped_shaft():
    """Вал Ø40×50 + Ø20×30 с центральной расточкой Ø35×20."""
    triangles = []
    triangles += cylinder_outer(20.0, 0.0, 50.0)
    triangles += cylinder_outer(10.0, 50.0, 80.0)
    triangles += disk(20.0, 0.0, -1.0)
    triangles += disk(10.0, 0.0, -1.0)
    # Торец ступени: кольцо от Ø20 до Ø10 на z=50
    ring_outer, ring_inner = _ring(20.0, 50.0), _ring(10.0, 50.0)
    for i in range(SEG):
        j = (i + 1) % SEG
        triangles.append(
            ((0.0, 0.0, 1.0), (ring_outer[i], ring_outer[j], ring_inner[j])),
        )
        triangles.append(
            ((0.0, 0.0, 1.0), (ring_outer[i], ring_inner[j], ring_inner[i])),
        )
    triangles += disk(10.0, 80.0, 1.0)
    triangles += cylinder_bore(17.5, 0.0, 20.0)
    triangles += disk(17.5, 20.0, 1.0)
    return triangles


def test_stepped_shaft_route() -> None:
    plan = pp.analyze_triangles_and_build_route(
        _stepped_shaft(),
        v_net_mm3=100_000.0,
        morphology=pp.MORPHOLOGY_TURNING,
    )
    assert plan.part_family == pp.PART_FAMILY_ROD
    # Заготовка: Ø40 + 2 мм припуск -> ряд ГОСТ Ø45; L=80+4+2
    assert plan.stock_diameter_mm == 45.0
    assert plan.stock_length_mm == 86.0
    # Наружка монотонна, но нижняя глухая Ø35 (сторона 2) недостижима
    # резцом сверху — переворот обязателен (физика LoS, п.2 цикла 11.12)
    assert plan.needs_reposition is True
    codes = {f.operation_code for f in plan.features}
    assert pp.OP_TURNING_ROUGH in codes
    assert pp.OP_TURNING_FINISH in codes
    assert pp.OP_BORING in codes  # Ø35 > 30 — растачивание
    # Черновые проходы по убыванию Ø: сначала обдирка всего вала до Ø40,
    # затем ступень Ø40→Ø20 только в её зоне
    rough = [f for f in plan.features if f.operation_code == pp.OP_TURNING_ROUGH]
    assert [f.diameter_mm for f in rough] == [40.0, 20.0]
    assert rough[0].z_start_mm < 2.0 and rough[0].z_end_mm > 78.0
    assert rough[1].z_start_mm >= 49.0
    assert rough[1].volume_mm3 == pytest.approx(
        0.8 * math.pi / 4.0 * (40.0**2 - 20.0**2) * 30.0, rel=0.05
    )
    # Расточке Ø35 (нижняя, сторона 2) предшествует предварительное
    # сверление (порядок: резец не врезается в сплошной металл); после
    # переворота внутренние переходы идут в Установе 2
    drill = [f for f in plan.features if f.operation_code == pp.OP_DRILLING]
    bore = next(f for f in plan.features if f.operation_code == pp.OP_BORING)
    assert len(drill) == 1
    assert drill[0].diameter_mm < 35.0
    assert drill[0].step_order < bore.step_order
    assert {bore.setup_number, drill[0].setup_number} == {2}
    # Чистовое точение — по группам Ø (посадочная шейка чистится своим
    # размером) + доводка расточки: у каждой строки свой Ø и своя зона
    finish = [f for f in plan.features if f.operation_code == pp.OP_TURNING_FINISH]
    assert sorted(f.diameter_mm for f in finish) == [20.0, 35.0, 40.0]
    by_d = {f.diameter_mm: f for f in finish}
    assert by_d[40.0].z_start_mm < 2.0 and by_d[40.0].z_end_mm > 48.0
    assert by_d[20.0].z_start_mm >= 49.0 and by_d[20.0].z_end_mm > 78.0
    # Сортировка: (установ, приоритет операции) не убывает
    setups = [
        (f.setup_number, pp._OP_PRIORITY[f.operation_code]) for f in plan.features
    ]
    assert setups == sorted(setups)


def test_small_bore_is_drilling_not_boring() -> None:
    triangles = (
        cylinder_outer(20.0, 0.0, 50.0)
        + disk(20.0, 0.0, -1.0)
        + disk(20.0, 50.0, 1.0)
        + cylinder_bore(4.0, 0.0, 50.0)
    )
    plan = pp.analyze_triangles_and_build_route(
        triangles, v_net_mm3=60_000.0, morphology=pp.MORPHOLOGY_TURNING
    )
    bore_steps = [f for f in plan.features if f.operation_code == pp.OP_DRILLING]
    assert len(bore_steps) == 1
    assert bore_steps[0].diameter_mm == 8.0  # Ø8 <= 30 — сверление
    assert pp.OP_BORING not in {f.operation_code for f in plan.features}


def test_groove_detection() -> None:
    triangles = (
        cylinder_outer(20.0, 0.0, 20.0)
        + cylinder_outer(15.0, 20.0, 24.0)  # L=4, зажата Ø40|Ø40 — канавка
        + cylinder_outer(20.0, 24.0, 44.0)
        + disk(20.0, 0.0, -1.0)
        + disk(20.0, 44.0, 1.0)
        + disk(15.0, 20.0, 1.0)
        + disk(15.0, 24.0, -1.0)
    )
    plan = pp.analyze_triangles_and_build_route(
        triangles, v_net_mm3=40_000.0, morphology=pp.MORPHOLOGY_TURNING
    )
    assert plan.groove_count == 1
    grooves = [f for f in plan.features if "Канавка" in f.title]
    assert len(grooves) == 1
    assert grooves[0].diameter_mm == 30.0
    assert grooves[0].operation_code == pp.OP_GROOVING
    # Ø убывает с одного конца (канава в середине) — but Dmax слева и справа
    # от канавки одинаковые: has_left=False -> без переворота
    assert plan.needs_reposition is False


def test_small_relief_groove_gets_own_operation() -> None:
    """Мелкая канавка выхода шлифовального круга (2×0,3 мм) — отдельный
    переход OP_GROOVING независимо от порога чернового объёма (КП «Червяк»:
    канавки детектировались, но растворялись в консолидации проходов)."""
    triangles = (
        cylinder_outer(12.5, 0.0, 30.0)
        + cylinder_outer(12.2, 30.0, 32.0)  # Ø24,4 × 2 — выход круга
        + cylinder_outer(12.5, 32.0, 62.0)
        + disk(12.5, 0.0, -1.0)
        + disk(12.5, 62.0, 1.0)
        + disk(12.2, 30.0, 1.0)
        + disk(12.2, 32.0, -1.0)
    )
    plan = pp.analyze_triangles_and_build_route(
        triangles, v_net_mm3=29_000.0, morphology=pp.MORPHOLOGY_TURNING
    )
    grooves = [f for f in plan.features if f.operation_code == pp.OP_GROOVING]
    assert len(grooves) == 1
    assert grooves[0].diameter_mm == pytest.approx(24.4, abs=0.2)
    assert grooves[0].d_from_mm == pytest.approx(25.0, abs=0.2)
    assert grooves[0].length_mm == pytest.approx(2.0, abs=0.1)
    # Объём ниже порога черновых (50 мм³) — но переход в маршруте
    assert grooves[0].volume_mm3 < 50.0
    # Черновое точение не резервирует длину канавки (L=60, не 62):
    # канавка режется отдельным канавочным резцом
    rough = [f for f in plan.features if f.operation_code == pp.OP_TURNING_ROUGH]
    assert rough
    assert rough[0].length_mm == pytest.approx(60.0, abs=0.5)


def test_shaft_requiring_reposition() -> None:
    # Dmax в середине: Ø20 — Ø40 — Ø20 (убывание с обоих концов)
    triangles = (
        cylinder_outer(10.0, 0.0, 20.0)
        + cylinder_outer(20.0, 20.0, 40.0)
        + cylinder_outer(10.0, 40.0, 60.0)
        + disk(10.0, 0.0, -1.0)
        + disk(10.0, 60.0, 1.0)
        + disk(10.0, 20.0, 1.0)
        + disk(10.0, 40.0, -1.0)
    )
    plan = pp.analyze_triangles_and_build_route(
        triangles, v_net_mm3=50_000.0, morphology=pp.MORPHOLOGY_TURNING
    )
    assert plan.needs_reposition is True
    assert "reposition" in plan.recommended_aux_codes
    assert {f.setup_number for f in plan.features} == {1, 2}


def test_plate_route_with_bottom_chamfer() -> None:
    # Плита 200×100×40 + фаска 0.8 мм по нижней кромке периметра
    triangles = box(200.0, 100.0, 39.2, origin=(0.0, 0.0, 0.8))
    # Нижняя фаска: наклонные грани в нижней зоне (для детектора важны
    # нормали с nz<0 около z=0 — триггер переворота), центр — центр плиты
    triangles += frustum(45.0, 44.2, 0.0, 0.8, center=(100.0, 50.0))
    plan = pp.analyze_triangles_and_build_route(
        triangles, v_net_mm3=780_000.0, morphology=pp.MORPHOLOGY_MILLING
    )
    assert plan.part_family == pp.PART_FAMILY_PLATE
    assert plan.stock_box_mm == (204.0, 104.0, 42.0)
    assert plan.needs_reposition is True
    orders = [f.step_order for f in plan.features]
    assert orders == sorted(orders)
    # Переворот — отдельный установ 2 после чистовой (этап 60)
    flip = [f for f in plan.features if f.step_order == 60]
    assert flip and flip[0].setup_number == 2
    # Баланс: сумма объёмов переходов <= полного съёма
    total = sum(f.volume_mm3 for f in plan.features)
    assert total <= plan.removed_volume_mm3 + 1.0


def test_plate_without_chamfer_no_reposition() -> None:
    plan = pp.analyze_triangles_and_build_route(
        box(200.0, 100.0, 40.0),
        v_net_mm3=800_000.0,
        morphology=pp.MORPHOLOGY_MILLING,
    )
    assert plan.part_family == pp.PART_FAMILY_PLATE
    assert plan.needs_reposition is False
    face = [f for f in plan.features if f.step_order == 20][0]
    # Торцевание: площадь верха 20000 мм² × 1 мм съёма
    assert face.volume_mm3 == 20_000.0
    assert plan.removed_volume_mm3 > 0.0
    # Черновая + чистовая = 80/20 остатка
    rough = [f for f in plan.features if f.step_order == 30][0]
    finish = [f for f in plan.features if f.step_order == 50][0]
    assert abs(rough.volume_mm3 / 0.8 - finish.volume_mm3 / 0.2) < 1.0


def test_family_heuristics_without_morphology_hint() -> None:
    # Цилиндр без подсказки: боковые радиальные грани доминируют, гистограмма
    # углов равномерна -> rod
    rod = pp.analyze_triangles_and_build_route(
        cylinder_outer(20.0, 0.0, 50.0) + disk(20.0, 0.0, -1.0) + disk(20.0, 50.0, 1.0),
        v_net_mm3=60_000.0,
    )
    assert rod.part_family == pp.PART_FAMILY_ROD
    # Коробка без подсказки: антипараллельные пики нормалей -> plate
    plate = pp.analyze_triangles_and_build_route(
        box(200.0, 100.0, 40.0), v_net_mm3=800_000.0
    )
    assert plate.part_family == pp.PART_FAMILY_PLATE
    # Круглая пластина-диск: торцы > 65% площади -> plate (кейс §6 ТЗ)
    disk_mesh = (
        cylinder_outer(115.0, -20.0, 20.0)
        + disk(115.0, -20.0, -1.0)
        + disk(115.0, 20.0, 1.0)
    )
    round_plate = pp.analyze_triangles_and_build_route(disk_mesh, v_net_mm3=1_412_000.0)
    assert round_plate.part_family == pp.PART_FAMILY_PLATE


def test_binary_and_ascii_stl_parsing() -> None:
    triangles = cylinder_outer(10.0, 0.0, 5.0) + disk(10.0, 0.0, -1.0)
    header = b"\0" * 80 + struct.pack("<I", len(triangles))
    body = b"".join(
        struct.pack(
            "<12fH",
            normal[0],
            normal[1],
            normal[2],
            verts[0][0],
            verts[0][1],
            verts[0][2],
            verts[1][0],
            verts[1][1],
            verts[1][2],
            verts[2][0],
            verts[2][1],
            verts[2][2],
            0,
        )
        for normal, verts in triangles
    )
    parsed = pp.parse_stl_triangles(header + body)
    assert len(parsed) == len(triangles)
    assert parsed[0][0] == pytest.approx(triangles[0][0], abs=1e-6)

    ascii_lines = ["solid test"]
    for normal, verts in triangles:
        axis = f"{normal[0]:.6f} {normal[1]:.6f} {normal[2]:.6f}"
        ascii_lines.append(f"facet normal {axis}")
        ascii_lines.append("  outer loop")
        for v in verts:
            ascii_lines.append(f"    vertex {v[0]:.6f} {v[1]:.6f} {v[2]:.6f}")
        ascii_lines.append("  endloop")
        ascii_lines.append("endfacet")
    ascii_lines.append("endsolid test")
    parsed_ascii = pp.parse_stl_triangles("\n".join(ascii_lines).encode())
    assert len(parsed_ascii) == len(triangles)


def test_route_via_stl_bytes_wrapper() -> None:
    triangles = (
        cylinder_outer(20.0, 0.0, 50.0) + disk(20.0, 0.0, -1.0) + disk(20.0, 50.0, 1.0)
    )
    header = b"\0" * 80 + struct.pack("<I", len(triangles))
    body = b"".join(
        struct.pack(
            "<12fH",
            normal[0],
            normal[1],
            normal[2],
            verts[0][0],
            verts[0][1],
            verts[0][2],
            verts[1][0],
            verts[1][1],
            verts[1][2],
            verts[2][0],
            verts[2][1],
            verts[2][2],
            0,
        )
        for normal, verts in triangles
    )
    plan = pp.analyze_stl_and_build_route(
        header + body, v_net_mm3=60_000.0, morphology=pp.MORPHOLOGY_TURNING
    )
    assert plan.part_family == pp.PART_FAMILY_ROD
    assert plan.features


def _wheel_mesh():
    """«Колесо» из «Итогов по расчету операций» §1: обод Ø221 (z −20..20),
    ступица Ø88 с вылетом до ±34, сквозное Ø55, цековки Ø65 на торцах
    ступицы, кольцевые выточки Ø202 между ступицей и ободом с двух сторон
    (центральная перемычка 8 мм)."""
    triangles: list = []
    triangles += cylinder_outer(110.5, -20.0, 20.0)  # обод
    triangles += cylinder_outer(44.0, -34.0, 34.0)  # ступица
    triangles += cylinder_bore(27.5, -34.0, 34.0)  # сквозное Ø55
    triangles += cylinder_bore(32.5, -34.0, -22.0)  # цековка Ø65 низ
    triangles += cylinder_bore(32.5, 22.0, 34.0)  # цековка Ø65 верх
    triangles += cylinder_bore(101.0, -20.0, -4.0)  # выточка Ø202 низ
    triangles += cylinder_bore(101.0, 4.0, 20.0)  # выточка Ø202 верх
    return triangles


def test_wheel_route_contour_separation() -> None:
    """Три правила «Итогов» §4 на детали-«колесе»: контурное разделение
    вместо медианы, кольцевые объёмы без двойного счёта, установы по Z_mid
    с консолидацией Ø и технологической сортировкой."""
    plan = pp.analyze_triangles_and_build_route(
        _wheel_mesh(), v_net_mm3=700_000.0, morphology=pp.MORPHOLOGY_TURNING
    )
    assert plan.part_family == pp.PART_FAMILY_ROD
    # max_outer 221 + припуск 4 = 225 -> ряд ГОСТ (нет 230/240!) -> Ø250;
    # L = 68 + рез 4 + торец 2
    assert plan.stock_diameter_mm == 250.0
    assert plan.stock_length_mm == 74.0
    assert plan.needs_reposition is True
    assert {f.setup_number for f in plan.features} == {1, 2}

    # Наружное точение: Ø88 только на вылете ступицы (обод не срезается);
    # проходы — по убыванию Ø от Ø заготовки
    rough = [f for f in plan.features if f.operation_code == pp.OP_TURNING_ROUGH]
    for setup_no in (1, 2):
        passes = [f for f in rough if f.setup_number == setup_no]
        assert [round(f.diameter_mm) for f in passes] == [221, 88]
        hub_pass = passes[1]
        assert hub_pass.volume_mm3 == pytest.approx(
            0.8 * math.pi / 4.0 * (221.0**2 - 88.0**2) * hub_pass.length_mm, rel=0.02
        )
    # Ø88-переходы — только за пределами обода (z > 19 / z < −19)
    hub_zones = [f for f in rough if round(f.diameter_mm) == 88]
    assert all(f.z_start_mm >= 19.0 for f in hub_zones if f.setup_number == 1)
    assert all(f.z_end_mm <= -19.0 for f in hub_zones if f.setup_number == 2)

    # Внутренние: сквозное Ø55 (Установ 1) -> Ø65 -> Ø202 по возрастанию,
    # без «зебры»: один Ø — один переход на установ
    boring = [f for f in plan.features if f.operation_code == pp.OP_BORING]
    setup1_inner = [f.diameter_mm for f in boring if f.setup_number == 1]
    assert any(round(d) == 55 for d in setup1_inner)  # Ø55 > 30 — растачивание
    assert setup1_inner == sorted(setup1_inner)
    keys = [
        (f.setup_number, f.operation_code, round(f.diameter_mm)) for f in plan.features
    ]
    assert len(keys) == len(set(keys))
    # Цековки Ø65 и выточки Ø202 — по обе стороны Z_mid (переворот);
    # торцевые цековки с перемычкой НЕ сливаются в одну «сквозную»
    internal_ops = boring + [
        f for f in plan.features if f.operation_code == pp.OP_FACE_GROOVING
    ]
    for d_expected in (65.0, 202.0):
        sides = {
            f.setup_number
            for f in internal_ops
            if abs(f.diameter_mm - d_expected) < 3.0
        }
        assert sides == {1, 2}, f"Ø{d_expected}: стороны {sides}"

    # Глубокие кольцевые выточки Ø202 — ТОРЦЕВАЯ КАНАВОЧНАЯ ВЫБОРКА
    # (трепанация): кольцо от ступицы Ø88, не сплошной цилиндр от оси
    grooves = [f for f in plan.features if f.operation_code == pp.OP_FACE_GROOVING]
    assert len(grooves) == 2
    for g in grooves:
        assert "канавочная" in g.title
        assert g.volume_mm3 == pytest.approx(
            math.pi / 4.0 * (202.0**2 - 88.0**2) * g.length_mm, rel=0.02
        )
    # Цековка Ø65 — кольцо от Ø55
    for c in (f for f in boring if abs(f.diameter_mm - 65.0) < 1.0):
        assert c.volume_mm3 == pytest.approx(
            math.pi / 4.0 * (65.0**2 - 55.0**2) * c.length_mm, rel=0.02
        )
    # Сквозное Ø55 из сплошного металла — ПАРА переходов: корпусное
    # сверло Ø50 (d − 3, максимум 50) + расточка кольцом до Ø55;
    # длина — вся заготовка (68 детали + 2×3 припуска)
    through_boring = next(f for f in boring if round(f.diameter_mm) == 55)
    assert through_boring.length_mm == pytest.approx(74.0, abs=1.0)
    through_drill = next(
        f
        for f in plan.features
        if f.operation_code == pp.OP_DRILLING and round(f.diameter_mm) == 50
    )
    assert through_drill.length_mm == pytest.approx(74.0, abs=1.0)
    assert through_drill.volume_mm3 + through_boring.volume_mm3 == pytest.approx(
        math.pi / 4.0 * 55.0**2 * through_boring.length_mm, rel=0.02
    )

    # Подрезка торцов: верх — полный круг Ø заготовки, низ — кольцо за
    # вычетом просверленного Ø55 (явные переходы вместо остатка стража)
    facing = [f for f in plan.features if f.operation_code == pp.OP_FACING]
    assert sorted(f.setup_number for f in facing) == [1, 2]
    allowance = (plan.stock_length_mm - 68.0) / 2.0
    top = next(f for f in facing if f.setup_number == 1)
    bottom = next(f for f in facing if f.setup_number == 2)
    assert top.volume_mm3 == pytest.approx(
        math.pi / 4.0 * 250.0**2 * allowance, rel=0.01
    )
    assert bottom.volume_mm3 == pytest.approx(
        math.pi / 4.0 * (250.0**2 - 55.0**2) * allowance, rel=0.01
    )

    # Чистовая — по группам Ø в каждом установе (+ доводка внутренних
    # поверхностей): шейки чистятся своим размером, маркер Ø > 0
    finish = [f for f in plan.features if f.operation_code == pp.OP_TURNING_FINISH]
    assert {f.setup_number for f in finish} == {1, 2}
    assert all(f.diameter_mm > 0 for f in finish)

    # Баланс: переходы не превышают полного съёма (заготовка − деталь)
    total = sum(f.volume_mm3 for f in plan.features)
    assert total <= plan.removed_volume_mm3 * 1.05


def test_two_blind_bores_same_d_not_through() -> None:
    """Две глухие расточки одного Ø с двух торцов — НЕ сквозное: стороны
    по Z_mid, переворот обязателен (перемЫчку не сверлим насквозь)."""
    triangles = (
        cylinder_outer(20.0, 0.0, 80.0)
        + disk(20.0, 0.0, -1.0)
        + disk(20.0, 80.0, 1.0)
        + cylinder_bore(20.0, 0.0, 10.0)  # Ø40 глухая снизу
        + cylinder_bore(20.0, 70.0, 80.0)  # Ø40 глухая сверху
        + disk(20.0, 10.0, 1.0)
        + disk(20.0, 70.0, -1.0)
    )
    plan = pp.analyze_triangles_and_build_route(
        triangles, v_net_mm3=90_000.0, morphology=pp.MORPHOLOGY_TURNING
    )
    assert plan.needs_reposition is True
    borings = [f for f in plan.features if f.operation_code == pp.OP_BORING]
    assert {f.setup_number for f in borings} == {1, 2}
    assert all(round(f.diameter_mm) == 40 for f in borings)
    assert any(f.z_start_mm >= 69.0 for f in borings)  # верхняя
    assert any(f.z_end_mm <= 11.0 for f in borings)  # нижняя
    assert all("сквозн" not in f.title.lower() for f in borings)


def test_blind_bores_chained_opposite_sides_split() -> None:
    """Сцепляемые по Ø глухие расточки по обе стороны Z_mid расщепляются
    по сторонам интервалов (не по размаху группы) — переворот назначается."""
    triangles = (
        cylinder_outer(20.0, 0.0, 80.0)
        + disk(20.0, 0.0, -1.0)
        + disk(20.0, 80.0, 1.0)
        + cylinder_bore(21.0, 5.0, 35.0)  # Ø42
        + cylinder_bore(22.0, 45.0, 75.0)  # Ø44 — цепляется с Ø42 (2.5 мм)
        + disk(21.0, 35.0, -1.0)
        + disk(22.0, 45.0, 1.0)
    )
    plan = pp.analyze_triangles_and_build_route(
        triangles, v_net_mm3=80_000.0, morphology=pp.MORPHOLOGY_TURNING
    )
    assert plan.needs_reposition is True
    borings = [f for f in plan.features if f.operation_code == pp.OP_BORING]
    assert {f.setup_number for f in borings} == {1, 2}


def annulus(r_inner: float, r_outer: float, z: float, nz: float):
    """Кольцевой торцевой диск-веер между r_inner и r_outer (замыкание)."""
    ring_o, ring_i = _ring(r_outer, z), _ring(r_inner, z)
    out = []
    for i in range(SEG):
        j = (i + 1) % SEG
        out.append(((0.0, 0.0, nz), (ring_i[i], ring_i[j], ring_o[j])))
        out.append(((0.0, 0.0, nz), (ring_i[i], ring_o[j], ring_o[i])))
    return out


def _reversed_winding(triangles):
    """Разворот обхода вершин (флип геометрической нормали, заявленная
    нормаль для классификатора сохраняется)."""
    return [(n, (v[2], v[1], v[0])) for n, v in triangles]


def _closed_wheel_mesh():
    """Замкнутое «колесо» для булева стража: согласованные обходы граней
    (Manifold-валидно), без Т-стыков — стенка сквозного видима только
    между цековками, ступица — до перемычки z=±4."""
    triangles: list = []
    triangles += cylinder_outer(110.5, -20.0, 20.0)  # обод наружный
    triangles += cylinder_outer(44.0, -34.0, -4.0)  # ступица наружная низ
    triangles += cylinder_outer(44.0, 4.0, 34.0)  # ступица наружная верх
    # Отверстия/полости: обход вершин К оси (нормали заявлены внутрь)
    triangles += _reversed_winding(cylinder_bore(27.5, -22.0, 22.0))
    triangles += _reversed_winding(cylinder_bore(32.5, -34.0, -22.0))
    triangles += _reversed_winding(cylinder_bore(32.5, 22.0, 34.0))
    triangles += _reversed_winding(cylinder_bore(101.0, -20.0, -4.0))
    triangles += _reversed_winding(cylinder_bore(101.0, 4.0, 20.0))
    # Торцы: базовый annulus смотрит вниз (−Z); верхние разворачиваем
    triangles += annulus(32.5, 44.0, -34.0, -1.0)  # торец ступицы низ
    triangles += annulus(27.5, 32.5, -22.0, -1.0)  # потолок цековки низ
    triangles += annulus(101.0, 110.5, -20.0, -1.0)  # торец обода низ
    triangles += annulus(44.0, 101.0, -4.0, -1.0)  # потолок полости низ
    triangles += _reversed_winding(annulus(44.0, 101.0, 4.0, 1.0))  # дно полости
    triangles += _reversed_winding(annulus(101.0, 110.5, 20.0, 1.0))  # торец обода
    triangles += _reversed_winding(annulus(27.5, 32.5, 22.0, 1.0))  # дно цековки
    triangles += _reversed_winding(annulus(32.5, 44.0, 34.0, 1.0))  # торец ступицы
    return triangles


def test_volume_balance_conservation() -> None:
    """Delta Guard: Σ точных зон + остаток == полный булев съём
    (закон сохранения стружки), съём совпадает с балансом заготовка-деталь."""
    pytest.importorskip("manifold3d")
    np = pytest.importorskip("numpy")
    trimesh = pytest.importorskip("trimesh")
    from app.domain.engine import volume_guard

    triangles = _closed_wheel_mesh()
    verts = np.array([v for _, tv in triangles for v in tv], dtype=np.float64)
    faces = np.arange(len(verts), dtype=np.int64).reshape(-1, 3)
    mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
    assert mesh.is_watertight

    plan = pp.analyze_triangles_and_build_route(
        triangles, v_net_mm3=mesh.volume, morphology=pp.MORPHOLOGY_TURNING
    )
    balance = volume_guard.compute_volume_balance(triangles, plan)
    assert balance is not None
    assert balance.exact_removed_mm3 == pytest.approx(plan.removed_volume_mm3, rel=0.02)
    covered = sum(v for v in balance.exact_volumes_mm3 if v is not None)
    assert covered + balance.residual_mm3 == pytest.approx(
        balance.exact_removed_mm3, rel=0.005
    )
    assert len(balance.exact_volumes_mm3) == len(plan.features)
    # Кольцевая выточка — точное кольцо от ступицы, не цилиндр от оси
    groove = max(
        (
            v
            for v, f in zip(balance.exact_volumes_mm3, plan.features, strict=True)
            if v is not None and f.diameter_mm > 190.0
        ),
        default=0.0,
    )
    assert groove == pytest.approx(
        math.pi / 4.0 * (202.0**2 - 88.0**2) * 16.0, rel=0.02
    )


def test_calibrate_feature_volumes() -> None:
    """Тома переходов без размазки: зоновые и замыкающий фрезерный —
    точные, модельные оценки (чистовой припуск) — как есть; остаток НЕ
    распределяется пропорционально (анти-натяжка K_norm из аудита)."""
    from app.domain.engine.volume_guard import calibrate_feature_volumes

    out = calibrate_feature_volumes(
        [100.0, 50.0, 30.0, 20.0, 60.0],
        [90.0, 40.0, None, None, 25.0],
        80.0,
    )
    assert out == [90.0, 40.0, 30.0, 20.0, 25.0]

    # Несогласованные длины (страж неприменим) — модели as-is
    out3 = calibrate_feature_volumes([1.0, 2.0], [5.0], 10.0)
    assert out3 == [1.0, 2.0]


def test_volume_balance_plate() -> None:
    """Delta Guard для плит: заготовка-параллелепипед по stock_box_mm,
    точный тотальный съём = остатку (по-переходные зоны не определены),
    сверка с модельным балансом заготовка − деталь."""
    pytest.importorskip("manifold3d")
    np = pytest.importorskip("numpy")
    trimesh = pytest.importorskip("trimesh")
    from app.domain.engine import volume_guard

    triangles = box(200.0, 100.0, 40.0)
    verts = np.array([v for _, tv in triangles for v in tv], dtype=np.float64)
    faces = np.arange(len(verts), dtype=np.int64).reshape(-1, 3)
    mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
    assert mesh.is_watertight

    plan = pp.analyze_triangles_and_build_route(
        triangles, v_net_mm3=mesh.volume, morphology=pp.MORPHOLOGY_MILLING
    )
    assert plan.part_family == pp.PART_FAMILY_PLATE
    balance = volume_guard.compute_volume_balance(triangles, plan)
    assert balance is not None
    assert balance.exact_removed_mm3 == pytest.approx(plan.removed_volume_mm3, rel=0.02)
    # Зон у плитных оценок нет: весь точный съём — остаток
    assert all(v is None for v in balance.exact_volumes_mm3)
    assert balance.residual_mm3 == pytest.approx(balance.exact_removed_mm3, rel=0.001)
    assert len(balance.exact_volumes_mm3) == len(plan.features)
    # Припуск вокруг плиты открыт по осям: он достаётся главной операции
    assert balance.accessible_residual_mm3 == pytest.approx(
        balance.residual_mm3, rel=1e-6
    )
    assert balance.noise_residual_mm3 == 0.0


def test_volume_balance_residual_keeps_enclosed_material_for_review() -> None:
    """Остаток с прямым доступом по оси заготовки доступен главной операции.
    Замкнутая полость остаётся на проверку, щели меньше 1 мм³ — численный шум."""
    pytest.importorskip("manifold3d")
    from manifold3d import Manifold

    from app.domain.engine import volume_guard
    from app.domain.engine.surface_sweep import sweep_mesh

    size = (60.0, 40.0, 20.0)

    def accessible(part: Manifold, size=size):
        delta = Manifold.cube(size) - part
        return volume_guard._accessible_residual(
            delta,
            part,
            sweep_mesh=sweep_mesh,
        )

    body = Manifold.cube([50.0, 30.0, 10.0]).translate((5.0, 5.0, 5.0))
    void = Manifold.sphere(3.0).translate((30.0, 20.0, 10.0))
    # припуск вокруг бруска открыт сверху и снизу, полость внутри — закрыта
    shell, noise = accessible(body - void)
    assert shell == pytest.approx(48000.0 - 15000.0, rel=1e-6)
    assert noise == 0.0

    # деталь «Т»: материал под полкой доступен только снизу
    stem = Manifold.cube([20.0, 40.0, 18.0]).translate((20.0, 0.0, 0.0))
    arms = Manifold.cube([60.0, 40.0, 8.0]).translate((0.0, 0.0, 18.0))
    t_size = (60.0, 40.0, 30.0)
    freed, noise = accessible(stem + arms, t_size)
    assert freed == pytest.approx(60.0 * 40.0 * 30.0 - (stem + arms).volume(), rel=1e-6)
    assert noise == 0.0

    # заготовка повторяет деталь: осталась только замкнутая полость
    assert accessible(Manifold.cube(size) - void) == (0.0, 0.0)

    # щель меньше 1 мм³ снаружи заготовки — численный шум
    sliver = Manifold.cube([0.5, 0.5, 0.5]).translate((-1.0, -1.0, -1.0))
    shell, noise = volume_guard._accessible_residual(
        Manifold.cube(size) - (body - void) + sliver,
        body - void,
        sweep_mesh=sweep_mesh,
    )
    assert shell == pytest.approx(33000.0, rel=1e-6)
    assert noise == pytest.approx(0.125)


def test_volume_balance_skips_residual_access_for_display_and_step_faces() -> None:
    pytest.importorskip("manifold3d")
    np = pytest.importorskip("numpy")
    trimesh = pytest.importorskip("trimesh")
    from app.domain.engine import volume_guard

    triangles = box(200.0, 100.0, 40.0)
    verts = np.array([v for _, tv in triangles for v in tv], dtype=np.float64)
    faces = np.arange(len(verts), dtype=np.int64).reshape(-1, 3)
    mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
    plan = pp.analyze_triangles_and_build_route(
        triangles, v_net_mm3=mesh.volume, morphology=pp.MORPHOLOGY_MILLING
    )
    display = volume_guard.compute_volume_balance(
        triangles, plan, mesh_step_order=plan.features[0].step_order
    )
    assert display is not None and display.residual_mm3 > 0
    assert display.accessible_residual_mm3 == 0.0
    assert display.noise_residual_mm3 == 0.0


def test_rod_axis_off_z_helper() -> None:
    """Дискриминация ориентации по поперечной паре габаритов."""
    from app.domain.engine.volume_guard import rod_axis_off_z

    assert rod_axis_off_z((189.0, 36.25, 36.25)) is True  # лежит вдоль X
    assert rod_axis_off_z((36.25, 189.0, 36.25)) is True  # лежит вдоль Y
    assert rod_axis_off_z((36.25, 36.25, 189.0)) is False  # вал вдоль Z
    assert rod_axis_off_z((250.0, 250.0, 72.0)) is False  # колесо (X≈Y)
    assert rod_axis_off_z((200.0, 100.0, 40.0)) is False  # неопределимо
    assert rod_axis_off_z((0.0, 0.0, 0.0)) is False


def test_rotation_axis_by_extents_helper() -> None:
    """Ось вращения по поперечной паре — общий хелпер geometry."""
    from app.domain.engine.geometry import rotation_axis_by_extents

    assert rotation_axis_by_extents((189.0, 36.25, 36.25)) == "x"
    assert rotation_axis_by_extents((36.25, 189.0, 36.25)) == "y"
    assert rotation_axis_by_extents((36.25, 36.25, 189.0)) == "z"  # вал
    assert rotation_axis_by_extents((250.0, 250.0, 72.0)) == "z"  # колесо
    assert rotation_axis_by_extents((200.0, 100.0, 40.0)) == "z"  # неопределимо
    assert rotation_axis_by_extents((0.0, 0.0, 0.0)) == "z"


def test_lying_rod_stock_is_rod_not_disc() -> None:
    """Инцидент «вал внутри круга»: лежачий вал (ось X) получает
    заготовку-пруток — Ø из поперечной пары, длина вдоль оси, — а не диск
    Ø≈длине вала (радиальные бины от оси Z для лежачей детали бессмысленны)."""

    def rot(p):
        return (p[2], p[1], -p[0])  # 90° вокруг Y: ось ложится вдоль X

    triangles = cylinder_outer(20.0, 0.0, 304.0)
    triangles += disk(20.0, 0.0, -1.0)
    triangles += disk(20.0, 304.0, 1.0)
    lying = [(rot(n), (rot(a), rot(b), rot(c))) for n, (a, b, c) in triangles]
    plan = pp.analyze_triangles_and_build_route(
        lying, v_net_mm3=380_000.0, morphology=pp.MORPHOLOGY_TURNING
    )
    assert plan.part_family == pp.PART_FAMILY_ROD
    # Ø40 + 2 мм обдирка -> ряд ГОСТ Ø45; L = 304 + 4 рез + 2 торцовка
    assert plan.stock_diameter_mm == 45.0
    assert plan.stock_length_mm == 310.0
    assert plan.blank_volume_mm3 == pytest.approx(math.pi / 4 * 45.0**2 * 310.0)
    # Ориентация-инвариант: тот же вал вдоль Z даёт те же размеры заготовки
    standing = pp.analyze_triangles_and_build_route(
        triangles, v_net_mm3=380_000.0, morphology=pp.MORPHOLOGY_TURNING
    )
    assert standing.stock_diameter_mm == plan.stock_diameter_mm
    assert standing.stock_length_mm == plan.stock_length_mm


def test_recognition_rejects_lying_rod() -> None:
    """Детальный распознаватель (контракт оси Z) отклоняет лежачий вал:
    раньше interp-спектр по несортированным углам замыливал прямоугольные
    сечения ⟂ Z, и маршрут строил заготовку-диск (инцидент «вал в круге»)."""
    np = pytest.importorskip("numpy")
    trimesh = pytest.importorskip("trimesh")
    from app.domain.engine import route_geometry

    mesh = trimesh.creation.cylinder(radius=20.0, height=304.0, sections=64)
    mesh.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [0, 1, 0]))
    stl_bytes = trimesh.exchange.stl.export_stl(mesh)
    triangles = pp.parse_stl_triangles(stl_bytes)
    assert route_geometry.recognize_axial_geometry(triangles) is None
    # Тот же цилиндр стоя (ось Z) распознаётся/маршрутизируется как обычно
    standing = trimesh.creation.cylinder(radius=20.0, height=304.0, sections=64)
    plan = pp.analyze_triangles_and_build_route(
        pp.parse_stl_triangles(trimesh.exchange.stl.export_stl(standing)),
        v_net_mm3=380_000.0,
        morphology=pp.MORPHOLOGY_TURNING,
    )
    assert plan.stock_diameter_mm == 45.0


def test_volume_balance_rejects_lying_rod() -> None:
    """Delta Guard отклоняет тело вращения, лежащее осью не вдоль Z:
    план/зоны строятся вдоль Z, а булев цикл для лежащей детали раздувается
    суперлинейно (инцидент «червяк 087137.02.0189 вдоль X» — переходы росли
    0.01 c → 53 c и запрос превью замораживал API)."""
    pytest.importorskip("manifold3d")
    np = pytest.importorskip("numpy")
    trimesh = pytest.importorskip("trimesh")
    from app.domain.engine import volume_guard

    # Замкнутый вал Ø40×100 вдоль Z
    triangles = cylinder_outer(20.0, -50.0, 50.0)
    triangles += disk(20.0, -50.0, -1.0)
    triangles += disk(20.0, 50.0, 1.0)
    verts = np.array([v for _, tv in triangles for v in tv], dtype=np.float64)
    faces = np.arange(len(verts), dtype=np.int64).reshape(-1, 3)
    mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
    assert mesh.is_watertight

    plan = pp.analyze_triangles_and_build_route(
        triangles, v_net_mm3=mesh.volume, morphology=pp.MORPHOLOGY_TURNING
    )
    assert plan.part_family == pp.PART_FAMILY_ROD
    assert plan.stock_diameter_mm

    def rot(p):
        return (p[2], p[1], -p[0])  # 90° вокруг Y: ось ложится вдоль X

    lying = [(rot(n), (rot(a), rot(b), rot(c))) for n, (a, b, c) in triangles]
    started = time.monotonic()
    assert volume_guard.compute_volume_balance(lying, plan) is None
    assert time.monotonic() - started < 5.0  # отказ мгновенный, не булев grind


@pytest.mark.skipif(not REAL_WHEEL_STL.exists(), reason="нет Безымянный.stl")
def test_real_wheel_volume_balance() -> None:
    """Живой Delta Guard на реальном STL: баланс сходится с моделью."""
    pytest.importorskip("manifold3d")
    from app.domain.engine import volume_guard

    data = REAL_WHEEL_STL.read_bytes()
    triangles = pp.parse_stl_triangles(data)
    plan = pp.analyze_triangles_and_build_route(
        triangles,
        v_net_mm3=844_365.0,
        axial_cv=0.0132,
        morphology=pp.MORPHOLOGY_TURNING,
    )
    balance = volume_guard.compute_volume_balance(triangles, plan)
    assert balance is not None
    assert balance.exact_removed_mm3 == pytest.approx(plan.removed_volume_mm3, rel=0.02)
    covered = sum(v for v in balance.exact_volumes_mm3 if v is not None)
    assert covered + balance.residual_mm3 == pytest.approx(
        balance.exact_removed_mm3, rel=0.005
    )


def test_deep_stepped_blind_bore_single_setup() -> None:
    """Глухая ступенчатая расточка СВЕРХУ через Z_mid: глубокая ступень
    доступна через верхнюю (проход пустотой Ø42) — один установ, без
    переворота. Деление по Z_mid отправляло бы её в Установ 2, куда
    резец физически не попадает (снизу сплошной металл)."""
    triangles = (
        cylinder_outer(20.0, 0.0, 80.0)
        + disk(20.0, 0.0, -1.0)
        + disk(20.0, 80.0, 1.0)
        + cylinder_bore(21.0, 50.0, 80.0)  # Ø42 цековка с верхнего торца
        + cylinder_bore(14.0, 20.0, 50.0)  # Ø28 глубже, та же сторона входа
        + disk(21.0, 50.0, -1.0)
        + disk(14.0, 20.0, -1.0)
    )
    plan = pp.analyze_triangles_and_build_route(
        triangles, v_net_mm3=90_000.0, morphology=pp.MORPHOLOGY_TURNING
    )
    assert plan.needs_reposition is False
    inner = [
        f for f in plan.features if f.operation_code in (pp.OP_DRILLING, pp.OP_BORING)
    ]
    assert inner, "глухие расточки не распознаны"
    assert {f.setup_number for f in inner} == {1}
    deep = [f for f in inner if round(f.diameter_mm) == 28]
    assert deep, "глубокая ступень Ø28 потеряна"
    assert deep[0].z_end_mm <= 51.0  # зона ступени, не вся деталь


def test_bottom_blind_bore_requires_reposition() -> None:
    """Односторонняя НИЖНЯЯ глухая расточка: наружка монотонна, но
    полость открыта только с нижнего торца — резцу сверху не добраться,
    переворот обязателен, внутренние переходы уходят в Установ 2
    (раньше {2} ⊉ {1,2} ошибочно оставляло их в Установе 1)."""
    triangles = (
        cylinder_outer(20.0, 0.0, 80.0)
        + disk(20.0, 0.0, -1.0)
        + disk(20.0, 80.0, 1.0)
        + cylinder_bore(15.0, 0.0, 25.0)  # Ø30 глухая с нижнего торца
        + disk(15.0, 25.0, 1.0)  # дно полости (металл выше)
    )
    plan = pp.analyze_triangles_and_build_route(
        triangles, v_net_mm3=80_000.0, morphology=pp.MORPHOLOGY_TURNING
    )
    assert plan.needs_reposition is True
    inner = [
        f for f in plan.features if f.operation_code in (pp.OP_DRILLING, pp.OP_BORING)
    ]
    assert inner, "нижняя глухая не распознана"
    assert {f.setup_number for f in inner} == {2}
    # Наружные токарные (черновые + чистовые по группам Ø; внутренняя
    # доводка помечена inner_diameter_mm) — только Установ 1
    outer = [
        f
        for f in plan.features
        if f.operation_code in (pp.OP_TURNING_ROUGH, pp.OP_TURNING_FINISH)
        and not f.inner_diameter_mm
    ]
    assert outer and {f.setup_number for f in outer} == {1}


def test_pre_drill_does_not_duplicate_axial_drilling() -> None:
    """Предсверление под расточку консолидируется с осевым сверлением
    того же Ø в установе (GROUP BY setup/op/Ø — анти-«зебра»). Обе
    полости нижние (сторона 2): консолидация внутри одного установа."""
    triangles = (
        cylinder_outer(20.0, 0.0, 60.0)
        + disk(20.0, 0.0, -1.0)
        + disk(20.0, 60.0, 1.0)
        + cylinder_bore(15.0, 0.0, 12.0)  # Ø30 глухая с нижнего торца
        + disk(15.0, 12.0, 1.0)
        + cylinder_bore(17.5, 20.0, 34.0)  # Ø35 глухая (предсверление Ø30 + расточка)
        + disk(17.5, 34.0, -1.0)
    )
    plan = pp.analyze_triangles_and_build_route(
        triangles, v_net_mm3=80_000.0, morphology=pp.MORPHOLOGY_TURNING
    )
    keys = [
        (f.setup_number, f.operation_code, round(f.diameter_mm))
        for f in plan.features
        if f.operation_code in (pp.OP_DRILLING, pp.OP_BORING)
    ]
    assert len(keys) == len(set(keys))
    drills30 = [
        f
        for f in plan.features
        if f.operation_code == pp.OP_DRILLING and round(f.diameter_mm) == 30
    ]
    assert len(drills30) == 1  # осевое + предсверление слиты в одну строку
    assert drills30[0].length_mm == pytest.approx(12.0 + 14.0, abs=2.0)


@pytest.mark.skipif(not REAL_WHEEL_STL.exists(), reason="нет Безымянный.stl")
def test_real_wheel_stl_route() -> None:
    """Живой смоук на реальном STL из «Итогов по расчету операций»:
    структура маршрута вместо «зебры» из 13 расточек."""
    data = REAL_WHEEL_STL.read_bytes()
    plan = pp.analyze_stl_and_build_route(
        data,
        v_net_mm3=844_365.0,
        axial_cv=0.0132,
        morphology=pp.MORPHOLOGY_TURNING,  # как /scad/upload (detect_morphology)
    )
    assert plan.part_family == pp.PART_FAMILY_ROD
    # Габарит max Ø228.8 (обод с ушками) + 4 мм -> ГОСТ Ø250; L = 66+6
    assert plan.stock_diameter_mm == 250.0
    assert plan.stock_length_mm == 72.0
    assert plan.needs_reposition is True
    assert "reposition" in plan.recommended_aux_codes
    # 20 строк: было 26 с «зеброй»; рост против 16 — по-группные чистовые
    # (шейка своим Ø) + доводка внутренних поверхностей установа
    assert len(plan.features) <= 22

    # Анти-зебра: внутри установа один Ø — один переход
    keys = [
        (f.setup_number, f.operation_code, round(f.diameter_mm)) for f in plan.features
    ]
    assert len(keys) == len(set(keys))

    # Черновое точение по убыванию Ø; ступица Ø88 — только на вылете
    rough = [f for f in plan.features if f.operation_code == pp.OP_TURNING_ROUGH]
    for setup_no in (1, 2):
        passes = [f for f in rough if f.setup_number == setup_no]
        diameters = [round(f.diameter_mm) for f in passes]
        assert diameters == sorted(diameters, reverse=True)
        hub = [f for f in passes if round(f.diameter_mm) == 88]
        assert hub and all(abs(f.z_start_mm) >= 19.0 for f in hub)

    # Сквозная расточка Ø55 — Установ 1 (кольцо от корпусного сверла Ø50);
    # глубокие торцевые выточки Ø202 — канавочная выборка кольцом от ступицы
    boring = [f for f in plan.features if f.operation_code == pp.OP_BORING]
    through = [f for f in boring if round(f.diameter_mm) == 55]
    assert len(through) == 1 and through[0].setup_number == 1
    grooves = [f for f in plan.features if f.operation_code == pp.OP_FACE_GROOVING]
    assert grooves, "торцевые канавочные выточки не распознаны"
    for g in grooves:
        assert "канавочная" in g.title
        assert g.volume_mm3 == pytest.approx(
            math.pi / 4.0 * (g.diameter_mm**2 - g.inner_diameter_mm**2) * g.length_mm,
            rel=0.03,
        )
    # Внутренние глухие элементы разнесены по сторонам Z_mid
    internal = boring + grooves
    assert {f.setup_number for f in internal} == {1, 2}

    # Двойной счёт устранён: сумма переходов <= полного съёма
    total = sum(f.volume_mm3 for f in plan.features)
    assert total < plan.removed_volume_mm3

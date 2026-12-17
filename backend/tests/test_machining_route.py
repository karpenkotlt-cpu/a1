import base64
import hashlib
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event

import numpy as np
import pytest
import trimesh
from manifold3d import CrossSection, FillRule, Manifold
from shapely.geometry import LineString, Polygon, box

from app.api.v1.scad import _suggest_route
from app.domain.dto.recognition import RecognitionSource
from app.domain.dto.route import GearDeclaration, ProcessCapability, RouteDeclarations
from app.domain.engine import process_planner
from app.domain.engine.axial_route import gear_from_scad, gear_module_estimate
from app.domain.engine.prismatic_surfaces import (
    FACE_MILLING,
    _connected_face_groups,
    _plane_profiles,
    _projected_outline,
)
from app.domain.engine.process_planner import (
    PART_FAMILY_PLATE,
    CutFrame,
    OperationRequirements,
    ProcessPlanResult,
    ProfileCut,
    RadialCut,
    RecognizedFeature,
    parse_stl_triangles,
)
from app.domain.engine.route_geometry import _Mesh
from app.domain.engine.route_resources import (
    CenterCapability,
    assess_operation,
    check_shared_setup,
)
from app.domain.engine.volume_guard import (
    CutMesh,
    VolumeBalance,
    compute_volume_balance,
)
from app.services import mesh_route
from app.services.mesh_route import analyze_prismatic, route_cut_mesh, route_to_dto
from app.services.model_pipeline import _measure_stl_bytes

WHEEL_STL = Path(__file__).resolve().parents[2] / "Безымянный.stl"


@pytest.mark.skipif(
    not WHEEL_STL.is_file(), reason="Local reference wheel STL is absent"
)
def test_wheel_route_uses_real_operations_and_independent_cut_zones() -> None:
    stl = WHEEL_STL.read_bytes()
    route = _suggest_route(
        stl,
        _measure_stl_bytes(stl),
        declarations=RouteDeclarations(
            gear=GearDeclaration(
                teeth=110, module_mm=2, helix_deg=11.8831, pressure_angle_deg=20
            ),
            bore_tolerance="H7",
            keyway_tolerance="Js9",
        ),
    )
    assert route is not None
    assert route.gear is not None
    assert route.gear.teeth == 110
    assert route.gear.width_mm == 45
    assert route.gear.source == "manual"
    assert route.mesh_face_count == (len(stl) - 84) // 50
    assert route.stock_diameter_mm == 250
    assert route.stock_length_mm == 72
    steps = {step.feature_id: step for step in route.features}
    assert all(step.operation_code != "milling" for step in steps.values())
    assert all(step.diameter_mm != 65.4 for step in steps.values())
    holes = steps["drill-pattern-1"]
    assert (holes.hole_count, holes.diameter_mm, holes.length_mm) == (4, 29, 11)
    assert holes.face_ranges
    assert holes.requirements and holes.requirements.reach_mm > holes.length_mm
    centers = set()
    for zone in holes.cut_zones:
        assert isinstance(zone, RadialCut)
        centers.add((round(zone.x_mm, 1), round(zone.y_mm, 1)))
    assert centers == {(-72.5, 0.0), (72.5, 0.0), (0.0, -72.5), (0.0, 72.5)}
    assert holes.volume_mm3 / 1000 == pytest.approx(29.06, abs=0.07)
    assert steps["bore-finish"].diameter_mm == 55
    assert "H7" in steps["bore-finish"].title
    assert "Js9" in steps["keyway"].title
    assert steps["keyway"].face_ranges
    assert steps["gear"].face_ranges
    assert steps["saw"].show_cut_zone
    assert steps["face-a"].show_cut_zone
    assert steps["recess-a"].face_ranges
    assert steps["recess-b"].face_ranges
    for step in steps.values():
        assert all(steps[dep].step_order < step.step_order for dep in step.depends_on)
    assert route.chip_volume_balance is not None
    balance = route.chip_volume_balance
    assert balance.residual_mm3 > 0
    assert balance.residual_z_range_mm is not None
    assert sum(step.exact_volume_mm3 or 0 for step in steps.values()) + (
        balance.residual_mm3
    ) == pytest.approx(balance.exact_removed_mm3, abs=2)


def test_gear_declaration_reads_scad_without_evaluating_it() -> None:
    source = "z=110;\nm_n=2.0;\nbeta=11+52/60+59/3600;\nalpha_n=20;"
    gear = gear_from_scad(source)
    assert gear is not None
    assert gear.teeth == 110
    assert gear.helix_deg == pytest.approx(11.8830556)
    assert gear_from_scad(source.replace("11+52/60+59/3600", "angle()")) is None


def test_gear_module_estimate_snaps_to_standard_series() -> None:
    # z=20, m=2, β=0: d_a=44, d_f=35 → оценка ровно 2,0 без замечаний
    standard = gear_module_estimate(20, 22.0, 17.5, 0.0)
    assert standard.module_mm == 2.0
    assert standard.notes == ()
    # Оценка 2,1 не попадает в стандартный ряд — принимается расчётный модуль
    unusual = gear_module_estimate(20, 23.1, 18.6, 0.0)
    assert unusual.module_mm == 2.1
    assert any("вне стандартного ряда" in note for note in unusual.notes)
    # Высота зуба 3,1 вместо 2,25·m=4,5 — признак коррекции зацепления
    shifted = gear_module_estimate(110, 114.1, 111.0, 11.8831)
    assert shifted.module_mm == 2.0
    assert any("Высота зуба" in note for note in shifted.notes)


@pytest.mark.skipif(
    not WHEEL_STL.is_file(), reason="Local reference wheel STL is absent"
)
def test_wheel_without_declaration_estimates_module_from_mesh() -> None:
    stl = WHEEL_STL.read_bytes()
    route = _suggest_route(stl, _measure_stl_bytes(stl))
    assert route is not None
    assert route.gear is not None
    gear = route.gear
    assert gear.source == "mesh"
    assert gear.module_mm == 2.0
    assert gear.pressure_angle_deg == 20.0
    assert any("оценён по диаметру вершин" in note for note in route.diagnostics)
    step = next(step for step in route.features if step.feature_id == "gear")
    assert step.requirements is not None
    assert step.requirements.gear_module_mm == 2.0
    assert step.requirements.gear_pressure_angle_deg == 20.0


@pytest.mark.skipif(
    not WHEEL_STL.is_file(), reason="Local reference wheel STL is absent"
)
def test_wheel_default_pressure_angle_follows_nsi_value() -> None:
    stl = WHEEL_STL.read_bytes()
    route = _suggest_route(
        stl,
        _measure_stl_bytes(stl),
        default_pressure_angle_deg=14.5,
    )
    assert route is not None and route.gear is not None
    assert route.gear.pressure_angle_deg == 14.5
    assert any("14,5°" in note for note in route.diagnostics)


def test_preview_openings_and_cut_mesh_share_the_measured_geometry() -> None:
    plate = Manifold.cube([80, 52, 16])
    profile = LineString([(10, 36), (30, 36)]).buffer(4)
    pocket = Manifold.extrude(
        CrossSection([list(profile.exterior.coords)[:-1]], FillRule.EvenOdd), 6
    )
    blind = Manifold.cylinder(4, 3, circular_segments=48).translate((56, 32, 13))
    conical = Manifold.cylinder(5, 2, circular_segments=48).translate((66, 39, 12))
    conical += Manifold.cylinder(1, 0, 2, circular_segments=48).translate((66, 39, 11))
    for x in (20, 52):
        plate -= Manifold.cylinder(18, 3, circular_segments=48).translate((x, 12, -1))
    model = (plate - pocket.translate((0, 0, 11)) - blind - conical).to_mesh()
    stl = trimesh.exchange.stl.export_stl(
        trimesh.Trimesh(
            vertices=model.vert_properties[:, :3], faces=model.tri_verts, process=False
        )
    )
    route = _suggest_route(stl, _measure_stl_bytes(stl))
    assert route is not None
    assert route.mesh_sha256 == hashlib.sha256(stl).hexdigest()
    assert route.cut_ref is not None
    openings = [
        step for step in route.features if step.feature_id and step.method_review
    ]
    (drill,) = [step for step in openings if "Сквозное отверстие" in step.title]
    blind_steps = [step for step in openings if "Глухое отверстие" in step.title]
    (slot,) = [step for step in openings if step.title.startswith("Паз ")]
    assert drill.hole_count == 2 and len(drill.cut_zones) == 2
    assert sorted(step.length_mm for step in blind_steps) == pytest.approx([3, 5])
    assert all(
        sum(end - start for start, end in step.face_ranges) > 48 * 2
        for step in blind_steps
    )
    (zone,) = slot.cut_zones
    assert isinstance(zone, ProfileCut)
    assert (zone.width_mm, zone.length_mm, slot.length_mm) == pytest.approx((8, 28, 5))
    assert slot.exact_volume_mm3 == pytest.approx(profile.area * 5, abs=0.2)
    cut = route_cut_mesh(route.cut_ref, slot.step_order)
    assert cut is not None
    assert cut.volume_mm3 == slot.exact_volume_mm3
    assert len(base64.b64decode(cut.vertices)) % 12 == 0
    assert len(base64.b64decode(cut.triangles)) % 12 == 0


@pytest.mark.parametrize("rotation", [(0, 0, 0), (0, 90, 0), (23, 31, 17)])
def test_external_shaft_slots_keep_separate_surfaces_after_rotation(
    rotation: tuple[float, float, float],
) -> None:
    def cutter(z0: float, z1: float, width: float, floor: float) -> Manifold:
        shape = LineString([(z0, 0), (z1, 0)]).buffer(width / 2)
        section = CrossSection([list(shape.exterior.coords)[:-1]], FillRule.EvenOdd)
        return Manifold.extrude(section, 12).transform(
            ((0, 0, 1, floor), (0, -1, 0, 0), (1, 0, 0, 0))
        )

    shaft = Manifold.cylinder(95, 18, circular_segments=80)
    closed = cutter(11.5, 28.5, 7, 15)
    opened = cutter(76, 105, 8, 13.5)
    part = (shaft - closed - opened - opened.rotate((0, 0, 180))).rotate(rotation)
    mesh = part.to_mesh()
    stl = trimesh.exchange.stl.export_stl(
        trimesh.Trimesh(
            vertices=mesh.vert_properties[:, :3], faces=mesh.tri_verts, process=False
        )
    )
    route = _suggest_route(stl, _measure_stl_bytes(stl))
    assert route is not None
    slots = [
        step
        for step in route.features
        if (step.feature_id or "").startswith("surface-recess-")
    ]
    assert len(slots) == 3
    selected_faces: set[int] = set()
    dimensions = []
    for step in slots:
        (zone,) = step.cut_zones
        assert isinstance(zone, ProfileCut) and zone.frame is not None
        faces = {face for start, end in step.face_ranges for face in range(start, end)}
        assert faces and selected_faces.isdisjoint(faces)
        selected_faces.update(faces)
        dimensions.append((zone.width_mm, zone.length_mm, zone.z_max_mm))
    for actual, expected in zip(
        sorted(dimensions, key=lambda dimensions: dimensions[0]),
        [(7, 24, 3), (8, 23, 4.5), (8, 23, 4.5)],
        strict=True,
    ):
        assert actual == pytest.approx(expected, abs=0.05)
    assert all(step.operation_code == "keyway" for step in slots)
    opened_steps = [step for step in slots if "с выходом на торец" in step.title]
    assert len(opened_steps) == 2
    first, second = [step.azimuth_deg for step in opened_steps]
    assert first is not None and second is not None
    assert abs(first - second) == pytest.approx(180, abs=0.1)


@pytest.mark.parametrize("roll", [0, 27])
def test_transverse_window_is_separate_from_true_axial_bore(roll: float) -> None:
    profile = box(63.2, -4.8, 108.8, 4.8).buffer(3.2)
    window = Manifold.extrude(
        CrossSection([list(profile.exterior.coords)[:-1]], FillRule.EvenOdd), 60
    ).transform(((0, 1, 0, 0), (0, 0, 1, -30), (1, 0, 0, 0)))
    shaft = Manifold.cylinder(355, 25, circular_segments=80)
    bore = Manifold.cylinder(21, 5, circular_segments=64).translate((0, 0, -1))
    mesh = (shaft - bore - window.rotate((0, 0, roll))).to_mesh()
    stl = trimesh.exchange.stl.export_stl(
        trimesh.Trimesh(
            vertices=mesh.vert_properties[:, :3], faces=mesh.tri_verts, process=False
        )
    )
    route = _suggest_route(stl, _measure_stl_bytes(stl))
    assert route is not None
    (step,) = [item for item in route.features if item.through]
    assert step.title.startswith("Фрезерование сквозного окна")
    (zone,) = step.cut_zones
    assert isinstance(zone, ProfileCut) and zone.frame is not None
    assert (zone.length_mm, zone.width_mm) == pytest.approx((52, 16), abs=0.05)
    assert zone.frame.normal[2] == pytest.approx(0, abs=0.01)
    assert (step.z_start_mm, step.z_end_mm) == pytest.approx((60, 112), abs=0.05)
    assert step.face_ranges

    drilling = [item for item in route.features if item.operation_code == "drilling"]
    assert len(drilling) == 1
    assert (drilling[0].diameter_mm, drilling[0].length_mm) == pytest.approx((10, 20))
    assert drilling[0].face_ranges
    assert all(
        item.z_end_mm < step.z_start_mm
        for item in route.features
        if item.operation_code in {"drilling", "boring"}
    )


@pytest.mark.parametrize(
    ("roll", "connected", "collar"),
    [(0, True, False), (27, True, False), (0, False, False), (0, True, True)],
)
def test_transverse_windows_verify_connection_and_own_walls(
    roll: float,
    connected: bool,
    collar: bool,
) -> None:
    main_profile = box(63.2, -4.8, 108.8, 4.8).buffer(3.2)
    side_profile = box(63, -6, 109, 6).buffer(2)
    main = Manifold.extrude(
        CrossSection([list(main_profile.exterior.coords)[:-1]], FillRule.EvenOdd), 60
    ).transform(((0, 1, 0, 0), (0, 0, 1, -30), (1, 0, 0, 0)))
    inner_limit = 0 if connected else 13
    side = Manifold.extrude(
        CrossSection([list(side_profile.exterior.coords)[:-1]], FillRule.EvenOdd), 32
    ).transform(((0, 0, 1, inner_limit), (0, -1, 0, 0), (1, 0, 0, 0)))
    shaft = Manifold.cylinder(355, 25, circular_segments=80)
    if collar:
        shaft += Manifold.cylinder(25, 52, circular_segments=96).translate((0, 0, 215))
    model = (shaft - main - side).rotate((0, 0, roll)).to_mesh()
    stl = trimesh.exchange.stl.export_stl(
        trimesh.Trimesh(
            vertices=model.vert_properties[:, :3], faces=model.tri_verts, process=False
        )
    )
    route = _suggest_route(stl, _measure_stl_bytes(stl))
    assert route is not None
    (window,) = [item for item in route.features if item.through]
    branches = [item for item in route.features if item.opens_into_passage]
    assert len(branches) == int(connected)
    assert all(
        not (item.feature_id or "").startswith("unassigned-") for item in route.features
    )
    if not connected:
        (pocket,) = [
            item for item in route.features if item.method_review and not item.through
        ]
        assert pocket.face_ranges and not pocket.opens_into_passage
        return

    (branch,) = branches
    (zone,) = branch.cut_zones
    assert isinstance(zone, ProfileCut) and zone.frame is not None
    assert (zone.length_mm, zone.width_mm) == pytest.approx((50, 16), abs=0.05)
    assert window.step_order < branch.step_order
    first_faces = {face for lo, hi in window.face_ranges for face in range(lo, hi)}
    second_faces = {face for lo, hi in branch.face_ranges for face in range(lo, hi)}
    assert first_faces and second_faces and first_faces.isdisjoint(second_faces)
    assert window.exact_volume_mm3 and branch.exact_volume_mm3
    balance = route.chip_volume_balance
    assert balance is not None
    allocated = sum(item.exact_volume_mm3 or 0 for item in route.features)
    assert allocated + balance.residual_mm3 == pytest.approx(
        balance.exact_removed_mm3, abs=1
    )


def test_oblique_plate_pocket_uses_its_own_plane() -> None:
    profile = LineString([(13, 19), (36, 19)]).buffer(4)
    pocket = Manifold.extrude(
        CrossSection([list(profile.exterior.coords)[:-1]], FillRule.EvenOdd), 7
    )
    rotated = (Manifold.cube([54, 35, 18]) - pocket.translate((0, 0, 13))).rotate(
        (32, 19, 26)
    )
    mesh = rotated.to_mesh()
    stl = trimesh.exchange.stl.export_stl(
        trimesh.Trimesh(
            vertices=mesh.vert_properties[:, :3], faces=mesh.tri_verts, process=False
        )
    )
    route = _suggest_route(stl, _measure_stl_bytes(stl))
    assert route is not None
    (step,) = [
        item
        for item in route.features
        if (item.feature_id or "").startswith("surface-recess-")
    ]
    assert step.title.startswith("Паз со скруглёнными концами")
    (zone,) = step.cut_zones
    assert isinstance(zone, ProfileCut) and zone.frame is not None
    assert (zone.length_mm, zone.width_mm, zone.z_max_mm) == pytest.approx(
        (31, 8, 5), abs=0.03
    )
    assert step.face_ranges


@pytest.mark.parametrize("rotation", [(0, 0, 0), (26, 31, 17)])
def test_prismatic_route_recognizes_side_hole_and_counterbore(
    rotation: tuple[float, float, float],
) -> None:
    block = Manifold.cube([80, 55, 30])
    hole = Manifold.cylinder(32, 4, circular_segments=64).translate((22, 14, -1))
    counterbore = Manifold.cylinder(4, 8, circular_segments=64).translate((22, 14, 27))
    side = (
        Manifold.cylinder(57, 5, circular_segments=64)
        .rotate((-90, 0, 0))
        .translate((60, -1, 15))
    )
    shape = (block - hole - side - counterbore).rotate(rotation).to_mesh()
    stl = trimesh.exchange.stl.export_stl(
        trimesh.Trimesh(
            vertices=shape.vert_properties[:, :3], faces=shape.tri_verts, process=False
        )
    )
    route = _suggest_route(stl, _measure_stl_bytes(stl))
    assert route is not None
    holes = [step for step in route.features if step.operation_code == "drilling"]
    assert sorted(step.diameter_mm for step in holes) == pytest.approx([8, 10])
    (step,) = [step for step in route.features if step.operation_code == "counterbore"]
    assert (step.diameter_mm, step.length_mm) == pytest.approx((16, 3), abs=0.01)
    assert len({step.setup_number for step in holes}) == 2
    assert route.chip_volume_balance is not None
    assert sum(step.volume_mm3 for step in route.features) == pytest.approx(
        route.chip_volume_balance.exact_removed_mm3, abs=0.3
    )


@pytest.fixture
def cut_cache_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[ProcessPlanResult, VolumeBalance]:
    monkeypatch.setattr(mesh_route, "_cut_sources", OrderedDict())
    monkeypatch.setattr(mesh_route, "_cut_meshes", OrderedDict())
    monkeypatch.setattr(mesh_route, "_cut_builds", {})
    first = RecognizedFeature(10, 1, "milling", "Первый переход", 0, 1, 0, 1, 1)
    plan = ProcessPlanResult(
        PART_FAMILY_PLATE, False, (), features=(first, replace(first, step_order=20))
    )
    return plan, VolumeBalance(2, 2, 0, 0, (1, 1), 2)


def test_cut_mesh_retries_missing_geometry_and_expires_with_its_source(
    cut_cache_plan: tuple[ProcessPlanResult, VolumeBalance],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan, balance = cut_cache_plan
    stl = b"model-a"
    monkeypatch.setattr(mesh_route, "_CUT_SOURCE_LIMIT_BYTES", len(stl))
    monkeypatch.setattr(mesh_route, "_CUT_MESH_LIMIT_BYTES", 8)
    calls = []

    def build(
        source: mesh_route.CutSource, feature: RecognizedFeature
    ) -> CutMesh | None:
        calls.append((source.stl, feature.step_order))
        if len(calls) == 1:
            return None
        return CutMesh("AAAA", "AAAA", float(feature.step_order))

    monkeypatch.setattr(mesh_route, "_build_cut_mesh", build)
    ref = mesh_route.register_cut_source(stl, plan, None, balance)
    assert ref is not None
    assert route_cut_mesh(ref, 30) is None
    assert route_cut_mesh(ref, 10) is None
    first = route_cut_mesh(ref, 10)
    assert first is not None
    assert mesh_route.register_cut_source(stl, plan, None, balance) == ref
    assert route_cut_mesh(ref, 10) is first
    assert calls == [(stl, 10), (stl, 10)]

    second = route_cut_mesh(ref, 20)
    assert second is not None and second != first
    assert (ref, 10) not in mesh_route._cut_meshes
    assert route_cut_mesh(ref, 10) == first
    assert calls == [(stl, 10), (stl, 10), (stl, 20), (stl, 10)]

    newer = mesh_route.register_cut_source(b"model-b", plan, None, balance)
    assert newer is not None and newer != ref
    assert not mesh_route._cut_meshes
    with pytest.raises(KeyError, match=ref):
        route_cut_mesh(ref, 10)


def test_concurrent_cut_requests_share_one_mesh_build(
    cut_cache_plan: tuple[ProcessPlanResult, VolumeBalance],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = Event()
    waiting = Event()
    release = Event()
    calls = []
    mesh = CutMesh("AAAA", "AAAA", 1)

    class ObservedBuild(Future[CutMesh | None]):
        def result(self, timeout: float | None = None) -> CutMesh | None:
            waiting.set()
            return super().result(timeout)

    def build(source: mesh_route.CutSource, feature: RecognizedFeature) -> CutMesh:
        calls.append(feature.step_order)
        started.set()
        assert release.wait(5)
        return mesh

    monkeypatch.setattr(mesh_route, "Future", ObservedBuild)
    monkeypatch.setattr(mesh_route, "_build_cut_mesh", build)
    plan, balance = cut_cache_plan
    ref = mesh_route.register_cut_source(b"model", plan, None, balance)
    assert ref is not None
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(route_cut_mesh, ref, 10)
        try:
            assert started.wait(5)
            second = pool.submit(route_cut_mesh, ref, 10)
            assert waiting.wait(5)
        finally:
            release.set()
        assert first.result(timeout=5) is mesh
        assert second.result(timeout=5) is mesh
    assert calls == [10]


def test_exterior_milling_uses_separate_faces_and_stock_removals() -> None:
    blank = Manifold.cube([100, 70, 20])
    notch = Manifold.cube([42, 24, 24]).translate((60, 16, -2))
    body = (blank - notch).to_mesh()
    stl = trimesh.exchange.stl.export_stl(
        trimesh.Trimesh(body.vert_properties[:, :3], body.tri_verts, process=False)
    )
    route = _suggest_route(stl, _measure_stl_bytes(stl))
    assert route is not None and route.cut_ref
    faces = [step for step in route.features if step.operation_code == "face_milling"]
    assert len({step.setup_number for step in faces}) == 2
    (outline,) = [
        step for step in route.features if step.operation_code == "profile_milling"
    ]
    (opening,) = [
        step for step in route.features if step.operation_code == "open_milling"
    ]
    used_faces = set()
    for step in (*faces, outline, opening):
        current = {i for start, end in step.face_ranges for i in range(start, end)}
        assert current and used_faces.isdisjoint(current)
        used_faces.update(current)
        cut = route_cut_mesh(route.cut_ref, step.step_order)
        assert cut is not None and cut.volume_mm3 == step.exact_volume_mm3
    assert opening.exact_volume_mm3 == pytest.approx(40 * 24 * 26, abs=0.3)
    assert route.chip_volume_balance is not None
    assert route.chip_volume_balance.residual_mm3 == 0


def test_outline_reused_when_stock_changes_and_rebuilt_for_changed_projection() -> None:
    original = Manifold.cube((19, 13, 7))
    changed = Manifold.cube((20, 13, 7))

    def stl_bytes(shape: Manifold) -> bytes:
        mesh = shape.to_mesh()
        return trimesh.exchange.stl.export_stl(
            trimesh.Trimesh(mesh.vert_properties[:, :3], mesh.tri_verts, process=False)
        )

    model = stl_bytes(original)
    measurements = _measure_stl_bytes(model)
    first_stock = (24.0, 18.0, 11.0)
    second_stock = (26.0, 18.0, 11.0)
    before = _projected_outline.cache_info()
    first = analyze_prismatic(model, measurements, first_stock)
    second = analyze_prismatic(model, measurements, second_stock)
    reused = _projected_outline.cache_info()
    assert reused.misses == before.misses + 1
    assert reused.hits == before.hits + 1
    assert first and first.balance and second and second.balance
    assert first.balance.exact_removed_mm3 == pytest.approx(24 * 18 * 11 - 19 * 13 * 7)
    assert second.balance.exact_removed_mm3 == pytest.approx(26 * 18 * 11 - 19 * 13 * 7)

    other_model = stl_bytes(changed)
    other = analyze_prismatic(
        other_model, _measure_stl_bytes(other_model), second_stock
    )
    assert _projected_outline.cache_info().misses == reused.misses + 1
    assert other and other.balance
    assert other.balance.exact_removed_mm3 == pytest.approx(26 * 18 * 11 - 20 * 13 * 7)


@pytest.mark.parametrize("with_bridge", [False, True])
def test_facing_profile_only_keeps_shadows_over_an_opening(with_bridge: bool) -> None:
    opening = Manifold.cube((4, 4, 3)).translate((3, 3, -1))
    plate = Manifold.cube((10, 10, 1)) - opening
    outside = Manifold.cube((1, 1, 1)).translate((0.5, 0.5, 2))
    shape = plate + outside
    expected = box(0, 0, 10, 10)
    if with_bridge:
        shape += Manifold.cube((6, 2, 1)).translate((2, 4, 2))
        expected = expected.difference(box(3, 4, 7, 6))
    body = shape.to_mesh()
    stl = trimesh.exchange.stl.export_stl(
        trimesh.Trimesh(body.vert_properties[:, :3], body.tri_verts, process=False)
    )
    mesh = _Mesh(parse_stl_triangles(stl))
    upper_plate = np.flatnonzero(
        (mesh.normals[:, 2] > 0.99) & (mesh.centers[:, 2] == 1)
    )
    (profile,) = _plane_profiles(
        mesh, upper_plate, np.array([0.0, 0.0, 1.0]), (10, 10, 4)
    )

    assert Polygon(profile.profile_xy, profile.holes_xy).equals(expected)


def test_surface_groups_keep_the_previous_order_and_isolated_faces() -> None:
    faces = np.array([1, 7, 9, 17, 25, 33, 41, 49, 65])
    edges = np.array([(25, 1), (41, 33), (1, 17), (25, 9), (33, 49), (9, 17), (25, 1)])
    expected = trimesh.graph.connected_components(edges, nodes=faces, engine="networkx")

    assert _connected_face_groups(edges, faces) == expected
    assert _connected_face_groups(np.empty((0, 2), dtype=int), faces) == [
        [face] for face in faces
    ]


def test_review_cut_contains_selectable_residual_regions() -> None:
    blank = Manifold.cube([20, 20, 20])
    large = Manifold.cube([4, 4, 4]).translate((2, 2, 2))
    small = Manifold.cube([3, 3, 3]).translate((10, 10, 10))
    fragment = Manifold.cube([0.5, 0.5, 0.5]).translate((17, 17, 17))
    body = (blank - large - small - fragment).to_mesh()
    stl = trimesh.exchange.stl.export_stl(
        trimesh.Trimesh(body.vert_properties[:, :3], body.tri_verts, process=False)
    )
    triangles = parse_stl_triangles(stl)
    plan = ProcessPlanResult(
        PART_FAMILY_PLATE,
        False,
        (),
        features=(RecognizedFeature(90, 0, "review", "Review", 0, 20, 0, 20, 91.125),),
        stock_box_mm=(20, 20, 20),
        removed_volume_mm3=91.125,
        residual_step_order=90,
        mesh_face_count=len(triangles),
    )
    balance = compute_volume_balance(triangles, plan)
    assert balance is not None
    assert balance.residual_mm3 == 91.1
    assert balance.selected_mesh is None
    route = route_to_dto(plan, balance, stl=stl)
    assert route.cut_ref is not None
    cut = route_cut_mesh(route.cut_ref, 90)
    assert cut is not None
    assert cut.volume_mm3 == balance.residual_mm3
    assert cut.small_component_count == 1
    assert cut.small_component_volume_mm3 == 0.125
    assert [region.volume_mm3 for region in cut.regions] == [64, 27]
    assert [region.bounds_mm for region in cut.regions] == [
        ((2, 2, 2), (6, 6, 6)),
        ((10, 10, 10), (13, 13, 13)),
    ]
    vertices = np.frombuffer(base64.b64decode(cut.vertices), dtype="<f4").reshape(-1, 3)
    indices = np.frombuffer(base64.b64decode(cut.triangles), dtype="<u4").reshape(-1, 3)
    previous_end = 0
    for region in cut.regions:
        start, end = region.triangle_range
        assert start == previous_end and start < end <= len(indices)
        region_mesh = trimesh.Trimesh(vertices, indices[start:end], process=False)
        assert region_mesh.volume == pytest.approx(region.volume_mm3)
        previous_end = end
    assert previous_end < len(indices)
    assert all(region.step_face_ids is None for region in cut.regions)

    mesh_hash = hashlib.sha256(stl).hexdigest()
    step_source = RecognitionSource(
        format="step",
        revision_sha256="1" * 64,
        mesh_sha256=mesh_hash,
        units_original="MM",
        face_triangle_ranges=[
            (index + 1, index, index + 1) for index in range(len(triangles))
        ],
    )
    tagged_route = route_to_dto(plan, balance, stl=stl, step_source=step_source)
    assert tagged_route.cut_ref is not None
    assert tagged_route.cut_ref != route.cut_ref
    tagged_cut = route_cut_mesh(tagged_route.cut_ref, 90)
    assert tagged_cut is not None
    assert tagged_cut.volume_mm3 == cut.volume_mm3
    for region, expected in zip(tagged_cut.regions, cut.regions, strict=True):
        assert region.volume_mm3 == expected.volume_mm3
        assert region.bounds_mm == expected.bounds_mm
        minimum, maximum = expected.bounds_mm
        assert region.step_face_ids == tuple(
            index + 1
            for index, (_, triangle) in enumerate(triangles)
            if all(
                all(
                    lo <= value <= hi
                    for value, lo, hi in zip(point, minimum, maximum, strict=True)
                )
                for point in triangle
            )
        )
        assert len(region.step_face_ids) == 12

    foreign_source = step_source.model_copy(update={"mesh_sha256": "2" * 64})
    assert (
        route_to_dto(plan, balance, stl=stl, step_source=foreign_source).cut_ref
        == route.cut_ref
    )


def test_raised_boss_wall_is_visible_as_a_finishing_pass() -> None:
    base = Manifold.cube([80, 60, 16])
    boss = Manifold.cylinder(11, 12, circular_segments=64).translate((40, 30, 15))
    body = (base + boss).to_mesh()
    stl = trimesh.exchange.stl.export_stl(
        trimesh.Trimesh(body.vert_properties[:, :3], body.tri_verts, process=False)
    )
    route = _suggest_route(stl, _measure_stl_bytes(stl))
    assert route is not None
    (wall,) = [step for step in route.features if step.operation_code == "wall_milling"]
    assert wall.face_ranges and wall.exact_volume_mm3 == 0
    assert wall.depends_on
    assert route.chip_volume_balance is not None
    assert sum(step.volume_mm3 for step in route.features) == pytest.approx(
        route.chip_volume_balance.exact_removed_mm3, abs=0.3
    )


def test_plate_balance_keeps_the_remaining_volume_through_a_zero_cut() -> None:
    def pocket(
        order: int, x: float, y: float, side: float, depth: float
    ) -> RecognizedFeature:
        profile = ProfileCut(
            x + side / 2,
            y + side / 2,
            2,
            2 + depth,
            side,
            side,
            0,
            tuple(box(x, y, x + side, y + side).exterior.coords[:-1]),
        )
        return RecognizedFeature(
            order,
            1,
            "milling",
            "Карман",
            2,
            2 + depth,
            0,
            depth,
            side**2 * depth,
            cut_zones=(profile,),
        )

    stock = Manifold.cube((20, 20, 10))
    first = Manifold.cube((4, 4, 2)).translate((2, 2, 2))
    second = Manifold.cube((3, 3, 3)).translate((12, 3, 2))
    unassigned = Manifold.cube((2, 2, 2)).translate((8, 12, 2))
    body = (stock - first - second - unassigned).to_mesh()
    stl = trimesh.exchange.stl.export_stl(
        trimesh.Trimesh(body.vert_properties[:, :3], body.tri_verts, process=False)
    )
    first_cut = pocket(10, 2, 2, 4, 2)
    plan = ProcessPlanResult(
        PART_FAMILY_PLATE,
        False,
        (),
        features=(
            first_cut,
            replace(first_cut, step_order=20, volume_mm3=0),
            pocket(30, 12, 3, 3, 3),
            RecognizedFeature(40, 0, "review", "Остаток", 0, 10, 0, 10, 8),
        ),
        stock_box_mm=(20, 20, 10),
        removed_volume_mm3=67,
        residual_step_order=40,
    )

    result = compute_volume_balance(parse_stl_triangles(stl), plan, mesh_step_order=30)
    assert result is not None and result.selected_mesh is not None
    assert result.exact_volumes_mm3 == (32, 0, 27, 8)
    assert result.accounted_removal_mm3 == 59
    assert result.residual_mm3 == 8
    assert result.selected_mesh.volume_mm3 == 27


def test_resource_uses_tool_reach_and_one_workholding_per_setup() -> None:
    requirements = OperationRequirements(
        "drilling", 228.82, 66, tool_diameter_mm=29, reach_mm=44
    )
    capability = ProcessCapability.model_validate(
        {
            "process": "drilling",
            "workholding": "face fixture",
            "max_part_diameter_mm": 250,
            "max_part_length_mm": 80,
            "tools": [
                {
                    "name": "short",
                    "min_diameter_mm": 29,
                    "max_diameter_mm": 29,
                    "reach_mm": 20,
                },
                {
                    "name": "long",
                    "min_diameter_mm": 29,
                    "max_diameter_mm": 29,
                    "reach_mm": 50,
                },
            ],
        }
    )
    center = CenterCapability("MILL", "Mill", capability)
    result = assess_operation(requirements, [center])
    assert result.status == "compatible"
    assert result.candidates[0].tools == ["long"]
    rejected = assess_operation(
        OperationRequirements("drilling", 260, 66, tool_diameter_mm=29), [center]
    )
    assert rejected.status == "incompatible"
    check_shared_setup([result, rejected])
    assert result.status == "setup_review"
    assert assess_operation(requirements, []).status == "needs_data"


def test_milling_band_tolerates_mesh_rounding() -> None:
    assert mesh_route._milling_band(3.0 - 1e-12) == ("MILL_CNC_D3", 3.0)
    assert mesh_route._milling_band(2.99) == ("MILL_CNC_D3", None)
    assert mesh_route._milling_band(2.0) is None
    assert mesh_route._milling_band(16.5 - 1e-9) == ("MILL_CNC_D16", 16.0)
    assert mesh_route._milling_band(16.4) == ("MILL_CNC_D10", 10.0)


def _end_mill(name: str, diameter: float, reach: float) -> dict:
    return {
        "name": name,
        "min_diameter_mm": diameter,
        "max_diameter_mm": diameter,
        "reach_mm": reach,
        "holder_diameter_mm": diameter,
        "corner_radius_mm": 0,
    }


def _milling_center(*tools: dict) -> CenterCapability:
    return CenterCapability(
        "MILL",
        "Mill",
        ProcessCapability.model_validate(
            {
                "process": "milling",
                "workholding": "Тиски",
                "max_part_diameter_mm": 400,
                "max_part_length_mm": 400,
                "tools": list(tools),
            }
        ),
        axes=3,
    )


def test_open_face_requires_a_face_mill() -> None:
    face = RecognizedFeature(
        10,
        1,
        FACE_MILLING,
        "Базовая плоскость",
        0,
        3.02,
        0,
        106,
        45235,
        tool_clearance_mm=50,
    )
    requirements = mesh_route._prismatic_requirements(face, (157.0, 106.0, 26.0))
    assert requirements is not None
    assert requirements.min_tool_diameter_mm == 50
    assert requirements.tool_diameter_mm is None

    end_mill = _end_mill("Концевая фреза Ø10", 10, 60)
    rejected = assess_operation(requirements, [_milling_center(end_mill)])
    assert rejected.status == "incompatible"
    assert rejected.reason == "Диаметр инструмента меньше требуемого для торцевания."

    face_mill = {
        "name": "Торцевая фреза Ø63",
        "min_diameter_mm": 50,
        "max_diameter_mm": 63,
        "reach_mm": 60,
    }
    (candidate,) = assess_operation(
        requirements, [_milling_center(end_mill, face_mill)]
    ).candidates
    assert candidate.tools == ["Торцевая фреза Ø63"]

    shoulder = replace(face, tool_clearance_mm=12)
    narrow = mesh_route._prismatic_requirements(shoulder, (157.0, 106.0, 26.0))
    assert narrow is not None and narrow.min_tool_diameter_mm is None
    (candidate,) = assess_operation(
        narrow, [_milling_center(end_mill, face_mill)]
    ).candidates
    assert candidate.tools == ["Концевая фреза Ø10"]


def test_nominal_slot_width_accepts_the_matching_cutter() -> None:
    width = 3.0 - 1e-12
    slot = RecognizedFeature(
        10,
        1,
        process_planner.OP_MILLING,
        "Открытый паз",
        20,
        23,
        0,
        40,
        360,
        cut_zones=(
            ProfileCut(
                0,
                0,
                20,
                23,
                width,
                40,
                0,
                tuple(box(-20, -width / 2, 20, width / 2).exterior.coords[:-1]),
            ),
        ),
    )
    requirements = mesh_route._prismatic_requirements(slot, (76.0, 116.0, 108.0))
    assert requirements is not None
    assert requirements.tool_diameter_mm == 3.0
    assert requirements.max_holder_diameter_mm == 3.0
    (candidate,) = assess_operation(
        requirements, [_milling_center(_end_mill("Концевая фреза Ø3", 3, 30))]
    ).candidates
    assert candidate.selected_tool == "Концевая фреза Ø3"
    narrower = replace(slot, cut_zones=(replace(slot.cut_zones[0], width_mm=2.5),))
    review = mesh_route._prismatic_requirements(narrower, (76.0, 116.0, 108.0))
    assert review is not None and review.tool_diameter_mm is None


def _residual_plan(
    residual: float, accessible: float = 0.0, noise: float = 0.0
) -> tuple[ProcessPlanResult, list, VolumeBalance]:
    triangles = [
        (((0, 0, 0), (10, 0, 0), (0, 10, 0)), ((0, 0, 0), (0, 10, 0), (10, 10, 0))),
        (((0, 0, 1), (10, 0, 1), (0, 10, 1)), ((0, 0, 1), (0, 10, 1), (10, 10, 1))),
    ]
    pocket = RecognizedFeature(
        10,
        1,
        "pocket_milling",
        "Карман",
        2,
        8,
        0,
        6,
        10000,
        cut_zones=(
            ProfileCut(
                10,
                10,
                2,
                8,
                20,
                20,
                0,
                tuple(box(0, 0, 20, 20).exterior.coords[:-1]),
            ),
        ),
    )
    review = RecognizedFeature(
        20,
        0,
        "review",
        "Оставшиеся поверхности и съём · требуется проверка",
        0,
        10,
        0,
        10,
        residual,
        feature_id=mesh_route.REVIEW_STEP,
        face_ranges=((0, 2),),
        method_review=True,
    )
    plan = ProcessPlanResult(
        PART_FAMILY_PLATE,
        False,
        (),
        features=(pocket, review),
        stock_box_mm=(20, 20, 10),
        removed_volume_mm3=10000,
        residual_step_order=20,
    )
    balance = VolumeBalance(
        exact_removed_mm3=10000.0,
        features_sum_mm3=10000.0,
        residual_mm3=residual,
        deviation_percent=0.0,
        exact_volumes_mm3=(10000.0 - residual, residual),
        accounted_removal_mm3=10000.0 - residual,
        accessible_residual_mm3=accessible,
        noise_residual_mm3=noise,
    )
    return plan, triangles, balance


def _zone_codes(plan: ProcessPlanResult, triangles: list, balance: VolumeBalance):
    return tuple(
        (zone.code, zone.volume_mm3)
        for zone in mesh_route._prismatic_zones(plan, triangles, balance)
    )


def test_small_residual_stays_with_the_main_face_operation() -> None:
    assert _zone_codes(*_residual_plan(40.0)) == (("MILL_CNC_D16", 9960.0),)
    assert _zone_codes(*_residual_plan(100.0)) == (
        ("MILL_CNC_D16", 9900.0),
        ("PRISMATIC_REVIEW", 100.0),
    )


def test_residual_reachable_along_the_axes_is_charged_to_the_main_operation():
    # 10% съёма остались от распознанных зон, но весь материал открыт по осям
    assert _zone_codes(*_residual_plan(1000.0, accessible=1000.0)) == (
        ("MILL_CNC_D16", 9000.0),
    )
    # закрытый материал остаётся на проверку технолога
    assert _zone_codes(*_residual_plan(1000.0, accessible=400.0)) == (
        ("MILL_CNC_D16", 9000.0),
        ("PRISMATIC_REVIEW", 600.0),
    )
    # щели тесселяции до 0,1% съёма — численный шум
    assert _zone_codes(*_residual_plan(8.0, noise=8.0)) == (("MILL_CNC_D16", 9992.0),)
    assert _zone_codes(*_residual_plan(60.0, noise=60.0)) == (
        ("MILL_CNC_D16", 9940.0),
        ("PRISMATIC_REVIEW", 60.0),
    )


def test_attributed_residual_is_explained_in_the_route() -> None:
    plan, _, balance = _residual_plan(1000.0, accessible=1000.0)
    route = mesh_route.route_to_dto(plan, balance)
    assert route.chip_volume_balance is not None
    assert route.chip_volume_balance.accessible_residual_mm3 == 1000.0
    review = route.features[-1]
    assert review.title == "Оставшиеся поверхности и съём · отнесён к главной операции"
    assert review.method_review is False
    assert review.method_basis == (
        "Съём доступен по оси заготовки и относится к главной операции"
    )

    plan, _, balance = _residual_plan(1000.0, accessible=400.0)
    route = mesh_route.route_to_dto(plan, balance)
    assert route.chip_volume_balance is not None
    assert route.chip_volume_balance.accessible_residual_mm3 == 400.0
    review = route.features[-1]
    assert review.title == "Оставшиеся поверхности и съём · требуется проверка"
    assert review.method_review is True
    assert review.method_basis is None


def test_attributed_residual_is_reported_as_a_warning() -> None:
    from app.domain.dto.calculation import CalculationResultDTO
    from app.services.calculation_service import CalculationService

    # 9% съёма отнесены к главной операции — технолог видит допущение
    plan, _, balance = _residual_plan(1000.0, accessible=900.0)
    result = CalculationResultDTO.model_construct(warnings=["Прежнее предупреждение"])
    CalculationService._note_attributed_residual(
        mesh_route.route_to_dto(plan, balance), result
    )
    assert result.warnings == [
        "Прежнее предупреждение",
        "Остаток съёма 0.9 см³ (9.0% съёма) доступен по осям заготовки "
        "и отнесён к черновой операции главной плоскости.",
    ]

    # остаток в пределах цели не требует упоминания
    plan, _, balance = _residual_plan(40.0)
    result = CalculationResultDTO.model_construct(warnings=[])
    CalculationService._note_attributed_residual(
        mesh_route.route_to_dto(plan, balance), result
    )
    assert result.warnings == []


def test_narrow_pocket_accepts_any_cutter_not_wider_than_the_pocket() -> None:
    stock = (166.0, 70.0, 70.5)
    pocket = RecognizedFeature(
        10,
        1,
        process_planner.OP_MILLING,
        "Карман",
        20,
        21.26,
        0,
        9,
        28.3,
        cut_zones=(
            ProfileCut(
                0,
                0,
                20,
                21.26,
                2.5,
                9,
                0.0,
                tuple(box(0, -1.25, 9, 1.25).exterior.coords[:-1]),
            ),
        ),
    )
    requirements = mesh_route._prismatic_requirements(pocket, stock)
    assert requirements is not None
    assert requirements.tool_diameter_mm is None
    assert requirements.max_tool_diameter_mm == 2.5
    big, small = (
        _end_mill("Концевая фреза Ø3", 3, 30),
        _end_mill("Концевая фреза Ø2", 2, 12),
    )
    assert assess_operation(requirements, [_milling_center(big)]).reason == (
        "Инструмент шире паза или кармана."
    )
    (candidate,) = assess_operation(
        requirements, [_milling_center(big, small)]
    ).candidates
    assert candidate.selected_tool == "Концевая фреза Ø2"

    plan = replace(
        _residual_plan(0.0)[0],
        features=(pocket,),
        residual_step_order=None,
        removed_volume_mm3=28.3,
    )
    balance = replace(
        _residual_plan(0.0)[2],
        exact_volumes_mm3=(28.3,),
        residual_mm3=0.0,
        accessible_residual_mm3=0.0,
    )
    (zone,) = mesh_route._prismatic_zones(plan, [], balance)
    assert (zone.code, zone.pending_reason, zone.volume_mm3) == (
        "MILL_CNC_D3",
        None,
        28.3,
    )


def test_through_zone_needs_half_the_reach_when_the_route_flips() -> None:
    stock = (166.0, 70.0, 70.5)
    cut = ProfileCut(
        0.0,
        0.0,
        -67.52,
        3.02,
        5.3,
        40.5,
        0.0,
        tuple(box(-20, -2.65, 20, 2.65).exterior.coords[:-1]),
        frame=CutFrame(
            (80.0, 35.0, 67.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, -1.0)
        ),
    )
    slot = RecognizedFeature(
        10,
        1,
        "open_milling",
        "Сквозная выборка",
        3.02,
        -67.52,
        0,
        70.54,
        9800,
        cut_zones=(cut,),
    )
    flipped = frozenset({(0.0, 0.0, 1.0)})
    assert mesh_route._tool_reach(slot, stock, frozenset()) == pytest.approx(
        (70.54, False)
    )
    assert mesh_route._tool_reach(slot, stock, flipped) == pytest.approx((35.27, True))
    single = mesh_route._prismatic_requirements(slot, stock)
    both = mesh_route._prismatic_requirements(slot, stock, flipped)
    assert single is not None and both is not None
    assert single.reach_mm == pytest.approx(70.54)
    assert single.machined_from_both_sides is False
    assert both.reach_mm == pytest.approx(35.27)
    assert both.machined_from_both_sides is True
    cutter = _milling_center(_end_mill("Концевая фреза Ø5", 5, 65))
    assert assess_operation(single, [cutter]).status == "incompatible"
    assert assess_operation(both, [cutter]).status == "compatible"

    blind = replace(slot, cut_zones=(replace(cut, z_min_mm=-30.0),))
    shallow = mesh_route._prismatic_requirements(blind, stock, flipped)
    assert shallow is not None
    assert shallow.reach_mm == pytest.approx(33.02)
    assert shallow.machined_from_both_sides is False

    upwards = CutFrame(
        (80.0, 35.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)
    )
    bottom = replace(
        slot,
        step_order=20,
        cut_zones=(replace(cut, frame=upwards, z_min_mm=-3.02, z_max_mm=67.52),),
    )
    plan = replace(_residual_plan(0.0)[0], features=(slot, bottom))
    normals = mesh_route.access_normals(plan)
    assert normals == frozenset({(0.0, 0.0, -1.0), (0.0, 0.0, 1.0)})
    routed = mesh_route._prismatic_requirements(slot, stock, normals)
    assert routed is not None and routed.machined_from_both_sides is True

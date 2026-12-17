"""Шаблонные элементы против геометрии модели (стадия 1 плана замены шаблонов)."""

import math
from pathlib import Path

import pytest
import trimesh
from fastapi.testclient import TestClient
from manifold3d import CrossSection, FillRule, Manifold
from shapely.geometry import LineString

from app.domain.dto.calculation import HoleArrayFeature, RectPocketFeature
from app.domain.engine import template_match
from app.services import scad_compiler
from tests.conftest import MANAGER_EMAIL, PASSWORD

WHEEL_STL = Path(__file__).resolve().parents[2] / "Безымянный.stl"


def _mesh(model: Manifold) -> trimesh.Trimesh:
    data = model.to_mesh()
    return trimesh.Trimesh(
        vertices=data.vert_properties[:, :3], faces=data.tri_verts, process=True
    )


def _cylinder(height: float, radius: float) -> Manifold:
    return Manifold.cylinder(height, radius, circular_segments=64)


def _plate_with_openings() -> trimesh.Trimesh:
    solid = Manifold.cube([80, 52, 16])
    for x in (12, 24):
        solid -= _cylinder(18, 5.5).translate((x, 12, -1))
    cone = 3 * math.tan(math.radians(31))
    blind = _cylinder(10, 3) + Manifold.cylinder(
        cone, 0, 3, circular_segments=64
    ).translate((0, 0, -cone))
    solid -= blind.translate((40, 36, 6))
    solid -= _cylinder(18, 3.25).translate((60, 36, -1))
    solid -= _cylinder(5, 5.5).translate((60, 36, 11))
    solid -= Manifold.cube([20, 12, 6]).translate((5, 28, 10))
    solid -= Manifold.cube([30, 6, 18]).translate((30, 4, -1))
    solid -= _cylinder(82, 2.5).rotate([0, 90, 0]).translate((-1, 46, 8))
    return _mesh(solid)


def _shaft_with_keyway() -> trimesh.Trimesh:
    solid = _cylinder(100, 10).rotate([0, 90, 0])
    profile = LineString([(23, 0), (47, 0)]).buffer(3)
    cut = Manifold.extrude(
        CrossSection([list(profile.exterior.coords)[:-1]], FillRule.EvenOdd), 6
    ).translate((0, 0, 6.5))
    return _mesh(solid - cut)


def _holes(**fields: object) -> HoleArrayFeature:
    return HoleArrayFeature.model_validate({"type": "HOLE_ARRAY", **fields})


_PLATE_CONTRACT = {
    "project_id": "123e4567-e89b-12d3-a456-426614174000",
    "batch_size": 20,
    "material": {
        "iso_group": "P",
        "k_mach_rough": "1.00",
        "k_mach_finish": "1.00",
        "density_g_cm3": "7.85",
        "cost_per_kg": "120.50",
        "scrap_price_per_kg": "15.00",
    },
    "base_template": {
        "type": "T4_PLATE",
        "dimensions": {"length": 50, "width": 50, "height": 10},
    },
    "scad_code": "cube([50,50,10]);",
}


def _pocket(**fields: object) -> RectPocketFeature:
    return RectPocketFeature.model_validate({"type": "RECT_POCKET", **fields})


def test_census_lists_holes_by_any_axis_and_recesses_by_width() -> None:
    openings = template_match.mesh_openings(_plate_with_openings())
    diameters = sorted(hole.diameter_mm for hole in openings.holes)
    # два сквозных Ø11, глухое Ø6 с конусом дна, Ø6,5 под цековкой, цековка
    # Ø11 и радиальное Ø5: оси не привязаны к координатным осям
    assert diameters == [5.0, 6.0, 6.5, 11.0, 11.0, 11.0]
    radial = next(hole for hole in openings.holes if hole.diameter_mm == 5.0)
    assert abs(abs(radial.axis[0]) - 1.0) < 1e-6
    blind = next(hole for hole in openings.holes if hole.diameter_mm == 6.0)
    assert blind.length_mm == pytest.approx(10.0, abs=0.05)
    counterbore = [
        h for h in openings.holes if h.diameter_mm == 11.0 and h.length_mm < 6
    ]
    assert len(counterbore) == 1
    widths = {round(r.width_mm, 2) for r in openings.recesses}
    assert {6.0, 12.0, 20.0} <= widths


def test_census_does_not_mistake_keyway_and_outer_surface_for_holes() -> None:
    openings = template_match.mesh_openings(_shaft_with_keyway())
    assert openings.holes == ()
    assert any(abs(r.width_mm - 6.0) <= 0.05 for r in openings.recesses)


def test_match_marks_missing_partial_and_full_elements() -> None:
    openings = template_match.MeshOpenings(
        holes=template_match._merge_coaxial(
            [
                template_match.MeshCavity(11.0, 16.0, (0.0, 0.0, 1.0), (0.0, 0.0, 8.0)),
                template_match.MeshCavity(
                    11.0, 16.0, (0.0, 0.0, 1.0), (40.0, 0.0, 8.0)
                ),
                template_match.MeshCavity(5.0, 12.0, (0.0, 0.0, 1.0), (20.0, 0.0, 8.0)),
            ]
        ),
        recesses=(template_match.MeshRecess(6.0, (0.0, 1.0, 0.0), (0.0, 0.0, 0.0)),),
    )
    matches = template_match.match_template_features(
        [
            _holes(count=2, diameter=11.0, depth=16.0, is_through=True),
            _holes(count=6, diameter=11.0, depth=16.0, is_through=True),
            _holes(count=4, diameter=6.0, depth=15.0, thread="M6"),
            _holes(count=1, diameter=8.0, depth=10.0),
            _pocket(count=1, length=30.0, width=6.0, depth=16.0),
            _pocket(count=1, length=40.0, width=8.0, depth=3.0),
        ],
        openings,
    )
    assert [(m.status, m.found_count) for m in matches] == [
        ("matched", 2),
        ("partial", 2),
        # резьба M6: отверстие под метчик Ø5 тоже считается этим элементом
        ("partial", 1),
        ("outside_model", 0),
        ("matched", 1),
        ("outside_model", 0),
    ]
    assert "исключён из расчёта" in matches[3].note
    assert "2 из 6" in matches[1].note
    assert matches[3].label == "1×Ø8 гл. 10 · IT11"


@pytest.mark.skipif(
    not WHEEL_STL.is_file(), reason="Local reference wheel STL is absent"
)
def test_census_of_reference_wheel_finds_bolt_holes_and_bore() -> None:
    openings = template_match.stl_openings(WHEEL_STL.read_bytes())
    bolt_holes = [h for h in openings.holes if h.diameter_mm == 29.0]
    assert len(bolt_holes) == 4
    assert all(h.length_mm == pytest.approx(11.0, abs=0.05) for h in bolt_holes)
    assert any(h.diameter_mm == 55.0 for h in openings.holes)
    assert any(abs(r.width_mm - 16.0) <= 0.2 for r in openings.recesses)


@pytest.mark.skipif(not scad_compiler.is_available(), reason="OpenSCAD недоступен")
def test_template_hole_outside_model_is_excluded_not_blocking(
    client: TestClient,
) -> None:
    headers = {"Authorization": f"Bearer {_login(client)}"}
    base = "/api/v1/calculate/25d-feature"
    request = {
        **_PLATE_CONTRACT,
        "features": [
            {"type": "HOLE_ARRAY", "count": 6, "diameter": 11, "depth": 10},
            {"type": "RECT_POCKET", "count": 1, "length": 20, "width": 12, "depth": 5},
        ],
    }
    plain = client.post(base, json={**request, "features": []}, headers=headers)
    excluded = client.post(base, json=request, headers=headers)
    ladder = client.post(f"{base}/ladder", json=request, headers=headers)
    assert plain.status_code == excluded.status_code == ladder.status_code == 200
    result = excluded.json()
    assert result["calculation_selection"]["review_reasons"] == []
    assert [m["status"] for m in result["template_elements"]] == [
        "outside_model",
        "outside_model",
    ]
    assert all("исключён из расчёта" in m["note"] for m in result["template_elements"])
    assert all(m["note"] in result["warnings"] for m in result["template_elements"])
    assert result["price_per_part"] == plain.json()["price_per_part"]
    row = next(
        item for item in ladder.json() if item["batch_size"] == request["batch_size"]
    )
    assert row["batch_total_price"] == result["batch_total_price"]
    assert row["calculation_selection"]["review_reasons"] == []
    assert plain.json()["template_elements"] is None


@pytest.mark.skipif(not scad_compiler.is_available(), reason="OpenSCAD недоступен")
def test_template_hole_present_in_model_is_matched_and_kept_for_route(
    client: TestClient,
) -> None:
    headers = {"Authorization": f"Bearer {_login(client)}"}
    base = "/api/v1/calculate/25d-feature"
    request = {
        **_PLATE_CONTRACT,
        "scad_code": (
            "difference(){cube([50,50,10]);"
            "for(x=[10,40]) translate([x,25,-1]) cylinder(h=12,d=11,$fn=64);}"
        ),
        "features": [
            {
                "type": "HOLE_ARRAY",
                "count": 2,
                "diameter": 11,
                "depth": 10,
                "is_through": True,
            },
            {"type": "HOLE_ARRAY", "count": 4, "diameter": 6, "depth": 10},
        ],
    }
    response = client.post(base, json=request, headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()
    assert [(m["status"], m["found_count"]) for m in result["template_elements"]] == [
        ("matched", 2),
        ("outside_model", 0),
    ]
    reasons = " ".join(result["missing_normatives"])
    assert "есть в модели, но маршрут не включает" not in reasons


@pytest.mark.skipif(not scad_compiler.is_available(), reason="OpenSCAD недоступен")
def test_template_match_failure_keeps_manual_confirmation(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(data: bytes) -> template_match.MeshOpenings:
        raise RuntimeError("census failed")

    monkeypatch.setattr(template_match, "stl_openings", broken)
    headers = {"Authorization": f"Bearer {_login(client)}"}
    request = {
        **_PLATE_CONTRACT,
        "features": [{"type": "HOLE_ARRAY", "count": 1, "diameter": 8, "depth": 10}],
    }
    response = client.post(
        "/api/v1/calculate/25d-feature", json=request, headers=headers
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["template_elements"] is None
    assert any(
        "не сопоставлены с моделью" in reason for reason in result["missing_normatives"]
    )
    assert result["price_per_part"] is None


def _login(client: TestClient) -> str:
    response = client.post(
        "/api/v1/auth/login",
        json={"email": MANAGER_EMAIL, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    return str(response.json()["access_token"])

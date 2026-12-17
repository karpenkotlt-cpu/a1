"""Фаза M1 (план «замены шаблонов на модели»): DTO фич-модификаторов
и полей MODEL-режима. Валидация без OpenSCAD — контракты уровня DTO.
"""

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.domain.dto.calculation import (
    CalculateRequestDTO,
    CsgFeatureDTO,
    SurfaceTagDTO,
)
from app.domain.engine.feature_validate import (
    PrimitiveValidationError,
    validate_primitive,
)
from tests.conftest import MANAGER_EMAIL, PASSWORD

MATERIAL = {
    "iso_group": "P",
    "k_mach_rough": "1.00",
    "k_mach_finish": "1.00",
    "density_g_cm3": "7.85",
    "cost_per_kg": "120.50",
}

TEMPLATE = {
    "type": "T4_PLATE",
    "dimensions": {"length": 200.0, "width": 100.0, "height": 40.0},
}

CSG_FEATURE = {
    "type": "CSG_FEATURE",
    "feature_id": "hole-1",
    "name": "Отв. М10",
    "process_type": "DRILL_HOLE",
    "primitive": "cylinder(h=30, d=8.5)",
    "translate_xyz": [10.0, 10.0, 0.0],
    "rotate_xyz": [0.0, 0.0, 0.0],
    "pattern_count": 4,
    "pattern_kind": "ANGULAR",
    "tool_diameter_mm": 8.5,
    "tolerance": "IT11",
    "thread": "M10",
}


def _login(client: TestClient) -> str:
    response = client.post(
        "/api/v1/auth/login",
        json={"email": MANAGER_EMAIL, "password": PASSWORD},
    )
    assert response.status_code == 200
    return str(response.json()["access_token"])


# --- whitelist primitive ----------------------------------------------------


def test_validate_primitive_normalizes_semicolon() -> None:
    assert validate_primitive("cylinder(h=30, d=8.5);") == "cylinder(h=30, d=8.5)"
    assert validate_primitive(" cube([40, 12, 5]) ; ") == "cube([40, 12, 5])"


@pytest.mark.parametrize(
    "primitive",
    [
        'cylinder(h=1, d=1); import("evil.stl")',
        'cylinder(h=1, d=1)\nimport("evil.stl");',
        "translate([1,0,0]) cylinder(h=30, d=8.5)",
        "rotate([90,0,0]) cube([1,2,3])",
        "cube(size = 10)",
        "cube([1,2,3]) cylinder(h=1,d=1)",
        "cylinder(h=$fn, d=8)",
        "cylinder(h=10, d=8, $fn=64)",
        "echo(1)",
        "for (i=[0:3]) cylinder(h=1,d=1)",
        "cylinder(h=1, d=1) // comment",
        "union() { cube([1,1,1]); }",
        "",
        ";;",
        "cylinder(d=8)",
    ],
)
def test_validate_primitive_rejects_injections(primitive: str) -> None:
    with pytest.raises(PrimitiveValidationError):
        validate_primitive(primitive)


@pytest.mark.parametrize(
    "primitive",
    [
        "cylinder(h=30, d=8.5)",
        "cylinder(h=10, r=3)",
        "cylinder(h=10, d1=8, d2=12)",
        "cylinder(d=8.5, h=30)",
        "cube([40, 12, 5])",
    ],
)
def test_validate_primitive_accepts_whitelist(primitive: str) -> None:
    assert validate_primitive(primitive) == primitive


# --- CsgFeatureDTO -----------------------------------------------------------


def test_csg_feature_valid() -> None:
    feature = CsgFeatureDTO.model_validate(CSG_FEATURE)
    assert feature.pattern_count == 4
    assert feature.thread == "M10"


def test_csg_feature_linear_pattern_requires_step() -> None:
    payload = {**CSG_FEATURE, "pattern_kind": "LINEAR_X", "pattern_step_mm": 0}
    with pytest.raises(ValidationError):
        CsgFeatureDTO.model_validate(payload)
    ok = CsgFeatureDTO.model_validate(
        {**CSG_FEATURE, "pattern_kind": "LINEAR_X", "pattern_step_mm": 20.0}
    )
    assert ok.pattern_step_mm == 20.0


def test_csg_feature_rejects_bad_thread() -> None:
    with pytest.raises(ValidationError):
        CsgFeatureDTO.model_validate({**CSG_FEATURE, "thread": "резьба"})


def test_surface_tag_bounds() -> None:
    tag = SurfaceTagDTO.model_validate(
        {
            "type": "SURFACE_TAG",
            "feature_id": "bore-h7",
            "surface_kind": "BORE",
            "manual_area_dm2": 1.5,
            "tolerance": "IT7",
        }
    )
    assert tag.surface_kind == "BORE"
    with pytest.raises(ValidationError):
        SurfaceTagDTO.model_validate(
            {
                "type": "SURFACE_TAG",
                "feature_id": "x",
                "manual_area_dm2": 0,
            }
        )


# --- CalculateRequestDTO: источник геометрии ---------------------------------


def test_request_requires_template_or_model_source() -> None:
    with pytest.raises(ValidationError):
        CalculateRequestDTO.model_validate(
            {"project_id": "123e4567-e89b-12d3-a456-426614174000", "material": MATERIAL}
        )


def test_request_scad_code_without_template_is_valid_dto() -> None:
    request = CalculateRequestDTO.model_validate(
        {
            "project_id": "123e4567-e89b-12d3-a456-426614174000",
            "material": MATERIAL,
            "scad_code": "cylinder(h=10, d=20);",
            "blank_strategy": "BAR_OR_PLATE",
        }
    )
    assert request.base_template is None
    assert request.blank_strategy == "BAR_OR_PLATE"
    assert request.allowance_mm == 3.0


def test_request_stl_incompatible_with_template() -> None:
    with pytest.raises(ValidationError):
        CalculateRequestDTO.model_validate(
            {
                "project_id": "123e4567-e89b-12d3-a456-426614174000",
                "material": MATERIAL,
                "base_template": TEMPLATE,
                "model_stl_id": "123e4567-e89b-12d3-a456-426614174001",
            }
        )


def test_request_model_features_require_model_source() -> None:
    with pytest.raises(ValidationError):
        CalculateRequestDTO.model_validate(
            {
                "project_id": "123e4567-e89b-12d3-a456-426614174000",
                "material": MATERIAL,
                "base_template": TEMPLATE,
                "features": [CSG_FEATURE],
            }
        )
    with pytest.raises(ValidationError):
        # шаблон + scad_code + CSG тоже нельзя: смешение семантик режимов
        CalculateRequestDTO.model_validate(
            {
                "project_id": "123e4567-e89b-12d3-a456-426614174000",
                "material": MATERIAL,
                "base_template": TEMPLATE,
                "scad_code": "cube([40, 12, 5]);",
                "features": [CSG_FEATURE],
            }
        )
    ok = CalculateRequestDTO.model_validate(
        {
            "project_id": "123e4567-e89b-12d3-a456-426614174000",
            "material": MATERIAL,
            "scad_code": "cube([40, 12, 5]);",
            "features": [CSG_FEATURE],
        }
    )
    assert ok.features[0].type == "CSG_FEATURE"


def test_request_old_snapshot_still_valid() -> None:
    """Старый снапшот (только шаблон) поднимается без новых полей."""
    request = CalculateRequestDTO.model_validate(
        {
            "project_id": "123e4567-e89b-12d3-a456-426614174000",
            "material": MATERIAL,
            "base_template": TEMPLATE,
            "features": [
                {
                    "type": "HOLE_ARRAY",
                    "count": 2,
                    "diameter": 8.0,
                    "depth": 10.0,
                }
            ],
        }
    )
    assert request.base_template is not None
    assert request.blank_strategy == "BAR_OR_PLATE"


# --- API: MODEL-режим (Фаза M2) -------------------------------------------------


def test_calculate_model_kill_switch_422(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill-switch: MODEL-запрос без OpenSCAD — явный 422, не 500."""
    monkeypatch.setattr("app.core.config.settings.openscad_enabled", False)
    token = _login(client)
    payload = {
        "project_id": "123e4567-e89b-12d3-a456-426614174000",
        "material": MATERIAL,
        "scad_code": "cylinder(h=10, d=20);",
        "features": [CSG_FEATURE],
    }
    response = client.post(
        "/api/v1/calculate/25d-feature",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 422
    assert (
        "MODEL" in response.json()["detail"] or "OpenSCAD" in response.json()["detail"]
    )


def test_calculate_csg_feature_with_template_rejected_by_dto(
    client: TestClient,
) -> None:
    """DTO: CSG-фичи несовместимы с base_template — 422 на валидации."""
    token = _login(client)
    payload = {
        "project_id": "123e4567-e89b-12d3-a456-426614174000",
        "material": MATERIAL,
        "base_template": TEMPLATE,
        "scad_code": "cube([60, 60, 20]);",
        "features": [CSG_FEATURE],
    }
    response = client.post(
        "/api/v1/calculate/25d-feature",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 422


def test_calculate_template_request_still_ok(client: TestClient) -> None:
    """Регресс: запрос без MODEL-полей проходит как раньше (422 не должно быть)."""
    token = _login(client)
    payload = {
        "project_id": "123e4567-e89b-12d3-a456-426614174000",
        "material": MATERIAL,
        "base_template": TEMPLATE,
        "margin_percent": "35.00",
    }
    response = client.post(
        "/api/v1/calculate/25d-feature",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert Decimal(response.json()["price_per_part"]) > 0


def test_ladder_model_mode_kill_switch(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.core.config.settings.openscad_enabled", False)
    token = _login(client)
    payload = {
        "project_id": "123e4567-e89b-12d3-a456-426614174000",
        "material": MATERIAL,
        "model_stl_id": "123e4567-e89b-12d3-a456-426614174002",
        "features": [CSG_FEATURE],
    }
    response = client.post(
        "/api/v1/calculate/25d-feature/ladder",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 422
    assert "OpenSCAD" in response.json()["detail"]

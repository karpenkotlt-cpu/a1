"""Фаза A внедрения OpenSCAD: юнит-тесты подмены геометрии, регрессия
«без scad_code — побитово прежний ответ», интеграция с реальным бинарником."""

import asyncio
import base64
import json
import math
from decimal import ROUND_HALF_UP, Decimal
from io import BytesIO
from itertools import pairwise
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.core.config import settings
from app.domain.dto.calculation import CalculateRequestDTO
from app.domain.engine import geometry, scad_metrics
from app.services import scad_compiler
from tests.conftest import ADMIN_EMAIL, MANAGER_EMAIL, PASSWORD
from tests.test_calculate_api import DOCX_CONTRACT

T1_SHAFT = {
    **DOCX_CONTRACT,
    "base_template": {
        "type": "T1_STEPPED_SHAFT",
        "dimensions": {
            "steps": [
                {"diameter": 20.0, "length": 30.0},
                {"diameter": 10.0, "length": 20.0},
            ]
        },
    },
    "features": [],
}

T1_SHAFT_SCAD = (
    "union() {\n"
    "  cylinder(h=30, d=20, $fn=96);\n"
    "  translate([0, 0, 30]) cylinder(h=20, d=10, $fn=96);\n"
    "}\n"
)


def _login(client: TestClient) -> str:
    response = client.post(
        "/api/v1/auth/login",
        json={"email": MANAGER_EMAIL, "password": PASSWORD},
    )
    assert response.status_code == 200
    return str(response.json()["access_token"])


def _mesh(
    volume_mm3: float, area_mm2: float, extents: tuple[float, float, float]
) -> scad_metrics.MeshMeasurements:
    return scad_metrics.MeshMeasurements(
        extents_mm=extents, volume_mm3=volume_mm3, area_mm2=area_mm2
    )


# ---------------------------------------------------------------- unit


def test_build_override_cylinder_keeps_analytic_gross() -> None:
    """v_net — из сетки; v_gross — аналитическая заготовка geometry.py."""
    request = CalculateRequestDTO.model_validate(
        {**T1_SHAFT, "batch_size": 1, "cooperation": []}
    )
    analytic = geometry.net_metrics(request)
    # вал: π/4·20²·30 + π/4·10²·20 = 10995.57 мм³; боковая + торцы
    v_net = math.pi / 4 * (20**2) * 30 + math.pi / 4 * (10**2) * 20
    a_side = math.pi * 20 * 30 + math.pi * 10 * 20
    a_faces = math.pi / 4 * (20**2 + 10**2)
    mesh = _mesh(v_net, a_side + a_faces, (20.0, 20.0, 50.0))

    override = scad_metrics.build_geometry_override(request, mesh)

    assert override.v_net_mm3 == pytest.approx(v_net, rel=1e-6)
    assert override.v_gross_mm3 == pytest.approx(analytic.v_gross_mm3, rel=1e-6)
    assert override.a_inner_mm2 == 0.0
    assert override.a_outer_mm2 == pytest.approx(mesh.area_mm2, rel=1e-6)
    assert override.a_surf_mm2 == pytest.approx(mesh.area_mm2, rel=1e-6)


def test_build_override_hole_and_bore_inner_area() -> None:
    """a_inner = Σπ·d·L отверстий + расточка T2 (inner_steps)."""
    request = CalculateRequestDTO.model_validate(
        {
            **DOCX_CONTRACT,
            "features": [
                {
                    "type": "HOLE_ARRAY",
                    "count": 6,
                    "diameter": 11.0,
                    "depth": 20.0,
                    "tolerance": "IT11",
                }
            ],
        }
    )
    mesh = _mesh(500_000.0, 80_000.0, (160.0, 160.0, 80.0))
    override = scad_metrics.build_geometry_override(request, mesh)
    bore = math.pi * 72 * 35 + math.pi * 60 * 45  # inner_steps T2
    holes = 6 * math.pi * 11 * 20  # HOLE_ARRAY
    assert override.a_inner_mm2 == pytest.approx(bore + holes, rel=1e-6)
    assert override.a_outer_mm2 == pytest.approx(80_000.0 - bore - holes, rel=1e-6)


def test_build_override_rejects_net_above_gross() -> None:
    request = CalculateRequestDTO.model_validate({**T1_SHAFT, "cooperation": []})
    huge_mesh = _mesh(10_000_000.0, 1_000.0, (200.0, 200.0, 200.0))
    with pytest.raises(ValueError, match="v_gross"):
        scad_metrics.build_geometry_override(request, huge_mesh)


def test_build_override_rejects_empty_and_negative_area() -> None:
    request = CalculateRequestDTO.model_validate({**T1_SHAFT, "cooperation": []})
    empty = _mesh(0.0, 0.0, (0.0, 0.0, 0.0))
    with pytest.raises(ValueError, match="пуста"):
        scad_metrics.build_geometry_override(request, empty)
    # площадь сетки меньше a_inner отверстий → a_outer < 0
    with_holes = CalculateRequestDTO.model_validate(
        {
            **T1_SHAFT,
            "cooperation": [],
            "features": [
                {
                    "type": "HOLE_ARRAY",
                    "count": 6,
                    "diameter": 11.0,
                    "depth": 20.0,
                    "tolerance": "IT11",
                }
            ],
        }
    )
    tiny_area = _mesh(1_000.0, 1.0, (10.0, 10.0, 10.0))
    with pytest.raises(ValueError, match="площади"):
        scad_metrics.build_geometry_override(with_holes, tiny_area)


def test_validate_code_blocks_file_io_and_oversize() -> None:
    with pytest.raises(scad_compiler.ScadCompileError, match="import"):
        scad_compiler._validate_code('import("part.stl"); cube(1);')
    with pytest.raises(scad_compiler.ScadCompileError, match="include"):
        scad_compiler._validate_code("include <lib.scad>\ncube(1);")
    with pytest.raises(scad_compiler.ScadCompileError, match="лимит"):
        scad_compiler._validate_code("//" + "x" * (settings.scad_max_code_bytes + 1))


def test_fn_injection_rule() -> None:
    """Этап 1: -D $fn=64 подставляется только когда явное значение
    в коде отсутствует или ≤ 64 (кастомайзер выше — не трогаем)."""
    assert scad_compiler._explicit_fn_max("cube(1);") is None
    assert scad_compiler._explicit_fn_max("$fn=24; cube(1);") == 24
    assert scad_compiler._explicit_fn_max("$fn=96;\n$fn=48;") == 96
    assert scad_compiler._explicit_fn_max("cylinder(h=10, d=20, $fn=96);") == 96


# --------------------------------------------------------- регрессия API


def test_request_without_scad_code_is_bitwise_same(client: TestClient) -> None:
    """Контракт стабильности: scad_code отсутствует или None — ответ совпадает."""
    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}
    first = client.post(
        "/api/v1/calculate/25d-feature", json=DOCX_CONTRACT, headers=headers
    )
    second = client.post(
        "/api/v1/calculate/25d-feature",
        json={**DOCX_CONTRACT, "scad_code": None},
        headers=headers,
    )
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()


def test_calculate_scad_syntax_error_is_422(client: TestClient) -> None:
    if not scad_compiler.is_available():
        pytest.skip("OpenSCAD binary not found")
    token = _login(client)
    payload = {**T1_SHAFT, "scad_code": "this is ) not scad ;;"}
    response = client.post(
        "/api/v1/calculate/25d-feature",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 422


def test_calculate_scad_unavailable_returns_clean_errors(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Нет бинарника → понятная ошибка (422 расчёт / 503 превью), а не 500."""
    token = _login(client)
    monkeypatch.setattr(scad_compiler, "resolve_openscad_binary", lambda: None)
    payload = {**T1_SHAFT, "scad_code": "cube(1);"}

    calculate = client.post(
        "/api/v1/calculate/25d-feature",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    preview = client.post(
        "/api/v1/scad/preview",
        json={"scad_code": "cube(1);"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert calculate.status_code == 422
    assert preview.status_code == 503


# ------------------------------------------------------- /scad/preview


def test_preview_requires_auth(client: TestClient) -> None:
    response = client.post("/api/v1/scad/preview", json={"scad_code": "cube(1);"})
    assert response.status_code == 401


def test_preview_rejects_oversized_code(client: TestClient) -> None:
    token = _login(client)
    response = client.post(
        "/api/v1/scad/preview",
        json={"scad_code": "x" * 100_001},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 422


def test_capability_endpoint(client: TestClient) -> None:
    response = client.get("/api/v1/scad/capability")
    assert response.status_code == 200
    body = response.json()
    assert isinstance(body["scad_available"], bool)
    assert body["scad_available"] == scad_compiler.is_available()


# ------------------------------------- интеграция с реальным бинарником

requires_openscad = pytest.mark.skipif(
    not scad_compiler.is_available(), reason="OpenSCAD binary not found"
)


@requires_openscad
def test_preview_cylinder_matches_analytics() -> None:
    """d=20 h=10: v_net = π/4·400·10 мм³ (допуск 0.5%), bbox = [20,20,10]."""
    code = "cylinder(h=10, d=20, $fn=96);"
    compiled, mesh = asyncio.run(scad_compiler.compile_and_measure(code))

    expected_mm3 = math.pi / 4 * 20**2 * 10
    assert mesh.volume_mm3 == pytest.approx(expected_mm3, rel=0.005)
    assert mesh.area_mm2 > 0
    assert mesh.extents_mm[0] == pytest.approx(20.0, rel=0.005)
    assert mesh.extents_mm[2] == pytest.approx(10.0, rel=0.005)
    assert compiled.stl_bytes[:5] == b"solid" or len(compiled.stl_bytes) > 84

    # Кэш LRU: повторная компиляция того же кода — тот же хэш без задержки
    again = asyncio.run(scad_compiler.compile_and_measure(code))
    assert again[0].code_hash == compiled.code_hash


@requires_openscad
def test_preview_api_returns_stl_and_metrics(client: TestClient) -> None:
    token = _login(client)
    response = client.post(
        "/api/v1/scad/preview",
        json={"scad_code": "cube([20, 10, 5]);"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    body = response.json()
    assert base64.b64decode(body["stl_base64"])
    assert body["bbox_mm"] == [20.0, 10.0, 5.0]
    assert body["v_net_cm3"] == pytest.approx(1.0, rel=0.005)
    assert body["compile_ms"] >= 0


@requires_openscad
def test_preview_empty_mesh_is_422(client: TestClient) -> None:
    token = _login(client)
    response = client.post(
        "/api/v1/scad/preview",
        json={"scad_code": "if (false) cube(1);"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 422


@requires_openscad
def test_preview_oversized_stl_is_422(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Механизм лимита: сетка больше порога → 422 с подсказкой про $fn."""
    monkeypatch.setattr(settings, "scad_max_stl_mb", 1)
    token = _login(client)
    # sphere $fn=384 → ~920k треугольников ≈ 46 МБ > 1 МБ (быстро на Manifold)
    response = client.post(
        "/api/v1/scad/preview",
        json={"scad_code": "sphere(300, $fn = 384);"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 422
    assert "$fn" in response.json()["detail"]


@requires_openscad
def test_preview_timeout_is_killed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Тяжёлая булева модель + timeout 2 c → 422, процесс убит."""
    monkeypatch.setattr(settings, "openscad_timeout_s", 2)
    token = _login(client)
    heavy = (
        "difference() {\n"
        "  cube(60, center=true);\n"
        "  for (i = [0:400])\n"
        "    translate([cos(i) * 25, sin(i) * 25, 0])\n"
        "      cylinder(h=80, d=6, $fn=64, center=true);\n"
        "}\n"
    )
    response = client.post(
        "/api/v1/scad/preview",
        json={"scad_code": heavy},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 422
    assert (
        "время" in response.json()["detail"] or "превысила" in response.json()["detail"]
    )


@requires_openscad
def test_calculate_with_scad_gross_matches_template_mode(client: TestClient) -> None:
    """v_gross аналитический в обоих режимах; v_net — из сетки (0.5%);
    маршрут/операции не меняются."""
    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}

    template_mode = client.post(
        "/api/v1/calculate/25d-feature", json=T1_SHAFT, headers=headers
    )
    scad_mode = client.post(
        "/api/v1/calculate/25d-feature",
        json={**T1_SHAFT, "scad_code": T1_SHAFT_SCAD},
        headers=headers,
    )
    assert template_mode.status_code == scad_mode.status_code == 200
    plain, scad = template_mode.json(), scad_mode.json()

    # v_gross/заготовка/маршрут — идентичны (одна аналитика припусков)
    assert scad["v_gross_cm3"] == plain["v_gross_cm3"]
    assert scad["m_gross_kg"] == plain["m_gross_kg"]
    assert [op["code"] for op in scad["operations"]] == [
        op["code"] for op in plain["operations"]
    ]
    # v_net из сетки совпадает с аналитикой того же вала в пределах 0.5%
    assert scad["v_net_cm3"] == pytest.approx(plain["v_net_cm3"], rel=0.005)
    assert scad["price_per_part"] is None
    assert float(scad["material_cost"]) == pytest.approx(
        float(plain["material_cost"]), rel=0.005
    )
    assert all(
        op["machine_rate_per_min"] is None
        for op in scad["operations"]
        if op["code"] == "TURN_CNC_EXT"
    )
    assert any("совместимый станок" in reason for reason in scad["missing_normatives"])


@requires_openscad
def test_ladder_compiles_scad_once(client: TestClient) -> None:
    """Лестница тиражей: ровно одна компиляция на запрос — miss LRU-кэша = 1
    (при ×7 подряд без кэша misses было бы 7)."""
    token = _login(client)
    scad_compiler._compile_cached.cache_clear()
    response = client.post(
        "/api/v1/calculate/25d-feature/ladder",
        json={**T1_SHAFT, "scad_code": T1_SHAFT_SCAD},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert len({rung["batch_size"] for rung in response.json()}) == 7
    assert scad_compiler._compile_cached.cache_info().misses == 1


@requires_openscad
def test_scad_quote_snapshot_roundtrip(client: TestClient) -> None:
    """C5: сохранение SCAD-КП → переоткрытие → тот же расчёт
    (компиляция детерминирована, снапшот переносит scad_code)."""
    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}
    payload = {
        "name": "Вал SCAD",
        "request": {**T1_SHAFT, "scad_code": T1_SHAFT_SCAD},
    }
    created = client.post("/api/v1/quotes", json=payload, headers=headers)
    assert created.status_code == 201
    quote_id = created.json()["id"]
    assert created.json()["request"]["scad_code"] == T1_SHAFT_SCAD

    reopened = client.get(f"/api/v1/quotes/{quote_id}", headers=headers)
    assert reopened.status_code == 200
    detail = reopened.json()
    assert detail["request"]["scad_code"] == T1_SHAFT_SCAD
    # повторный расчёт того же запроса — те же числа
    recalculated = client.post(
        "/api/v1/calculate/25d-feature",
        json=detail["request"],
        headers=headers,
    )
    assert recalculated.status_code == 200
    assert recalculated.json() == detail["result"]


@requires_openscad
def test_shaft_stock_and_edited_route_share_the_saved_snapshot(
    client: TestClient,
) -> None:
    request = json.loads(
        (Path(__file__).parent / "fixtures" / "t1-report-baseline.json").read_text(
            encoding="utf-8"
        )
    )["request"]
    headers = {"Authorization": f"Bearer {_login(client)}"}
    admin = {"Authorization": f"Bearer {_login_admin(client)}"}
    centers = client.get("/api/v1/work-centers", headers=admin).json()
    center = next(row for row in centers if row["code"] == "TURN_CNC_01")
    capability = {
        "process": "turning",
        "workholding": "Патрон",
        "max_part_diameter_mm": 60,
        "max_part_length_mm": 120,
        "tools": [{"name": "Токарный резец"}],
    }
    center_path = f"/api/v1/work-centers/{center['id']}"
    assert (
        client.patch(
            center_path, json={"route_capabilities": [capability]}, headers=admin
        ).status_code
        == 200
    )
    cheap = client.post(
        "/api/v1/work-centers",
        json={
            "code": "TURN_TOO_SMALL",
            "name": "Малый токарный",
            "machine_type": "TURNING_CNC",
        },
        headers=admin,
    )
    assert cheap.status_code == 201
    updated = client.patch(
        f"/api/v1/work-centers/{cheap.json()['id']}",
        json={
            "route_capabilities": [capability],
            "max_turning_diameter_mm": "30",
            "machine_rate_per_min": "1",
        },
        headers=admin,
    )
    assert updated.status_code == 200
    calc_path = "/api/v1/calculate/25d-feature"
    response = client.post(calc_path, json=request, headers=headers)
    assert response.status_code == 200, response.text
    automatic = response.json()
    shaft = automatic["report"]["stepped_shaft"]
    stock = shaft["stock"]
    assert stock["purchase"]["diameter_mm"] == automatic["standard_stock_diameter_mm"]
    assert stock["purchase"]["length_mm"] == automatic["blank_length_mm"] == 86
    assert stock["after_sawing"]["length_mm"] == 82
    assert stock["purchase"]["mass_kg"] == automatic["blank_weight_kg"]
    steps = shaft["steps"]
    saw, *turning = steps
    assert saw["operation_code"] == "sawing"
    assert saw["time_status"] == "missing"
    assert saw["resources"]["status"] == "needs_data"
    assert saw["assigned_resource"] is None
    assert all(step["norm_code"] == "TURN_CNC_EXT" for step in turning)
    assert all(
        step["assigned_resource"]["center_code"] == center["code"] for step in turning
    )
    assert all(
        Decimal(operation["machine_rate_per_min"])
        == Decimal(center["machine_rate_per_min"])
        for operation in automatic["operations"]
        if operation["code"] == "TURN_CNC_EXT"
    )
    ledger = automatic["report"]["route_ledger"]
    assert {row["step_id"] for row in ledger["rows"]} >= {
        step["step_id"] for step in steps
    }
    assert all(
        row["operation_indices"]
        for row in ledger["rows"]
        if row["resource"] is not None
    )
    assert (
        sum(step["removed_mm3"] or 0 for step in steps) + shaft["remaining_removed_mm3"]
    ) == pytest.approx(shaft["total_removed_mm3"], abs=0.01)
    assert shaft["total_removed_mm3"] / 1000 == pytest.approx(
        automatic["v_removed_cm3"], abs=0.001
    )
    linked = {
        step_id
        for operation in automatic["operations"]
        for step_id in (operation["route_step_ids"] or [])
    }
    assert {step["step_id"] for step in turning} <= linked
    assert shaft["mesh_sha256"]
    assert any(step["geometry"]["face_ranges"] for step in turning)
    assert shaft["cut_ref"] is not None
    cut_path = f"/api/v1/scad/route-cut/{shaft['cut_ref']}/{saw['step_order']}"
    cut = client.get(cut_path, headers=headers)
    assert cut.status_code == 200, cut.text
    assert cut.json()["volume_mm3"] == saw["removed_mm3"]

    moved_step = turning[-2]["step_id"]
    edited_order = [saw, *turning[:-2], turning[-1], turning[-2]]
    edits = {
        "steps": [
            {
                "step_id": step["step_id"],
                "setup_number": (
                    2 if step["step_id"] == moved_step else step["setup_number"]
                ),
            }
            for step in edited_order
        ],
        "setup_resources": {
            "2": {"center_code": center["code"], "workholding": "Патрон"}
        },
    }
    request["shaft_route_edit"] = edits
    edited = client.post(calc_path, json=request, headers=headers)
    assert edited.status_code == 200, edited.text
    result = edited.json()
    planned = result["report"]["stepped_shaft"]["steps"]
    assert len({step["step_id"] for step in planned}) == len(planned)
    assert planned[-1]["step_id"] == moved_step
    assert planned[-1]["depends_on"] == [planned[-2]["step_id"]]
    assert planned[-1]["setup_number"] == 2
    assert planned[-1]["resource_source"] == "manual"
    assert planned[-1]["assigned_resource"]["center_code"] == center["code"]
    assert result["operations"] == automatic["operations"]
    assert result["price_per_part"] == automatic["price_per_part"]
    assert result["setup_time_min"] == automatic["setup_time_min"]
    assert result["calculation_version"] != automatic["calculation_version"]

    payload = {
        "name": "Контрольный вал с правками маршрута",
        "request": request,
        "status": "draft",
        "expected_calculation_version": result["calculation_version"],
    }
    saved = client.post("/api/v1/quotes", json=payload, headers=headers)
    assert saved.status_code == 201, saved.text
    url = f"/api/v1/quotes/{saved.json()['id']}"
    assert saved.json()["request"]["shaft_route_edit"] == edits
    assert (
        saved.json()["result"]["report"]["route_ledger"]
        == result["report"]["route_ledger"]
    )
    export = client.get(url + "/export.xlsx", headers=headers)
    assert export.status_code == 200
    sheet = load_workbook(BytesIO(export.content))["Техмаршрут"]
    assert "Ведомость переходов" in sheet.parent.sheetnames
    assert sheet["C2"].value == 86 and sheet["C3"].value == 82
    assert sheet.cell(sheet.max_row, 4).value == "Вручную"

    capability["max_part_diameter_mm"] = 30
    assert (
        client.patch(
            center_path, json={"route_capabilities": [capability]}, headers=admin
        ).status_code
        == 200
    )
    current = client.post(calc_path, json=request, headers=headers).json()
    rejected = current["report"]["stepped_shaft"]["steps"][-1]
    assert rejected["resources"]["status"] == "incompatible"
    assert rejected["assigned_resource"] is None
    assert (
        client.post("/api/v1/quotes", json=payload, headers=headers).status_code == 409
    )
    assert (
        client.get(url, headers=headers).json()["result"]["report"] == result["report"]
    )


@requires_openscad
def test_separate_cost_saves_known_charges_in_unpriced_draft(
    client: TestClient,
) -> None:
    headers = {"Authorization": f"Bearer {_login(client)}"}
    request = {
        **T1_SHAFT,
        "scad_code": T1_SHAFT_SCAD,
        "calculation_mode": "separate",
    }
    response = client.post(
        "/api/v1/calculate/25d-feature", json=request, headers=headers
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["price_per_part"] is None
    assert result["batch_total_price"] is None
    report = result["report"]["separate_cost"]
    assert report["time_plan"] is None
    purchase = next(
        line for line in report["lines"] if line["code"] == "material_purchase"
    )
    assert Decimal(purchase["amount"]["batch"]) > 0
    assert report["missing"]
    shaft = result["report"]["stepped_shaft"]
    unassigned = {
        step["step_id"]: step["resources"]["reason"]
        for step in shaft["steps"]
        if step["assigned_resource"] is None
    }
    resources = {
        row["step_id"]: row["reason"]
        for row in result["report"]["recommendations"]
        if row["code"] == "assign_resource"
    }
    assert unassigned and set(resources) == set(unassigned)
    assert all(
        resources[step_id] == reason for step_id, reason in unassigned.items() if reason
    )

    payload = {
        "name": "Раздельный расчёт с пропусками",
        "request": request,
        "expected_calculation_version": result["calculation_version"],
        "status": "final",
    }
    assert (
        client.post("/api/v1/quotes", json=payload, headers=headers).status_code == 422
    )
    payload["status"] = "draft"
    draft_response = client.post("/api/v1/quotes", json=payload, headers=headers)
    assert draft_response.status_code == 201, draft_response.text
    draft = draft_response.json()
    assert draft["price_per_part"] is None and draft["batch_total_price"] is None
    assert draft["result"] == result
    assert draft["decision"]["code"] == "ATTENTION"
    assert draft["decision"]["production_cost_per_unit"] is None
    export = client.get(f"/api/v1/quotes/{draft['id']}/export.xlsx", headers=headers)
    assert export.status_code == 200
    workbook = load_workbook(BytesIO(export.content))
    summary = {row[0]: row[1] for row in workbook.worksheets[0].values if row[0]}
    assert summary["Машинное время Tшт, мин"] is None
    assert summary["Наладка Tпз, мин"] is None
    sheet = workbook["Ведомость"]
    for row in sheet.values:
        if row[0] == "Цена КП":
            assert row[1] is None and row[2] is None
        if row[0] == "Закупка заготовки":
            assert row[1] == float(purchase["amount"]["batch"])


@requires_openscad
def test_separate_cost_prices_and_snapshots_batch_charges(client: TestClient) -> None:
    request = json.loads(
        (Path(__file__).parent / "fixtures" / "t1-report-baseline.json").read_text(
            encoding="utf-8"
        )
    )["request"]
    headers = {"Authorization": f"Bearer {_login(client)}"}
    admin = {"Authorization": f"Bearer {_login_admin(client)}"}
    calc_path = "/api/v1/calculate/25d-feature"
    centers_path = "/api/v1/work-centers"
    legacy = client.post(calc_path, json=request, headers=headers).json()
    centers = client.get(centers_path, headers=admin).json()
    turning = next(row for row in centers if row["code"] == "TURN_CNC_01")
    saw = client.post(
        centers_path,
        headers=admin,
        json={
            "code": "SAW_T1_TEST",
            "name": "Тестовая пила",
            "machine_type": "BANDSAW",
        },
    )
    assert saw.status_code == 201, saw.text
    profile = {
        "operator_rate_per_hour": "600",
        "depreciation_per_hour": "120",
        "electric_power_kw": "10",
        "electric_load_factor": "0.5",
    }
    for row, process, workholding in (
        (saw.json(), "sawing", "Призма"),
        (turning, "turning", "Патрон"),
    ):
        passport = [
            {
                "process": process,
                "workholding": workholding,
                "max_part_diameter_mm": 60,
                "max_part_length_mm": 120,
                "tools": [{"name": "Тестовый инструмент"}],
            }
        ]
        response = client.patch(
            f"{centers_path}/{row['id']}",
            headers=admin,
            json={"split_cost_profile": profile, "route_capabilities": passport},
        )
        assert response.status_code == 200, response.text
    rule = {"percent": "10", "base": ["labor"]}
    policy_config = {
        "name": "Тестовая политика T1",
        "rounding": "HALF_UP",
        "scrap_recovery": "0.7",
        "energy_tariff_per_kwh": "8",
        "material_tzr": {"percent": "2", "base": ["material_purchase"]},
        "additional_labor": rule,
        "contributions": {"percent": "30", "base": ["labor", "additional_labor"]},
        "shop_overhead": rule,
        "plant_overhead": {"percent": "5", "base": ["shop_overhead", "labor"]},
        "commercial": {"percent": "2", "base": ["plant_overhead", "labor"]},
        "floor_articles": ["material_purchase", "scrap_credit", "energy"],
    }
    policy = client.post("/api/v1/cost-policies", headers=admin, json=policy_config)
    assert policy.status_code == 201, policy.text
    actual = {
        **request,
        "calculation_mode": "separate",
        "surface_roughness_ra": 1.6,
        "material_override_reason": "Параметры стали из контрольной сметы по валу.",
    }
    pending = client.post(calc_path, json=actual, headers=headers)
    assert pending.status_code == 200, pending.text
    plan = pending.json()["report"]
    steps = plan["stepped_shaft"]["steps"]
    assert steps[0]["assigned_resource"]["center_code"] == "SAW_T1_TEST"
    assert all(step["assigned_resource"] for step in steps)
    setups = {step["setup_number"] for step in steps}
    expected_step_ids = {step["step_id"] for step in steps}
    assert {
        row["step_id"]
        for row in plan["recommendations"]
        if row["code"] == "confirm_piece_time"
    } == expected_step_ids
    setup_advice = [
        row for row in plan["recommendations"] if row["code"] == "confirm_setup_time"
    ]
    assert len(setup_advice) == len(setups)
    assert all(row["step_id"] in expected_step_ids for row in setup_advice)
    norm_config = {
        "route_key": plan["separate_cost"]["route_key"],
        "steps": {
            step["step_id"]: {
                "minutes_per_part": "6" if index == 0 else "1",
                "operator_fraction": "0.5",
                "tool_basket_code": "TURN_CNC_EXT" if index == 1 else None,
            }
            for index, step in enumerate(steps)
        },
        "setups": {
            str(setup): {"minutes_per_batch": "12", "operator_fraction": "1"}
            for setup in setups
        },
    }
    norms = client.post("/api/v1/shaft-cost-norms", headers=admin, json=norm_config)
    assert norms.status_code == 201, norms.text
    retessellated = client.post(
        calc_path,
        json={
            **actual,
            "scad_code": actual["scad_code"].replace("$fn=96", "$fn=128"),
        },
        headers=headers,
    )
    assert retessellated.status_code == 200, retessellated.text
    other_report = retessellated.json()["report"]
    assert (
        other_report["stepped_shaft"]["mesh_sha256"]
        != plan["stepped_shaft"]["mesh_sha256"]
    )
    assert other_report["separate_cost"]["route_key"] == norm_config["route_key"]
    assert other_report["separate_cost"]["norms"]["version"] == norms.json()["version"]
    saw_group = saw.json()["group_code"]
    without_fund = client.post(calc_path, json=actual, headers=headers)
    assert without_fund.status_code == 200, without_fund.text
    initial_capacity = without_fund.json()["report"]["capacity_load"]
    initial_saw = next(
        row
        for row in initial_capacity["groups"]
        if row["work_center_group"] == saw_group
    )
    assert initial_saw["fund_status"] == "missing"
    assert initial_saw["after_percent"] is None
    assert Decimal(initial_saw["added_minutes"]) == 132
    assert initial_capacity["bottleneck_group"] is None
    fund = client.post(
        "/api/v1/capacity",
        headers=admin,
        json={
            "work_center_group": saw_group,
            "horizon_days": 14,
            "total_fund_minutes": "240",
            "scheduled_minutes": "180",
        },
    )
    assert fund.status_code == 201, fund.text
    fund_path = f"/api/v1/capacity/{fund.json()['id']}"
    mixed = client.post(calc_path, json=actual, headers=headers).json()["report"][
        "capacity_load"
    ]
    other_horizon = next(
        row for row in mixed["groups"] if row["work_center_group"] == saw_group
    )
    assert other_horizon["source_horizon_days"] == 14
    assert other_horizon["fund_status"] == "different_horizon"
    assert other_horizon["before_percent"] is None and mixed["bottleneck_group"] is None
    assert (
        client.patch(fund_path, headers=admin, json={"horizon_days": 30}).status_code
        == 200
    )
    response = client.post(calc_path, json=actual, headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()
    ledger = result["report"]["separate_cost"]
    assert not ledger["missing"], ledger["missing"]
    recommendations = result["report"]["recommendations"]
    assert [row["code"] for row in recommendations] == ["verify_roughness"]
    assert "Ra 1,6" in recommendations[0]["reason"]
    assert ledger["norms"] == norms.json()
    assert ledger["policy"] == policy.json()
    capacity = result["report"]["capacity_load"]
    assert capacity["horizon_days"] == 30
    assert capacity["bottleneck_group"] == saw_group
    groups = {row["work_center_group"]: row for row in capacity["groups"]}
    saw_load = groups[saw_group]
    other_load = groups[turning["group_code"]]
    assert all(row["source_horizon_days"] == 30 for row in groups.values())
    assert saw_load["center_codes"] == ["SAW_T1_TEST"]
    assert Decimal(saw_load["before_percent"]) == 75
    assert Decimal(saw_load["after_percent"]) == 130
    assert Decimal(other_load["before_percent"]) == 30
    added_minutes = sum(Decimal(row["added_minutes"]) for row in groups.values())
    assert added_minutes == Decimal(
        str(result["machine_time_per_unit_min"])
    ) * 20 + 12 * len(setups)
    assert all(
        step["time_status"] == "confirmed"
        for step in result["report"]["stepped_shaft"]["steps"]
    )
    assert len([row for row in ledger["time"] if row["is_setup"]]) == len(setups)
    assert Decimal(str(result["setup_time_total_min"])) == 12 * len(setups)
    time_plan = ledger["time_plan"]
    intervals = time_plan["intervals"]
    assert [interval["step_id"] for interval in intervals[: len(steps)]] == [
        step["step_id"] for step in steps
    ]
    assert Decimal(intervals[0]["start_min"]) == 0
    assert Decimal(intervals[0]["end_min"]) == Decimal("6.6")
    assert all(
        before["end_min"] == after["start_min"] for before, after in pairwise(intervals)
    )
    expected_time = sum(Decimal(interval["duration_min"]) for interval in intervals)
    assert Decimal(intervals[-1]["end_min"]) == expected_time
    assert Decimal(time_plan["time_per_unit_with_setup_min"]) == expected_time
    batch_minutes = sum(
        Decimal(time_plan[key]) for key in ("work_minutes_batch", "setup_minutes_batch")
    )
    assert batch_minutes == expected_time * 20
    assert time_plan["inter_operation_minutes"] == 240
    assert time_plan["working_days"] == math.ceil((batch_minutes + 240) / 480)
    assert result["production_cycle_working_days"] == time_plan["working_days"]
    saw_energy = next(
        row for row in ledger["energy"] if row["step_id"] == steps[0]["step_id"]
    )
    assert Decimal(saw_energy["hours"]) == 2
    assert Decimal(saw_energy["kwh"]) == 10
    assert Decimal(saw_energy["amount"]["batch"]) == 80
    manual_energy = [row for row in ledger["energy"] if row["center_code"] is None]
    assert manual_energy and all(
        Decimal(row["amount"]["batch"]) == 0 for row in manual_energy
    )

    def article(*codes: str) -> Decimal:
        return sum(
            (
                Decimal(line["amount"]["batch"])
                for line in ledger["lines"]
                if line["code"] in codes
            ),
            Decimal("0"),
        )

    saw_labor = next(
        line
        for line in ledger["lines"]
        if line["code"] == "labor" and line["step_id"] == steps[0]["step_id"]
    )
    assert Decimal(saw_labor["amount"]["batch"]) == 600
    assert article("tools") == Decimal("1718.18")
    assert article("additional_labor") == (article("labor") / 10).quantize(
        Decimal(".01")
    )
    production = Decimal(ledger["production"]["batch"])
    assert production == Decimal(ledger["shop"]["batch"]) + article("plant_overhead")
    assert Decimal(ledger["full"]["batch"]) == production + article("commercial")
    assert Decimal(ledger["floor"]["batch"]) == article(
        *policy_config["floor_articles"]
    )
    assert (
        Decimal(result["batch_total_price"])
        == sum(Decimal(line["amount"]["batch"]) for line in ledger["lines"])
        == sum(Decimal(group["amount"]["batch"]) for group in ledger["structure"])
    )
    assert result["price_per_part"] == ledger["price"]["unit"]
    price_unit = Decimal(result["price_per_part"])
    assert price_unit == (Decimal(result["batch_total_price"]) / 20).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )

    ladder = client.post(calc_path + "/ladder", json=actual, headers=headers)
    assert ladder.status_code == 200, ladder.text
    by_batch = {row["batch_size"]: row for row in ladder.json()}
    assert by_batch[20]["batch_total_price"] == result["batch_total_price"]
    assert Decimal(by_batch[1]["price_per_part"]) > Decimal(result["price_per_part"])

    payload = {
        "name": "Раздельный T1, тестовые нормы",
        "request": actual,
        "status": "final",
        "expected_calculation_version": result["calculation_version"],
    }
    saved = client.post("/api/v1/quotes", json=payload, headers=headers)
    assert saved.status_code == 201, saved.text
    assert saved.json()["request"]["cost_policy_version"] == policy.json()["version"]
    url = f"/api/v1/quotes/{saved.json()['id']}"
    replay = client.get(url + "/replay", headers=headers)
    assert replay.status_code == 200 and replay.json()["status"] == "matches", (
        replay.text
    )
    verdict = client.post(
        url + "/decision", json={"target_price_per_unit": "0"}, headers=headers
    )
    assert verdict.status_code == 200, verdict.text
    assert verdict.json()["code"] == "NO_GO"
    assert verdict.json()["production_cost_per_unit"] == ledger["production"]["unit"]
    export = client.get(url + "/export.xlsx", headers=headers)
    assert export.status_code == 200
    workbook = load_workbook(BytesIO(export.content))
    assert workbook["Ведомость"]["B10"].value == float(result["batch_total_price"])
    assert workbook["Энергия"]["K2"].value == 80
    assert workbook["Нормы времени"]["E2"].value == 6
    assert workbook["Гантт и срок"]["B1"].value == float(expected_time)
    assert workbook["Гантт и срок"]["B2"].value == time_plan["working_days"]
    sheet = workbook["Загрузка APS"]
    saw_row = next(
        row for row in sheet.iter_rows(min_row=4) if row[0].value == saw_group
    )
    assert [cell.value for cell in saw_row[5:9]] == [132, 132, 0.75, 1.3]
    assert saw_row[8].data_type == "n" and saw_row[8].number_format == "0.00%"

    assert (
        client.patch(
            fund_path, headers=admin, json={"scheduled_minutes": "60"}
        ).status_code
        == 200
    )
    updated_load = client.post(calc_path, json=actual, headers=headers).json()
    assert updated_load["price_per_part"] == result["price_per_part"]
    assert updated_load["report"]["capacity_load"] != capacity
    assert (
        client.post("/api/v1/quotes", json=payload, headers=headers).status_code == 409
    )
    assert (
        client.get(url, headers=headers).json()["result"]["report"]["capacity_load"]
        == capacity
    )

    missing_power = client.patch(
        f"{centers_path}/{turning['id']}",
        headers=admin,
        json={"split_cost_profile": {**profile, "electric_power_kw": None}},
    )
    assert missing_power.status_code == 200
    incomplete = client.post(calc_path, json=actual, headers=headers).json()
    partial = incomplete["report"]["separate_cost"]
    assert incomplete["price_per_part"] is None
    assert partial["time_plan"] == time_plan
    assert any("электрическая мощность" in reason for reason in partial["missing"])
    assert all(
        row["kwh"] is None and row["amount"]["batch"] is None
        for row in partial["energy"]
        if row["center_code"] == turning["code"]
    )

    changed = client.patch(
        f"{centers_path}/{turning['id']}",
        headers=admin,
        json={"split_cost_profile": {**profile, "electric_power_kw": "20"}},
    )
    assert changed.status_code == 200, changed.text
    assert (
        client.post("/api/v1/quotes", json=payload, headers=headers).status_code == 409
    )
    assert client.get(url, headers=headers).json()["result"] == result
    legacy_after = client.post(calc_path, json=request, headers=headers).json()
    for field in (
        "price_per_part",
        "batch_total_price",
        "machine_time_min",
        "setup_time_min",
    ):
        assert legacy_after[field] == legacy[field]

    _check_turning_cutting_modes(
        client, headers, admin, payload, norm_config, steps[1], turning["id"]
    )
    _check_separate_tool_items(client, headers, admin, payload, norm_config, steps)


def _check_turning_cutting_modes(
    client: TestClient,
    headers: dict[str, str],
    admin: dict[str, str],
    payload: dict,
    norm_config: dict,
    step: dict,
    center_id: int,
) -> None:
    calc_path = "/api/v1/calculate/25d-feature"
    norms_path = "/api/v1/shaft-cost-norms"
    center_path = f"/api/v1/work-centers/{center_id}"
    request = payload["request"]
    before = client.post(calc_path, json=request, headers=headers).json()
    tool = "Тестовый инструмент"
    limits = {
        "cutting_speed_m_min": {"minimum": 120, "maximum": 200},
        "feed_mm_per_rev": {"maximum": 0.25},
        "depth_of_cut_mm": {"maximum": 1.5},
    }
    passport = {
        "process": "turning",
        "workholding": "Патрон",
        "max_part_diameter_mm": 60,
        "max_part_length_mm": 120,
        "tools": [{"name": tool, "turning_limits": limits}],
    }
    center = client.patch(
        center_path,
        headers=admin,
        json={"max_rpm": 1800, "route_capabilities": [passport]},
    )
    assert center.status_code == 200, center.text
    mode = {
        "tool_name": tool,
        "cutting_speed_m_min": 120,
        "spindle_rpm": 1800,
        "feed_mm_per_rev": 0.25,
        "depth_of_cut_mm": 0.5,
        "working_diameter_mm": round(120_000 / (math.pi * 1800), 3),
        "source": "Тестовая техкарта T1",
    }
    step_id = step["step_id"]
    marked_steps = {
        **norm_config["steps"],
        step_id: {**norm_config["steps"][step_id], "cutting_mode": mode},
    }
    published = client.post(
        norms_path, headers=admin, json={**norm_config, "steps": marked_steps}
    )
    assert published.status_code == 201, published.text
    result = client.post(calc_path, json=request, headers=headers).json()
    report = result["report"]
    check = report["stepped_shaft"]["steps"][1]["cutting_mode_check"]
    assert check["issues"] == [] and check["max_rpm"] == 1800
    assert check["calculated_feed_mm_min"] == 450
    assert check["calculated_speed_m_min"] == pytest.approx(120, abs=0.01)
    assert report["separate_cost"]["norms"]["steps"][step_id]["cutting_mode"] == mode
    assert result["price_per_part"] == before["price_per_part"]
    assert result["machine_time_min"] == before["machine_time_min"]

    save = {**payload, "expected_calculation_version": result["calculation_version"]}
    saved = client.post("/api/v1/quotes", json=save, headers=headers)
    assert saved.status_code == 201, saved.text
    url = f"/api/v1/quotes/{saved.json()['id']}"
    export = client.get(url + "/export.xlsx", headers=headers)
    assert export.status_code == 200, export.text
    row = load_workbook(BytesIO(export.content))["Режимы резания"][2]
    assert row[3].value == tool and mode["source"] in row[9].value
    assert [cell.value for cell in row[4:9]] == [120, 1800, 0.25, 0.5, 1800]
    assert all(cell.data_type == "n" for cell in row[4:9])

    inconsistent = {**mode, "cutting_speed_m_min": 140}
    invalid_steps = {
        **marked_steps,
        step_id: {**marked_steps[step_id], "cutting_mode": inconsistent},
    }
    assert (
        client.post(
            norms_path, headers=admin, json={**norm_config, "steps": invalid_steps}
        ).status_code
        == 201
    )
    mismatch = client.post(calc_path, json=request, headers=headers).json()
    assert mismatch["price_per_part"] is None
    assert any("πDn/1000" in reason for reason in mismatch["missing_normatives"])

    limits["feed_mm_per_rev"]["maximum"] = 0.2
    center = client.patch(
        center_path,
        headers=admin,
        json={"max_rpm": 1700, "route_capabilities": [passport]},
    )
    assert center.status_code == 200, center.text
    recalculated = client.post(calc_path, json=request, headers=headers).json()
    notes = recalculated["missing_normatives"]
    assert any("превышают предел" in reason and "1700" in reason for reason in notes)
    assert any("Подача" in reason and "0.2 мм/об" in reason for reason in notes)
    assert recalculated["price_per_part"] is None
    assert recalculated["machine_time_min"] == result["machine_time_min"]
    assert client.post("/api/v1/quotes", json=save, headers=headers).status_code == 409
    save["expected_calculation_version"] = recalculated["calculation_version"]
    assert client.post("/api/v1/quotes", json=save, headers=headers).status_code == 422
    draft = client.post(
        "/api/v1/quotes", json={**save, "status": "draft"}, headers=headers
    )
    assert draft.status_code == 201, draft.text
    assert client.get(url, headers=headers).json()["result"] == result
    assert client.post(norms_path, headers=admin, json=norm_config).status_code == 201


def _check_separate_tool_items(
    client: TestClient,
    headers: dict[str, str],
    admin: dict[str, str],
    payload: dict,
    norm_config: dict,
    steps: list[dict],
) -> None:
    calc_path = "/api/v1/calculate/25d-feature"
    baskets_path = "/api/v1/tool-baskets"
    aggregate = client.post(calc_path, json=payload["request"], headers=headers).json()
    basket = next(
        row
        for row in client.get(baskets_path, headers=admin).json()
        if row["operation_group"] == "TURN_CNC_EXT" and row["material_iso_group"] == "P"
    )
    basket_url = f"{baskets_path}/{basket['id']}"
    plate = {
        "id": "615c72f2-6e04-4c4a-b14a-09a1dc00ca2c",
        "name": "Тестовая пластина",
        "designation": "CNMG 120408",
        "price": "500",
        "resource": "100",
        "resource_unit": "parts",
    }
    holder = {
        "id": "cb693b6f-9dbc-47d9-bc0f-d8769f0ca38b",
        "name": "Тестовая державка",
        "designation": "Тест 25×25",
        "price": "3000",
        "resource": "600",
        "resource_unit": "minutes",
    }
    response = client.patch(basket_url, headers=admin, json={"items": [plate, holder]})
    assert response.status_code == 200, response.text
    refreshed = client.post(calc_path, json=payload["request"], headers=headers).json()
    assert refreshed["batch_total_price"] == aggregate["batch_total_price"]
    assert refreshed["calculation_version"] != aggregate["calculation_version"]
    assert (
        refreshed["rates_snapshot"]["nsi_revision"]
        == aggregate["rates_snapshot"]["nsi_revision"] + 1
    )

    norm_steps = norm_config["steps"]
    first, second = (steps[index]["step_id"] for index in (2, 3))
    use_plate = {"item_id": plate["id"], "quantity": 2}
    use_holder = {"item_id": holder["id"], "quantity": 1}
    selected = {
        **norm_config,
        "steps": {
            **norm_steps,
            first: {
                **norm_steps[first],
                "tool_basket_code": "TURN_CNC_EXT",
                "tool_items": [use_plate, use_holder],
            },
            second: {
                **norm_steps[second],
                "tool_basket_code": "TURN_CNC_EXT",
                "tool_items": [{**use_plate, "quantity": 1}, use_holder],
            },
        },
    }
    norms_path = "/api/v1/shaft-cost-norms"
    duplicated = {
        **selected,
        "steps": {
            **selected["steps"],
            first: {**selected["steps"][first], "tool_items": [use_plate, use_plate]},
        },
    }
    assert client.post(norms_path, headers=admin, json=duplicated).status_code == 422
    publication = client.post(norms_path, headers=admin, json=selected)
    assert publication.status_code == 201, publication.text

    response = client.post(calc_path, json=payload["request"], headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()
    report = result["report"]["separate_cost"]
    assert not report["missing"], report["missing"]
    tools = [row for row in report["lines"] if row["code"] == "tools"]
    named = [line for line in tools if line["tool_item"] is not None]
    assert [(row["step_id"], row["tool_item"]["item_id"]) for row in named] == [
        (first, plate["id"]),
        (first, holder["id"]),
        (second, plate["id"]),
        (second, holder["id"]),
    ]
    assert [Decimal(row["basis"]) for row in named] == [40, 20, 20, 20]
    assert [Decimal(row["amount"]["batch"]) for row in named] == [210, 105, 105, 105]
    assert not [
        row
        for row in tools
        if row["step_id"] in (first, second) and not row["tool_item"]
    ]
    assert Decimal(report["tooling_total"]["batch"]) == Decimal("2243.18")
    assert result["tool_cost"] == report["tooling_total"]["unit"]
    assert sum(Decimal(row["amount"]["batch"]) for row in tools) == Decimal("2243.18")
    save_payload = {
        **payload,
        "name": "Раздельный T1, тест поимённого инструмента",
        "expected_calculation_version": result["calculation_version"],
    }
    saved = client.post("/api/v1/quotes", json=save_payload, headers=headers)
    assert saved.status_code == 201, saved.text
    url = f"/api/v1/quotes/{saved.json()['id']}"
    export = client.get(f"{url}/export.xlsx", headers=headers)
    assert export.status_code == 200, export.text
    sheet = load_workbook(BytesIO(export.content))["Инструмент и оснастка"]
    plate_row = next(row for row in sheet.iter_rows() if row[1].value == plate["name"])
    assert [cell.value for cell in plate_row[4:9]] == [2, 500, 100, "дет.", 40]
    assert [cell.value for cell in plate_row[12:14]] == [210, 10.5]
    assert [cell.value for cell in plate_row[15:19]] == [1, 1.05, 1, 1]
    assert sheet[f"M{sheet.max_row}"].value == 2243.18
    assert sheet[f"N{sheet.max_row}"].value == 112.16

    new_holder = {**holder, "price": "3600"}
    edited = client.patch(
        basket_url,
        headers=admin,
        json={"items": [plate, new_holder], "regrindable": True},
    )
    assert edited.status_code == 200, edited.text
    assert (
        client.post("/api/v1/quotes", json=save_payload, headers=headers).status_code
        == 409
    )
    request = payload["request"]
    worn_request = {**request, "material": {**request["material"], "tool_wear": "1.2"}}
    worn_route = client.post(calc_path, json=worn_request, headers=headers).json()[
        "report"
    ]["separate_cost"]
    publication = client.post(
        norms_path,
        headers=admin,
        json={**selected, "route_key": worn_route["route_key"]},
    )
    assert publication.status_code == 201, publication.text
    recalculated = client.post(calc_path, json=worn_request, headers=headers).json()
    changed = [
        row
        for row in recalculated["report"]["separate_cost"]["lines"]
        if row["tool_item"]
    ]
    assert [row["amount"]["batch"] for row in changed] == [
        "184.80",
        "110.88",
        "92.40",
        "110.88",
    ]
    assert changed[0]["tool_item"]["factors"] == {
        "material_wear": "1.2",
        "replacement": "1.05",
        "regrind_cost": "2.2",
        "regrind_resource": 3,
    }
    assert (
        client.patch(
            basket_url, headers=admin, json={"items": [new_holder]}
        ).status_code
        == 200
    )
    pending = client.post(calc_path, json=request, headers=headers).json()
    assert pending["price_per_part"] is None
    pending_report = pending["report"]["separate_cost"]
    assert pending_report["tooling_total"] == {"batch": None, "unit": None}
    pending_named = [row for row in pending_report["lines"] if row["tool_item"]]
    assert [row["amount"]["batch"] for row in pending_named] == [
        None,
        "92.40",
        None,
        "92.40",
    ]
    assert plate["id"] in pending_named[0]["missing_reason"]
    assert client.get(url, headers=headers).json()["result"] == result


@requires_openscad
def test_shaft_stock_comparison_drives_calculation_and_saved_exports(
    client: TestClient,
) -> None:
    request = json.loads(
        (Path(__file__).parent / "fixtures" / "t1-report-baseline.json").read_text(
            encoding="utf-8"
        )
    )["request"]
    headers = {"Authorization": f"Bearer {_login(client)}"}
    admin = {"Authorization": f"Bearer {_login_admin(client)}"}
    calc_path = "/api/v1/calculate/25d-feature"
    materials_path = "/api/v1/materials"
    material_payload = {
        "grade": "Сталь 45, тест сортамента",
        "iso_group": "P",
        "density_g_cm3": "7.85",
        "machinability_factor": "1",
        "cost_per_kg": "120.50",
        "scrap_price_per_kg": "15.00",
    }
    material = client.post(materials_path, json=material_payload, headers=admin)
    assert material.status_code == 201, material.text
    material_id = material.json()["id"]
    path = f"{materials_path}/{material_id}/round-assortment"
    stock_payload = {"size_mm": "45", "standard": "Тестовый стандарт"}
    assert client.post(path, json=stock_payload, headers=headers).status_code == 403
    ids = {}
    for diameter in (40, 45, 50):
        row = client.post(
            path, json={**stock_payload, "size_mm": str(diameter)}, headers=admin
        )
        assert row.status_code == 201, row.text
        ids[diameter] = row.json()["id"]
    assert client.post(path, json=stock_payload, headers=admin).status_code == 409
    assert [
        Decimal(row["size_mm"]) for row in client.get(path, headers=headers).json()
    ] == [40, 45, 50]

    centers_path = "/api/v1/work-centers"
    centers = client.get(centers_path, headers=headers).json()
    turning = next(row for row in centers if row["code"] == "TURN_CNC_01")
    saw = client.post(
        centers_path,
        headers=admin,
        json={
            "code": "SAW_STOCK_TEST",
            "name": "Тестовая пила",
            "machine_type": "BANDSAW",
        },
    )
    assert saw.status_code == 201, saw.text
    turning_path = f"{centers_path}/{turning['id']}"

    def passport(process: str, diameter: int, holding: str) -> dict[str, object]:
        return {
            "route_capabilities": [
                {
                    "process": process,
                    "max_part_diameter_mm": diameter,
                    "max_part_length_mm": 120,
                    "workholding": holding,
                    "tools": [{"name": "Тестовый инструмент"}],
                }
            ]
        }

    assert (
        client.patch(
            turning_path, headers=admin, json=passport("turning", 60, "Патрон")
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"{centers_path}/{saw.json()['id']}",
            headers=admin,
            json=passport("sawing", 60, "Призма"),
        ).status_code
        == 200
    )
    legacy = client.post(calc_path, json=request, headers=headers)
    assert legacy.status_code == 200, legacy.text
    request["material_id"] = material_id
    default = client.post(calc_path, json=request, headers=headers)
    assert default.status_code == 200, default.text
    automatic = default.json()
    for field in (
        "price_per_part",
        "batch_total_price",
        "v_gross_cm3",
        "machine_time_min",
        "kim",
    ):
        assert automatic[field] == legacy.json()[field]
    comparison = automatic["report"]["stock_comparison"]
    assert comparison["recommended_variant_id"] == f"assortment:{ids[45]}"
    rows = {row["assortment_id"]: row for row in comparison["variants"]}
    assert set(rows) == {None, ids[45], ids[50]}
    assert all(row["applicability"] == "compatible" for row in rows.values())
    assert rows[ids[45]]["purchase_cost_batch"] == rows[None]["purchase_cost_batch"]
    cost50 = Decimal(rows[ids[50]]["purchase_cost_batch"])
    assert cost50 > Decimal(rows[ids[45]]["purchase_cost_batch"])
    assert rows[ids[50]]["kim"] < rows[ids[45]]["kim"]
    assert (
        client.post(
            calc_path, json={**request, "stock_assortment_id": ids[40]}, headers=headers
        ).status_code
        == 422
    )

    selected_request = {**request, "stock_assortment_id": ids[50]}
    response = client.post(calc_path, json=selected_request, headers=headers)
    assert response.status_code == 200, response.text
    selected = response.json()
    comparison = selected["report"]["stock_comparison"]
    advice = next(
        row
        for row in selected["report"]["recommendations"]
        if row["code"] == "compare_stock"
    )
    assert advice["variant_id"] == comparison["recommended_variant_id"]
    assert advice["section"] == "material" and "Ø45" in advice["action"]
    shaft = selected["report"]["stepped_shaft"]
    assert (
        shaft["stock"]["variant_id"]
        == comparison["selected_variant_id"]
        == f"assortment:{ids[50]}"
    )
    assert (
        shaft["stock"]["purchase"]["diameter_mm"]
        == selected["standard_stock_diameter_mm"]
        == 50
    )
    assert shaft["stock"]["purchase"]["length_mm"] == selected["blank_length_mm"] == 86
    assert shaft["stock"]["after_sawing"]["length_mm"] == 82
    assert shaft["stock"]["purchase"]["mass_kg"] == selected["m_gross_kg"]
    assert shaft["steps"][0]["geometry"]["diameter_mm"] == 50
    assert shaft["total_removed_mm3"] / 1000 == pytest.approx(
        selected["v_removed_cm3"], abs=0.001
    )
    assert selected["v_net_cm3"] == automatic["v_net_cm3"]
    assert selected["machine_time_min"] > automatic["machine_time_min"]
    assert selected["price_per_part"] is None
    assert Decimal(selected["production_cost_per_part"]) > Decimal(
        automatic["production_cost_per_part"]
    )
    ladder = client.post(calc_path + "/ladder", json=selected_request, headers=headers)
    assert ladder.status_code == 200, ladder.text
    assert (
        next(row for row in ladder.json() if row["batch_size"] == 20)[
            "batch_total_price"
        ]
        == selected["batch_total_price"]
    )

    split = client.post(
        calc_path,
        json={**selected_request, "calculation_mode": "separate"},
        headers=headers,
    )
    assert split.status_code == 200, split.text
    assert split.json()["price_per_part"] is None
    purchase = next(
        line
        for line in split.json()["report"]["separate_cost"]["lines"]
        if line["code"] == "material_purchase"
    )
    assert Decimal(purchase["amount"]["batch"]) == cost50

    payload = {
        "name": "T1 Ø50 из тестового сортамента",
        "request": selected_request,
        "status": "draft",
        "expected_calculation_version": selected["calculation_version"],
    }
    saved = client.post("/api/v1/quotes", headers=headers, json=payload)
    assert saved.status_code == 201, saved.text
    url = f"/api/v1/quotes/{saved.json()['id']}"
    assert saved.json()["material_id"] == material_id
    export = client.get(url + "/export.xlsx", headers=headers)
    assert "Варианты заготовки" not in load_workbook(BytesIO(export.content)).sheetnames
    with_options = client.get(
        url + "/export.xlsx?include_stock_options=1", headers=headers
    )
    sheet = load_workbook(BytesIO(with_options.content))["Варианты заготовки"]
    choice = next(row for row in sheet.values if row[1] == 50)
    assert choice[8] == float(cost50)
    assert choice[10] == "Да"

    assert (
        client.patch(
            turning_path, headers=admin, json=passport("turning", 48, "Патрон")
        ).status_code
        == 200
    )
    narrower = client.post(calc_path, json=request, headers=headers).json()["report"][
        "stock_comparison"
    ]
    assert narrower["variants"][-1]["assortment_id"] == ids[50]
    assert narrower["variants"][-1]["applicability"] == "incompatible"
    changed = client.patch(
        f"{path}/{ids[50]}",
        headers=admin,
        json={"size_mm": "50", "standard": "Новая версия стандарта"},
    )
    assert changed.status_code == 200, changed.text
    assert (
        client.post("/api/v1/quotes", headers=headers, json=payload).status_code == 409
    )
    assert client.delete(f"{path}/{ids[50]}", headers=admin).status_code == 204
    assert (
        client.post(calc_path, json=selected_request, headers=headers).status_code
        == 422
    )
    archived = client.get(url, headers=headers).json()["result"]["report"]
    assert archived["stock_comparison"] == comparison
    assert advice in archived["recommendations"]


@requires_openscad
def test_preview_suggests_route_for_stepped_shaft(client: TestClient) -> None:
    """Система определения этапов: компилированный вал -> маршрут точения
    со ступенями из нормалей сетки (сценарий А — единый бэкенд-анализ)."""
    token = _login(client)
    code = (
        "union() {\n"
        "  cylinder(h=50, d=40, $fn=64);\n"
        "  translate([0, 0, 50]) cylinder(h=30, d=20, $fn=64);\n"
        "}\n"
    )
    response = client.post(
        "/api/v1/scad/preview",
        json={"scad_code": code},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    route = response.json()["suggested_route"]
    assert route is not None
    assert route["part_family"] == "rod"
    # Заготовка: Ø40 + припуск 2 -> ряд ГОСТ Ø45; L = 80 + рез 4 + торец 2
    assert route["stock_diameter_mm"] == 45.0
    assert route["stock_length_mm"] == 86.0
    codes = {f["operation_code"] for f in route["features"]}
    assert "turning_rough" in codes
    assert "turning_finish" in codes
    # Черновые проходы по убыванию Ø: обдирка Ø45→Ø40 всего вала,
    # затем Ø40→Ø20 только в зоне ступени (верхняя половина)
    rough = [f for f in route["features"] if f["operation_code"] == "turning_rough"]
    assert [round(f["diameter_mm"]) for f in rough] == [40, 20]
    step20 = rough[1]
    assert step20["z_start_mm"] >= 49.0
    # Чистовое точение — по группам Ø: шейка Ø40 и ступень Ø20 чистятся
    # каждая своим размером (у каждой строки свой Ø и своя зона)
    finish = [f for f in route["features"] if f["operation_code"] == "turning_finish"]
    assert sorted(round(f["diameter_mm"]) for f in finish) == [20, 40]
    by_d = {round(f["diameter_mm"]): f for f in finish}
    assert by_d[40]["z_end_mm"] <= 51.0
    assert by_d[20]["z_start_mm"] >= 49.0


@requires_openscad
def test_preview_suggests_route_for_plate(client: TestClient) -> None:
    """Базовое фрезерование плиты оценивается по той же заготовке, что в смете."""
    token = _login(client)
    response = client.post(
        "/api/v1/scad/preview",
        json={"scad_code": "cube([200, 100, 40]);"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    route = response.json()["suggested_route"]
    assert route is not None
    assert route["part_family"] == "plate"
    assert route["stock_box_mm"] == [206.0, 106.0, 46.0]
    assert route["needs_reposition"] is True
    milling = route["features"]
    assert [step["operation_code"] for step in milling] == [
        "face_milling",
        "profile_milling",
        "face_milling",
    ]
    expected_removed = math.prod(route["stock_box_mm"]) - 200 * 100 * 40
    assert sum(step["exact_volume_mm3"] for step in milling) == pytest.approx(
        expected_removed, abs=1
    )
    assert all(step["face_ranges"] for step in milling)
    assert route["chip_volume_balance"]["residual_mm3"] == 0
    calculated = client.post(
        "/api/v1/calculate/25d-feature",
        json={
            **DOCX_CONTRACT,
            "base_template": None,
            "features": [],
            "scad_code": "cube([200, 100, 40]);",
            "blank_shape": "AUTO",
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert calculated.status_code == 200, calculated.text
    assert calculated.json()["stock_box_mm"] == route["stock_box_mm"]


def _login_admin(client: TestClient) -> str:
    response = client.post(
        "/api/v1/auth/login",
        json={"email": ADMIN_EMAIL, "password": PASSWORD},
    )
    assert response.status_code == 200
    return str(response.json()["access_token"])


def _cylinder_stl(radius: float, height: float) -> bytes:
    """Замкнутый бинарный STL-цилиндр (боковая + торцы)."""
    import math
    import struct

    seg = 48

    def ring(z: float) -> list[tuple[float, float, float]]:
        return [
            (
                radius * math.cos(2 * math.pi * i / seg),
                radius * math.sin(2 * math.pi * i / seg),
                z,
            )
            for i in range(seg)
        ]

    lower, upper = ring(0.0), ring(height)
    tris = []
    for i in range(seg):
        j = (i + 1) % seg
        phi = 2 * math.pi * (i + 0.5) / seg
        normal = (math.cos(phi), math.sin(phi), 0.0)
        tris.append((normal, (lower[i], lower[j], upper[j])))
        tris.append((normal, (lower[i], upper[j], upper[i])))
        tris.append(((0.0, 0.0, 1.0), ((0.0, 0.0, height), upper[i], upper[j])))
        tris.append(((0.0, 0.0, -1.0), ((0.0, 0.0, 0.0), lower[j], lower[i])))
    body = b"".join(
        struct.pack(
            "<12fH",
            n[0],
            n[1],
            n[2],
            v[0][0],
            v[0][1],
            v[0][2],
            v[1][0],
            v[1][1],
            v[1][2],
            v[2][0],
            v[2][1],
            v[2][2],
            0,
        )
        for n, v in tris
    )
    return b"\0" * 80 + struct.pack("<I", len(tris)) + body


def test_upload_equipment_warnings(client: TestClient) -> None:
    """Габаритные лимиты оборудования («честность», Этап 3): заготовка
    больше проходного Ø токарной группы — предупреждение в маршруте."""
    admin_headers = {"Authorization": f"Bearer {_login_admin(client)}"}
    centers = client.get("/api/v1/work-centers", headers=admin_headers).json()
    turn = next(c for c in centers if c["code"] == "TURN_CNC_01")
    patched = client.patch(
        f"/api/v1/work-centers/{turn['id']}",
        json={"max_turning_diameter_mm": "100.0"},
        headers=admin_headers,
    )
    assert patched.status_code == 200
    assert patched.json()["max_turning_diameter_mm"] == "100.0"

    token = _login(client)
    response = client.post(
        "/api/v1/scad/upload",
        files={"file": ("fat.stl", _cylinder_stl(55.0, 60.0), "model/stl")},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    route = response.json()["suggested_route"]
    assert route is not None and route["part_family"] == "rod"
    warnings = route.get("equipment_warnings")
    assert warnings, "нет предупреждения о проходном Ø"
    assert any("проходной" in w.lower() for w in warnings)
    # Ø120 < 200: предупреждение об оборотах патрона не требуется
    assert all("обороты" not in w for w in warnings)


def test_suggest_route_canonicalizes_lying_bushing() -> None:
    """Канонизация оси (инцидент «вал внутри круга», этап 2): лежачая
    втулка (ось X) анализируется повёрнутой осью на Z — маршрут строится
    в контракте оси Z, пруток Ø45×310 (не диск Ø≈304), зоны/центр — в
    повёрнутой системе с axis_rotation="x" для разворота на фронте."""
    pytest.importorskip("trimesh")
    pytest.importorskip("manifold3d")
    import trimesh

    from app.api.v1.scad import _suggest_route

    outer = trimesh.creation.cylinder(radius=20.0, height=304.0, sections=48)
    bore = trimesh.creation.cylinder(radius=10.0, height=306.0, sections=48)
    bushing = trimesh.boolean.difference([outer, bore], engine="manifold")
    bushing.apply_translation((0.0, 0.0, 152.0))  # торцы z=0..304
    assert bushing.is_watertight

    lying = bushing.copy()
    # 90° вокруг Y — та же перестановка, что разворачивает бэкенд:
    # (x, y, z) -> (z, y, -x), ось ложится вдоль X
    lying.apply_transform(
        trimesh.transformations.rotation_matrix(math.pi / 2, [0, 1, 0])
    )
    assert tuple(float(v) for v in lying.extents) == pytest.approx((304.0, 40.0, 40.0))

    mesh = scad_metrics.MeshMeasurements(
        extents_mm=(304.0, 40.0, 40.0),
        volume_mm3=abs(float(bushing.volume)),
        area_mm2=float(bushing.area),
        is_watertight=True,
        radial_section_cv=0.006,
    )
    route = _suggest_route(trimesh.exchange.stl.export_stl(lying), mesh)
    assert route is not None
    # Канонизация: маршрут построен в повёрнутой системе (ось детали = Z)
    assert route.axis_rotation == "x"
    assert route.part_family == "rod"
    # Пруток Ø45×310, а не диск Ø≈304 (инцидент «вал внутри круга»)
    assert route.stock_diameter_mm == 45.0
    assert route.stock_length_mm == 310.0
    # Переходы в повёрнутой системе: Ø точения ≈ деталь (40), а не длина
    # вала (304) — прежний баг давал «токарные» зоны Ø≈304 по старому диску
    assert route.features
    assert max(f.diameter_mm for f in route.features) < 60.0
    # Контракт отображения: каждый переход несёт маркер Ø (пунктир
    # approximateZone) — чистовой с diameter=0 был невидим во вьюпорте
    assert all(f.diameter_mm > 0 for f in route.features)
    # Баланс стружки сходится на повёрнутой сетке (геометрический стек есть)
    assert route.chip_volume_balance is not None

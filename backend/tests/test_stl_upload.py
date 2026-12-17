"""Фаза M3 (план «замены шаблонов на модели»): загрузка STL, серверный
import() из хранилища, санитайзер и REWORK-цикл. Парсинг/сохранение не
требуют бинарника; компиляция import() — skipif по его наличию.
"""

import base64
import io
from contextlib import asynccontextmanager
from decimal import Decimal
from importlib import import_module
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.models import Operation, OperationPerformanceRate, ToolBasket
from app.db.models.enums import OperationType
from app.db.session import get_session
from app.services import model_pipeline, scad_compiler
from tests.conftest import ADMIN_EMAIL, MANAGER_EMAIL, PASSWORD

MATERIAL = {
    "iso_group": "P",
    "k_mach_rough": "1.00",
    "k_mach_finish": "1.00",
    "density_g_cm3": "7.85",
    "cost_per_kg": "120.50",
}


def _login(client: TestClient) -> str:
    response = client.post(
        "/api/v1/auth/login",
        json={"email": MANAGER_EMAIL, "password": PASSWORD},
    )
    assert response.status_code == 200
    return str(response.json()["access_token"])


def _cube_stl_bytes(extents: tuple[float, float, float] = (60.0, 60.0, 20.0)) -> bytes:
    """Генерирует бинарный STL-бокс без OpenSCAD (сами байты через trimesh)."""
    import trimesh

    box = trimesh.creation.box(extents=extents)
    buf = io.BytesIO()
    box.export(buf, file_type="stl")
    return buf.getvalue()


@pytest.fixture()
def _stl_storage(tmp_path: object, monkeypatch: pytest.MonkeyPatch) -> object:
    storage = tmp_path  # type: ignore[assignment]
    monkeypatch.setattr(settings, "stl_storage_dir", str(storage))
    return storage


# --- upload -----------------------------------------------------------------------


def test_upload_stl_happy_path(client: TestClient, _stl_storage: object) -> None:
    token = _login(client)
    response = client.post(
        "/api/v1/scad/upload",
        files={"file": ("part.stl", _cube_stl_bytes(), "model/stl")},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["bbox_mm"] == [60.0, 60.0, 20.0]
    assert body["v_net_cm3"] == pytest.approx(72.0, rel=1e-3)
    assert body["detected_morphology"] == "PRISMATIC_MILLING"
    assert body["is_watertight"] is True
    # Файл лежит в хранилище под выданным id
    stl_path = model_pipeline.stl_storage_path(_uuid_of(body["stl_id"]))
    assert stl_path.is_file()


def _uuid_of(value: str) -> object:
    from uuid import UUID as _UUID

    return _UUID(value)


def test_upload_rejects_garbage(client: TestClient, _stl_storage: object) -> None:
    token = _login(client)
    response = client.post(
        "/api/v1/scad/upload",
        files={"file": ("part.stl", b"not an stl at all", "model/stl")},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 422


def test_upload_requires_auth(client: TestClient, _stl_storage: object) -> None:
    response = client.post(
        "/api/v1/scad/upload",
        files={"file": ("part.stl", _cube_stl_bytes(), "model/stl")},
    )
    assert response.status_code == 401


def test_delete_uploaded_stl(client: TestClient, _stl_storage: object) -> None:
    token = _login(client)
    uploaded = client.post(
        "/api/v1/scad/upload",
        files={"file": ("part.stl", _cube_stl_bytes(), "model/stl")},
        headers={"Authorization": f"Bearer {token}"},
    )
    stl_id = uploaded.json()["stl_id"]
    deleted = client.delete(
        f"/api/v1/scad/upload/{stl_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert deleted.status_code == 200
    missing = client.delete(
        f"/api/v1/scad/upload/{stl_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert missing.status_code == 404


# --- санитайзер: серверный import против пользовательского --------------------------


def test_server_import_wrapper_passes_sanitizer() -> None:
    """Единственная легальная форма import(): обёртка конвейера."""
    stl_id = uuid4()
    code = model_pipeline.wrap_stl_import(stl_id)
    scad_compiler._validate_code(code, allow_server_import=True)  # noqa: SLF001


def test_user_import_still_blocked_even_with_flag() -> None:
    with pytest.raises(scad_compiler.ScadCompileError):
        scad_compiler._validate_code(  # noqa: SLF001
            'import("other.stl");', allow_server_import=True
        )
    with pytest.raises(scad_compiler.ScadCompileError):
        scad_compiler._validate_code(
            'import("http://evil/x.stl", convexity=10); import("y.stl", convexity=10);',
            allow_server_import=True,
        )


def test_include_use_blocked_with_server_flag() -> None:
    with pytest.raises(scad_compiler.ScadCompileError):
        scad_compiler._validate_code(  # noqa: SLF001
            "include <evil.scad>", allow_server_import=True
        )


# --- интеграция: REWORK-цикл по загруженной детали -----------------------------------


def test_rework_cycle_uploaded_stl(client: TestClient, _stl_storage: object) -> None:
    """Сценарий Б: STL заказчика + фичи; материал = 0, только фичи и наладка."""
    if not scad_compiler.is_available():
        pytest.skip("OpenSCAD недоступен — интеграционный тест пропущен")
    token = _login(client)
    uploaded = client.post(
        "/api/v1/scad/upload",
        files={"file": ("part.stl", _cube_stl_bytes(), "model/stl")},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert uploaded.status_code == 200
    stl_id = uploaded.json()["stl_id"]

    payload = {
        "project_id": "123e4567-e89b-12d3-a456-426614174000",
        "batch_size": 5,
        "material": MATERIAL,
        "model_stl_id": stl_id,
        "blank_strategy": "REWORK_ONLY",
        "features": [
            {
                "type": "CSG_FEATURE",
                "feature_id": "hole-1",
                "name": "Отв. Ø8 сквозное",
                "process_type": "DRILL_HOLE",
                "primitive": "cylinder(h=40, d=8)",
                # Куб trimesh центрирован: (0,0,0) — центр; цилиндр
                # z∈[-20..20] полностью накрывает толщину [-10..10]
                "translate_xyz": [0.0, 0.0, -20.0],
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
    assert body["material_cost"] == "0.00"
    assert body["detected_morphology"] == "PRISMATIC_MILLING"
    # Сквозное отверстие Ø8 в пластине 20: дельта ≈ π/4·64·20 = 1005 мм³
    assert body["v_removed_cm3"] == pytest.approx(1.005, rel=0.02)
    assert Decimal(body["price_per_part"]) > 0


def test_ladder_rework_by_stl(client: TestClient, _stl_storage: object) -> None:
    if not scad_compiler.is_available():
        pytest.skip("OpenSCAD недоступен — интеграционный тест пропущен")
    token = _login(client)
    uploaded = client.post(
        "/api/v1/scad/upload",
        files={"file": ("part.stl", _cube_stl_bytes((30.0, 30.0, 10.0)), "model/stl")},
        headers={"Authorization": f"Bearer {token}"},
    )
    payload = {
        "project_id": "123e4567-e89b-12d3-a456-426614174000",
        "batch_size": 5,
        "material": MATERIAL,
        "model_stl_id": uploaded.json()["stl_id"],
        "blank_strategy": "REWORK_ONLY",
    }
    response = client.post(
        "/api/v1/calculate/25d-feature/ladder",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200, response.text
    assert len(response.json()) >= 6


def test_unclosed_stl_can_be_viewed_but_cannot_be_quoted(
    client: TestClient, _stl_storage: object
) -> None:
    import trimesh

    if not scad_compiler.is_available():
        pytest.skip("Для расчёта моделей требуется OpenSCAD")
    box = trimesh.creation.box(extents=(40, 30, 15))
    box.update_faces(list(range(len(box.faces) - 1)))
    auth = {"Authorization": f"Bearer {_login(client)}"}
    uploaded = client.post(
        "/api/v1/scad/upload",
        files={"file": ("open.stl", box.export(file_type="stl"), "model/stl")},
        headers=auth,
    )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["valid_for_calculation"] is False
    request = {
        "project_id": str(uuid4()),
        "material": MATERIAL,
        "model_stl_id": uploaded.json()["stl_id"],
    }
    result = client.post("/api/v1/calculate/25d-feature", headers=auth, json=request)
    assert result.status_code == 422
    assert "замкнутая сетка" in result.json()["detail"]
    quote = client.post(
        "/api/v1/quotes",
        json={"name": "Незамкнутая STL", "request": request},
        headers=auth,
    )
    assert quote.status_code == 422


def test_saved_stl_and_route_can_be_restored(
    client: TestClient, _stl_storage: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "openscad_enabled", False)
    auth = {"Authorization": f"Bearer {_login(client)}"}
    stl = _cube_stl_bytes()
    uploaded = client.post(
        "/api/v1/scad/upload",
        files={"file": ("part.stl", stl, "model/stl")},
        headers=auth,
    )
    assert uploaded.status_code == 200, uploaded.text
    model = uploaded.json()
    assert model["valid_for_calculation"] is True
    stl_id = model["stl_id"]
    request = {"project_id": str(uuid4()), "material": MATERIAL, "model_stl_id": stl_id}
    for suffix in ("", "/ladder"):
        calculated = client.post(
            f"/api/v1/calculate/25d-feature{suffix}", headers=auth, json=request
        )
        assert calculated.status_code == 200, calculated.text
    saved = client.post(
        "/api/v1/quotes",
        headers=auth,
        json={
            "name": "STL с данными чертежа",
            "request": request,
            "route_declarations": {"bore_tolerance": "H7"},
        },
    )
    assert saved.status_code == 201, saved.text
    quote_path = f"/api/v1/quotes/{saved.json()['id']}"
    detail = client.get(quote_path, headers=auth).json()
    assert detail["route_declarations"]["bore_tolerance"] == "H7"
    path = f"/api/v1/scad/upload/{stl_id}"
    assert client.delete(path, headers=auth).status_code == 409
    model_pipeline.stl_storage_path(UUID(stl_id)).unlink()
    restored = client.post(
        f"{path}/restore", json=detail["route_declarations"], headers=auth
    )
    assert restored.status_code == 200, restored.text
    body = restored.json()
    assert base64.b64decode(body["stl_base64"]) == stl
    assert body["bbox_mm"] == model["bbox_mm"]
    assert body["suggested_route"]["features"] == model["suggested_route"]["features"]
    exported = client.get(f"{quote_path}/export.xlsx", headers=auth)
    assert exported.status_code == 200, exported.text
    assert exported.content.startswith(b"PK")


def test_prismatic_plan_prices_drilling_on_the_selected_stock(
    client: TestClient, _stl_storage: object
) -> None:
    import trimesh
    from manifold3d import Manifold

    login = client.post(
        "/api/v1/auth/login", json={"email": ADMIN_EMAIL, "password": PASSWORD}
    )
    assert login.status_code == 200
    admin = {"Authorization": f"Bearer {login.json()['access_token']}"}
    for code, size, tariff in [("MILL_SMALL", 60, "1"), ("MILL_FITS", 130, "42")]:
        center = client.post(
            "/api/v1/work-centers",
            json={
                "code": code,
                "name": code,
                "machine_type": "MILLING_3AXIS",
            },
            headers=admin,
        )
        assert center.status_code == 201
        tool = {
            "name": "Инструмент",
            "min_diameter_mm": 1,
            "max_diameter_mm": 70,
            "reach_mm": 75,
        }
        center = client.patch(
            f"/api/v1/work-centers/{center.json()['id']}",
            json={
                "machine_rate_per_min": tariff,
                "route_capabilities": [
                    {
                        "process": process,
                        "workholding": "Тиски",
                        "max_part_diameter_mm": size,
                        "max_part_length_mm": size,
                        "tools": [tool],
                    }
                    for process in ("milling", "drilling")
                ],
            },
            headers=admin,
        )
        assert center.status_code == 200, center.text

    block = Manifold.cube([65, 50, 20])
    hole = Manifold.cylinder(22, 4, circular_segments=48).translate((20, 10, -1))
    side = (
        Manifold.cylinder(52, 4, circular_segments=48)
        .rotate((-90, 0, 0))
        .translate((48, -1, 10))
    )
    body = (block - hole - side).to_mesh()
    stl = trimesh.exchange.stl.export_stl(
        trimesh.Trimesh(vertices=body.vert_properties[:, :3], faces=body.tri_verts)
    )
    auth = {"Authorization": f"Bearer {_login(client)}"}
    uploaded = client.post(
        "/api/v1/scad/upload",
        headers=auth,
        files={"file": ("part.stl", stl, "model/stl")},
    )
    assert uploaded.status_code == 200, uploaded.text
    calculated = client.post(
        "/api/v1/calculate/25d-feature",
        headers=auth,
        json={
            "project_id": str(uuid4()),
            "material": MATERIAL,
            "model_stl_id": uploaded.json()["stl_id"],
            "blank_shape": "AUTO",
            "allowance_mm": 4,
        },
    )
    assert calculated.status_code == 200, calculated.text
    result = calculated.json()
    route = result["report"]["mesh_route"]
    assert result["stock_box_mm"] == route["stock_box_mm"] == [73, 58, 28]
    assert result["required_setups_count"] == 3
    faces = [
        step for step in route["features"] if step["operation_code"] == "face_milling"
    ]
    (facing,) = [row for row in result["operations"] if row["code"] == "MILL_CNC_FACE"]
    assert facing["machine_time_min"] > 0
    assert Decimal(facing["machine_rate_per_min"]) == 42
    assert set(facing["route_step_ids"]) == {step["feature_id"] for step in faces}
    (drill,) = [row for row in result["operations"] if row["code"] == "DRILL_CNC"]
    assert drill["machine_time_min"] > 0
    assert Decimal(drill["machine_rate_per_min"]) == 42
    assert drill["setup_time_min"] == 0
    assert set(drill["route_step_ids"]) == {
        step["feature_id"]
        for step in route["features"]
        if step["operation_code"] == "drilling"
    }
    for row in result["report"]["route_ledger"]["rows"]:
        if row["step_id"] in set(drill["route_step_ids"]) | set(
            facing["route_step_ids"]
        ):
            assert row["resource"]["center_code"] == "MILL_FITS"
            assert row["removed_mm3"] is not None


def test_vmc_passport_prices_a_prismatic_part_in_one_workholding(
    client: TestClient, _stl_storage: object
) -> None:
    import trimesh
    from manifold3d import Manifold

    passport = import_module("migrations.versions.c4d8e2f6a7b1_vmc_route_passport")

    async def seed_milling() -> None:
        overrides = client.app.dependency_overrides
        session_context = asynccontextmanager(overrides[get_session])
        async with session_context() as session:
            for code, q, s, cost, life in (
                ("MILL_CNC_D16", "24", "5", "3800", "45"),
                ("MILL_CNC_D10", "12", "3.5", "2200", "40"),
                ("MILL_CNC_D5", "3.2", "2.1", "900", "35"),
                ("MILL_CNC_D3", "0.45", "0.22", "350", "30"),
            ):
                session.add(
                    Operation(
                        code=code,
                        name=code,
                        operation_type=OperationType.MILLING,
                        work_center_group="MILLING_3AXIS",
                        setup_time_base_min=Decimal("12"),
                        performance_rates=[
                            OperationPerformanceRate(
                                material_iso_group="P",
                                q_rough_cm3_min=Decimal(q),
                                s_finish_dm2_min=Decimal(s),
                            )
                        ],
                    )
                )
                session.add(
                    ToolBasket(
                        operation_group=code,
                        material_iso_group="P",
                        tool_set_cost=Decimal(cost),
                        tool_life_min=Decimal(life),
                        regrindable=True,
                    )
                )
            session.add(
                ToolBasket(
                    operation_group="DRILL_CARBIDE",
                    material_iso_group="P",
                    tool_set_cost=Decimal("26000"),
                    tool_life_min=Decimal("60"),
                    regrindable=True,
                    diameter_from_mm=Decimal("27.0"),
                    diameter_to_mm=Decimal("45.0"),
                )
            )
            await session.commit()

    assert client.portal is not None
    client.portal.call(seed_milling)
    login = client.post(
        "/api/v1/auth/login", json={"email": ADMIN_EMAIL, "password": PASSWORD}
    )
    admin = {"Authorization": f"Bearer {login.json()['access_token']}"}
    created = client.post(
        "/api/v1/work-centers",
        json={"code": "VMC", "name": "ОЦ", "machine_type": "MILLING_3AXIS"},
        headers=admin,
    )
    assert created.status_code == 201, created.text
    saved = client.patch(
        f"/api/v1/work-centers/{created.json()['id']}",
        json={
            "machine_rate_per_min": "35",
            "workspace_x_mm": passport.TRAVELS_MM[0],
            "workspace_y_mm": passport.TRAVELS_MM[1],
            "workspace_z_mm": passport.TRAVELS_MM[2],
            "route_capabilities": passport.CAPABILITIES,
        },
        headers=admin,
    )
    assert saved.status_code == 200, saved.text

    body = Manifold.cube([65, 50, 20])
    for cutter in (
        Manifold.cube([30, 16, 6]).translate((10, 17, 15)),
        Manifold.cube([12, 2.5, 1.0]).translate((40, 20, 19)),
        Manifold.cylinder(22, 4.25, circular_segments=48).translate((50, 12, -1)),
        Manifold.cylinder(22, 4.25, circular_segments=48).translate((50, 38, -1)),
        Manifold.cylinder(22, 15, circular_segments=64).translate((25, 25, -1)),
    ):
        body = body - cutter
    mesh = body.to_mesh()
    stl = trimesh.exchange.stl.export_stl(
        trimesh.Trimesh(mesh.vert_properties[:, :3], mesh.tri_verts)
    )
    auth = {"Authorization": f"Bearer {_login(client)}"}
    uploaded = client.post(
        "/api/v1/scad/upload",
        headers=auth,
        files={"file": ("part.stl", stl, "model/stl")},
    )
    assert uploaded.status_code == 200, uploaded.text
    request = {
        "project_id": str(uuid4()),
        "material": MATERIAL,
        "model_stl_id": uploaded.json()["stl_id"],
        "blank_shape": "AUTO",
        "allowance_mm": 4,
    }
    calculated = client.post(
        "/api/v1/calculate/25d-feature", headers=auth, json=request
    )
    assert calculated.status_code == 200, calculated.text
    result = calculated.json()
    assert result["price_per_part"] is not None, result["missing_normatives"]
    assert result["missing_normatives"] == []
    operations = {row["code"]: row for row in result["operations"]}
    priced = {"MILL_CNC_FACE", "MILL_CNC_D16", "MILL_CNC_D3", "DRILL_CNC"}
    assert set(operations) >= priced, sorted(operations)
    for code in sorted(priced):
        assert Decimal(operations[code]["machine_rate_per_min"]) == 35
        assert operations[code]["pending_reason"] is None
        assert Decimal(operations[code]["tool_cost"]) > 0
        (tool_charge,) = [
            charge for charge in operations[code]["charges"]
            if charge["title"] == "Инструмент"
        ]
        assert tool_charge["source"] == "Инструментальные корзины"
    rows = [row for row in result["report"]["route_ledger"]["rows"] if row["resource"]]
    assert {row["step_id"] for row in rows} == {
        step["feature_id"]
        for step in result["report"]["mesh_route"]["features"]
        if step["operation_code"] != "review"
    }
    assert {row["resource"]["center_code"] for row in rows} == {"VMC"}
    assert {Decimal(row["resource"]["machine_rate_per_min"]) for row in rows} == {35}
    facing = [
        row["resource"]["selected_tool"]
        for row in rows
        if row["operation_code"] == "face_milling"
    ]
    assert set(facing) == {"Торцевая фреза Ø50–63, BT40 · списание по корзине операции"}
    assert len(facing) == 2
    narrow = [
        step
        for step in result["report"]["mesh_route"]["features"]
        if (step["requirements"] or {}).get("max_tool_diameter_mm")
    ]
    assert [step["assigned_resource"]["selected_tool"] for step in narrow] == [
        "Концевая фреза Ø2, BT40 · списание по корзине операции"
    ]
    balance = result["report"]["mesh_route"]["chip_volume_balance"]
    assert balance["accessible_residual_mm3"] is not None
    assert balance["accessible_residual_mm3"] <= balance["residual_mm3"]

    stainless = client.post(
        "/api/v1/calculate/25d-feature",
        headers=auth,
        json={**request, "material": {**MATERIAL, "iso_group": "N"}},
    )
    assert stainless.status_code == 200, stainless.text
    refused = stainless.json()
    assert refused["price_per_part"] is None
    steps = [
        step
        for step in refused["report"]["mesh_route"]["features"]
        if step["operation_code"] != "review"
    ]
    assert all(step["assigned_resource"] is None for step in steps)
    assert any("ISO N" in (step["resources"]["reason"] or "") for step in steps)

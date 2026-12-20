import asyncio
import base64
import hashlib
import importlib.util
import math
import re
import struct
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.domain.engine.costing import RouteCostZone
from app.domain.engine.prismatic_surfaces import REVIEW_STEP
from app.services import mesh_route, step_import
from app.services.part_recognition import RESIDUAL_CONFIRMATION_REASON
from app.services.step_import import StepImportError, convert_step
from tests.conftest import ADMIN_EMAIL, MANAGER_EMAIL, PASSWORD, TECHNOLOGIST_EMAIL

requires_ocp = pytest.mark.skipif(
    importlib.util.find_spec("OCP") is None, reason="Install backend[step]"
)


def _step_file(path: Path, kind: str, unit: str = "MM") -> bytes:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import (
        BRepPrimAPI_MakeBox,
        BRepPrimAPI_MakeCone,
        BRepPrimAPI_MakeCylinder,
        BRepPrimAPI_MakeSphere,
    )
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    def cylinder(x: float, y: float, z: float, radius: float, length: float) -> Any:
        axes = gp_Ax2(gp_Pnt(x, y, z), gp_Dir(0, 0, 1))
        return BRepPrimAPI_MakeCylinder(axes, radius, length).Shape()

    if kind == "shaft":
        shape = BRepAlgoAPI_Fuse(
            cylinder(0, 0, 0, 14, 35), cylinder(0, 0, 35, 10, 25)
        ).Shape()
    elif kind == "bushing":
        shape = BRepAlgoAPI_Cut(
            cylinder(0, 0, 0, 20, 45), cylinder(0, 0, -1, 10, 47)
        ).Shape()
    elif kind == "plate":
        shape = BRepAlgoAPI_Cut(
            BRepPrimAPI_MakeBox(70, 50, 16).Shape(), cylinder(22, 23, -1, 4, 18)
        ).Shape()
    elif kind == "tapered_hole":
        axes = gp_Ax2(gp_Pnt(22, 23, -1), gp_Dir(0, 0, 1))
        cone = BRepPrimAPI_MakeCone(axes, 4, 9, 18).Shape()
        shape = BRepAlgoAPI_Cut(BRepPrimAPI_MakeBox(70, 50, 16).Shape(), cone).Shape()
    elif kind in {"pocket", "slot"}:
        blank = BRepPrimAPI_MakeBox(70, 50, 16).Shape()
        cut = (
            BRepPrimAPI_MakeBox(gp_Pnt(25, 16, 8), 20, 15, 9).Shape()
            if kind == "pocket"
            else BRepPrimAPI_MakeBox(gp_Pnt(28, -1, 8), 8, 24, 9).Shape()
        )
        shape = BRepAlgoAPI_Cut(blank, cut).Shape()
    elif kind == "sphere":
        shape = BRepPrimAPI_MakeSphere(25.0).Shape()
    else:
        shape = BRepPrimAPI_MakeBox(30, 20, 16).Shape()
    writer = STEPControl_Writer()
    assert Interface_Static.SetCVal_s("write.step.unit", unit)
    try:
        assert writer.Transfer(shape, STEPControl_AsIs) == IFSelect_RetDone
        if kind == "multiple_roots":
            assert (
                writer.Transfer(cylinder(60, 0, 0, 10, 25), STEPControl_AsIs)
                == IFSelect_RetDone
            )
        assert writer.Write(str(path)) == IFSelect_RetDone
    finally:
        Interface_Static.SetCVal_s("write.step.unit", "MM")
    return path.read_bytes()


def _assembly_file(
    path: Path, unit: str = "MM", *, single: bool = False, with_surface: bool = False
) -> bytes:
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Ax1, gp_Dir, gp_Pln, gp_Pnt, gp_Trsf, gp_Vec
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.STEPCAFControl import STEPCAFControl_Writer
    from OCP.STEPControl import STEPControl_AsIs
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDocStd import TDocStd_Document
    from OCP.TopLoc import TopLoc_Location
    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    def location(x: float, y: float, z: float, rotation: float = 0) -> Any:
        transform = gp_Trsf()
        transform.SetRotation(gp_Ax1(gp_Pnt(), gp_Dir(0, 0, 1)), rotation)
        transform.SetTranslationPart(gp_Vec(x, y, z))
        return TopLoc_Location(transform)

    def name(label: Any, value: str) -> Any:
        TDataStd_Name.Set_s(label, TCollection_ExtendedString(value))
        return label

    doc = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
    tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    plate = name(tool.AddShape(BRepPrimAPI_MakeBox(30, 20, 16).Shape(), False), "PLATE")
    root = name(tool.NewShape(), "FIXTURE")
    carrier = name(tool.NewShape(), "HOLDER")
    name(tool.AddComponent(carrier, plate, location(12, 13, 14)), "LEFT")
    name(tool.AddComponent(root, carrier, location(200, 40, 60, math.pi / 2)), "UPPER")
    if not single:
        name(tool.AddComponent(root, carrier, location(100, 50, 20)), "LOWER")
        # A separate definition and the same displayed position name.
        other = name(
            tool.AddShape(BRepPrimAPI_MakeBox(40, 20, 16).Shape(), False), "PLATE"
        )
        name(tool.AddComponent(root, other, location(320, 40, 50)), "LEFT")
    if with_surface:
        plane = gp_Pln(gp_Pnt(), gp_Dir(0, 0, 1))
        face = BRepBuilderAPI_MakeFace(plane, 0, 12, 0, 12).Face()
        surface = tool.AddShape(face, False)
        name(tool.AddComponent(root, surface, location(60, 0, 20)), "SURFACE")
    tool.UpdateAssemblies()
    writer = STEPCAFControl_Writer()
    assert Interface_Static.SetCVal_s("write.step.unit", unit)
    try:
        assert writer.Transfer(doc, STEPControl_AsIs)
        assert writer.Write(str(path)) == IFSelect_RetDone
    finally:
        Interface_Static.SetCVal_s("write.step.unit", "MM")
    return path.read_bytes()


@pytest.fixture
def api_headers(client: TestClient) -> dict[str, str]:
    token = client.post(
        "/api/v1/auth/login", json={"email": MANAGER_EMAIL, "password": PASSWORD}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@requires_ocp
@pytest.mark.parametrize(
    ("kind", "extents", "feature_type"),
    [
        ("shaft", [28, 28, 60], "external_cylindrical_step"),
        ("bushing", [40, 40, 45], "cylindrical_bore_wall"),
        ("plate", [70, 50, 16], "hole_through"),
        ("pocket", [70, 50, 16], "pocket"),
        ("slot", [70, 50, 16], "slot"),
    ],
)
def test_step_geometry_and_restoration(
    kind: str,
    extents: list[int],
    feature_type: str,
    client: TestClient,
    api_headers: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "stl_storage_dir", str(tmp_path / "uploads"))
    payload = _step_file(tmp_path / "part.step", kind)
    upload = client.post(
        "/api/v1/scad/upload-step",
        headers=api_headers,
        files={"file": ("part.step", payload)},
    )
    assert upload.status_code == 200, upload.text
    body = upload.json()
    normal = struct.unpack_from("<3f", base64.b64decode(body["stl_base64"]), 84)
    assert sum(value * value for value in normal) == pytest.approx(1, abs=1e-6)
    result = body["recognition"]
    assert result["schema_version"] == "2.0.0"
    assert result["source"]["format"] == "step"
    assert result["source"]["revision_sha256"] == hashlib.sha256(payload).hexdigest()
    assert result["source"]["scale_to_mm"] == 1
    assert result["source"]["face_triangle_ranges"]
    assert result["geometry_summary"]["bbox_dimensions_mm"] == pytest.approx(extents)
    assert any(feature["type"] == feature_type for feature in result["features"])
    if kind in {"pocket", "slot"}:
        (recess,) = (
            feature
            for feature in result["features"]
            if feature["type"] == kind and feature["data_origin"] == ["brep_analytic"]
        )
        assert recess["dimensions"]["depth_mm"] == pytest.approx(8)
        assert len(recess["face_ids"]) == (5 if kind == "pocket" else 4)
        (mesh_recess,) = (
            feature
            for feature in result["features"]
            if feature["type"] == kind
            and feature["data_origin"] == ["brep_mapped_mesh"]
        )
        assert mesh_recess["dimensions"]["depth_mm"] == pytest.approx(8)
        assert mesh_recess["dimensions"]["width_mm"] == pytest.approx(
            15 if kind == "pocket" else 8
        )
        assert mesh_recess["dimensions"]["length_mm"] == pytest.approx(
            20 if kind == "pocket" else 23
        )
        assert any(
            item["recess_kind"] == kind and item["operation_code"] == "milling"
            for item in body["suggested_route"]["features"]
        )
    path = "/api/v1/scad/upload/" + body["stl_id"] + "/restore"
    restored = client.post(path, headers=api_headers)
    assert restored.status_code == 200, restored.text
    assert restored.json()["recognition"] == result
    if kind in {"bushing", "plate"}:
        request = {
            "project_id": str(uuid4()),
            "model_stl_id": body["stl_id"],
            "blank_shape": "AUTO",
            "material": {
                "iso_group": "P",
                "k_mach_rough": "1",
                "k_mach_finish": "1",
                "density_g_cm3": "7.85",
                "cost_per_kg": "120",
            },
        }
        calculation = client.post(
            "/api/v1/calculate/25d-feature", headers=api_headers, json=request
        )
        assert calculation.status_code == 200, calculation.text
        report = calculation.json()
        assert report["calculation_selection"]["geometry_source"] == "step"
        assert report["calculation_selection"]["geometry_method"] == "model"
        assert report["report"]["recognition"]["source"] == result["source"]
    if kind == "bushing":
        purchase = report["round_stock"]["purchase"]
        recognition_stock = report["report"]["recognition"]["stock"]
        preview_stock = result["stock"]["profile_dimensions_mm"]
        assert purchase["diameter_mm"] > preview_stock["diameter"]
        assert recognition_stock["profile_dimensions_mm"] == pytest.approx(
            {"diameter": purchase["diameter_mm"], "length": purchase["length_mm"]}
        )
        assert recognition_stock["stock_volume_mm3"] == pytest.approx(
            purchase["volume_mm3"], abs=0.051
        )
    if kind == "plate":
        assert report["stock_box_mm"] == pytest.approx([76, 56, 22])
        request.update(blank_shape="PLATE", plate_dimensions_mm=[82, 66, 23])
        url = "/api/v1/calculate/25d-feature"
        undersized = client.post(
            url,
            headers=api_headers,
            json={**request, "plate_dimensions_mm": [69, 90, 23]},
        )
        assert undersized.status_code == 422, undersized.text
        assert "оси X" in undersized.json()["detail"]
        incompatible = client.post(
            url, headers=api_headers, json={**request, "blank_shape": "ROUND"}
        )
        assert incompatible.status_code == 422, incompatible.text
        ladder = client.post(url + "/ladder", headers=api_headers, json=request)
        assert ladder.status_code == 200, ladder.text
        assert all(
            row["calculation_selection"]["stock_shape"] == "PLATE"
            for row in ladder.json()
        )
        draft = client.post(
            "/api/v1/quotes",
            headers=api_headers,
            json={"name": "Проверка STEP", "request": request},
        )
        assert draft.status_code == 201, draft.text
        quote_path = f"/api/v1/quotes/{draft.json()['id']}"
        saved = client.get(quote_path, headers=api_headers).json()
        assert saved["request"]["plate_dimensions_mm"] == [82, 66, 23]
        assert saved["result"]["stock_box_mm"] == [82, 66, 23]
        assert saved["result"]["mass_balance"]["purchased_kg"] == pytest.approx(
            82 * 66 * 23 * 7.85e-6
        )
        route = saved["result"]["report"]["mesh_route"]
        assert route["stock_box_mm"] == [82, 66, 23]
        part_volume = result["geometry_summary"]["part_volume_mm3"]
        assert route["chip_volume_balance"]["exact_removed_mm3"] == pytest.approx(
            82 * 66 * 23 - part_volume, abs=2
        )
        assert (
            client.get(quote_path + "/export.xlsx", headers=api_headers).status_code
            == 200
        )
        assert (
            client.get(quote_path + "/replay", headers=api_headers).json()["status"]
            == "matches"
        )


@requires_ocp
def test_step_sphere_imports_watertight(
    client: TestClient,
    api_headers: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The OCCT mesher leaves degenerate triangles on the sphere poles. They
    # used to break mesh watertightness after STL vertex merging, and the
    # import failed with mesh_deviation although volume and extents matched.
    monkeypatch.setattr(settings, "stl_storage_dir", str(tmp_path / "uploads"))
    payload = _step_file(tmp_path / "ball.step", "sphere")
    upload = client.post(
        "/api/v1/scad/upload-step",
        headers=api_headers,
        files={"file": ("ball.step", payload)},
    )
    assert upload.status_code == 200, upload.text
    body = upload.json()
    assert body["is_watertight"] is True
    assert body["valid_for_calculation"] is True
    assert body["v_net_cm3"] == pytest.approx(65.4498, rel=0.005)
    assert body["bbox_mm"] == pytest.approx([50, 50, 50], abs=0.012)
    result = body["recognition"]
    assert result["source"]["format"] == "step"
    assert result["source"]["face_triangle_ranges"]
    assert result["geometry_summary"]["bbox_dimensions_mm"] == pytest.approx(
        [50, 50, 50]
    )
    assert result["geometry_summary"]["part_volume_mm3"] == pytest.approx(
        65449.85, rel=1e-6
    )


@requires_ocp
def test_step_hole_choice_reprices_the_same_region(
    client: TestClient,
    api_headers: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "stl_storage_dir", str(tmp_path / "uploads"))
    upload = client.post(
        "/api/v1/scad/upload-step",
        headers=api_headers,
        files={"file": ("plate.step", _step_file(tmp_path / "plate.step", "plate"))},
    )
    assert upload.status_code == 200, upload.text
    model = upload.json()
    request = {
        "project_id": str(uuid4()),
        "model_stl_id": model["stl_id"],
        "blank_shape": "PLATE",
        "material": {
            "iso_group": "P",
            "k_mach_rough": "1",
            "k_mach_finish": "1",
            "density_g_cm3": "7.85",
            "cost_per_kg": "120",
        },
    }
    url = "/api/v1/calculate/25d-feature"
    initial = client.post(url, headers=api_headers, json=request)
    assert initial.status_code == 200, initial.text
    initial_route = initial.json()["report"]["mesh_route"]
    (hole,) = (
        step for step in initial_route["features"] if step["hole_review_face_ids"]
    )
    choice = {
        "face_ids": hole["hole_review_face_ids"],
        "operation": "hole_milling",
        "basis": "Карта проверки, U1/01",
    }
    review = {
        "mesh_sha256": model["recognition"]["source"]["mesh_sha256"],
        "choices": [choice],
    }
    edited_request = {**request, "step_hole_review": review}
    edited = client.post(url, headers=api_headers, json=edited_request)
    assert edited.status_code == 200, edited.text
    result = edited.json()
    route = result["report"]["mesh_route"]
    (milled,) = (
        step for step in route["features"] if step["operation_code"] == "hole_milling"
    )
    assert milled["feature_id"] == hole["feature_id"]
    assert milled["face_ranges"] == hole["face_ranges"]
    assert milled["exact_volume_mm3"] == hole["exact_volume_mm3"]
    assert milled["requirements"]["process"] == "milling"
    assert milled["requirements"]["tool_diameter_mm"] == 5
    assert milled["method_review"] is False
    assert milled["method_basis"] == choice["basis"]
    assert route["chip_volume_balance"] == initial_route["chip_volume_balance"]
    assert any(
        operation["code"] == "MILL_CNC_D5"
        and hole["feature_id"] in (operation["route_step_ids"] or [])
        for operation in result["operations"]
    )
    (recognized,) = (
        operation
        for setup in result["report"]["recognition"]["setups"]
        for operation in setup["operations"]
        if operation["type"] == "hole_milling"
    )
    assert recognized["method_basis"] == choice["basis"]
    reset = client.post(url, headers=api_headers, json=request)
    assert reset.status_code == 200, reset.text
    (automatic,) = (
        step
        for step in reset.json()["report"]["mesh_route"]["features"]
        if step["feature_id"] == hole["feature_id"]
    )
    assert automatic["operation_code"] == "drilling"
    assert automatic["method_review"] is True
    for bad_review in (
        {**review, "mesh_sha256": "0" * 64},
        {**review, "choices": [{**choice, "face_ids": [999]}]},
    ):
        stale = client.post(
            url, headers=api_headers, json={**request, "step_hole_review": bad_review}
        )
        assert stale.status_code == 422, stale.text
    draft = client.post(
        "/api/v1/quotes",
        headers=api_headers,
        json={"name": "Проверка выбранного способа", "request": edited_request},
    )
    assert draft.status_code == 201, draft.text
    quote_path = f"/api/v1/quotes/{draft.json()['id']}"
    saved = client.get(quote_path, headers=api_headers).json()
    assert saved["request"]["step_hole_review"] == review
    assert (
        client.get(quote_path + "/replay", headers=api_headers).json()["status"]
        == "matches"
    )


@requires_ocp
def test_step_volume_gap_only_allows_a_draft(
    client: TestClient,
    api_headers: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "stl_storage_dir", str(tmp_path / "uploads"))
    upload = client.post(
        "/api/v1/scad/upload-step",
        headers=api_headers,
        files={"file": ("plate.step", _step_file(tmp_path / "plate.step", "plate"))},
    )
    assert upload.status_code == 200, upload.text
    analyze_prismatic = mesh_route.analyze_prismatic

    def volume_gap(*args: Any, **kwargs: Any) -> mesh_route.PrismaticAnalysis:
        analysis = analyze_prismatic(*args, **kwargs)
        assert analysis is not None and analysis.balance is not None
        balance = replace(
            analysis.balance,
            accounted_removal_mm3=analysis.balance.exact_removed_mm3 - 10,
            residual_mm3=0,
        )
        return replace(analysis, balance=balance)

    monkeypatch.setattr(mesh_route, "analyze_prismatic", volume_gap)
    request = {
        "project_id": str(uuid4()),
        "model_stl_id": upload.json()["stl_id"],
        "blank_shape": "PLATE",
        "plate_dimensions_mm": [82, 66, 23],
        "material_override_reason": "Контрольный образец",
        "material": {
            "iso_group": "P",
            "k_mach_rough": "1",
            "k_mach_finish": "1",
            "density_g_cm3": "7.85",
            "cost_per_kg": "120",
        },
    }
    response = client.post(
        "/api/v1/calculate/25d-feature", headers=api_headers, json=request
    )
    assert response.status_code == 200, response.text
    result = response.json()
    recognition = result["report"]["recognition"]
    assert recognition["volume_balance"]["residual_ratio_pct"] == 0
    assert recognition["volume_balance"]["status"] == "review_required"
    reason = "Распределённый съём и остаток не сходятся с булевым съёмом."
    assert reason in result["missing_normatives"]
    payload = {
        "name": "Проверка расхождения баланса",
        "request": request,
        "expected_calculation_version": result["calculation_version"],
    }
    denied = client.post(
        "/api/v1/quotes", headers=api_headers, json={**payload, "status": "final"}
    )
    assert denied.status_code == 422, denied.text
    assert reason in denied.json()["detail"]
    draft = client.post("/api/v1/quotes", headers=api_headers, json=payload)
    assert draft.status_code == 201, draft.text
    assert draft.json()["status"] == "draft"


@requires_ocp
def test_technologist_confirms_only_the_current_step_residual(
    client: TestClient,
    api_headers: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "stl_storage_dir", str(tmp_path / "uploads"))
    upload = client.post(
        "/api/v1/scad/upload-step",
        headers=api_headers,
        files={"file": ("block.step", _step_file(tmp_path / "block.step", "block"))},
    )
    assert upload.status_code == 200, upload.text
    analyst = client.post(
        "/api/v1/auth/login",
        json={"email": TECHNOLOGIST_EMAIL, "password": PASSWORD},
    )
    technologist = {"Authorization": f"Bearer {analyst.json()['access_token']}"}
    admin = client.post(
        "/api/v1/auth/login", json={"email": ADMIN_EMAIL, "password": PASSWORD}
    )
    admin_headers = {"Authorization": f"Bearer {admin.json()['access_token']}"}
    centers = client.get("/api/v1/work-centers", headers=admin_headers).json()
    mill = next(center for center in centers if center["code"] == "MILL_3AX_01")
    resources = client.patch(
        f"/api/v1/work-centers/{mill['id']}",
        headers=admin_headers,
        json={
            "route_capabilities": [
                {
                    "process": "milling",
                    "workholding": "Призма",
                    "max_part_diameter_mm": 160,
                    "max_part_length_mm": 160,
                    "tools": [
                        {
                            "name": "Контрольная фреза",
                            "min_diameter_mm": 1,
                            "max_diameter_mm": 63,
                            "reach_mm": 80,
                        }
                    ],
                }
            ]
        },
    )
    assert resources.status_code == 200, resources.text
    analyze_prismatic = mesh_route.analyze_prismatic
    residual_fraction = 0.01
    other_surface = False

    def measured_residual(*args: Any, **kwargs: Any) -> mesh_route.PrismaticAnalysis:
        analysis = analyze_prismatic(*args, **kwargs)
        assert analysis is not None and analysis.balance is not None
        initial = analysis.balance.exact_removed_mm3
        residual = round(initial * residual_fraction, 1)
        features = tuple(
            replace(
                feature,
                face_ranges=((0, 1),) if other_surface else (),
            )
            if feature.feature_id == REVIEW_STEP
            else feature
            for feature in analysis.plan.features
        )
        exact = tuple(
            residual if feature.feature_id == REVIEW_STEP else volume
            for feature, volume in zip(
                features, analysis.balance.exact_volumes_mm3, strict=True
            )
        )
        return replace(
            analysis,
            plan=replace(analysis.plan, features=features),
            balance=replace(
                analysis.balance,
                accounted_removal_mm3=round(initial - residual, 1),
                residual_mm3=residual,
                exact_volumes_mm3=exact,
            ),
            zones=(
                RouteCostZone(
                    "PRISMATIC_REVIEW",
                    "Оставшиеся поверхности",
                    residual,
                    200 if other_surface else 0,
                    0,
                    "Проверьте оставшиеся поверхности.",
                    (REVIEW_STEP,),
                ),
            ),
        )

    monkeypatch.setattr(mesh_route, "analyze_prismatic", measured_residual)
    request = {
        "project_id": str(uuid4()),
        "model_stl_id": upload.json()["stl_id"],
        "blank_shape": "PLATE",
        "plate_dimensions_mm": [36, 26, 22],
        "material_override_reason": "Контрольный образец",
        "material": {
            "iso_group": "P",
            "k_mach_rough": "1",
            "k_mach_finish": "1",
            "density_g_cm3": "7.85",
            "cost_per_kg": "120",
        },
    }

    def calculate(
        data: dict[str, Any], headers: dict[str, str] = api_headers
    ) -> dict[str, Any]:
        response = client.post(
            "/api/v1/calculate/25d-feature", headers=headers, json=data
        )
        assert response.status_code == 200, response.text
        return response.json()

    initial = calculate(request, technologist)
    assert RESIDUAL_CONFIRMATION_REASON in initial["missing_normatives"]
    before = calculate(request)
    quote_payload = {"name": "Проверка подтверждённого остатка", "status": "final"}
    blocked = client.post(
        "/api/v1/quotes",
        headers=api_headers,
        json={
            **quote_payload,
            "request": request,
            "expected_calculation_version": before["calculation_version"],
        },
    )
    assert blocked.status_code == 422, blocked.text
    assert RESIDUAL_CONFIRMATION_REASON in blocked.json()["detail"]
    approval_url = "/api/v1/calculate/step-residual-approval"
    payload = {
        "request": request,
        "expected_calculation_version": initial["calculation_version"],
        "evidence": "Проверено по утверждённой карте.",
    }
    assert (
        client.post(approval_url, headers=api_headers, json=payload).status_code == 403
    )
    stale = client.post(
        approval_url,
        headers=technologist,
        json={**payload, "expected_calculation_version": "0" * 64},
    )
    assert stale.status_code == 409, stale.text
    approved = client.post(approval_url, headers=technologist, json=payload)
    assert approved.status_code == 200, approved.text
    proof = approved.json()
    accepted_request = {**request, "step_residual_approval": proof}
    accepted = calculate(accepted_request)
    decision = accepted["report"]["step_residual_review"]["decision"]
    assert decision == {
        key: value for key, value in proof.items() if key != "signature"
    }
    assert decision["approved_by_name"] == "Technologist"
    assert accepted["report"]["recognition"]["volume_balance"]["status"] == (
        "technologist_confirmed"
    )
    assert RESIDUAL_CONFIRMATION_REASON not in accepted["missing_normatives"]
    assert accepted["missing_normatives"] == []
    quote = client.post(
        "/api/v1/quotes",
        headers=api_headers,
        json={
            **quote_payload,
            "request": accepted_request,
            "expected_calculation_version": accepted["calculation_version"],
        },
    )
    assert quote.status_code == 201, quote.text
    stored = quote.json()
    assert stored["result"]["report"]["step_residual_review"]["decision"] == decision
    assert stored["request"]["step_residual_approval"] == proof
    replay = client.get(f"/api/v1/quotes/{stored['id']}/replay", headers=api_headers)
    assert replay.json()["status"] == "matches", replay.text
    another_batch = calculate({**accepted_request, "batch_size": 5})
    assert another_batch["report"]["step_residual_review"]["decision"] == decision

    forged = {**proof, "evidence": "Подменённое основание"}
    for changed in (
        {**request, "step_residual_approval": forged},
        {**accepted_request, "plate_dimensions_mm": [37, 26, 22]},
    ):
        result = calculate(changed)
        assert result["report"]["step_residual_review"]["decision"] is None
        assert RESIDUAL_CONFIRMATION_REASON in result["missing_normatives"]

    other_surface = True
    unresolved = calculate(request, technologist)
    approved = client.post(
        approval_url,
        headers=technologist,
        json={
            **payload,
            "expected_calculation_version": unresolved["calculation_version"],
        },
    )
    assert approved.status_code == 200, approved.text
    still_incomplete = {**request, "step_residual_approval": approved.json()}
    result = calculate(still_incomplete)
    assert result["report"]["step_residual_review"]["decision"] is not None
    blocked = client.post(
        "/api/v1/quotes",
        headers=api_headers,
        json={
            **quote_payload,
            "request": still_incomplete,
            "expected_calculation_version": result["calculation_version"],
        },
    )
    assert blocked.status_code == 422, blocked.text
    assert "Проверьте оставшиеся поверхности." in blocked.json()["detail"]

    residual_fraction = 0.03
    critical = calculate(accepted_request, technologist)
    assert critical["report"]["step_residual_review"] is None
    refused = client.post(
        approval_url,
        headers=technologist,
        json={
            **payload,
            "expected_calculation_version": critical["calculation_version"],
            "request": accepted_request,
        },
    )
    assert refused.status_code == 422, refused.text


@requires_ocp
def test_setup_reference_links_current_route_and_preserves_quote(
    client: TestClient,
    api_headers: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "stl_storage_dir", str(tmp_path / "uploads"))
    upload = client.post(
        "/api/v1/scad/upload-step",
        headers=api_headers,
        files={"file": ("plate.step", _step_file(tmp_path / "plate.step", "plate"))},
    )
    assert upload.status_code == 200, upload.text
    model = upload.json()
    request = {
        "project_id": str(uuid4()),
        "model_stl_id": model["stl_id"],
        "blank_shape": "PLATE",
        "material": {
            "iso_group": "P",
            "k_mach_rough": "1",
            "k_mach_finish": "1",
            "density_g_cm3": "7.85",
            "cost_per_kg": "120",
        },
    }
    calculate_url = "/api/v1/calculate/25d-feature"
    response = client.post(calculate_url, headers=api_headers, json=request)
    assert response.status_code == 200, response.text
    baseline = response.json()
    (hole,) = (
        step
        for step in baseline["report"]["mesh_route"]["features"]
        if step["hole_review_face_ids"]
    )
    part = {
        "designation": "TEST-PLATE",
        "step_sha256": model["recognition"]["source"]["revision_sha256"],
    }
    reference = {
        "schema_version": 1,
        "purpose": "route_reference",
        "part": part,
        "source": {"file_name": "sample.pdf", "sha256": "1" * 64},
        "stock": {"length_width_height_mm": [82, 66, 23]},
        "setups": [
            {
                "operations": [
                    {"id": "U1/01", "cam_name": "01_HOLE_MILLING"},
                    {"id": "U1/02", "cam_name": "02_THREAD_MILLING"},
                    {"id": "U1/03", "cam_name": "03_PLANAR_DEBURRING"},
                    {"id": "U1/04", "cam_name": "04_CAVITY_MILL"},
                ]
            }
        ],
        "geometry_links": [
            {
                "operation_id": "U1/01",
                "step_face_ids": hole["hole_review_face_ids"],
                "diameter_mm": hole["diameter_mm"],
                "review_status": "candidate",
                "evidence": "Control case for the hole wall.",
            }
        ],
    }
    attach_url = f"/api/v1/calculate/setup-reference/{model['stl_id']}"
    for different_part in (
        {**part, "step_sha256": "0" * 64},
        {**part, "occurrence_id": "9.1"},
    ):
        stale = client.post(
            attach_url, headers=api_headers, json={**reference, "part": different_part}
        )
        assert stale.status_code == 409, stale.text
    attached = client.post(attach_url, headers=api_headers, json=reference)
    assert attached.status_code == 200, attached.text
    request["setup_reference"] = attached.json()
    preview = client.post(calculate_url, headers=api_headers, json=request)
    assert preview.status_code == 200, preview.text
    preview_result = preview.json()
    mismatch = preview_result["report"]["setup_reference"]
    assert mismatch["status"] == "stock_mismatch"
    assert mismatch["comparison"] is None
    assert mismatch["actual_stock_mm"] == baseline["stock_box_mm"]
    assert preview_result["operations"] == baseline["operations"]
    request["plate_dimensions_mm"] = mismatch["expected_stock_mm"]
    initial = client.post(calculate_url, headers=api_headers, json=request)
    assert initial.status_code == 200, initial.text
    initial_result = initial.json()
    initial_comparison = initial_result["report"]["setup_reference"]["comparison"]
    assert initial_comparison["unlinked_sheet_operations"] == [
        "U1/02",
        "U1/03",
        "U1/04",
    ]
    manual = {
        "operation_id": "U1/02",
        "step_face_ids": hole["hole_review_face_ids"],
        "status": "candidate",
        "evidence": "Проверка общей зоны по траектории.",
    }
    bad_reference = {
        **attached.json(),
        "manual_links": [{**manual, "step_face_ids": [999_999]}],
    }
    invalid = client.post(attach_url, headers=api_headers, json=bad_reference)
    assert invalid.status_code == 422, invalid.text
    assert "999999" in invalid.json()["detail"]
    invalid_calculation = client.post(
        calculate_url,
        headers=api_headers,
        json={**request, "setup_reference": bad_reference},
    )
    assert invalid_calculation.status_code == 422, invalid_calculation.text
    request["setup_reference"] = {
        **attached.json(),
        "manual_links": [
            manual,
            {**manual, "operation_id": "U1/03", "status": "confirmed"},
        ],
    }
    draft = client.post(
        "/api/v1/quotes",
        headers=api_headers,
        json={"name": "Проверка карты наладки", "request": request},
    )
    assert draft.status_code == 201, draft.text
    saved_url = f"/api/v1/quotes/{draft.json()['id']}"
    saved = client.get(saved_url, headers=api_headers).json()
    report = saved["result"]["report"]["setup_reference"]
    assert saved["request"]["setup_reference"] == request["setup_reference"]
    assert report["status"] == "compared"
    assert report["source"]["file_name"] == "sample.pdf"
    check, link, confirmed = report["comparison"]["geometry_checks"]
    assert check["status"] == "process_differs"
    assert check["geometry_link_status"] == "candidate"
    (candidate,) = check["route_candidates"]
    assert link["manual_status"] == "candidate"
    assert link["status"] == "geometry_only"
    assert link["route_candidates"] == [candidate]
    assert confirmed["manual_status"] == "confirmed"
    assert report["comparison"]["unlinked_sheet_operations"] == ["U1/04"]
    assert saved["result"]["operations"] == initial_result["operations"]
    assert (
        saved["result"]["report"]["mesh_route"]["chip_volume_balance"]
        == initial_result["report"]["mesh_route"]["chip_volume_balance"]
    )
    assert any(
        step["feature_id"] in candidate["target_feature_ids"]
        and step["hole_review_face_ids"] == hole["hole_review_face_ids"]
        for step in saved["result"]["report"]["mesh_route"]["features"]
    )
    assert (
        client.get(saved_url + "/replay", headers=api_headers).json()["status"]
        == "matches"
    )


@requires_ocp
def test_multibody_step_reports_review(
    client: TestClient, api_headers: dict[str, str], tmp_path: Path
) -> None:
    response = client.post(
        "/api/v1/scad/upload-step",
        headers=api_headers,
        files={
            "file": (
                "multi.step",
                _step_file(tmp_path / "multi.step", "multiple_roots"),
            )
        },
    )
    assert response.status_code == 422, response.text
    assert response.headers["X-Recognition-Status"] == "review_required"
    assert response.headers["X-Recognition-Reason"] == "multiple_bodies"


@requires_ocp
@pytest.mark.parametrize(("unit", "scale"), [("MM", 1), ("INCH", 25.4)])
def test_step_assembly_selects_nested_occurrence_and_keeps_source(
    unit: str,
    scale: float,
    client: TestClient,
    api_headers: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uploads = tmp_path / "uploads"
    monkeypatch.setattr(settings, "stl_storage_dir", str(uploads))
    data = _assembly_file(tmp_path / "assembly.step", unit)
    files = {"file": ("assembly.step", data)}
    endpoint = "/api/v1/scad/upload-step"
    catalog = client.post(endpoint, headers=api_headers, files=files)
    assert catalog.status_code == 200, catalog.text
    assert not uploads.exists()
    body = catalog.json()
    assert body["kind"] == "assembly"
    assert body["revision_sha256"] == hashlib.sha256(data).hexdigest()
    assert len(body["positions"]) == 3
    upper, lower, separate = body["positions"]
    assert upper["name"] == lower["name"] == separate["name"] == "LEFT"
    assert upper["assembly_path"] == "FIXTURE / UPPER"
    assert lower["assembly_path"] == "FIXTURE / LOWER"
    assert upper["definition_id"] == lower["definition_id"] != separate["definition_id"]
    assert [position["multiplicity"] for position in body["positions"]] == [2, 2, 1]
    for row, expected in zip(
        upper["transform_mm"],
        ((0, -1, 0, 187), (1, 0, 0, 52), (0, 0, 1, 74)),
        strict=True,
    ):
        assert row == pytest.approx(expected, abs=1e-6)
    selection = {
        "occurrence_id": upper["occurrence_id"],
        "revision_sha256": body["revision_sha256"],
    }
    upload = client.post(endpoint, headers=api_headers, files=files, data=selection)
    assert upload.status_code == 200, upload.text
    imported = upload.json()
    recognition = imported["recognition"]
    source = recognition["source"]
    assert source["assembly_position"] == {
        k: v for k, v in upper.items() if k != "review_reason"
    }
    assert source["revision_sha256"] == body["revision_sha256"]
    assert source["scale_to_mm"] == scale
    assert recognition["geometry_summary"]["bbox_dimensions_mm"] == pytest.approx(
        [30, 20, 16]
    )
    assert recognition["geometry_summary"]["part_volume_mm3"] == pytest.approx(9600)
    stl = base64.b64decode(imported["stl_base64"])
    points = [
        point
        for offset in range(84, len(stl), 50)
        for point in struct.iter_unpack("<3f", stl[offset + 12 : offset + 48])
    ]
    assert [min(axis) for axis in zip(*points, strict=True)] == pytest.approx([0, 0, 0])
    stl_id = imported["stl_id"]
    assert list(uploads.rglob("*.step"))[0].read_bytes() == data
    restored = client.post(f"/api/v1/scad/upload/{stl_id}/restore", headers=api_headers)
    assert restored.status_code == 200, restored.text
    assert restored.json()["recognition"] == recognition
    request = {
        "project_id": str(uuid4()),
        "model_stl_id": stl_id,
        "blank_shape": "AUTO",
        "batch_size": 5,
        "material": {
            "iso_group": "P",
            "k_mach_rough": "1",
            "k_mach_finish": "1",
            "density_g_cm3": "7.85",
            "cost_per_kg": "120",
        },
    }
    draft = client.post(
        "/api/v1/quotes",
        headers=api_headers,
        json={"name": "Позиция STEP", "request": request},
    )
    assert draft.status_code == 201, draft.text
    quote_path = f"/api/v1/quotes/{draft.json()['id']}"
    saved = client.get(quote_path, headers=api_headers).json()
    assert saved["request"]["batch_size"] == 5
    assert saved["result"]["report"]["recognition"]["source"] == source
    assert (
        client.get(quote_path + "/replay", headers=api_headers).json()["status"]
        == "matches"
    )


@requires_ocp
def test_step_assembly_selection_requires_matching_revision(
    client: TestClient, api_headers: dict[str, str], tmp_path: Path
) -> None:
    data = _assembly_file(tmp_path / "single_occurrence.step", single=True)
    files = {"file": ("assembly.step", data)}
    endpoint = "/api/v1/scad/upload-step"
    catalog = client.post(endpoint, headers=api_headers, files=files)
    assert catalog.status_code == 200, catalog.text
    body = catalog.json()
    assert body["kind"] == "assembly"
    (item,) = body["positions"]
    assert item["multiplicity"] == 1
    selection = {"occurrence_id": item["occurrence_id"], "revision_sha256": "0" * 64}
    stale = client.post(endpoint, headers=api_headers, files=files, data=selection)
    assert stale.status_code == 409, stale.text
    assert stale.headers["X-Recognition-Reason"] == "revision_mismatch"
    selection = {"occurrence_id": "999", "revision_sha256": body["revision_sha256"]}
    unknown = client.post(endpoint, headers=api_headers, files=files, data=selection)
    assert unknown.status_code == 422, unknown.text
    assert unknown.headers["X-Recognition-Reason"] == "unknown_occurrence"


@requires_ocp
def test_step_assembly_rejects_external_documents(
    client: TestClient, api_headers: dict[str, str], tmp_path: Path
) -> None:
    data = _assembly_file(tmp_path / "external.step")
    definition = re.search(rb"#(\d+) = PRODUCT_DEFINITION\(", data)
    assert definition is not None
    data = data.replace(
        b"ENDSEC;\nEND-ISO-10303-21;",
        b"#9001=DOCUMENT_TYPE('digital');\n"
        b"#9002=DOCUMENT_FILE('outside.step','',$,#9001,'',$);\n"
        b"#9003=APPLIED_DOCUMENT_REFERENCE(#9002,'',(#"
        + definition[1]
        + b"));\nENDSEC;\nEND-ISO-10303-21;",
    )
    assert b"#9003" in data
    response = client.post(
        "/api/v1/scad/upload-step",
        headers=api_headers,
        files={"file": ("external.step", data)},
    )
    assert response.status_code == 422, response.text
    assert response.headers["X-Recognition-Reason"] == "external_references"


@requires_ocp
def test_step_assembly_surface_position_stays_in_review(
    client: TestClient, api_headers: dict[str, str], tmp_path: Path
) -> None:
    data = _assembly_file(tmp_path / "surface.step", single=True, with_surface=True)
    endpoint = "/api/v1/scad/upload-step"
    files = {"file": ("surface.step", data)}
    catalog = client.post(endpoint, headers=api_headers, files=files)
    assert catalog.status_code == 200, catalog.text
    body = catalog.json()
    solid, surface = body["positions"]
    assert solid["review_reason"] is None
    assert surface["name"] == "SURFACE"
    assert surface["review_reason"]
    selection = {
        "occurrence_id": surface["occurrence_id"],
        "revision_sha256": body["revision_sha256"],
    }
    upload = client.post(endpoint, headers=api_headers, files=files, data=selection)
    assert upload.status_code == 422, upload.text
    assert upload.headers["X-Recognition-Reason"] == "occurrence_review_required"


@requires_ocp
def test_step_inspection_preserves_faces_when_route_exceeds_triangle_limit(
    client: TestClient,
    api_headers: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.domain.engine import prismatic_route

    monkeypatch.setattr(settings, "stl_storage_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(prismatic_route, "MAX_FACES", 10)
    payload = _step_file(tmp_path / "plate.step", "tapered_hole")
    response = client.post(
        "/api/v1/scad/upload-step",
        headers=api_headers,
        files={"file": ("plate.step", payload)},
    )
    assert response.status_code == 200, response.text
    model = response.json()
    recognition = model["recognition"]
    inspection = recognition["step_inspection"]
    assert inspection["route_triangle_limit"] == 10
    assert inspection["initial_triangle_count"] is None
    mesh = base64.b64decode(model["stl_base64"])
    assert inspection["triangle_count"] == (len(mesh) - 84) // 50 > 10
    (face_id,) = inspection["unresolved_face_ids"]
    (face_range,) = [
        (start, end)
        for id_, start, end in recognition["source"]["face_triangle_ranges"]
        if id_ == face_id
    ]
    assert 0 <= face_range[0] < face_range[1] <= inspection["triangle_count"]
    assert recognition["source"]["mesh_sha256"] == hashlib.sha256(mesh).hexdigest()
    assert recognition["volume_balance"]["status"] == "unmeasured"
    restored = client.post(
        f"/api/v1/scad/upload/{model['stl_id']}/restore", headers=api_headers
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["recognition"]["step_inspection"] == inspection


@requires_ocp
def test_step_import_compacts_dense_mesh_with_the_original_face_ids(
    client: TestClient,
    api_headers: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.domain.engine import prismatic_route
    from app.services.step_import import _save_step

    monkeypatch.setattr(settings, "stl_storage_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(prismatic_route, "MAX_FACES", 500)
    data = _step_file(tmp_path / "plate.step", "plate")
    original_stl, original = convert_step(data)
    original_id = _save_step(data, original_stl, original)
    response = client.post(
        "/api/v1/scad/upload-step",
        headers=api_headers,
        files={"file": ("plate.step", data)},
    )
    assert response.status_code == 200, response.text
    model = response.json()
    recognition = model["recognition"]
    source = recognition["source"]
    inspection = recognition["step_inspection"]
    assert (
        0 < inspection["triangle_count"] <= 500 < inspection["initial_triangle_count"]
    )
    assert inspection["route_triangle_limit"] is None
    assert source["mesh_angle_rad"] > original.source.mesh_angle_rad
    assert source["mesh_deviation_mm"] == original.source.mesh_deviation_mm
    assert source["revision_sha256"] == original.source.revision_sha256
    assert [face for face, _, _ in source["face_triangle_ranges"]] == [
        face for face, _, _ in original.source.face_triangle_ranges
    ]
    assert recognition["geometry_summary"]["part_volume_mm3"] == pytest.approx(
        original.brep.part_volume_mm3
    )
    restored = client.post(
        f"/api/v1/scad/upload/{model['stl_id']}/restore", headers=api_headers
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["recognition"]["step_inspection"] == inspection
    prepared = client.post(
        f"/api/v1/scad/upload/{original_id}/prepare-step-route", headers=api_headers
    )
    assert prepared.status_code == 200, prepared.text
    assert prepared.json()["stl_id"] not in (str(original_id), model["stl_id"])
    assert prepared.json()["recognition"]["source"] == source
    old = client.post(f"/api/v1/scad/upload/{original_id}/restore", headers=api_headers)
    assert old.status_code == 200, old.text
    assert base64.b64decode(old.json()["stl_base64"]) == original_stl


@requires_ocp
@pytest.mark.parametrize("timed_out", [False, True])
def test_step_import_keeps_primary_mesh_when_compaction_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, timed_out: bool
) -> None:
    from app.domain.engine import prismatic_route
    from app.services import step_import

    monkeypatch.setattr(prismatic_route, "MAX_FACES", 500)
    data = _step_file(tmp_path / "plate.step", "plate")
    original, metadata = convert_step(data)
    assert metadata.source.face_triangle_ranges[-1][2] > 500
    run = subprocess.run
    script = """
from app.services import step_worker

tessellate = step_worker._tessellate

def fail_compaction(solid, path, **kwargs):
    if path.name == "compact.stl":
        raise RuntimeError("Compact tessellation failed")
    return tessellate(solid, path, **kwargs)

step_worker._tessellate = fail_compaction
step_worker.main()
"""

    def fail_after_primary(
        arguments: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[bytes]:
        assert arguments[-1] == "--compact-if-over=500"
        completed = run([arguments[0], "-c", script, *arguments[3:]], **kwargs)
        job = Path(arguments[3])
        assert completed.returncode != 0
        assert (job / "result.json").is_file()
        assert (job / "phase").read_text(encoding="ascii") == "compact_tessellation"
        if timed_out:
            raise subprocess.TimeoutExpired(arguments, kwargs["timeout"])
        return completed

    monkeypatch.setattr(subprocess, "run", fail_after_primary)
    prepared = step_import.prepare_step_upload(data, None, None)
    assert not isinstance(prepared, step_import.StepAssemblyCatalog)
    stl, _, result = prepared
    assert stl == original
    assert result == metadata


@requires_ocp
def test_step_timeout_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    data = _step_file(tmp_path / "wait.step", "shaft")
    monkeypatch.setattr(settings, "step_timeout_s", 0.0001)
    with pytest.raises(StepImportError, match=r"Лимит: 0\.0001 с") as error:
        convert_step(data)
    assert error.value.code == "timeout"
    assert "STEP worker timeout: phase=" in caplog.text


@requires_ocp
def test_step_tessellation_timeout_retries_loose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Таймаут в фазе тесселяции — повтор один раз в режиме --loose.

    Многовитковая резьба мешается дольше базового бюджета; повтор получает
    ускоренный месер и удвоенный бюджет, сетка остаётся с ослабленным допуском.
    """
    import json

    calls: list[tuple[list[str], float]] = []

    def fake_launch(
        job: Path,
        data: bytes,
        occurrence_id: str | None,
        options: list[str],
        timeout_s: float,
        *,
        compact: bool = False,
    ) -> StepImportError | None:
        calls.append((list(options), timeout_s))
        (job / "phase").write_text("tessellation", encoding="ascii")
        if len(calls) == 1:
            return StepImportError("timeout", "Превышено время обработки STEP.")
        result = {
            "source": {
                "units_original": "MILLIMETRE",
                "mesh_angle_rad": 0.12,
            },
            "report": {
                "part_family": "turning_candidate",
                "bounds_mm": [[0.0, 0.0, 0.0], [10.0, 10.0, 10.0]],
                "part_volume_mm3": 1000.0,
                "surface_area_mm2": 600.0,
                "features": [],
                "unresolved_face_ids": [],
            },
            "mesh_deviation_mm": 0.01,
            "face_triangle_ranges": [[1, 0, 12]],
        }
        (job / "result.json").write_text(json.dumps(result), encoding="utf-8")
        (job / "model.stl").write_bytes(b"\0" * 84 + struct.pack("<I", 12))
        return None

    monkeypatch.setattr(step_import, "_launch_worker", fake_launch)
    meshes = step_import._run_step_job(b"ISO-10303-21; step", None, None)
    assert calls == [
        ([], settings.step_timeout_s),
        (["--loose"], 2 * settings.step_timeout_s),
    ]
    _, metadata = meshes.primary
    assert metadata.source.mesh_deviation_mm == pytest.approx(0.01)
    assert metadata.source.mesh_angle_rad == pytest.approx(0.12)


@requires_ocp
def test_step_worker_loose_mode_reports_looser_tessellation(
    tmp_path: Path,
) -> None:
    """Режим --loose: Watson-месер, допуск 0,01 мм и угол 0,12 рад."""
    import json
    import sys

    import trimesh

    from app.services import step_worker

    data = _step_file(tmp_path / "loose.step", "shaft")
    job = tmp_path / "loose-job"
    job.mkdir()
    (job / "source.step").write_bytes(data)
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.services.step_worker",
            str(job),
            str(settings.step_worker_memory_mb),
            "--loose",
        ],
        cwd=Path(__file__).resolve().parents[2],
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0
    result = json.loads((job / "result.json").read_text(encoding="utf-8"))
    assert result.get("error_code") is None
    assert result["mesh_deviation_mm"] == pytest.approx(
        step_worker.LOOSE_MESH_DEVIATION_MM
    )
    assert result["source"]["mesh_angle_rad"] == pytest.approx(
        step_worker.COMPACT_MESH_ANGLE_RAD
    )
    assert result["face_triangle_ranges"]
    mesh = trimesh.load_mesh(str(job / "model.stl"))
    assert mesh.is_watertight
    assert mesh.volume == pytest.approx(result["report"]["part_volume_mm3"], rel=0.005)


def test_coaxial_cylinders_use_axis_offset_and_length() -> None:
    import numpy as np

    from app.domain.engine.step_brep import Cylinder, _coaxial_mask

    cylinder = Cylinder(
        1, np.zeros(3), np.array([0.0, 0.0, 1.0]), (0.0, 2.0), 1.0, True
    )
    tilt = 5e-7
    axes = np.array(
        [[0, 0, 1], [0, 0, -1], [0, 0, 1], [tilt, 0, 1], [tilt, 0, 1], [0, 1, 0]]
    )
    origins = np.array(
        [[0, 0, 0], [0, 0, -5], [0.001, 0, 0], [0, 0, 0], [0, 0, 0], [0, 0, 0]]
    )
    lengths = np.array([2, 4, 2, 2, 100, 2])
    assert _coaxial_mask(cylinder, axes, origins, lengths, 1e-5).tolist() == [
        True,
        True,
        False,
        True,
        False,
        False,
    ]


@requires_ocp
def test_step_inches_are_normalized(tmp_path: Path) -> None:
    data = _step_file(tmp_path / "inch.step", "plate", unit="INCH")
    _, meta = convert_step(data)
    assert meta.source.scale_to_mm == 25.4
    minimum, maximum = meta.brep.bounds_mm
    assert [b - a for a, b in zip(minimum, maximum, strict=True)] == pytest.approx(
        [70, 50, 16], abs=0.01
    )


def _solid_measure(
    path: Path, data: bytes
) -> tuple[int, list[float], list[float], float]:
    """Число тел, габариты и объём STEP, прочитанного заново в миллиметрах."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    path.write_bytes(data)
    reader = STEPControl_Reader()
    assert reader.ReadFile(str(path)) == IFSelect_RetDone
    assert reader.TransferRoots() == 1
    shape = reader.OneShape()
    solids = TopExp_Explorer(shape, TopAbs_SOLID)
    count = 0
    while solids.More():
        count += 1
        solids.Next()
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box, False)
    values = box.Get()
    properties = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, properties)
    return count, list(values[:3]), list(values[3:]), properties.Mass()


@pytest.mark.parametrize(
    ("kind", "extents", "volume"),
    [("block", [30, 20, 16], 9600.0), ("plate", [70, 50, 16], 55195.752)],
)
@requires_ocp
def test_editor_step_is_one_body_in_calculation_coordinates(
    kind: str,
    extents: list[float],
    volume: float,
    api_headers: dict[str, str],
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "stl_storage_dir", str(tmp_path / "uploads"))
    data = _step_file(tmp_path / "part.step", kind)
    upload = client.post(
        "/api/v1/scad/upload-step",
        headers=api_headers,
        files={"file": ("part.step", data)},
    )
    assert upload.status_code == 200, upload.text
    stl_id = UUID(upload.json()["stl_id"])
    exported, metadata = asyncio.run(step_import.export_editor_step(stl_id))
    assert exported.startswith(b"ISO-10303-21;")
    assert b"MILLI." in exported and b"INCH" not in exported
    assert metadata == step_import.load_metadata(stl_id)
    count, minimum, maximum, measured = _solid_measure(
        tmp_path / "editor.step", exported
    )
    assert count == 1
    assert minimum == pytest.approx([0, 0, 0], abs=1e-3)
    assert maximum == pytest.approx(extents, abs=1e-3)
    assert measured == pytest.approx(volume, rel=1e-4)


@requires_ocp
def test_editor_step_of_assembly_position_drops_the_placement(
    api_headers: dict[str, str],
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uploads = tmp_path / "uploads"
    monkeypatch.setattr(settings, "stl_storage_dir", str(uploads))
    data = _assembly_file(tmp_path / "assembly.step", "INCH")
    files = {"file": ("assembly.step", data)}
    catalog = client.post(
        "/api/v1/scad/upload-step", headers=api_headers, files=files
    ).json()
    upper = catalog["positions"][0]
    upload = client.post(
        "/api/v1/scad/upload-step",
        headers=api_headers,
        files=files,
        data={
            "occurrence_id": upper["occurrence_id"],
            "revision_sha256": catalog["revision_sha256"],
        },
    )
    assert upload.status_code == 200, upload.text
    stl_id = UUID(upload.json()["stl_id"])
    exported, metadata = asyncio.run(step_import.export_editor_step(stl_id))
    position = metadata.source.assembly_position
    assert position is not None
    assert position.occurrence_id == upper["occurrence_id"]
    assert position.assembly_path == upper["assembly_path"] == "FIXTURE / UPPER"
    for row, expected in zip(position.transform_mm, upper["transform_mm"], strict=True):
        assert row == pytest.approx(expected)
    count, minimum, maximum, measured = _solid_measure(
        tmp_path / "editor.step", exported
    )
    # The occurrence is rotated and moved in the assembly; the editor receives
    # the body where the calculation measures it: at the definition origin.
    assert count == 1
    assert minimum == pytest.approx([0, 0, 0], abs=1e-3)
    assert maximum == pytest.approx([30, 20, 16], abs=1e-3)
    assert measured == pytest.approx(9600, rel=1e-4)


@requires_ocp
def test_step_source_copy_requires_the_same_mesh(
    api_headers: dict[str, str],
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "stl_storage_dir", str(tmp_path / "uploads"))
    data = _step_file(tmp_path / "plate.step", "plate")
    upload = client.post(
        "/api/v1/scad/upload-step",
        headers=api_headers,
        files={"file": ("plate.step", data)},
    )
    assert upload.status_code == 200, upload.text
    stl_id = UUID(upload.json()["stl_id"])
    metadata = step_import.load_metadata(stl_id)
    assert metadata is not None

    with pytest.raises(StepImportError) as error:
        asyncio.run(step_import.export_editor_step(uuid4()))
    assert error.value.code == "step_not_found"

    # A changed mesh does not inherit the STEP snapshot.
    target = step_import.stl_storage_path(uuid4())
    target.write_bytes(b"changed")
    assert step_import.copy_step_source(stl_id, UUID(target.stem)) is None
    assert not target.with_suffix(".step").exists()

    target.write_bytes(base64.b64decode(upload.json()["stl_base64"]))
    assert step_import.copy_step_source(stl_id, UUID(target.stem)) == metadata
    assert target.with_suffix(".step").read_bytes() == data
    assert step_import.load_metadata(UUID(target.stem)) == metadata
    assert step_import.copy_step_source(uuid4(), UUID(target.stem)) is None

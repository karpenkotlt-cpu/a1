import hashlib
import json
import struct
import sys
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import trimesh
from fastapi.testclient import TestClient
from manifold3d import Manifold, OpType

from app.core.config import settings
from app.domain.dto.recognition import (
    PartRecognitionResult,
    RecognitionOperation,
    RecognitionSetup,
    RecognitionSource,
)
from app.domain.dto.tool_access import AxialMotion, ToolAssembly
from app.domain.engine.tool_access import check_tool_access, read_closed_stl
from app.services.model_pipeline import stl_storage_path
from scripts.check_tool_access import main
from tests.conftest import MANAGER_EMAIL, PASSWORD
from tests.test_step_recognition import _step_file, requires_ocp


def pocket_fixture() -> tuple[Manifold, Manifold, Manifold, Manifold, Manifold]:
    stock = Manifold.cube((40, 40, 20))
    cavity = Manifold.cube((10, 10, 17)).translate((15, 15, 4))
    part = Manifold.batch_boolean([stock, cavity], OpType.Subtract)
    top_clamp = Manifold.cube((18, 6, 5)).translate((25, 17, 20))
    side_clamp = Manifold.cube((5, 6, 7)).translate((40, 17, 0))
    return stock, cavity, part, top_clamp, side_clamp


def motion() -> AxialMotion:
    return AxialMotion(
        tip_end_mm=(20, 20, 5),
        axis_toward_holder=(0, 0, 1),
        travel_mm=22,
        clearance_mm=0.2,
        phase="approach",
    )


def tool(stickout_mm: float = 17, cutting_length_mm: float = 4) -> ToolAssembly:
    return ToolAssembly(
        cutter_diameter_mm=4,
        cutting_length_mm=cutting_length_mm,
        shank_diameter_mm=4,
        stickout_mm=stickout_mm,
        holder_diameter_mm=14,
        holder_length_mm=25,
    )


def test_deep_pocket_blocks_holder_and_accepts_reachable_tool() -> None:
    _, _, part, _, clamp = pocket_fixture()
    geometry = {"finished_part": part, "workpiece": part, "fixtures": {"side": clamp}}
    short = check_tool_access(motion(), tool(8), **geometry)
    assert {(hit.component, hit.obstacle) for hit in short} == {("holder", "workpiece")}
    assert check_tool_access(motion(), tool(), **geometry) == []


def test_fixture_switch_and_rotated_access() -> None:
    _, _, part, top_clamp, side_clamp = pocket_fixture()
    hits = check_tool_access(
        motion(),
        tool(),
        finished_part=part,
        workpiece=part,
        fixtures={"top": top_clamp},
    )
    assert {(hit.component, hit.obstacle, hit.fixture_id) for hit in hits} == {
        ("holder", "fixture", "top")
    }

    angle = (0, 90, 0)
    rotated_part = part.rotate(angle)
    rotated_motion = AxialMotion.model_validate(
        {
            **motion().model_dump(),
            "tip_end_mm": [5, 20, -20],
            "axis_toward_holder": [1, 0, 0],
        }
    )
    assert (
        check_tool_access(
            rotated_motion,
            tool(),
            finished_part=rotated_part,
            workpiece=rotated_part,
            fixtures={"side": side_clamp.rotate(angle)},
        )
        == []
    )


def test_cutting_only_allows_planned_removal_and_protects_the_part() -> None:
    stock, cavity, part, _, clamp = pocket_fixture()
    geometry = {"finished_part": part, "workpiece": stock, "fixtures": {"side": clamp}}
    cutter = tool(22, 20)
    assert check_tool_access(motion(), cutter, **geometry)

    cutting = motion().model_copy(update={"phase": "cutting"})
    with pytest.raises(ValueError, match="объём съёма требуется"):
        check_tool_access(cutting, cutter, **geometry)
    assert check_tool_access(cutting, cutter, allowed_removal=cavity, **geometry) == []
    wrong_tip = cutting.model_copy(update={"tip_end_mm": (24.5, 20, 5)})
    hits = check_tool_access(wrong_tip, cutter, allowed_removal=stock, **geometry)
    assert {(hit.component, hit.obstacle) for hit in hits} == {
        ("cutter", "finished_part")
    }


def test_fixtures_must_be_present_and_must_not_penetrate_the_stock() -> None:
    _, _, part, _, clamp = pocket_fixture()
    with pytest.raises(ValueError, match="оснастки"):
        check_tool_access(
            motion(), tool(), finished_part=part, workpiece=part, fixtures={}
        )
    hits = check_tool_access(
        motion(),
        tool(),
        finished_part=part,
        workpiece=part,
        fixtures={"clamp": clamp.translate((-1, 0, 0))},
    )
    assert {(hit.component, hit.obstacle) for hit in hits} == {("setup", "fixture")}

    with pytest.raises(ValueError, match="не вмещает"):
        check_tool_access(
            motion(),
            tool(),
            finished_part=part,
            workpiece=part.translate((50, 0, 0)),
            fixtures={"side": clamp},
        )


def mesh_reference(folder: Path, name: str, body: Manifold) -> dict[str, str]:
    mesh = body.to_mesh64()
    data = trimesh.Trimesh(
        vertices=mesh.vert_properties,
        faces=mesh.tri_verts,
        process=False,
    ).export(file_type="stl")
    assert isinstance(data, bytes)
    path = folder / f"{name}.stl"
    path.write_bytes(data)
    return {"stl": path.name, "revision_sha256": hashlib.sha256(data).hexdigest()}


def access_cases(folder: Path) -> list[dict[str, Any]]:
    stock, cavity, part, top_clamp, side_clamp = pocket_fixture()
    part_ref = mesh_reference(folder, "part", part)
    stock_ref = mesh_reference(folder, "stock", stock)
    cavity_ref = mesh_reference(folder, "cavity", cavity)
    top_ref = mesh_reference(folder, "top-clamp", top_clamp)
    side_ref = mesh_reference(folder, "side-clamp", side_clamp)
    baseline = {
        "operation_id": "OP-10",
        "source_reference": "Синтетический контроль кармана",
        "finished_part": part_ref,
        "workpiece": part_ref,
        "motion": motion().model_dump(mode="json"),
        "tool": tool().model_dump(mode="json"),
    }
    return [
        {
            **baseline,
            "name": "Короткий вылет",
            "setup_id": "S-01",
            "fixtures": {"side": side_ref},
            "tool": tool(8).model_dump(mode="json"),
        },
        {
            **baseline,
            "name": "Верхний прижим",
            "setup_id": "S-02",
            "fixtures": {"top": top_ref},
        },
        {
            **baseline,
            "name": "Боковой прижим",
            "setup_id": "S-03",
            "fixtures": {"side": side_ref},
        },
        {
            **baseline,
            "name": "Разрешённый съём",
            "setup_id": "S-03",
            "fixtures": {"side": side_ref},
            "workpiece": stock_ref,
            "motion": {**baseline["motion"], "phase": "cutting"},
            "tool": tool(22, 20).model_dump(mode="json"),
            "allowed_removal": cavity_ref,
        },
    ]


def test_access_command_checks_mesh_setup_and_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cases = access_cases(tmp_path)
    cases.append(
        {
            **cases[2],
            "name": "Изменённая ревизия",
            "fixtures": {
                "side": {**cases[2]["fixtures"]["side"], "revision_sha256": "0" * 64}
            },
        }
    )
    cases.extend(
        [
            {**cases[2], "name": "Переход другого установа", "setup_id": "S-04"},
            {
                **cases[2],
                "name": "Другая сетка детали",
                "finished_part": cases[3]["workpiece"],
            },
        ]
    )
    recognition = PartRecognitionResult(
        part_id=uuid4(),
        source=RecognitionSource(
            format="step",
            revision_sha256="a" * 64,
            mesh_sha256=cases[0]["finished_part"]["revision_sha256"],
            units_original="MM",
        ),
        setups=[
            RecognitionSetup(
                setup_id=setup,
                operations=[
                    RecognitionOperation(
                        op_id="OP-10",
                        sequence=10,
                        type="milling",
                        target_feature_ids=[],
                    )
                ],
            )
            for setup in ("S-01", "S-02", "S-03")
        ],
    )
    snapshot = tmp_path / "quote.json"
    snapshot.write_text(
        json.dumps(
            {"result": {"report": {"recognition": recognition.model_dump(mode="json")}}}
        ),
        encoding="utf-8",
    )
    manifest = tmp_path / "access.json"
    report_file = tmp_path / "report.json"
    manifest.write_text(json.dumps({"cases": cases}), encoding="utf-8-sig")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "check_tool_access",
            str(manifest),
            "--output",
            str(report_file),
            "--calculation",
            str(snapshot),
        ],
    )
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 1
    result = json.loads(report_file.read_bytes())
    assert result["status"] == "incomplete"
    assert [row["status"] for row in result["cases"]] == [
        "blocked",
        "blocked",
        "clear",
        "clear",
        "incomplete",
        "incomplete",
        "incomplete",
    ]
    assert result["calculation_source"]["revision_sha256"] == "a" * 64
    assert result["cases"][1]["collisions"][0]["fixture_id"] == "top"
    assert "SHA-256" in result["cases"][-3]["detail"]
    assert "отсутствует" in result["cases"][-2]["detail"]
    assert "снимка" in result["cases"][-1]["detail"]


def test_open_stl_cannot_be_used_as_collision_geometry() -> None:
    mesh = trimesh.creation.box()
    mesh.update_faces(list(range(11)))
    with pytest.raises(ValueError, match="замкнутая"):
        read_closed_stl(mesh.export(file_type="stl"))


def test_closed_binary_stl_reuses_vertex_grid_without_trimesh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mesh = trimesh.creation.box(extents=(2, 4, 8)).apply_translation((1, 2, 4))
    data = bytearray(mesh.export(file_type="stl"))
    data[:5] = b"solid"  # A binary STL may also start with this word.
    for offset in range(96, 132, 4):
        if struct.unpack_from("<f", data, offset)[0] == 0:
            struct.pack_into("<f", data, offset, 2.5e-9)
            break
    else:
        pytest.fail("Expected a coordinate on a box face at zero.")

    def unexpected_reader(*args: object, **kwargs: object) -> None:
        pytest.fail("A closed binary STL should use the lightweight reader.")

    monkeypatch.setattr(trimesh, "load_mesh", unexpected_reader)
    assert read_closed_stl(bytes(data)).volume() == pytest.approx(64)


def test_closed_ascii_stl_remains_supported() -> None:
    mesh = trimesh.creation.box(extents=(2, 4, 8))
    data = mesh.export(file_type="stl_ascii").encode("ascii")
    assert read_closed_stl(data).volume() == pytest.approx(64)


@pytest.mark.parametrize("invert_all", [False, True])
def test_incorrect_stl_winding_cannot_confirm_access(invert_all: bool) -> None:
    mesh = trimesh.creation.box()
    if invert_all:
        mesh.invert()
    else:
        mesh.faces[0] = mesh.faces[0][::-1]
    with pytest.raises(ValueError, match="согласованным обходом"):
        read_closed_stl(mesh.export(file_type="stl"))


@requires_ocp
def test_step_calculation_keeps_blocked_tool_access_as_draft(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "stl_storage_dir", str(tmp_path / "uploads"))
    login = client.post(
        "/api/v1/auth/login", json={"email": MANAGER_EMAIL, "password": PASSWORD}
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    step = client.post(
        "/api/v1/scad/upload-step",
        headers=headers,
        files={"file": ("block.step", _step_file(tmp_path / "block.step", "block"))},
    )
    assert step.status_code == 200, step.text
    step_model = step.json()
    request = {
        "project_id": str(uuid4()),
        "model_stl_id": step_model["stl_id"],
        "blank_shape": "PLATE",
        "plate_dimensions_mm": [36, 26, 22],
        "material_override_reason": "Контрольная плита",
        "material": {
            "iso_group": "P",
            "k_mach_rough": "1",
            "k_mach_finish": "1",
            "density_g_cm3": "7.85",
            "cost_per_kg": "120",
        },
    }

    def calculate(data: dict[str, Any]) -> dict[str, Any]:
        response = client.post(
            "/api/v1/calculate/25d-feature", headers=headers, json=data
        )
        assert response.status_code == 200, response.text
        return response.json()

    def upload_fixture(name: str, position: tuple[int, int, int]) -> dict[str, str]:
        fixture = trimesh.creation.box(extents=[6, 6, 6])
        fixture.apply_translation(position)
        response = client.post(
            "/api/v1/scad/upload",
            headers=headers,
            files={"file": (f"{name}.stl", fixture.export(file_type="stl"))},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        return {"stl_id": data["stl_id"], "revision_sha256": data["mesh_sha256"]}

    reference = calculate(request)["report"]["recognition"]
    source = reference["source"]
    setup = reference["setups"][0]
    operation = setup["operations"][0]
    top = upload_fixture("top", (15, 10, 32))
    side = upload_fixture("side", (38, 10, 7))
    condition = {
        "name": "Проверка подвода",
        "setup_id": setup["setup_id"],
        "operation_id": operation["op_id"],
        "operation_type": operation["type"],
        "target_feature_ids": operation["target_feature_ids"],
        "source_reference": "Синтетический контроль",
        "workpiece": {
            "stl_id": step_model["stl_id"],
            "revision_sha256": source["mesh_sha256"],
        },
        "fixtures": {"top": top},
        "motion": {**motion().model_dump(mode="json"), "tip_end_mm": [15, 10, 18]},
        "tool": tool().model_dump(mode="json"),
    }
    plan = {
        "step_sha256": source["revision_sha256"],
        "mesh_sha256": source["mesh_sha256"],
        "plate_dimensions_mm": request["plate_dimensions_mm"],
        "cases": [condition],
    }
    attach_url = f"/api/v1/calculate/step-tool-access/{step_model['stl_id']}"
    attached = client.post(attach_url, headers=headers, json=plan)
    assert attached.status_code == 200, attached.text
    wrong_mesh = client.post(
        attach_url, headers=headers, json={**plan, "mesh_sha256": "0" * 64}
    )
    assert wrong_mesh.status_code == 409, wrong_mesh.text

    checked_request = {**request, "step_tool_access": plan}
    blocked = calculate(checked_request)
    access = blocked["report"]["step_tool_access"]
    assert access["status"] == "blocked"
    assert access["cases"][0]["collisions"][0]["fixture_id"] == "top"
    assert any("коллизия" in reason for reason in blocked["missing_normatives"])
    quote = {
        "name": "Контроль доступа",
        "request": checked_request,
        "expected_calculation_version": blocked["calculation_version"],
    }
    refused = client.post(
        "/api/v1/quotes", headers=headers, json={**quote, "status": "final"}
    )
    assert refused.status_code == 422, refused.text
    assert "коллизия" in refused.json()["detail"]
    draft = client.post("/api/v1/quotes", headers=headers, json=quote)
    assert draft.status_code == 201, draft.text
    assert draft.json()["result"]["report"]["step_tool_access"] == access

    clear_plan = {**plan, "cases": [{**condition, "fixtures": {"side": side}}]}
    clear_request = {**request, "step_tool_access": clear_plan}
    clear = calculate(clear_request)
    assert clear["report"]["step_tool_access"]["status"] == "clear"
    assert clear["missing_normatives"] == calculate(request)["missing_normatives"]
    saved = client.post(
        "/api/v1/quotes",
        headers=headers,
        json={
            **quote,
            "request": clear_request,
            "expected_calculation_version": clear["calculation_version"],
        },
    )
    assert saved.status_code == 201, saved.text
    fixture_id = UUID(side["stl_id"])
    assert stl_storage_path(fixture_id, saved=True).is_file()
    stl_storage_path(fixture_id).unlink()
    assert calculate(clear_request)["report"]["step_tool_access"]["status"] == "clear"

    changed = calculate({**clear_request, "plate_dimensions_mm": [37, 26, 22]})
    assert changed["report"]["step_tool_access"]["status"] == "incomplete"
    assert any(
        "отличается от рассчитанной плиты" in reason
        for reason in changed["missing_normatives"]
    )

    monkeypatch.setattr(settings, "step_timeout_s", 0.001)
    slow = calculate(clear_request)
    assert slow["report"]["step_tool_access"]["status"] == "incomplete"
    assert "Превышено время проверки доступа инструмента." in slow["missing_normatives"]

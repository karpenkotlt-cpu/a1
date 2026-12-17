import base64
import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from manifold3d import Manifold

from app.core.config import settings
from scripts.benchmark_step_api import load_inputs, run
from tests.conftest import MANAGER_EMAIL, PASSWORD
from tests.test_step_recognition import _step_file, requires_ocp
from tests.test_tool_access import mesh_reference, motion, tool


def build_benchmark_sample(folder: Path, client: httpx.Client) -> Path:
    step_path = folder / "block.step"
    step = client.post(
        "scad/upload-step",
        files={"file": (step_path.name, _step_file(step_path, "block"))},
    )
    assert step.status_code == 200, step.text
    upload = step.json()
    model_id = upload["stl_id"]
    request = {
        "project_id": str(uuid4()),
        "model_stl_id": model_id,
        "blank_shape": "PLATE",
        "plate_dimensions_mm": [36, 26, 22],
        "material_override_reason": "Синтетический замер",
        "material": {
            "iso_group": "P",
            "k_mach_rough": "1",
            "k_mach_finish": "1",
            "density_g_cm3": "7.85",
            "cost_per_kg": "120",
        },
    }
    try:
        calculated = client.post("calculate/25d-feature", json=request)
        assert calculated.status_code == 200, calculated.text
        result = calculated.json()
    finally:
        assert client.delete(f"scad/upload/{model_id}").is_success
    (folder / "calculation.json").write_text(
        json.dumps({"request": request, "result": result}, ensure_ascii=False),
        encoding="utf-8",
    )
    (folder / "part.stl").write_bytes(base64.b64decode(upload["stl_base64"]))
    part = {"stl": "part.stl", "revision_sha256": upload["mesh_sha256"]}
    setup = result["report"]["recognition"]["setups"][0]
    operation = setup["operations"][0]
    fixtures = {
        "top": Manifold.cube((6, 6, 6), center=True).translate((15, 10, 32)),
        "side": Manifold.cube((6, 6, 6), center=True).translate((38, 10, 7)),
    }
    cases = []
    for name, expected in (("top", "blocked"), ("side", "clear")):
        access_file = f"{name}-access.json"
        fixture = mesh_reference(folder, f"{name}-clamp", fixtures[name])
        entry = {
            "name": name,
            "setup_id": setup["setup_id"],
            "operation_id": operation["op_id"],
            "source_reference": "Синтетический замер осевого подвода",
            "finished_part": part,
            "workpiece": part,
            "fixtures": {name: fixture},
            "motion": {**motion().model_dump(mode="json"), "tip_end_mm": [15, 10, 18]},
            "tool": tool().model_dump(mode="json"),
        }
        (folder / access_file).write_text(
            json.dumps({"cases": [entry]}, ensure_ascii=False), encoding="utf-8"
        )
        cases.append(
            {
                "name": name,
                "step": step_path.name,
                "calculation": "calculation.json",
                "access": access_file,
                "expected_checks": {name: expected},
            }
        )
    path = folder / "benchmark-api.json"
    path.write_text(json.dumps(cases, indent=2), encoding="utf-8")
    return path


@requires_ocp
def test_api_benchmark_times_expected_collisions_and_removes_uploaded_files(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = tmp_path / "uploads"
    monkeypatch.setattr(settings, "stl_storage_dir", str(storage))
    client.base_url = httpx.URL("http://testserver/api/v1/")
    auth = client.post(
        "auth/login", json={"email": MANAGER_EMAIL, "password": PASSWORD}
    )
    assert auth.status_code == 200, auth.text
    client.headers["Authorization"] = f"Bearer {auth.json()['access_token']}"
    manifest_path = build_benchmark_sample(tmp_path, client)
    _, cases, assets = load_inputs(manifest_path)
    result = run(client, cases, assets, concurrency=2, warmups=0, repeats=1)
    assert result["status"] == "complete", result
    assert result["summary"]["status_counts"] == {"ok": 2}
    assert result["summary"]["upload_p95_seconds"] > 0
    assert result["summary"]["calculation_p95_seconds"] > 0
    assert [sample["access_status"] for sample in result["samples"]] == [
        "blocked",
        "clear",
    ]
    assert result["samples"][0]["draft_required"] is True
    assert list(storage.iterdir()) == []

    cases[0].config.expected_checks["top"] = "clear"
    unexpected = run(client, cases[:1], assets, concurrency=1, warmups=0, repeats=1)
    assert unexpected["status"] == "incomplete"
    assert unexpected["summary"]["status_counts"] == {"unexpected_access": 1}
    assert unexpected["summary"]["p95_success_seconds"] is None
    assert list(storage.iterdir()) == []

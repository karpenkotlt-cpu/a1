import json
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient

from app.core.config import settings
from app.services.model_pipeline import stl_storage_path
from app.services.solidcraft import Revision, _save_revision
from tests.conftest import MANAGER_EMAIL
from tests.test_quotes import _auth, _login


@pytest.mark.parametrize("modeled", [False, True])
def test_edited_cad_keeps_threading_in_axial_route_and_blocks_final_price(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, modeled: bool
) -> None:
    monkeypatch.setattr(settings, "stl_storage_dir", str(tmp_path / "mesh"))
    monkeypatch.setattr(settings, "cad_storage_dir", str(tmp_path / "cad"))
    # Stepped through passage with an open annular groove at its narrow end.
    contour = np.array(
        [
            [18, -15],
            [18, -7],
            [15, -7],
            [15, 8],
            [12, 8],
            *([[12, z] for z in np.linspace(8, 15, 113)[1:-1]] if modeled else []),
            [12, 15],
            [8, 15],
            [8, 12],
            [6, 12],
            [6, 15],
            [4.5, 15],
            [4.5, 0],
            [10, 0],
            [10, -15],
            [18, -15],
        ]
    )
    mesh = trimesh.creation.revolve(contour, sections=96)
    if modeled:
        z = mesh.vertices[:, 2]
        radii = np.linalg.norm(mesh.vertices[:, :2], axis=1)
        mask = np.isclose(radii, 12) & (z > 8) & (z < 15)
        angle = np.arctan2(mesh.vertices[mask, 1], mesh.vertices[mask, 0])
        depth = 0.135 * (1 + np.cos(angle - 2 * np.pi * z[mask] / 0.5))
        mesh.vertices[mask, :2] *= (1 - depth / 12)[:, None]
    if mesh.volume < 0:
        mesh.invert()
    model_id = uuid4()
    path = stl_storage_path(model_id)
    path.parent.mkdir(parents=True)
    path.write_bytes(trimesh.exchange.stl.export_stl(mesh))
    _save_revision(
        Revision(
            id=model_id,
            owner_id=1,
            origin="step",
            document=json.dumps(
                {
                    "format": "solidcraft/96",
                    "features": [
                        {"type": "import"},
                        {
                            "type": "thread",
                            "face": [12, 0, 10],
                            "designation": "M24x0.5",
                            "modeled": modeled,
                        },
                        {"type": "thread", "face": [10, 0, -8], "form": "bspp"},
                        {"type": "thread", "suppressed": True, "designation": "M20x1"},
                    ],
                }
            ),
        )
    )
    headers = _auth(_login(client, MANAGER_EMAIL))
    preview = client.post(f"/api/v1/scad/upload/{model_id}/restore", headers=headers)
    assert preview.status_code == 200, preview.text
    expected = [
        [
            "facing",
            "turning_rough",
            "turning_finish",
            "centering",
            "drilling",
            "drilling_enlarge",
            "boring_rough",
            "boring_finish",
            "thread_internal",
        ],
        [
            "facing",
            "turning_rough",
            "turning_finish",
            "boring_rough",
            "boring_finish",
            "grooving",
            "thread_external",
        ],
    ]

    def sequences(report: dict) -> list[list[str]]:
        return [
            [row["type"] for row in setup["operations"]]
            for setup in report["setups"]
            if setup["setup_id"] != "S-00"
        ]

    assert sequences(preview.json()["recognition"]) == expected
    request = {
        "project_id": str(uuid4()),
        "model_stl_id": str(model_id),
        "blank_shape": "ROUND",
        "material": {
            "iso_group": "P",
            "k_mach_rough": "1",
            "k_mach_finish": "1",
            "density_g_cm3": "7.85",
            "cost_per_kg": "120",
        },
    }
    response = client.post(
        "/api/v1/calculate/25d-feature", json=request, headers=headers
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["price_per_part"] is None
    recognition = body["report"]["recognition"]
    assert sequences(recognition) == expected
    threads = {
        row["type"]: row for row in recognition["features"] if "thread" in row["type"]
    }
    assert threads["thread_external"]["dimensions"]["thread_pitch_mm"] == 0.5
    assert threads["thread_internal"]["dimensions"]["thread_designation"] == "BSPP"
    assert {row["code"] for row in body["operations"] if row["pending_reason"]} >= {
        "THREAD_INTERNAL",
        "THREAD_EXTERNAL",
    }
    ledger = body["report"]["route_ledger"]["rows"]
    assert [
        row["time_status"] for row in ledger if row["step_id"].startswith("cad-thread:")
    ] == [
        "missing",
        "estimated" if modeled else "missing",
    ]
    external = next(
        row for row in body["operations"] if row["code"] == "THREAD_EXTERNAL"
    )
    if modeled:
        length = threads["thread_external"]["dimensions"]["length_mm"]
        assert length == pytest.approx(7, abs=0.15)
        assert external["time_lines"][0]["minutes"] == pytest.approx(length * 4 / 250)
        assert external["time_lines"][0]["time_source"]["kind"] == "rule_estimate"
        assert external["machine_rate_per_min"] == "30.0000"
        assert Decimal(external["cost"]) > 0
        assert external["setup_time_min"] == 0
        assert "инструментальн" in external["pending_reason"]
    else:
        assert Decimal(external["cost"]) == 0

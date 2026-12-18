from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.services import adem90_service
from tests.conftest import ADMIN_EMAIL, MANAGER_EMAIL
from tests.test_adem90 import (
    CNC,
    COMMON,
    COMMON_SOURCE,
    REREZ,
    REREZ_SOURCE,
    _finding,
    _login,
    _write_package,
)

IMPORT = "/api/v1/adem90/import"


def _import(client: TestClient, headers: dict[str, str], version: str) -> dict:
    response = client.post(IMPORT, params={"version": version}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def test_import_is_idempotent_and_publish_bumps_nsi_revision(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = _login(client, ADMIN_EMAIL)
    created = client.post(
        "/api/v1/materials",
        headers=admin,
        json={
            "grade": "Сталь 45",
            "gost": "ГОСТ 1050-2013",
            "iso_group": "P",
            "density_g_cm3": "7.82",
            "machinability_factor": "1.00",
            "cost_per_kg": "120.50",
            "scrap_price_per_kg": "15.00",
        },
    )
    assert created.status_code == 201, created.text
    material_id = created.json()["id"]
    _write_package(
        tmp_path / "v1",
        {COMMON_SOURCE: COMMON, REREZ_SOURCE: REREZ},
        version="v1",
        content_sha256="1" * 64,
    )
    monkeypatch.setattr(
        adem90_service, "package_directory", lambda version: tmp_path / version
    )

    result = _import(client, admin, "v1")
    assert result["unchanged"] is False
    package = result["package"]
    assert (package["status"], package["table_count"], package["row_count"]) == (
        "draft",
        8,
        7,
    )
    assert package["report"]["nsi"]["materials"] == 1
    assert package["report"]["completeness"]["rows_loaded"] == 7
    assert package["report"]["quality"]["missing_required"] == []
    density = _finding(package, "material", "density_g_cm3", "Сталь 45")
    assert density["code"] == f"material:{material_id}:density_g_cm3"
    assert (density["status"], density["project_value"]) == ("conflict", "7.82")
    power = _finding(package, "machine", "spindle_power_kw", CNC)
    assert power["status"] == "adem_only"
    assert package["conflicts_total"] >= 2
    assert package["conflicts_open"] == package["conflicts_total"]

    again = _import(client, admin, "v1")
    assert again["unchanged"] is True
    assert again["package"]["row_count"] == 7
    path = f"/api/v1/adem90/packages/{package['id']}"
    tables = client.get(f"{path}/tables", headers=admin).json()
    assert sum(table["row_count"] for table in tables) == 7
    rows = client.get(f"/api/v1/adem90/tables/{tables[0]['id']}/rows", headers=admin)
    assert len(rows.json()["rows"]) == tables[0]["row_count"]

    decided = client.patch(
        f"{path}/findings/{density['code']}",
        headers=admin,
        json={"resolution": "project", "note": "Плотность по ГОСТ 1050-2013"},
    )
    assert decided.status_code == 200, decided.text
    body = decided.json()
    assert body["conflicts_open"] == body["conflicts_total"] - 1
    stored = _finding(body, "material", "density_g_cm3", "Сталь 45")
    assert (stored["resolution"], stored["decided_by"]) == ("project", ADMIN_EMAIL)
    manual = client.patch(
        f"{path}/findings/{density['code']}",
        headers=admin,
        json={"resolution": "manual"},
    )
    assert manual.status_code == 422

    published = client.post(f"{path}/publish", headers=admin)
    assert published.status_code == 200, published.text
    body = published.json()
    assert body["status"] == "published" and body["is_current"]
    assert body["nsi_revision"] >= 1
    current = client.get("/api/v1/adem90/packages/current", headers=admin).json()
    assert current["version"] == "v1"
    locked = client.patch(
        f"{path}/findings/{density['code']}",
        headers=admin,
        json={"resolution": "adem"},
    )
    assert locked.status_code == 409
    assert client.delete(path, headers=admin).status_code == 409

    extra = (300, "16К20", "400", "220", "11", "12.5;1600", "об/мин")
    turning = replace(REREZ.tables[0], rows=REREZ.tables[0].rows + (extra,))
    changed = replace(REREZ, sha256="e" * 64, tables=(turning, REREZ.tables[1]))
    _write_package(
        tmp_path / "v2",
        {COMMON_SOURCE: COMMON, REREZ_SOURCE: changed},
        version="v2",
        content_sha256="2" * 64,
    )
    second = _import(client, admin, "v2")["package"]
    changes = second["report"]["changes"]
    assert (changes["compared_with"], changes["tables_changed"]) == ("v1", 1)
    published = client.post(
        f"/api/v1/adem90/packages/{second['id']}/publish", headers=admin
    )
    assert published.status_code == 200, published.text
    listing = {
        item["version"]: item
        for item in client.get("/api/v1/adem90/packages", headers=admin).json()
    }
    assert listing["v1"]["status"] == "retired"
    assert (listing["v2"]["status"], listing["v2"]["is_current"]) == ("published", True)
    assert listing["v2"]["nsi_revision"] > listing["v1"]["nsi_revision"]

    manager = _login(client, MANAGER_EMAIL)
    assert client.get("/api/v1/adem90/packages", headers=manager).status_code == 200
    forbidden = client.post(IMPORT, params={"version": "v1"}, headers=manager)
    assert forbidden.status_code == 403
    missing = client.post(IMPORT, params={"version": "v404"}, headers=admin)
    assert missing.status_code == 422
    assert missing.json()["detail"] == ["Отсутствует файл manifest.json"]
    assert client.get("/api/v1/adem90/packages/9999", headers=admin).status_code == 404

    _write_package(
        tmp_path / "v3",
        {COMMON_SOURCE: COMMON},
        version="v3",
        content_sha256="3" * 64,
    )
    draft = _import(client, admin, "v3")["package"]
    deleted = client.delete(f"/api/v1/adem90/packages/{draft['id']}", headers=admin)
    assert deleted.status_code == 204
    gone = client.get(f"/api/v1/adem90/packages/{draft['id']}", headers=admin)
    assert gone.status_code == 404

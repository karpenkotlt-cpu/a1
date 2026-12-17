from fastapi.testclient import TestClient

from app.services.production_reference import T1PlanningPresetDTO
from tests.conftest import MANAGER_EMAIL, PASSWORD


def test_t1_planning_data_keeps_contract_values_pending(client: TestClient) -> None:
    path = "/api/v1/production-reference/t1/2026/1"
    assert client.get(path).status_code == 401
    login = client.post(
        "/api/v1/auth/login", json={"email": MANAGER_EMAIL, "password": PASSWORD}
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    response = client.get(path, headers=headers)
    assert response.status_code == 200, response.text
    preset = T1PlanningPresetDTO.model_validate(response.json())
    assert preset.version == 1
    assert (preset.region, preset.material, preset.batch_size) == (
        "Самарская область",
        "Сталь 45",
        20,
    )
    fields = {
        entry.field: entry for section in preset.sections for entry in section.entries
    }
    supplier = fields["Самараэнерго, октябрь 2026"]
    assert supplier.value is not None and "12,97486" in supplier.value
    assert supplier.sources[0].url.host == "www.samaraenergo.ru"
    assert fields["Тариф площадки и потребление станков"].value is None
    assert fields["Тшт отрезки и точения на ЧПУ"].value is None
    assert fields["Тпз отрезки и точения"].value is None
    assert client.get("/api/v1/cost-policies", headers=headers).json() == []

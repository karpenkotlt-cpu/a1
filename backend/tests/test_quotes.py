from decimal import Decimal
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.core.config import settings
from app.domain.dto.calculation import (
    CalculateRequestDTO,
    CalculationReportDTO,
    CalculationResultDTO,
)
from app.domain.engine.costing import OperationRates
from app.services.calculation_service import CalculationService
from tests.conftest import ADMIN_EMAIL, MANAGER_EMAIL, PASSWORD, TECHNOLOGIST_EMAIL

QUOTE_REQUEST = {
    "project_id": "123e4567-e89b-12d3-a456-426614174000",
    "batch_size": 20,
    "material_override_reason": "Параметры материала из контрольного примера.",
    "material": {
        "iso_group": "P",
        "k_mach_rough": "1.00",
        "k_mach_finish": "1.00",
        "density_g_cm3": "7.85",
        "cost_per_kg": "120.50",
        "scrap_price_per_kg": "15.00",
    },
    "base_template": {
        "type": "T2_BUSHING",
        "dimensions": {
            "outer_steps": [
                {"diameter": 160.0, "length": 20.0},
                {"diameter": 100.0, "length": 60.0},
            ],
            "inner_steps": [
                {"diameter": 72.0, "length": 35.0},
                {"diameter": 60.0, "length": 45.0},
            ],
        },
    },
    "features": [
        {
            "type": "HOLE_ARRAY",
            "count": 6,
            "diameter": 11.0,
            "depth": 20.0,
            "is_through": True,
            "tolerance": "IT11",
            "thread": None,
        }
    ],
    "margin_percent": "35.00",
}


def _login(client: TestClient, email: str) -> str:
    response = client.post(
        "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert response.status_code == 200
    return str(response.json()["access_token"])


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _payload() -> dict[str, object]:
    return {"name": "Корпус подшипника", "material_id": None, "request": QUOTE_REQUEST}


def _version(client: TestClient, headers: dict[str, str], request: object) -> str:
    response = client.post(
        "/api/v1/calculate/25d-feature", json=request, headers=headers
    )
    assert response.status_code == 200, response.text
    version = response.json()["calculation_version"]
    assert isinstance(version, str)
    return version


def test_create_quote_with_management_params(client: TestClient) -> None:
    """Этап 3: целевая цена заказчика, плановая маржа и слепок ставок
    сохраняются в КП и не зависят от будущих изменений справочников."""
    manager = _auth(_login(client, MANAGER_EMAIL))
    payload = {
        **_payload(),
        "target_price_per_unit": "1500.00",
        "margin_pct": "30.00",
    }
    response = client.post("/api/v1/quotes", json=payload, headers=manager)
    assert response.status_code == 201
    body = response.json()
    assert body["target_price_per_unit"] == "1500.00"
    assert body["margin_pct"] == "30.00"
    snapshot = body["rates_snapshot"]
    assert snapshot is not None
    assert "TURN_CNC_EXT" in snapshot["machine_rates_per_min"]
    assert snapshot["material"]["cost_per_kg"] == "120.50"

    detail = client.get("/api/v1/quotes/1", headers=manager)
    assert detail.status_code == 200
    assert detail.json()["rates_snapshot"] == snapshot

    listing = client.get("/api/v1/quotes", headers=manager)
    assert listing.status_code == 200
    row = listing.json()[0]
    assert row["margin_pct"] == "30.00"
    assert row["target_price_per_unit"] == "1500.00"


def test_create_quote_defaults_margin_25(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    response = client.post("/api/v1/quotes", json=_payload(), headers=manager)
    assert response.status_code == 201
    assert response.json()["margin_pct"] == "25.00"
    assert response.json()["target_price_per_unit"] is None


def test_create_quote_requires_auth(client: TestClient) -> None:
    response = client.post("/api/v1/quotes", json=_payload())
    assert response.status_code == 401


def test_pilot_billing_limits_new_quotes_per_account(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = client.get("/api/v1/billing/plans")
    assert plans.status_code == 200
    assert [
        (plan["code"], plan["price_kopecks"], plan["period_days"], plan["quote_limit"])
        for plan in plans.json()
    ] == [
        ("trial", 0, None, 5),
        ("estimate", 149_000, 30, 50),
        ("production", 399_000, 30, 150),
    ]
    assert client.get("/api/v1/billing/me").status_code == 401
    manager = _auth(_login(client, MANAGER_EMAIL))
    admin = _auth(_login(client, ADMIN_EMAIL))
    historical = client.post("/api/v1/quotes", json=_payload(), headers=manager)
    assert historical.status_code == 201

    user_id = client.get("/api/v1/auth/me", headers=manager).json()["id"]
    monkeypatch.setattr(settings, "billing_pilot_user_ids", {user_id})
    assert client.get("/api/v1/billing/me", headers=manager).json() == {
        "plan_code": "trial",
        "quotes_used": 0,
    }
    assert client.get("/api/v1/billing/me", headers=admin).json()["plan_code"] is None

    integral_version = _version(client, manager, QUOTE_REQUEST)
    rejected = client.post(
        "/api/v1/quotes",
        json={
            **_payload(),
            "status": "final",
            "expected_calculation_version": "0" * len(integral_version),
        },
        headers=manager,
    )
    assert rejected.status_code == 409
    separate = {
        **QUOTE_REQUEST,
        "base_template": {
            "type": "T1_STEPPED_SHAFT",
            "dimensions": {"steps": [{"diameter": 40, "length": 20}]},
        },
        "features": [],
        "scad_code": "cylinder(d=40,h=20);",
        "calculation_mode": "separate",
    }
    for path in (
        "/api/v1/calculate/25d-feature",
        "/api/v1/calculate/25d-feature/ladder",
    ):
        advanced = client.post(path, json=separate, headers=manager)
        assert advanced.status_code == 402
    assert (
        client.post(
            "/api/v1/quotes", json={**_payload(), "request": separate}, headers=manager
        ).status_code
        == 402
    )
    assert client.get("/api/v1/billing/me", headers=manager).json()["quotes_used"] == 0

    final = {
        **_payload(),
        "status": "final",
        "expected_calculation_version": integral_version,
    }
    assert client.post("/api/v1/quotes", json=final, headers=manager).status_code == 201
    for _ in range(4):
        created = client.post("/api/v1/quotes", json=_payload(), headers=manager)
        assert created.status_code == 201
    exhausted = client.post("/api/v1/quotes", json=_payload(), headers=manager)
    assert exhausted.status_code == 402
    assert client.get("/api/v1/billing/me", headers=manager).json()["quotes_used"] == 5

    old_quote = f"/api/v1/quotes/{historical.json()['id']}"
    assert client.get(old_quote, headers=manager).status_code == 200
    assert client.get(f"{old_quote}/export.xlsx", headers=manager).status_code == 200
    assert client.get(f"{old_quote}/calendar-plan", headers=manager).status_code == 402
    outside_pilot = client.post("/api/v1/quotes", json=_payload(), headers=admin)
    assert outside_pilot.status_code == 201
    assert client.delete(old_quote, headers=manager).status_code == 204
    after_delete = client.post("/api/v1/quotes", json=_payload(), headers=manager)
    assert after_delete.status_code == 402


def test_create_and_list_quote(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    response = client.post("/api/v1/quotes", json=_payload(), headers=manager)
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "draft"
    assert float(body["price_per_part"]) > 0
    assert body["author_email"] == MANAGER_EMAIL
    assert body["request"]["base_template"]["type"] == "T2_BUSHING"
    assert body["result"]["m_net_kg"] > 0

    response = client.get("/api/v1/quotes", headers=manager)
    assert response.status_code == 200
    assert len(response.json()) == 1
    assert response.json()[0]["calculation_mode"] == "integral"

    detail = client.get("/api/v1/quotes/1", headers=manager)
    assert detail.status_code == 200
    assert detail.json()["name"] == "Корпус подшипника"


def test_feedback_belongs_to_the_saved_version_and_replays_once(
    client: TestClient,
) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    technologist = _auth(_login(client, TECHNOLOGIST_EMAIL))
    saved = client.post("/api/v1/quotes", headers=manager, json=_payload())
    assert saved.status_code == 201, saved.text
    quote_path = f"/api/v1/quotes/{saved.json()['id']}"
    quote = client.get(quote_path, headers=manager).json()
    path = f"{quote_path}/feedback"
    payload = {
        "submission_id": str(uuid4()),
        "report_version": quote["report_version"],
        "section": "costs",
        "message": "  Проверить ставку операции.  ",
    }
    assert payload["report_version"] == quote["result"]["calculation_version"]
    assert client.get(path).status_code == 401
    assert client.post(path, json=payload).status_code == 401
    assert client.get(path, headers=technologist).json() == []
    assert (
        client.post(
            path, headers=technologist, json={**payload, "report_version": "0" * 64}
        ).status_code
        == 409
    )
    assert (
        client.post(
            path, headers=technologist, json={**payload, "section": "route"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            path, headers=technologist, json={**payload, "message": "   "}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/quotes/9999/feedback", headers=technologist, json=payload
        ).status_code
        == 404
    )

    created = client.post(path, headers=technologist, json=payload)
    assert created.status_code == 201, created.text
    note = created.json()
    assert note["quote_id"] == quote["id"]
    assert note["author_email"] == TECHNOLOGIST_EMAIL
    assert note["report_version"] == payload["report_version"]
    assert note["section"] == "costs"
    assert note["message"] == "Проверить ставку операции."
    assert client.post(path, headers=technologist, json=payload).json() == note
    assert (
        client.post(
            path, headers=technologist, json={**payload, "message": "Другая запись"}
        ).status_code
        == 409
    )
    assert client.get(path, headers=manager).json() == [note]
    assert client.get(quote_path, headers=manager).json() == quote


def test_support_review_permissions_conflict_and_reply(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    tech = _auth(_login(client, TECHNOLOGIST_EMAIL))
    admin = _auth(_login(client, ADMIN_EMAIL))
    saved = client.post("/api/v1/quotes", headers=manager, json=_payload())
    assert saved.status_code == 201, saved.text
    quote_path = f"/api/v1/quotes/{saved.json()['id']}"
    quote = client.get(quote_path, headers=manager).json()
    feedback_path = quote_path + "/feedback"
    payload = {
        "submission_id": str(uuid4()),
        "report_version": quote["report_version"],
        "section": "costs",
        "message": "Проверить начисления.",
    }
    created = client.post(feedback_path, headers=manager, json=payload)
    assert created.status_code == 201, created.text
    note = created.json()
    assert note["status"] == "new" and note["review_version"] == 0
    assert note["reply"] is None

    queue_path = "/api/v1/support/feedback"
    review_path = f"{queue_path}/{note['id']}"
    assert client.get(queue_path).status_code == 401
    assert client.get(queue_path, headers=manager).status_code == 403
    rows = [{**note, "quote_name": quote["name"]}]
    assert client.get(queue_path, headers=tech).json() == rows
    assert client.get(queue_path, headers=admin).json() == rows

    review = {
        "status": "in_progress",
        "expected_review_version": 0,
        "reply": "  Начали проверку.  ",
    }
    assert client.patch(review_path, headers=manager, json=review).status_code == 403
    accepted = client.patch(review_path, headers=tech, json=review)
    assert accepted.status_code == 200, accepted.text
    processing = accepted.json()
    assert processing["status"] == "in_progress"
    assert processing["review_version"] == 1
    assert processing["reply"]["author_email"] == TECHNOLOGIST_EMAIL
    assert processing["reply"]["message"] == "Начали проверку."

    close = {"status": "closed", "expected_review_version": 0}
    assert client.patch(review_path, headers=admin, json=close).status_code == 409
    close["expected_review_version"] = 1
    closed = client.patch(review_path, headers=admin, json=close)
    assert closed.status_code == 200, closed.text
    visible = client.get(feedback_path, headers=manager).json()[0]
    assert visible["status"] == "closed" and visible["review_version"] == 2
    assert visible["reply"] == processing["reply"]
    assert visible["report_version"] == payload["report_version"]
    assert client.get(quote_path, headers=manager).json() == quote
    assert client.post(feedback_path, headers=manager, json=payload).json() == visible


def test_export_quote_xlsx(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    response = client.post("/api/v1/quotes", json=_payload(), headers=manager)
    assert response.status_code == 201
    quote_id = response.json()["id"]

    export = client.get(f"/api/v1/quotes/{quote_id}/export.xlsx", headers=manager)
    assert export.status_code == 200
    assert export.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml"
    )
    assert export.content[:2] == b"PK"
    assert len(export.content) > 1000
    sheet = load_workbook(BytesIO(export.content)).active
    assert sheet is not None
    cells = {
        label.value: value for label, value, *_ in sheet.iter_rows() if label.value
    }
    detail = client.get(f"/api/v1/quotes/{quote_id}", headers=manager).json()
    assert detail["result"]["report"]["route_ledger"]["rows"]
    assert cells["Цена за деталь, ₽"].data_type == "n"
    assert cells["Цена за деталь, ₽"].value == float(detail["price_per_part"])
    assert cells["ИТОГО за партию, ₽"].data_type == "n"
    assert cells["ИТОГО за партию, ₽"].value == float(detail["batch_total_price"])
    assert cells["Вердикт"].value == detail["decision"]["title"]


def test_export_saved_report_schema_version(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_calculate = CalculationService.calculate

    async def calculate_with_report(
        self: CalculationService, request: CalculateRequestDTO
    ) -> CalculationResultDTO:
        result = await original_calculate(self, request)
        result.report = CalculationReportDTO(schema_version=1)
        return result

    monkeypatch.setattr(CalculationService, "calculate", calculate_with_report)
    manager = _auth(_login(client, MANAGER_EMAIL))
    response = client.post("/api/v1/quotes", json=_payload(), headers=manager)
    assert response.status_code == 201
    quote_id = response.json()["id"]

    detail = client.get(f"/api/v1/quotes/{quote_id}", headers=manager)
    assert detail.status_code == 200
    assert detail.json()["result"]["report"]["schema_version"] == 1

    export = client.get(f"/api/v1/quotes/{quote_id}/export.xlsx", headers=manager)
    assert export.status_code == 200
    sheet = load_workbook(BytesIO(export.content)).active
    assert sheet is not None
    rows = {
        label: value for label, value, *_ in sheet.iter_rows(values_only=True) if label
    }
    assert rows["Версия детализации отчёта"] == 1


def test_delete_quote_permissions(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    admin = _auth(_login(client, ADMIN_EMAIL))

    response = client.post("/api/v1/quotes", json=_payload(), headers=admin)
    assert response.status_code == 201
    quote_id = response.json()["id"]

    denied = client.delete(f"/api/v1/quotes/{quote_id}", headers=manager)
    assert denied.status_code == 403

    allowed = client.delete(f"/api/v1/quotes/{quote_id}", headers=admin)
    assert allowed.status_code == 204

    missing = client.delete(f"/api/v1/quotes/{quote_id}", headers=admin)
    assert missing.status_code == 404


def _t4_request(length: float) -> dict[str, object]:
    return {
        **QUOTE_REQUEST,
        "base_template": {
            "type": "T4_PLATE",
            "dimensions": {"length": length, "width": 100.0, "height": 40.0},
        },
    }


def test_find_analogues(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    for name, request in [
        ("Плита 200", _t4_request(200)),
        ("Плита 240", _t4_request(240)),
        ("Втулка", QUOTE_REQUEST),
    ]:
        saved = client.post(
            "/api/v1/quotes",
            json={
                "name": name,
                "request": request,
                "status": "final",
                "expected_calculation_version": _version(client, manager, request),
            },
            headers=manager,
        )
        assert saved.status_code == 201, saved.text
    draft = client.post(
        "/api/v1/quotes",
        json={"name": "Черновая плита", "request": _t4_request(200)},
        headers=manager,
    )
    assert draft.status_code == 201

    query = {
        "template_type": "T4_PLATE",
        "iso_group": "P",
        "length_mm": 200.0,
        "width_mm": 100.0,
        "height_mm": 40.0,
    }
    response = client.post("/api/v1/quotes/similar", json=query, headers=manager)
    assert response.status_code == 200
    analogues = response.json()
    names = [a["name"] for a in analogues]
    assert names == ["Плита 200", "Плита 240"]
    assert analogues[0]["deviation_percent"] == 0.0
    assert analogues[1]["deviation_percent"] == 20.0
    assert float(analogues[0]["price_per_part"]) > 0

    # Жёсткий допуск отсекает 240-ю плиту
    strict = client.post(
        "/api/v1/quotes/similar",
        json={**query, "tolerance_percent": 10.0},
        headers=manager,
    )
    assert [a["name"] for a in strict.json()] == ["Плита 200"]

    # Другая ISO-группа — пусто
    other_iso = client.post(
        "/api/v1/quotes/similar",
        json={**query, "iso_group": "S"},
        headers=manager,
    )
    assert other_iso.json() == []

    # Неполные габариты токарного шаблона — 422
    invalid = client.post(
        "/api/v1/quotes/similar",
        json={"template_type": "T1_STEPPED_SHAFT", "length_mm": 100.0},
        headers=manager,
    )
    assert invalid.status_code == 422


def test_find_analogues_requires_auth(client: TestClient) -> None:
    response = client.post("/api/v1/quotes/similar", json={"template_type": "T4_PLATE"})
    assert response.status_code == 401


def test_final_quote_requires_confirmation_after_rate_change(
    client: TestClient,
) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    admin = _auth(_login(client, ADMIN_EMAIL))
    payload = {**_payload(), "status": "final"}
    version = _version(client, manager, QUOTE_REQUEST)
    unconfirmed = client.post("/api/v1/quotes", json=payload, headers=manager)
    assert unconfirmed.status_code == 409
    centers = client.get("/api/v1/work-centers", headers=admin).json()
    center = next(row for row in centers if row["code"] == "TURN_CNC_01")
    update = client.patch(
        f"/api/v1/work-centers/{center['id']}",
        json={"machine_rate_per_min": "45.00"},
        headers=admin,
    )
    assert update.status_code == 200
    stale = client.post(
        "/api/v1/quotes",
        json={**payload, "expected_calculation_version": version},
        headers=manager,
    )
    assert stale.status_code == 409
    assert client.get("/api/v1/quotes", headers=manager).json() == []

    calculation = client.post(
        "/api/v1/calculate/25d-feature", json=QUOTE_REQUEST, headers=manager
    ).json()
    saved = client.post(
        "/api/v1/quotes",
        json={
            **payload,
            "expected_calculation_version": calculation["calculation_version"],
        },
        headers=manager,
    )
    assert saved.status_code == 201, saved.text
    quote = saved.json()
    assert quote["status"] == "final"
    assert quote["price_per_part"] == calculation["price_per_part"]
    assert quote["result"] == calculation


def test_quote_replays_catalogue_material_after_revision_changes(
    client: TestClient,
) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    admin = _auth(_login(client, ADMIN_EMAIL))
    material = client.post(
        "/api/v1/materials",
        headers=admin,
        json={
            "grade": "Сталь для проверки снимка",
            "iso_group": "P",
            "density_g_cm3": "7.85",
            "machinability_factor": "1",
            "cost_per_kg": "120.50",
            "scrap_price_per_kg": "15",
        },
    )
    assert material.status_code == 201, material.text
    material_id = material.json()["id"]
    request = {
        **QUOTE_REQUEST,
        "material_id": material_id,
        "material_override_reason": None,
        "material": {**QUOTE_REQUEST["material"], "cost_per_kg": "1"},
    }
    calc_path = "/api/v1/calculate/25d-feature"
    original = client.post(calc_path, json=request, headers=manager).json()
    snapshot = original["rates_snapshot"]
    assert snapshot["material_source"] == "nsi"
    assert snapshot["effective_material"]["cost_per_kg"] == "120.50"
    payload = {
        "name": "Проверка воспроизводимости",
        "request": request,
        "status": "final",
        "expected_calculation_version": original["calculation_version"],
    }
    saved = client.post("/api/v1/quotes", json=payload, headers=manager)
    assert saved.status_code == 201, saved.text
    quote = saved.json()
    assert quote["request"]["material"]["cost_per_kg"] == "120.50"
    quote_path = f"/api/v1/quotes/{quote['id']}"
    saved_before = client.get(quote_path, headers=manager).json()
    changed = client.patch(
        f"/api/v1/materials/{material_id}",
        headers=admin,
        json={"cost_per_kg": "175.00"},
    )
    assert changed.status_code == 200, changed.text
    current = client.post(calc_path, json=request, headers=manager).json()
    revision = current["rates_snapshot"]["nsi_revision"]
    assert revision == snapshot["nsi_revision"] + 1
    assert current["price_per_part"] != original["price_per_part"]
    recalculation = client.post(f"{quote_path}/recalculate", headers=manager)
    assert recalculation.status_code == 200, recalculation.text
    assert recalculation.json()["request"]["material"]["cost_per_kg"] == "175.00"
    assert recalculation.json()["result"]["price_per_part"] == current["price_per_part"]
    assert recalculation.json()["result"]["rates_snapshot"]["nsi_revision"] == revision
    assert client.get(quote_path, headers=manager).json() == saved_before

    legacy = client.post(
        "/api/v1/quotes",
        headers=manager,
        json={
            "name": "КП со старой ссылкой на материал",
            "material_id": material_id,
            "request": {**request, "material_id": None},
            "status": "draft",
        },
    )
    assert legacy.status_code == 201, legacy.text
    legacy_quote = legacy.json()
    assert legacy_quote["request"]["material_id"] is None
    preview = client.post(
        f"/api/v1/quotes/{legacy_quote['id']}/recalculate", headers=manager
    ).json()
    assert preview["request"]["material_id"] == material_id
    assert preview["result"]["price_per_part"] == current["price_per_part"]

    stale = client.post("/api/v1/quotes", json=payload, headers=manager)
    assert stale.status_code == 409
    audit = client.get("/api/v1/nsi-audit", headers=admin).json()
    assert any(
        row["revision"] == revision
        and row["entity_id"] == material_id
        and row["changes"] == {"cost_per_kg": "175.00"}
        for row in audit
    )
    replay = client.get(f"/api/v1/quotes/{quote['id']}/replay", headers=manager)
    assert replay.status_code == 200, replay.text
    assert replay.json() == {
        "status": "matches",
        "nsi_revision": snapshot["nsi_revision"],
        "price_per_part": original["price_per_part"],
        "batch_total_price": original["batch_total_price"],
        "production_cycle_working_days": original["production_cycle_working_days"],
    }


def test_final_requires_a_reason_for_manual_material(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    payload = {**_payload(), "status": "final"}
    request = {**QUOTE_REQUEST, "material_override_reason": None}
    denied = client.post(
        "/api/v1/quotes",
        json={
            **payload,
            "request": request,
            "expected_calculation_version": _version(client, manager, request),
        },
        headers=manager,
    )
    assert denied.status_code == 422
    accepted = client.post(
        "/api/v1/quotes",
        json={
            **payload,
            "expected_calculation_version": _version(client, manager, QUOTE_REQUEST),
        },
        headers=manager,
    )
    assert accepted.status_code == 201, accepted.text
    saved = accepted.json()["rates_snapshot"]
    assert saved["material_source"] == "manual"
    assert saved["manual_material"] == {
        "author_id": client.get("/api/v1/auth/me", headers=manager).json()["id"],
        "reason": QUOTE_REQUEST["material_override_reason"],
    }


def test_missing_normatives_only_allow_drafts(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    operation_rates = CalculationService._operation_rates

    async def without_boring(
        service: CalculationService, code: str
    ) -> OperationRates | None:
        if code == "TURN_CNC_INT":
            return None
        return await operation_rates(service, code)

    monkeypatch.setattr(CalculationService, "_operation_rates", without_boring)
    request = {
        **QUOTE_REQUEST,
        "features": [{"type": "HOLE_ARRAY", "count": 1, "diameter": 2, "depth": 20}],
    }
    result = client.post(
        "/api/v1/calculate/25d-feature", json=request, headers=manager
    ).json()
    assert any("расточки" in item for item in result["missing_normatives"])
    assert any("Ø2" in item for item in result["missing_normatives"])
    payload = {
        **_payload(),
        "request": request,
        "expected_calculation_version": result["calculation_version"],
    }
    denied = client.post(
        "/api/v1/quotes", json={**payload, "status": "final"}, headers=manager
    )
    assert denied.status_code == 422
    draft = client.post("/api/v1/quotes", json=payload, headers=manager)
    assert draft.status_code == 201
    assert draft.json()["status"] == "draft"


def test_quote_decision_matches_xlsx_and_responds_to_price(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    request = {**_t4_request(200), "features": [], "margin_percent": "25"}
    calculated = client.post(
        "/api/v1/calculate/25d-feature", json=request, headers=manager
    )
    assert calculated.status_code == 200
    result = calculated.json()
    target = (Decimal(result["production_cost_per_part"]) * Decimal("1.10")).quantize(
        Decimal("0.01")
    )
    saved = client.post(
        "/api/v1/quotes",
        json={
            "name": "Контроль маржи",
            "request": request,
            "status": "final",
            "expected_calculation_version": result["calculation_version"],
            "target_price_per_unit": str(target),
            "margin_pct": "25",
        },
        headers=manager,
    )
    assert saved.status_code == 201, saved.text
    quote = saved.json()
    assert quote["decision"]["code"] == "ATTENTION"
    assert "Маржа 10.0% ниже целевой 25%" in quote["decision"]["reasons"]
    path = f"/api/v1/quotes/{quote['id']}"
    export = client.get(f"{path}/export.xlsx", headers=manager)
    assert export.status_code == 200
    workbook = load_workbook(BytesIO(export.content), read_only=True)
    try:
        assert workbook.active is not None
        rows = {row[0]: row[1] for row in workbook.active.values}
        assert rows["Вердикт"] == quote["decision"]["title"]
        assert rows["Версия расчёта"] == quote["result"]["calculation_version"]
    finally:
        workbook.close()

    preview = client.post(
        f"{path}/decision",
        json={"target_price_per_unit": "100", "margin_pct": "25"},
        headers=manager,
    )
    assert preview.status_code == 200
    assert preview.json()["code"] == "NO_GO"
    assert client.get(path, headers=manager).json()["decision"] == quote["decision"]

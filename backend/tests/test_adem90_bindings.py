"""Привязки объектов НСИ к строкам пакета ADEM: API и действие в паспортах."""

import asyncio

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.adem90.compare import COMMON_SOURCE
from app.adem90.passports import (
    PASSPORT_SOURCE,
    build_passport,
    passport_fields,
)
from app.db.models import AdemBinding, AdemPackage, WorkCenter
from app.db.models.base import Base
from app.db.models.enums import AdemPackageStatus, MachineType
from app.domain.engine.process_planner import OperationRequirements
from app.domain.engine.route_resources import CenterCapability, assess_operation
from app.repositories.uow import UnitOfWork
from app.services import adem90_service
from app.services.adem90_bindings_service import _form_number
from app.services.master_data_service import MasterDataService
from tests.adem90_fixtures import DUMPS, FORMS, TURNING_ROW
from tests.conftest import ADMIN_EMAIL, MANAGER_EMAIL, TECHNOLOGIST_EMAIL
from tests.test_adem90 import _login, _write_package

IMPORT = "/api/v1/adem90/import"
BINDINGS = "/api/v1/adem90/bindings"
ADEM = "/api/v1/adem90"
CAPABILITY = {
    "process": "turning",
    "workholding": "патрон",
    "max_part_diameter_mm": 500,
    "max_part_length_mm": 2100,
    "tools": [{"name": "Проходной резец"}],
}


def _binding(entity: str, entity_id: int, table: str, key: int) -> dict:
    source = COMMON_SOURCE if table == "MATMAIN" else PASSPORT_SOURCE
    return {
        "entity": entity,
        "entity_id": entity_id,
        "source_path": source,
        "table_name": table,
        "row_key": key,
    }


def _center(client: TestClient, headers: dict, code: str, name: str, kind: str) -> int:
    response = client.post(
        "/api/v1/work-centers",
        headers=headers,
        json={"code": code, "name": name, "machine_type": kind, "group_code": kind},
    )
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


def _material(client: TestClient, headers: dict) -> int:
    response = client.post(
        "/api/v1/materials",
        headers=headers,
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
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


def _centers(client: TestClient, headers: dict) -> dict[str, dict]:
    listing = client.get("/api/v1/work-centers", headers=headers).json()
    return {row["code"]: row for row in listing}


def test_route_capabilities_take_empty_fields_from_bound_passport() -> None:
    async def run() -> list[CenterCapability]:
        engine = create_async_engine("sqlite+aiosqlite://")
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session, UnitOfWork(session) as uow:
                session.add(
                    AdemPackage(
                        version="v1",
                        status=AdemPackageStatus.PUBLISHED,
                        content_sha256="1" * 64,
                        manifest_sha256="2" * 64,
                        report={},
                        findings=[],
                    )
                )
                bound = WorkCenter(
                    code="TURN_16K20",
                    name="Токарный универсальный 16К20",
                    machine_type=MachineType.TURNING_CONVENTIONAL,
                    group_code="TURNING_MANUAL",
                    is_active=True,
                    route_capabilities=[CAPABILITY],
                )
                plain = WorkCenter(
                    code="TURN_PLAIN",
                    name="Токарный без привязки",
                    machine_type=MachineType.TURNING_CONVENTIONAL,
                    group_code="TURNING_MANUAL",
                    is_active=True,
                    route_capabilities=[CAPABILITY],
                )
                session.add_all([bound, plain])
                await session.flush()
                session.add(
                    AdemBinding(
                        entity="work_center",
                        entity_id=bound.id,
                        source_path=PASSPORT_SOURCE,
                        table_name="OBORPTOK",
                        row_key=211,
                        title="16К20",
                        fields=passport_fields(build_passport("turning", TURNING_ROW)),
                    )
                )
                await session.flush()
                return await MasterDataService(uow).route_capabilities()
        finally:
            await engine.dispose()

    capabilities = {item.code: item for item in asyncio.run(run())}
    bound = capabilities["TURN_16K20"]
    assert bound.max_turning_diameter_mm == 400.0 and bound.max_rpm == 1600
    assert bound.sources["max_turning_diameter_mm"] == "ADEM · OBORPTOK · 16К20"
    assert bound.required_missing == ()
    plain = capabilities["TURN_PLAIN"]
    assert plain.max_turning_diameter_mm is None and plain.sources == {}
    fits = OperationRequirements("turning", 380, 200)
    assert assess_operation(fits, [bound]).status == "compatible"
    rejected = assess_operation(OperationRequirements("turning", 450, 200), [bound])
    assert rejected.status == "incompatible"
    assert "ADEM · OBORPTOK · 16К20" in rejected.reason


def test_binding_api_confirms_passports_and_shows_provenance(
    client: TestClient, tmp_path, monkeypatch
) -> None:
    admin = _login(client, ADMIN_EMAIL)
    mill = _center(client, admin, "MILL_6T12", "Фрезерный 6Т12", "MILLING_3AXIS")
    drill = _center(client, admin, "DRILL_2M112", "Сверлильный 2М112", "DRILLING")
    grind = _center(client, admin, "GRIND_3M131", "Шлифовальный 3М131", "GRINDING")
    steel = _material(client, admin)
    _write_package(
        tmp_path / "v1", DUMPS, version="v1", content_sha256="4" * 64, forms=FORMS
    )
    monkeypatch.setattr(
        adem90_service, "package_directory", lambda version: tmp_path / version
    )
    package = client.post(IMPORT, params={"version": "v1"}, headers=admin).json()
    package_url = f"{ADEM}/packages/{package['package']['id']}"

    # До публикации версии пакета привязки недоступны
    assert client.get(f"{ADEM}/forms", headers=admin).json() == []
    refused = client.post(
        BINDINGS, headers=admin, json=_binding("work_center", mill, "OBORPFREZ", 293)
    )
    assert refused.status_code == 409
    assert refused.json()["detail"] == "Нет опубликованной версии пакета ADEM."
    assert client.post(f"{package_url}/publish", headers=admin).status_code == 200

    forms = {f["kind"]: f for f in client.get(f"{ADEM}/forms", headers=admin).json()}
    assert set(forms) == {"turning", "milling", "drilling", "grinding"}
    assert forms["turning"]["title"] == "Паспорт токарного оборудования"
    assert forms["turning"]["fields"][1]["adem_path"] == "max_part_diameter_mm"
    passports = client.get(
        f"{ADEM}/passports", params={"kind": "drilling"}, headers=admin
    ).json()
    assert [p["model"] for p in passports] == ["2М112"]
    assert passports[0]["fields"]["max_drill_mm"]["value"] == "35"
    assert passports[0]["bound_to"] == []
    wrong_kind = client.get(
        f"{ADEM}/passports", params={"kind": "robot"}, headers=admin
    )
    assert wrong_kind.status_code == 409

    # Предложения по модели из названия станка и подтверждение паспорта
    for center_id, table, key, model in (
        (mill, "OBORPFREZ", 293, "6Т12"),
        (drill, "OBORPDRIL", 219, "2М112"),
        (grind, "OBORPSHLIF", 50, "3М131"),
    ):
        found = client.get(
            f"{ADEM}/suggestions",
            params={"entity": "work_center", "entity_id": center_id},
            headers=admin,
        ).json()
        assert [(c["table_name"], c["row_key"]) for c in found] == [(table, key)]
        made = client.post(
            BINDINGS, headers=admin, json=_binding("work_center", center_id, table, key)
        )
        assert made.status_code == 201, made.text
        assert made.json()["title"] == model
        assert made.json()["package_version"] == "v1"

    listed = _centers(client, admin)
    assert listed["GRIND_3M131"]["adem"]["bindings"][0]["title"] == "3М131"
    assert listed["GRIND_3M131"]["adem"]["form"]["kind"] == "grinding"
    cnc = listed["TURN_CNC_01"]["adem"]
    assert cnc["bindings"] == [] and cnc["suggestions"][0]["row_key"] == 187
    assert cnc["form"]["kind"] == "turning"
    cnc_id = listed["TURN_CNC_01"]["id"]
    grinding = client.get(
        f"{ADEM}/passports", params={"kind": "grinding"}, headers=admin
    ).json()
    assert [o["code"] for o in grinding[0]["bound_to"]] == ["GRIND_3M131"]

    # Паспорт другой группы и строка, которой нет в опубликованной версии
    other = client.post(
        BINDINGS, headers=admin, json=_binding("work_center", cnc_id, "OBORPFREZ", 293)
    )
    assert other.status_code == 409 and "другой группе" in other.json()["detail"]
    missing = client.post(
        BINDINGS, headers=admin, json=_binding("work_center", cnc_id, "OBORPTOK", 999)
    )
    assert missing.status_code == 409 and "не найдена" in missing.json()["detail"]

    # Материал: отличия и предложения до привязки, сортамент — после неё
    card = next(
        m["adem"]
        for m in client.get("/api/v1/materials", headers=admin).json()
        if m["id"] == steel
    )
    assert card["package_version"] == "v1" and card["bindings"] == []
    assert any(
        f["code"].endswith(":density_g_cm3") and f["status"] == "conflict"
        for f in card["differences"]
    )
    assert card["suggestions"][0]["title"] == "45 · ГОСТ 1050-88"
    assortment_url = f"{ADEM}/materials/{steel}/assortment"
    assert client.get(assortment_url, headers=admin).json()["coverage"] == "no_binding"
    linked = client.post(
        BINDINGS, headers=admin, json=_binding("material", steel, "MATMAIN", 10)
    )
    assert linked.status_code == 201, linked.text
    assert linked.json()["fields"]["strength"]["value"] == "598"
    assortment = client.get(assortment_url, headers=admin).json()
    assert assortment["coverage"] == "ok" and assortment["marks"] == ["45"]
    assert [row["diameter_mm"] for row in assortment["rows"]] == ["8", "50", "80"]
    absent = client.get(f"{ADEM}/materials/9999/assortment", headers=admin)
    assert absent.status_code == 404

    # Роли: чтение — всем, привязка — технолог и администратор
    manager = _login(client, MANAGER_EMAIL)
    assert client.get(BINDINGS, headers=manager).status_code == 200
    forbidden = client.post(
        BINDINGS, headers=manager, json=_binding("work_center", cnc_id, "OBORPTOK", 187)
    )
    assert forbidden.status_code == 403
    technologist = _login(client, TECHNOLOGIST_EMAIL)
    payload = _binding("work_center", cnc_id, "OBORPTOK", 187)
    made = client.post(BINDINGS, headers=technologist, json=payload)
    assert made.status_code == 201, made.text
    repeated = client.post(BINDINGS, headers=technologist, json=payload)
    assert repeated.json()["id"] == made.json()["id"]
    assert _centers(client, technologist)["TURN_CNC_01"]["adem"]["bindings"]
    removed = client.delete(f"{BINDINGS}/{made.json()['id']}", headers=technologist)
    assert removed.status_code == 204
    assert (
        client.delete(
            f"{BINDINGS}/{made.json()['id']}", headers=technologist
        ).status_code
        == 404
    )
    assert _centers(client, technologist)["TURN_CNC_01"]["adem"]["bindings"] == []
    unknown_tool = client.get(
        f"{ADEM}/suggestions",
        params={"entity": "tool", "entity_id": 999},
        headers=admin,
    )
    assert unknown_tool.status_code == 409


def test_grinding_forms_are_ordered_by_group_number() -> None:
    names = ["OborPasportShlif10.ini", "OborPasportShlif5.ini", "OborPasportShlif2.ini"]
    ordered = [
        "OborPasportShlif2.ini",
        "OborPasportShlif5.ini",
        "OborPasportShlif10.ini",
    ]
    assert sorted(names, key=_form_number) == ordered
    assert _form_number("OborPasportTok.ini") == 0

import json
from decimal import ROUND_HALF_UP, Decimal
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.domain.dto.procurement import StockProcurementTermsDTO
from app.domain.engine.geometry import RoundStock
from app.domain.engine.stock_procurement import plan_stock_procurement
from tests.test_scad import _login, _login_admin, requires_openscad

TERMS = {
    "saw_kerf_mm": "4",
    "reusable_from_mm": "100",
    "bars": [
        {
            "length_mm": "1000",
            "price": "1500",
            "supplier_url": "https://example.invalid/round-bar",
        }
    ],
    "cut_pieces": [{"length_mm": "82", "price": "160"}],
    "cutting_service": {"price_per_cut": "10", "returns_offcuts": True},
}


def test_bar_patterns_conserve_mass_and_value_each_tail_once() -> None:
    stock = RoundStock(45, 80, assortment_id=1)
    terms = StockProcurementTermsDTO.model_validate(
        {
            **TERMS,
            "bars": [*TERMS["bars"], {"length_mm": "860"}, {"length_mm": "85"}],
            "cutting_service": {"price_per_cut": "10", "returns_offcuts": False},
        }
    )
    report = plan_stock_procurement(
        stock,
        terms,
        None,
        batch_size=20,
        density=Decimal("7.82"),
        material_rate=Decimal("120.50"),
        round_money=lambda value: value.quantize(
            Decimal(".01"), rounding=ROUND_HALF_UP
        ),
    )
    by_offer = {
        (row.selection.mode, row.selection.length_mm): row for row in report.variants
    }
    assert len(by_offer) == 5
    bar = by_offer["bar", Decimal("1000")]
    assert bar.quantity == 2 and bar.cuts == 20 and bar.max_pieces_per_bar == 11
    assert [
        (row.bar_count, row.pieces_per_bar, row.offcut_per_bar_mm, row.offcut_use)
        for row in bar.patterns
    ] == [(1, 11, 54, "scrap"), (1, 9, 226, "reuse")]
    kg_per_mm = bar.purchased_kg / 2000
    assert bar.kerf_kg + bar.offcut_kg + 82 * 20 * kg_per_mm == bar.purchased_kg
    assert bar.reusable_kg == 226 * kg_per_mm
    assert bar.scrap_offcut_kg == 54 * kg_per_mm
    assert bar.purchase_cost == 3000 and bar.total_cost == 3000 - bar.reusable_credit
    exact = by_offer["bar", Decimal("860")]
    assert exact.quantity == 2 and exact.offcut_kg == 0 and exact.total_cost is None
    service = by_offer["bar_with_cutting", Decimal("1000")]
    assert all(pattern.offcut_use == "supplier" for pattern in service.patterns)
    assert service.reusable_credit == service.scrap_offcut_kg == 0
    assert service.cutting_cost == 200 and service.total_cost == 3200
    pieces = by_offer["cut_piece", Decimal("82")]
    assert pieces.quantity == 20 and pieces.cuts == pieces.offcut_kg == 0
    assert pieces.total_cost == 3200


@requires_openscad
def test_procurement_drives_material_charges_route_and_saved_export(
    client: TestClient,
) -> None:
    admin = {"Authorization": f"Bearer {_login_admin(client)}"}
    manager = {"Authorization": f"Bearer {_login(client)}"}
    baseline = json.loads(
        (Path(__file__).parent / "fixtures" / "t1-report-baseline.json").read_text(
            encoding="utf-8"
        )
    )["request"]
    material = client.post(
        "/api/v1/materials",
        headers=admin,
        json={
            "grade": "Сталь 45, тест закупки",
            "iso_group": "P",
            "density_g_cm3": "7.82",
            "machinability_factor": "1",
            "cost_per_kg": "120.50",
            "scrap_price_per_kg": "15",
        },
    )
    assert material.status_code == 201, material.text
    material_id = material.json()["id"]
    assortment_path = f"/api/v1/materials/{material_id}/round-assortment"
    stock = client.post(
        assortment_path,
        headers=admin,
        json={"size_mm": "45", "standard": "Тестовый прокат"},
    )
    assert stock.status_code == 201, stock.text
    stock_id = stock.json()["id"]
    procurement_path = f"{assortment_path}/{stock_id}/procurement"
    assert client.put(procurement_path, headers=manager, json=TERMS).status_code == 403
    configured = client.put(procurement_path, headers=admin, json=TERMS)
    assert configured.status_code == 200, configured.text
    assert (
        configured.json()["procurement"]["bars"][0]["supplier_url"]
        == TERMS["bars"][0]["supplier_url"]
    )

    request = {
        **baseline,
        "material_id": material_id,
        "stock_assortment_id": stock_id,
        "material": {
            **baseline["material"],
            "density_g_cm3": "7.82",
            "cost_per_kg": "120.50",
        },
    }
    calc_path = "/api/v1/calculate/25d-feature"
    integral = client.post(calc_path, headers=manager, json=request)
    assert integral.status_code == 200, integral.text
    assert integral.json()["report"]["stock_procurement"]["selected"] is None

    policy = client.post(
        "/api/v1/cost-policies",
        headers=admin,
        json={
            "name": "Тестовая политика закупки",
            "rounding": "HALF_UP",
            "scrap_recovery": "0.7",
            "energy_tariff_per_kwh": "8",
            "floor_articles": ["material_purchase", "scrap_credit"],
            "material_tzr": {"percent": "0", "base": ["material_purchase"]},
            **{
                code: {"percent": "0", "base": ["labor"]}
                for code in (
                    "additional_labor",
                    "contributions",
                    "shop_overhead",
                    "plant_overhead",
                    "commercial",
                )
            },
        },
    )
    assert policy.status_code == 201, policy.text

    shortened = {
        **request,
        "scad_code": (
            "$fn=96; union() { cylinder(d=40,h=50); "
            "translate([0,0,50]) cylinder(d=20,h=20); }"
        ),
        "calculation_mode": "separate",
        "stock_purchase": {"mode": "bar", "length_mm": "1000"},
    }
    corrected = client.post(calc_path, headers=manager, json=shortened)
    assert corrected.status_code == 200, corrected.text
    result = corrected.json()
    shortened_plan = result["report"]["stock_procurement"]
    assert Decimal(shortened_plan["part_length_mm"]) == 70
    assert Decimal(shortened_plan["facing_allowance_mm"]) == 2
    assert Decimal(shortened_plan["blank_length_mm"]) == 72
    assert result["blank_length_mm"] == 76
    assert shortened_plan["variants"][0]["max_pieces_per_bar"] == 13
    assert (
        client.post(
            calc_path,
            headers=manager,
            json={
                **shortened,
                "stock_purchase": {"mode": "cut_piece", "length_mm": "82"},
            },
        ).status_code
        == 422
    )

    def calculate(
        mode: str, length: str
    ) -> tuple[dict[str, object], dict[str, object]]:
        actual = {
            **request,
            "calculation_mode": "separate",
            "stock_purchase": {"mode": mode, "length_mm": length},
        }
        response = client.post(calc_path, headers=manager, json=actual)
        assert response.status_code == 200, response.text
        return actual, response.json()

    market, bar = calculate("bar", "1000")
    bar_reports = bar["report"]
    bar_plan = bar_reports["stock_procurement"]
    bar_option = next(
        row for row in bar_plan["variants"] if row["selection"] == bar_plan["selected"]
    )
    assert {
        step["operation_code"] for step in bar_reports["stepped_shaft"]["steps"]
    } >= {"sawing"}
    assert bar["blank_length_mm"] == 86
    assert bar_option["cuts"] == 20 and bar_option["quantity"] == 2
    bar_lines = bar_reports["separate_cost"]["lines"]
    (credit,) = [row for row in bar_lines if row["title"] == "Зачёт делового остатка"]
    assert Decimal(credit["amount"]["batch"]) == -Decimal(bar_option["reusable_credit"])
    assert Decimal(credit["basis"]) == Decimal(bar_option["reusable_kg"])
    (scrap,) = [row for row in bar_lines if row["title"] == "Возврат отходов"]
    expected_chip_mass = (bar["v_gross_cm3"] - bar["v_net_cm3"]) * 7.82 / 1000 * 20
    assert (
        abs(
            float(scrap["basis"])
            - expected_chip_mass
            - float(bar_option["scrap_offcut_kg"])
        )
        < 0.001
    )

    _, supplier = calculate("bar_with_cutting", "1000")
    _, pieces = calculate("cut_piece", "82")
    for delivered in (supplier, pieces):
        detail = delivered["report"]["stepped_shaft"]
        assert detail["stock"]["saw_kerf_mm"] == 0
        assert delivered["blank_length_mm"] == 82
        assert all(step["operation_code"] != "sawing" for step in detail["steps"])
    supplier_charges = [
        row
        for row in supplier["report"]["separate_cost"]["lines"]
        if row["code"] == "material_purchase"
    ]
    assert [
        (row["basis_unit"], Decimal(row["amount"]["batch"])) for row in supplier_charges
    ] == [("хлыст", 3000), ("рез", 200)]
    (piece_charge,) = [
        row
        for row in pieces["report"]["separate_cost"]["lines"]
        if row["code"] == "material_purchase"
    ]
    assert (
        piece_charge["basis_unit"] == "отрезок"
        and Decimal(piece_charge["amount"]["batch"]) == 3200
    )

    payload = {
        "name": "Тестовый раскрой T1",
        "request": market,
        "status": "draft",
        "expected_calculation_version": bar["calculation_version"],
    }
    saved = client.post("/api/v1/quotes", headers=manager, json=payload)
    assert saved.status_code == 201, saved.text
    url = f"/api/v1/quotes/{saved.json()['id']}"
    export = client.get(url + "/export.xlsx", headers=manager)
    sheet = load_workbook(BytesIO(export.content))["Раскрой и закупка"]
    assert sheet["B1"].value == 80 and sheet["B2"].value == 2
    assert sheet["G7"].data_type == "n" and sheet["G7"].value == 3000
    assert sheet["E7"].value == 20 and sheet["L7"].value == "Да"
    assert sheet["M7"].hyperlink.target == TERMS["bars"][0]["supplier_url"]
    repriced = {**TERMS, "bars": [{"length_mm": "1000", "price": "1600"}]}
    assert client.put(procurement_path, headers=admin, json=repriced).status_code == 200
    assert (
        client.post("/api/v1/quotes", headers=manager, json=payload).status_code == 409
    )
    archive = client.get(url, headers=manager).json()
    assert archive["result"]["report"]["stock_procurement"] == bar_plan

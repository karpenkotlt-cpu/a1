import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import Quote, User
from app.db.session import get_session
from app.main import app
from tests.conftest import ADMIN_EMAIL, MANAGER_EMAIL, TECHNOLOGIST_EMAIL
from tests.test_calendar_planning import norm, step
from tests.test_resource_calendar import auth

DAY = "2026-11-26"
START = f"{DAY}T08:00:00+04:00"
CALENDAR = "/api/v1/resource-calendar"


def insert_saved_draft(center_code: str) -> int:
    fixture = json.loads(
        (Path(__file__).parent / "fixtures" / "t1-report-baseline.json").read_text(
            encoding="utf-8"
        )
    )
    operation = step("Точение", 10, 1, center_code)
    times = [
        norm(operation, center_code, "6"),
        norm(operation, center_code, "12", setup=True),
    ]
    stock = {"diameter_mm": 45, "length_mm": 82, "volume_mm3": 130415, "mass_kg": 1.02}
    unknown = {"batch": None, "unit": None}
    report = {
        "schema_version": 1,
        "stepped_shaft": {
            "stock": {
                "variant_id": "test",
                "rule_version": 1,
                "purchase": stock,
                "after_sawing": stock,
                "saw_kerf_mm": 4,
                "facing_allowance_mm": 2,
            },
            "steps": [operation.model_dump(mode="json")],
            "axis_rotation": None,
            "stock_center_xy": [0, 0],
            "stock_z_start_mm": 0,
            "mesh_face_count": 10,
            "total_removed_mm3": 100,
            "allocated_removed_mm3": 100,
            "remaining_removed_mm3": 0,
            "diagnostics": [],
        },
        "separate_cost": {
            "route_key": "test",
            "policy": None,
            "norms": None,
            "profiles": {},
            "lines": [],
            "energy": [],
            "time": [row.model_dump(mode="json") for row in times],
            "technology": unknown,
            "shop": unknown,
            "production": unknown,
            "full": unknown,
            "floor": unknown,
            "price": unknown,
            "structure": [],
            "missing": ["Нет утверждённой ставки"],
        },
    }

    async def insert() -> int:
        async for session in app.dependency_overrides[get_session]():
            author = await session.scalar(
                select(User).where(User.email == MANAGER_EMAIL)
            )
            assert author is not None
            quote = Quote(
                name="Тестовая бронь черновика",
                project_id=fixture["project_id"],
                author_id=author.id,
                batch_size=20,
                status="draft",
                request_snapshot={**fixture["request"], "calculation_mode": "separate"},
                result_snapshot={
                    **fixture["result"],
                    "price_per_part": None,
                    "batch_total_price": None,
                    "report": report,
                },
            )
            session.add(quote)
            await session.commit()
            return quote.id
        raise AssertionError("Expected an isolated test session")

    return asyncio.run(insert())


def test_quote_booking_rejects_stale_plans_and_releases_the_whole_draft(
    client: TestClient,
) -> None:
    admin = auth(client, ADMIN_EMAIL)
    tech = auth(client, TECHNOLOGIST_EMAIL)
    manager = auth(client, MANAGER_EMAIL)
    center = client.get("/api/v1/work-centers", headers=admin).json()[0]
    quote_url = f"/api/v1/quotes/{insert_saved_draft(center['code'])}"
    assert (
        client.get("/api/v1/quotes", headers=manager).json()[0]["calculation_mode"]
        == "separate"
    )
    booking_url = quote_url + "/calendar-booking"
    params = {"earliest_start": START, "horizon_days": 1}
    calendar_params = {
        "work_center_id": center["id"],
        "from_date": DAY,
        "horizon_days": 1,
    }

    def calendar_entry(kind: str, start: str, end: str, headers: dict[str, str]):
        return client.post(
            CALENDAR,
            headers=headers,
            json={
                "work_center_id": center["id"],
                "kind": kind,
                "starts_at": f"{DAY}T{start}:00+04:00",
                "ends_at": f"{DAY}T{end}:00+04:00",
            },
        )

    def preview():
        response = client.get(
            quote_url + "/calendar-plan", params=params, headers=manager
        )
        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
        return response.json()

    def payload(plan):
        return {**params, "expected_plan_version": plan["plan_version"]}

    def entries():
        return client.get(CALENDAR, params=calendar_params, headers=manager).json()[
            "entries"
        ]

    assert calendar_entry("shift", "08:00", "09:20", admin).status_code == 201
    partial = preview()
    assert partial["issue"]["remaining_parts"] == 9
    assert (
        client.post(booking_url, headers=tech, json=payload(partial)).status_code == 422
    )
    assert calendar_entry("shift", "13:00", "14:20", admin).status_code == 201
    initial = preview()
    assert initial["issue"] is None
    assert (
        client.post(booking_url, headers=manager, json=payload(initial)).status_code
        == 403
    )
    busy = calendar_entry("occupied", "08:00", "08:10", tech)
    assert busy.status_code == 201, busy.text
    stale = client.post(booking_url, headers=tech, json=payload(initial))
    assert stale.status_code == 409
    assert client.get(booking_url, headers=manager).json() is None
    assert all(row["booked_quote_id"] is None for row in entries())

    planned = preview()
    assert planned["issue"] is None
    details_before = client.get(quote_url, headers=manager).json()
    response = client.post(booking_url, headers=tech, json=payload(planned))
    assert response.status_code == 201, response.text
    booked = response.json()
    assert client.get(booking_url, headers=manager).json() == booked
    assert (
        client.post(booking_url, headers=tech, json=payload(planned)).json() == booked
    )
    assert booked["plan"]["plan_version"] == planned["plan_version"]
    assert client.get(quote_url, headers=manager).json() == details_before
    linked = [row for row in entries() if row["booked_quote_id"] is not None]
    assert len(linked) == 2
    assert (
        client.delete(f"{CALENDAR}/{linked[0]['id']}", headers=admin).status_code == 409
    )
    assert client.delete(quote_url, headers=manager).status_code == 409

    version = {"version": booked["version"]}
    assert (
        client.delete(booking_url, headers=manager, params=version).status_code == 403
    )
    assert client.delete(booking_url, headers=tech, params=version).status_code == 204
    assert all(row["booked_quote_id"] is None for row in entries())
    assert len(entries()) == 3
    assert client.get(booking_url, headers=manager).json() is None
    assert (
        client.post(booking_url, headers=tech, json=payload(planned)).status_code == 409
    )
    rebooked = client.post(booking_url, headers=tech, json=payload(preview()))
    assert rebooked.status_code == 201, rebooked.text
    assert rebooked.json()["version"] != booked["version"]
    assert client.delete(booking_url, headers=tech, params=version).status_code == 409
    assert client.get(booking_url, headers=manager).json() == rebooked.json()
    assert (
        client.delete(
            booking_url, headers=tech, params={"version": rebooked.json()["version"]}
        ).status_code
        == 204
    )
    assert client.delete(quote_url, headers=manager).status_code == 204

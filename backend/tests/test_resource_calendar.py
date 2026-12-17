from datetime import date
from decimal import Decimal

from fastapi.testclient import TestClient

from app.domain.dto.resource_calendar import CalendarEntryDTO
from app.domain.dto.separate_cost import ChargedTimeDTO
from app.domain.engine.aps import project_calendar_loads
from app.domain.engine.resource_calendar import calendar_period
from tests.conftest import ADMIN_EMAIL, MANAGER_EMAIL, PASSWORD, TECHNOLOGIST_EMAIL

PATH = "/api/v1/resource-calendar"
DATE = "2026-11-25"


def auth(client: TestClient, email: str) -> dict[str, str]:
    login = client.post(
        "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert login.status_code == 200
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def window(start: str, end: str) -> dict[str, str]:
    return {
        "starts_at": f"{DATE}T{start}:00+04:00",
        "ends_at": f"{DATE}T{end}:00+04:00",
    }


def test_calendar_permissions_conflicts_and_shift_coverage(client: TestClient) -> None:
    admin = auth(client, ADMIN_EMAIL)
    tech = auth(client, TECHNOLOGIST_EMAIL)
    manager = auth(client, MANAGER_EMAIL)
    center = client.get("/api/v1/work-centers", headers=admin).json()[0]["id"]
    filters = {"work_center_id": center, "from_date": DATE, "horizon_days": 30}

    def create(kind: str, start: str, end: str, actor: dict[str, str] = admin):
        return client.post(
            PATH,
            json={"work_center_id": center, "kind": kind, **window(start, end)},
            headers=actor,
        )

    assert client.get(PATH, params=filters).status_code == 401
    blank = client.get(PATH, params=filters, headers=manager).json()
    assert blank["minutes"] == {"fund_minutes": None, "occupied_minutes": None}
    assert blank["period"]["starts_at"] == "2026-11-24T20:00:00Z"
    assert create("shift", "08:00", "12:00", tech).status_code == 403
    assert create("occupied", "08:00", "09:00", manager).status_code == 403
    assert create("occupied", "08:00", "09:00", tech).status_code == 409
    assert create("shift", "12:00", "08:00").status_code == 422

    morning = create("shift", "08:00", "12:00")
    assert morning.status_code == 201, morning.text
    assert morning.json()["starts_at"] == "2026-11-25T04:00:00Z"
    shift_url = f"{PATH}/{morning.json()['id']}"
    assert create("shift", "11:00", "14:00").status_code == 409
    assert create("shift", "13:00", "17:00").status_code == 201
    assert create("occupied", "11:00", "14:00", tech).status_code == 409

    busy = create("occupied", "09:00", "10:00", tech)
    assert busy.status_code == 201, busy.text
    busy_url = f"{PATH}/{busy.json()['id']}"
    assert create("occupied", "09:30", "10:30", tech).status_code == 409
    assert create("occupied", "10:00", "11:00", tech).status_code == 201
    response = client.patch(busy_url, headers=tech, json=window("08:30", "09:30"))
    assert response.status_code == 200, response.text
    assert (
        client.patch(
            shift_url, headers=admin, json=window("09:00", "12:00")
        ).status_code
        == 409
    )
    assert client.delete(shift_url, headers=admin).status_code == 409

    result = client.get(PATH, params=filters, headers=manager).json()
    assert result["minutes"] == {"fund_minutes": "480.0", "occupied_minutes": "120.0"}
    assert result["entries"][1]["starts_at"] == "2026-11-25T04:30:00Z"
    assert client.delete(busy_url, headers=tech).status_code == 204
    assert (
        client.get(PATH, params=filters, headers=manager).json()["minutes"][
            "occupied_minutes"
        ]
        == "60.0"
    )


def test_calendar_projection_clips_the_period_and_keeps_known_batch_time() -> None:
    period = calendar_period(1, date.fromisoformat(DATE))
    rows = [
        CalendarEntryDTO(
            id=1,
            kind="shift",
            work_center_id=1,
            starts_at="2026-11-24T22:00:00+04:00",
            ends_at="2026-11-25T04:00:00+04:00",
        ),
        CalendarEntryDTO(
            id=2,
            kind="occupied",
            work_center_id=1,
            starts_at="2026-11-24T23:00:00+04:00",
            ends_at="2026-11-25T01:00:00+04:00",
        ),
    ]
    events = [
        ChargedTimeDTO(
            title="Точение",
            setup_number=1,
            center_code="LATHE",
            minutes_per_part=Decimal("2"),
            operator_fraction=None,
        ),
        ChargedTimeDTO(
            title="Наладка",
            setup_number=1,
            center_code="LATHE",
            is_setup=True,
            minutes_per_batch=Decimal("20"),
            operator_fraction=None,
        ),
        ChargedTimeDTO(
            title="Отрезка",
            setup_number=0,
            center_code="SAW",
            minutes_per_part=Decimal("1"),
            operator_fraction=None,
        ),
        ChargedTimeDTO(
            title="Наладка отрезки",
            setup_number=0,
            center_code="SAW",
            is_setup=True,
            operator_fraction=None,
        ),
    ]
    projection = project_calendar_loads(
        events, 20, period, {"LATHE": "TURNING", "SAW": "BANDSAW"}, {"LATHE": rows}
    )
    assert projection is not None
    lathe, saw = projection.centers
    assert lathe.fund_minutes == 240 and lathe.occupied_minutes == 60
    assert lathe.added_minutes == 60
    assert lathe.before_percent == 25 and lathe.after_percent == 50
    assert saw.fund_minutes is None and saw.after_percent is None
    assert saw.known_batch_minutes == 20 and saw.added_minutes is None
    assert saw.missing_times == ["Наладка отрезки"]

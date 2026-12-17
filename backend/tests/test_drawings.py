from hashlib import sha256
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.api.v1 import drawings as drawings_api
from app.core.config import settings
from app.domain.engine.drawing_ocr import read_drawing_annotations
from tests.conftest import ADMIN_EMAIL, MANAGER_EMAIL, TECHNOLOGIST_EMAIL
from tests.test_quotes import QUOTE_REQUEST, _auth, _login


def _drawing_bytes(fmt: str = "PNG") -> bytes:
    with BytesIO() as buffer:
        Image.new("RGB", (48, 36), "white").save(buffer, format=fmt)
        return buffer.getvalue()


@pytest.mark.parametrize(
    ("fmt", "media_type"), [("PNG", "image/png"), ("JPEG", "image/jpeg")]
)
def test_drawing_upload_preserves_encoded_image(
    client: TestClient, fmt: str, media_type: str
) -> None:
    data = _drawing_bytes(fmt)
    headers = _auth(_login(client, MANAGER_EMAIL))
    files = {"file": ("Чертёж T1", data, "application/octet-stream")}
    assert client.post("/api/v1/drawings", files=files).status_code == 401
    saved = client.post("/api/v1/drawings", files=files, headers=headers)
    assert saved.status_code == 201, saved.text
    document = saved.json()
    assert document["filename"] == "Чертёж T1"
    assert document["media_type"] == media_type
    assert document["size_bytes"] == len(data)
    assert document["sha256"] == sha256(data).hexdigest()
    assert (document["width"], document["height"]) == (48, 36)

    path = f"/api/v1/drawings/{document['id']}/content"
    assert client.get(path).status_code == 401
    content = client.get(path, headers=headers)
    assert content.status_code == 200
    assert content.content == data
    assert content.headers["content-type"] == media_type
    assert content.headers["cache-control"] == "private, no-store"


def test_drawing_requires_decodable_image_within_limits(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = _auth(_login(client, MANAGER_EMAIL))
    data = _drawing_bytes()
    for invalid in (b"plain text", data[: len(data) // 2]):
        rejected = client.post(
            "/api/v1/drawings",
            headers=headers,
            files={"file": ("image.png", invalid, "image/png")},
        )
        assert rejected.status_code == 422, rejected.text

    files = {"file": ("image.png", data, "image/png")}
    with monkeypatch.context() as limits:
        limits.setattr(settings, "drawing_max_pixels", 100)
        assert (
            client.post("/api/v1/drawings", headers=headers, files=files).status_code
            == 422
        )
    monkeypatch.setattr(settings, "drawing_max_bytes", len(data) - 1)
    assert (
        client.post("/api/v1/drawings", headers=headers, files=files).status_code == 413
    )


def test_quote_archives_only_confirmed_drawing_requirements(client: TestClient) -> None:
    manager = _auth(_login(client, MANAGER_EMAIL))
    tech = _auth(_login(client, TECHNOLOGIST_EMAIL))
    admin = _auth(_login(client, ADMIN_EMAIL))
    data = _drawing_bytes()
    response = client.post(
        "/api/v1/drawings",
        headers=manager,
        files={"file": ("T1.png", data, "image/png")},
    )
    assert response.status_code == 201, response.text
    drawing = response.json()
    drawing_path = f"/api/v1/drawings/{drawing['id']}"
    quote_path = "/api/v1/quotes"
    payload = {
        "name": "КП с чертежом",
        "request": QUOTE_REQUEST,
        "drawing_id": drawing["id"],
        "expected_drawing_requirements_version": None,
    }
    assert client.get(drawing_path, headers=admin).status_code == 200
    assert client.get(drawing_path + "/content", headers=tech).status_code == 404
    assert client.post(quote_path, headers=tech, json=payload).status_code == 404

    shared = client.post(quote_path, headers=manager, json=payload)
    assert shared.status_code == 201, shared.text
    draft = shared.json()
    assert draft["drawing"]["confirmed_requirements"] is None
    assert client.get(drawing_path + "/content", headers=tech).content == data
    zone = {
        "zone": "Шейка Ø20",
        "nominal_mm": "20",
        "lower_deviation_mm": "-0.013",
        "upper_deviation_mm": "0",
        "roughness_ra": "1.6",
        "hardness": "241–285 HB",
        "note": "Контроль по чертежу",
    }
    changes = {"zones": [zone], "expected_version": None}
    requirements_path = drawing_path + "/requirements"
    assert (
        client.patch(requirements_path, headers=manager, json=changes).status_code
        == 403
    )

    confirmed = client.patch(requirements_path, headers=tech, json=changes)
    assert confirmed.status_code == 200, confirmed.text
    first = confirmed.json()["confirmed_requirements"]
    assert first["confirmed_by"] == TECHNOLOGIST_EMAIL
    assert first["zones"] == [zone]
    assert client.post(quote_path, headers=manager, json=payload).status_code == 409
    payload["expected_drawing_requirements_version"] = first["version"]
    saved = client.post(quote_path, headers=manager, json=payload)
    assert saved.status_code == 201, saved.text
    archived = saved.json()
    assert archived["drawing"]["confirmed_requirements"] == first
    report_without_drawing_review = {
        **archived["result"]["report"],
        "recommendations": draft["result"]["report"]["recommendations"],
    }
    assert {**archived["result"], "report": report_without_drawing_review} == draft[
        "result"
    ]
    review = archived["result"]["report"]["recommendations"][0]
    assert review["code"] == "compare_drawing_roughness"
    assert review["section"] == "drawing" and "Ra 1,6" in review["reason"]

    invalid = {
        "zones": [{**zone, "upper_deviation_mm": "-0.020"}],
        "expected_version": first["version"],
    }
    assert (
        client.patch(requirements_path, headers=admin, json=invalid).status_code == 422
    )
    next_version = client.patch(
        requirements_path,
        headers=admin,
        json={
            "zones": [{**zone, "roughness_ra": "0.8"}],
            "expected_version": first["version"],
        },
    )
    assert next_version.status_code == 200, next_version.text
    assert (
        next_version.json()["confirmed_requirements"]["zones"][0]["roughness_ra"]
        == "0.8"
    )
    assert (
        client.patch(requirements_path, headers=tech, json=changes).status_code == 409
    )
    old_version = client.get(f"{quote_path}/{archived['id']}", headers=tech).json()
    assert old_version["drawing"] == archived["drawing"]
    assert old_version["result"]["report"]["recommendations"] == [review]
    assert (
        client.get(f"{quote_path}/{draft['id']}", headers=tech).json()["drawing"][
            "confirmed_requirements"
        ]
        is None
    )
    for quote in (draft, archived):
        assert (
            client.delete(f"{quote_path}/{quote['id']}", headers=manager).status_code
            == 204
        )
    assert client.get(drawing_path + "/content", headers=tech).status_code == 404
    assert client.get(drawing_path + "/content", headers=manager).content == data


def test_drawing_ocr_proposals_require_confirmation_and_keep_their_source(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    tsv = "\n".join(
        (
            "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop"
            "\twidth\theight\tconf\ttext",
            "5\t1\t1\t1\t1\t1\t10\t20\t40\t10\t95\tØ40",
            "5\t1\t1\t1\t1\t2\t60\t20\t40\t10\t95\t±0,02",
            "5\t1\t1\t1\t1\t3\t120\t20\t20\t10\t95\tRa",
            "5\t1\t1\t1\t1\t4\t145\t20\t15\t10\t95\t1,6",
            "5\t1\t2\t1\t1\t1\t30\t80\t75\t10\t95\tHRC 45–50",
            "5\t1\t3\t1\t1\t1\t155\t80\t30\t10\t95\tØ20",
            "5\t1\t3\t1\t1\t2\t187\t80\t25\t10\t95\t+0.03/-0.01",
        )
    )
    annotations = read_drawing_annotations(tsv, 200, 100)
    monkeypatch.setattr(drawings_api, "recognize_drawing", lambda data: annotations)
    manager = _auth(_login(client, MANAGER_EMAIL))
    tech = _auth(_login(client, TECHNOLOGIST_EMAIL))
    uploaded = client.post(
        "/api/v1/drawings",
        headers=manager,
        files={"file": ("OCR.png", _drawing_bytes(), "image/png")},
    )
    assert uploaded.status_code == 201
    drawing_id = uploaded.json()["id"]
    drawing_path = f"/api/v1/drawings/{drawing_id}"
    path = drawing_path + "/recognize"
    assert client.post(path).status_code == 401
    assert client.post(path, headers=manager).status_code == 403
    assert client.post(path, headers=tech).status_code == 404

    quote_payload = {
        "name": "КП с результатом OCR",
        "request": QUOTE_REQUEST,
        "drawing_id": drawing_id,
        "expected_drawing_requirements_version": None,
    }
    shared = client.post("/api/v1/quotes", headers=manager, json=quote_payload)
    assert shared.status_code == 201, shared.text
    recognized = client.post(path, headers=tech)
    assert recognized.status_code == 200, recognized.text
    size, roughness, hardness, shaft_end = recognized.json()["zones"]
    assert (
        size["nominal_mm"],
        size["lower_deviation_mm"],
        size["upper_deviation_mm"],
    ) == ("40", "-0.02", "0.02")
    assert size["source"] == {
        "text": "Ø40 ±0,02",
        "box": {"left": 0.05, "top": 0.2, "right": 0.5, "bottom": 0.3},
    }
    assert roughness["roughness_ra"] == "1.6"
    assert roughness["source"]["box"]["left"] == 0.6
    assert hardness["hardness"] == "HRC 45–50"
    assert shaft_end["lower_deviation_mm"] == "-0.01"
    assert shaft_end["upper_deviation_mm"] == "0.03"
    assert shaft_end["source"]["box"]["right"] == 1
    assert (
        client.get(drawing_path, headers=tech).json()["confirmed_requirements"] is None
    )

    corrected = {**size, "zone": "Шейка вала", "nominal_mm": "39.9"}
    confirmed = client.patch(
        drawing_path + "/requirements",
        headers=tech,
        json={"expected_version": None, "zones": [corrected]},
    )
    assert confirmed.status_code == 200, confirmed.text
    requirements = confirmed.json()["confirmed_requirements"]
    assert requirements["zones"] == [corrected]
    quote_payload["expected_drawing_requirements_version"] = requirements["version"]
    final = client.post("/api/v1/quotes", headers=manager, json=quote_payload)
    assert final.status_code == 201, final.text
    assert final.json()["drawing"]["confirmed_requirements"] == requirements
    previous = client.get(f"/api/v1/quotes/{shared.json()['id']}", headers=manager)
    assert previous.json()["drawing"]["confirmed_requirements"] is None

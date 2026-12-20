import asyncio
import hashlib
import json
import math
import struct
import subprocess
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import trimesh
from fastapi.testclient import TestClient

from app.core.config import settings
from app.domain.dto.calculation import CalculationResultDTO
from app.services import model_pipeline, scad_compiler, solidcraft
from app.services.scad_commands import step
from app.services.scad_gear import gear_cad_plan
from app.services.scad_native import translate_scad
from app.services.scad_plate import plate_commands
from app.services.scad_shaft_modules import shaft_module_commands, worm_cad_commands
from app.services.scad_turning import turning_commands
from app.services.step_transfer import compact_planar_step
from tests.conftest import ADMIN_EMAIL, PASSWORD, TECHNOLOGIST_EMAIL
from tests.test_step_recognition import _step_file, requires_ocp
from tests.test_stl_upload import MATERIAL, _login

PLATE = """
L = 80;
W = 50;
T = 10;
D = 8;
difference() {
  cube([L, W, T]);
  translate([L - 10, W/2, -1]) cylinder(h = T + 2, d = D);
}
"""

GEAR = """
$fn = 90;
z = 30;
m_n = 2;
beta = 0;
alpha_n = 20;
d_bore = 55; // Ø55 H7
difference() {
  linear_extrude(height = 66, center = true)
    polygon([for (i = [0 : 4*z-1])
      let(a = i*360/(4*z), r = (i%4 == 1 || i%4 == 2) ? 114.41 : 112)
      [r*cos(a), r*sin(a)]
    ]);
  cylinder(d = d_bore, h = 68, center = true);
}
"""

SHAFT = """
$fn = 4600;
d1 = 24; l1 = 20;
d2 = d1 * 2; l2 = 35;
d3 = 30; l3 = 25;
union() {
  cylinder(h = l1, d = d1);
  translate([0, 0, l1]) cylinder(h = l2, d = d2);
  translate([0, 0, l1 + l2]) cylinder(h = l3, d = d3);
}
"""

MODULE_SHAFT = """
$fn = 120;
horizontal = true;
keyways = true;
d1 = 22;
d2 = 36;
d3 = 28;
l1 = 24;
l2 = 54;
l3 = 42;
z2 = l1 + l2;
end_z = z2 + l3;
chamfer = 1;
key_width = 6;
groove_width = 2;
groove_depth = 0.5;
slot_count = 2;
drill_angle = -90;
eps = 0.04;
echo(str("Length = ", end_z));

module step_cylinder(z_start, length, d, ch_left = 0, ch_right = 0) {
    translate([0, 0, z_start])
    union() {
        if (ch_left > 0) {
            cylinder(h = ch_left, d1 = d - 2*ch_left, d2 = d);
        }
        translate([0, 0, ch_left - (ch_left > 0 ? eps : 0)])
            cylinder(h = length - ch_left - ch_right
                + (ch_left > 0 ? eps : 0) + (ch_right > 0 ? eps : 0), d = d);
        if (ch_right > 0) {
            translate([0, 0, length - ch_right])
                cylinder(h = ch_right, d1 = d, d2 = d - 2*ch_right);
        }
    }
}

module keyway_slot(z_start, z_end, r_shaft, width, depth, open_right = false) {
    r_slot = width / 2;
    x_pos = r_shaft - depth;
    actual_z_end = open_right ? (z_end + r_slot + 5) : z_end;
    if (actual_z_end - z_start > width) {
        hull() {
            translate([x_pos, 0, z_start + r_slot])
                rotate([0, 90, 0])
                cylinder(h = depth + 10, r = r_slot);
            translate([x_pos, 0, actual_z_end - r_slot])
                rotate([0, 90, 0])
                cylinder(h = depth + 10, r = r_slot);
        }
    }
}

module relief_groove(z_pos, d_shaft, width, depth) {
    translate([0, 0, z_pos])
    difference() {
        cylinder(h = width, d = d_shaft + 2);
        translate([0, 0, -eps])
            cylinder(h = width + 2*eps, d = d_shaft - 2*depth);
    }
}

rotate([0, horizontal ? 90 : 0, 0])
difference() {
    union() {
        step_cylinder(0, l1 + eps, d1, ch_left = chamfer);
        step_cylinder(l1, l2 + eps, d2);
        step_cylinder(z2, l3, d3, ch_right = chamfer);
    }
    relief_groove(l1 - groove_width + eps, d1, groove_width, groove_depth);
    if (keyways) {
        depth = 3;
        for (i = [0 : slot_count - 1]) {
            rotate([0, 0, i * (360 / slot_count)])
                keyway_slot(z2 - 14, z2, d2/2, key_width, 3, open_right = true);
        }
        keyway_slot(z_start = l1 + 5, z_end = l1 + 25, r_shaft = d2/2,
                    width = key_width, depth = depth);
    }
    translate([0, 0, end_z - 18])
        rotate([drill_angle, 0, 0])
        translate([0, 0, d3/2 - 2])
        cylinder(h = 12, d = 4);
}
"""


def test_plate_history_keeps_expressions() -> None:
    steps = plate_commands(PLATE)
    assert steps is not None
    assert steps[-1]["params"] == {
        "name": "Hole 1",
        "operation": "cut",
        "targets": ["Plate"],
        "base": ["L - 10", "W/2", "-1"],
        "height": "T + 2",
        "diameter": "D",
    }
    assert plate_commands(PLATE.replace("cube([L, W, T]);", "sphere(d=L);")) is None


def test_generated_plate_grid_uses_dimensions() -> None:
    steps = plate_commands("""
        $fn = 120;
        p_l = 80;
        p_w = 50;
        p_h = 10;
        function circle_pos(count, i, radius) =
          [radius * cos(360 * i / count), radius * sin(360 * i / count)];
        function grid_pos(count, i, span_a, span_b) =
          let (cols = ceil(sqrt(count)), rows = ceil(count / cols),
               col = i % cols, row = floor(i / cols))
          [
            cols == 1 ? 0 : (col - (cols - 1) / 2) * (span_a / cols),
            rows == 1 ? 0 : (row - (rows - 1) / 2) * (span_b / rows)
          ];
        difference() {
          translate([-p_l / 2, -p_w / 2, 0]) cube([p_l, p_w, p_h]);
          for (i = [0 : 4 - 1])
            let (p = grid_pos(4, i, 56, 35))
              translate([p[0], p[1], -1])
                cylinder(h = 12, d = 6, $fn = 48);
        }
        """)
    assert steps is not None
    assert len(steps) == 9
    assert steps[-1]["params"] == {
        "name": "Hole 4",
        "operation": "cut",
        "targets": ["Plate"],
        "base": ["p_l * 0.175", "p_w * 0.175", "-1"],
        "height": "p_h + 2",
        "diameter": "hole_diameter_1",
    }


def test_non_circular_profile_keeps_its_facets() -> None:
    code = "cylinder(h=10, d=20, $fn=6);"
    assert turning_commands(code) is None
    steps = translate_scad(code)
    assert any(command["command"] == "solid.extrude" for command in steps)
    assert not any(command["command"] == "solid.cylinder" for command in steps)
    profile = next(item["params"] for item in steps if item["command"] == "sketch.line")
    assert isinstance(profile, dict)
    assert profile["closed"]
    assert len(profile["points"]) == 6
    assert all(math.hypot(*point) == pytest.approx(10) for point in profile["points"])


def test_uniform_planar_scale_keeps_an_analytic_circle() -> None:
    commands = translate_scad("sx=2; linear_extrude(4) scale(sx) circle(r=2);")
    assert any(command["command"] == "sketch.circle.center" for command in commands)


def test_different_module_is_not_assumed_to_have_the_same_shape() -> None:
    altered = MODULE_SHAFT.replace("x_pos = r_shaft - depth;", "x_pos = depth;")
    assert shaft_module_commands(MODULE_SHAFT) is not None
    assert shaft_module_commands(altered) is None


class _FakeCli:
    """Ответы подменённого SolidCraft CLI: произвольная версия, замкнутые модели."""

    def __init__(self) -> None:
        self.version_output = "solidcraft-cli 9.9.9\n"
        self.run_exit_code = 0
        self.run_stderr = ""
        self.report: dict[str, object] = _CLOSED_CYLINDER
        self.document: dict[str, object] = _NATIVE_CYLINDER
        self.runs = 0
        self.run_args: list[list[str]] = []
        self.run_timeouts: list[int | None] = []

    def process(
        self, args: list[str], cwd: Path | None = None, *, timeout_s: int | None = None
    ) -> subprocess.CompletedProcess[str]:
        if args[1:] == ["--version"]:
            code = 0 if self.version_output else 1
            return subprocess.CompletedProcess(args, code, self.version_output, "")
        self.runs += 1
        self.run_args.append(list(args))
        self.run_timeouts.append(timeout_s)
        assert cwd is not None
        (cwd / "report.json").write_text(json.dumps(self.report), encoding="utf-8")
        if "--out" in args:
            name = args[args.index("--out") + 1]
            (cwd / name).write_bytes(_EXPORT_BOX_STL)
        if "--save" in args:
            name = args[args.index("--save") + 1]
            (cwd / name).write_text(json.dumps(self.document), encoding="utf-8")
        return subprocess.CompletedProcess(
            args, self.run_exit_code, "", self.run_stderr
        )


_CLOSED_CYLINDER = {
    "bodies": [
        {
            "name": "SCAD body 1",
            "closed": True,
            "bbox": {"min": [-5.0, -5.0, 0.0], "max": [5.0, 5.0, 10.0]},
            "volume_mm3": 1570.796,
            "faces": 3,
            "face_types": {"cylinder": 1, "plane": 2},
        }
    ],
    "body_count": 1,
    "total": {"volume_mm3": 1570.796},
}
_NATIVE_CYLINDER = {
    "format": "solidcraft/90",
    "name": "parametric",
    "units": "mm",
    "params": [],
    "features": [{"id": 1, "type": "cylinder", "body_names": ["SCAD body 1"]}],
}
# Экспорт «part.stl» подменённого CLI: замкнутый бокс, объём совпадает
# с _CLOSED_CYLINDER в пределах сверки _export_stl.
_EXPORT_BOX_STL = trimesh.exchange.stl.export_stl(
    trimesh.creation.box(extents=(10.0, 10.0, 15.70796))
)


@pytest.fixture
def fake_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _FakeCli:
    fake = _FakeCli()
    monkeypatch.setattr(settings, "cad_storage_dir", str(tmp_path / "cad"))
    monkeypatch.setattr(solidcraft, "_binary", lambda: "solidcraft-cli")
    monkeypatch.setattr(solidcraft, "_process", fake.process)
    yield fake
    solidcraft._cli_version.cache_clear()
    solidcraft._require_supported.cache_clear()


def test_any_solidcraft_cli_version_is_accepted(fake_cli: _FakeCli) -> None:
    assert solidcraft._require_supported("solidcraft-cli") == "9.9.9"
    revision = solidcraft.import_scad_source("cylinder(h=10, d=10, $fn=64);", 1)
    assert revision.version == "9.9.9"


def test_solidcraft_cli_without_version_is_unavailable(
    fake_cli: _FakeCli,
) -> None:
    fake_cli.version_output = ""
    with pytest.raises(
        solidcraft.SolidCraftUnavailable, match="не ответил на запрос версии"
    ):
        solidcraft._require_supported("solidcraft-cli")


def test_solidcraft_cli_failing_the_probe_is_unavailable(
    fake_cli: _FakeCli,
) -> None:
    fake_cli.version_output = "solidcraft-cli 0.30.0\n"
    fake_cli.run_exit_code = 2
    fake_cli.run_stderr = "error: unexpected argument '--param-check'"
    with pytest.raises(solidcraft.SolidCraftUnavailable, match="0.30.0.*--param-check"):
        solidcraft._require_supported("solidcraft-cli")


@pytest.fixture
def native_cad_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "cad_storage_dir", str(tmp_path / "cad"))
    monkeypatch.setattr(settings, "stl_storage_dir", str(tmp_path / "stl"))
    try:
        solidcraft._require_supported(solidcraft._binary())
    except solidcraft.SolidCraftUnavailable as exc:
        pytest.skip(str(exc))


@pytest.fixture
def cad_storage(native_cad_storage: None) -> None:
    if not scad_compiler.is_available():
        pytest.skip("Тесту импорта требуется OpenSCAD")


def test_scad_cad_quote_round_trip(client: TestClient, cad_storage: None) -> None:
    auth = {"Authorization": f"Bearer {_login(client)}"}
    other_login = client.post(
        "/api/v1/auth/login", json={"email": TECHNOLOGIST_EMAIL, "password": PASSWORD}
    )
    other = {"Authorization": f"Bearer {other_login.json()['access_token']}"}
    imported = client.post(
        "/api/v1/cad/from-scad", headers=auth, json={"scad_code": PLATE}
    )
    assert imported.status_code == 201, imported.text
    source_id = imported.json()["id"]
    source_path = f"/api/v1/cad/revisions/{source_id}"
    assert client.get(source_path, headers=other).status_code == 404
    source = client.get(source_path, headers=auth).json()
    assert source["origin"] == "scad_parametric"
    document = json.loads(source["document"])
    length = next(p for p in document["params"] if p["name"] == "L")
    length["expr"] = "100"
    edited = json.dumps(document)

    published = client.post(
        "/api/v1/cad/revisions",
        headers=auth,
        json={"document": edited, "parent_id": source_id},
    )
    assert published.status_code == 201, published.text
    model = published.json()
    revision_id = model["stl_id"]
    assert model["cad_revision_id"] == revision_id
    assert model["bbox_mm"] == pytest.approx([100, 50, 10], abs=0.01)
    assert model["v_net_cm3"] == pytest.approx((5000 - 16 * math.pi) / 100, abs=0.003)

    request = {
        "project_id": str(uuid4()),
        "batch_size": 3,
        "material": MATERIAL,
        "model_stl_id": revision_id,
        "blank_shape": "AUTO",
    }
    response = client.post("/api/v1/calculate/25d-feature", headers=auth, json=request)
    assert response.status_code == 200, response.text
    assert response.json()["stock_box_mm"] == pytest.approx([106, 56, 16])
    quote = client.post(
        "/api/v1/quotes", headers=auth, json={"name": "CAD Plate", "request": request}
    )
    assert quote.status_code == 201, quote.text
    model_pipeline.stl_storage_path(UUID(revision_id)).unlink()
    restored = client.post(f"/api/v1/scad/upload/{revision_id}/restore", headers=auth)
    assert restored.status_code == 200, restored.text
    assert restored.json()["cad_revision_id"] == revision_id
    reopened = client.get(f"/api/v1/cad/revisions/{revision_id}", headers=other)
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["document"] == edited
    assert reopened.json()["source_scad"] == PLATE
    assert (
        client.get(source_path, headers=auth).json()["document"] == source["document"]
    )


def test_native_import_rebuilds_scad_modules_and_profiles_without_openscad(
    client: TestClient,
    native_cad_storage: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "openscad_enabled", False)
    code = """
    $fn = 24;
    length = 30;
    radius = 4;
    thickness = 8;
    spacing = length / 3;
    count = 2;

    module pad(size) {
        linear_extrude(height=thickness, center=true)
        hull() {
            translate([-size/2 + radius, 0]) circle(r=radius);
            translate([size/2 - radius, 0]) circle(r=radius);
        }
    }
    module boss() {
        translate([0, 0, thickness/2]) rotate_extrude()
            polygon([[0,0], [3,0], [3,3], [2,4], [0,4]]);
    }
    difference() {
        union() { pad(length); boss(); }
        for (i = [0:count-1])
            translate([spacing*(2*i-1), 0, -thickness])
                cylinder(h=2*thickness, d=2);
    }
    """
    auth = {"Authorization": f"Bearer {_login(client)}"}
    response = client.post(
        "/api/v1/cad/from-scad", headers=auth, json={"scad_code": code}
    )
    assert response.status_code == 201, response.text
    imported = solidcraft.load_revision(UUID(response.json()["id"]))
    assert imported.origin == "scad_parametric"
    assert imported.source_scad == code
    assert not solidcraft._revision_path(imported.id).with_suffix(".stl").exists()
    document = json.loads(imported.document)
    assert {"sketch", "extrude", "revolve", "cylinder", "combine"} <= {
        feature["type"] for feature in document["features"]
    }
    assert not solidcraft._imported_features(document)

    with solidcraft._workdir() as job:
        (job / "model.json").write_text(imported.document, encoding="utf-8")
        report = solidcraft._run(job, "--in", "model.json", "--param", "length=36")
    body = report["bodies"][0]
    assert body["bbox"]["max"][0] == pytest.approx(18)
    assert body["face_types"]["cylinder"] >= 5
    expected_volume = (36 - 8) * 8 * 8 + (128 + 27 + 19 / 3 - 16) * math.pi
    assert body["volume_mm3"] == pytest.approx(expected_volume)

    response = client.post(
        "/api/v1/cad/revisions",
        headers=auth,
        json={"document": imported.document, "parent_id": str(imported.id)},
    )
    assert response.status_code == 201, response.text
    published = response.json()
    assert published["source_unchanged"] is False
    reopened = client.get(
        f"/api/v1/cad/revisions/{published['cad_revision_id']}", headers=auth
    )
    assert reopened.status_code == 200
    assert reopened.json()["document"] == imported.document


def test_native_import_revolves_a_profile_with_generated_points(
    client: TestClient, native_cad_storage: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "openscad_enabled", False)
    code = """
    $fn = 120;
    R = 10;
    H = 8;
    module blank() {
        rotate_extrude(angle=360) polygon([
            [0, 0],
            for (i = [0:3]) if (i % 2 == 0) let (z = i * H / 2) [R, z],
            [0, H],
        ]);
    }
    difference() {
        blank();
        translate([0, 0, -1]) cylinder(r=3, h=H+2);
    }
    """
    auth = {"Authorization": f"Bearer {_login(client)}"}
    response = client.post(
        "/api/v1/cad/from-scad", headers=auth, json={"scad_code": code}
    )
    assert response.status_code == 201, response.text
    revision = solidcraft.load_revision(UUID(response.json()["id"]))
    document = json.loads(revision.document)
    assert revision.origin == "scad_parametric"
    assert {"sketch", "revolve", "combine"} <= {
        feature["type"] for feature in document["features"]
    }
    assert not solidcraft._imported_features(document)
    assert not solidcraft._revision_path(revision.id).with_suffix(".stl").exists()

    with solidcraft._workdir() as job:
        (job / "model.json").write_text(revision.document, encoding="utf-8")
        original = solidcraft._run(job, "--in", "model.json")
        edited = solidcraft._run(job, "--in", "model.json", "--param", "R=12")
    assert original["body_count"] == edited["body_count"] == 1
    for report, radius in ((original, 10), (edited, 12)):
        body = report["bodies"][0]
        assert body["closed"]
        assert body["face_types"]["cylinder"] == 2
        assert body["bbox"]["max"] == pytest.approx([radius, radius, 8])
        assert body["volume_mm3"] == pytest.approx(math.pi * (radius**2 - 9) * 8)


def test_native_import_rebuilds_both_pow_arguments(
    client: TestClient, native_cad_storage: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "openscad_enabled", False)
    code = """
    input_scale = 2;
    input_power = 3;
    function side(scale, power) = pow(scale, power);
    cube([side(input_scale, input_power), 9 + pow(-2, input_power), 3]);
    """
    auth = {"Authorization": f"Bearer {_login(client)}"}
    imported = client.post(
        "/api/v1/cad/from-scad", headers=auth, json={"scad_code": code}
    )
    assert imported.status_code == 201, imported.text
    revision = solidcraft.load_revision(UUID(imported.json()["id"]))
    assert revision.origin == "scad_parametric"

    with solidcraft._workdir() as job:
        (job / "model.json").write_text(revision.document, encoding="utf-8")
        original = solidcraft._run(job, "--in", "model.json")
        edited = solidcraft._run(
            job,
            "--in",
            "model.json",
            "--param",
            "input_scale=3",
            "--param",
            "input_power=2",
        )
    assert original["bodies"][0]["bbox"]["max"] == pytest.approx([8, 1, 3])
    assert edited["bodies"][0]["bbox"]["max"] == pytest.approx([9, 13, 3])


def test_native_import_rebuilds_min_and_max_over_numbers_and_vectors(
    client: TestClient, native_cad_storage: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "openscad_enabled", False)
    code = """
    first_length = 10;
    second_length = 7;
    cube([
        max(first_length, second_length, 8),
        max([first_length, second_length, 3]),
        min([first_length, second_length, 12])
    ]);
    """
    auth = {"Authorization": f"Bearer {_login(client)}"}
    imported = client.post(
        "/api/v1/cad/from-scad", headers=auth, json={"scad_code": code}
    )
    assert imported.status_code == 201, imported.text
    revision = solidcraft.load_revision(UUID(imported.json()["id"]))
    assert revision.origin == "scad_parametric"

    with solidcraft._workdir() as job:
        (job / "model.json").write_text(revision.document, encoding="utf-8")
        original = solidcraft._run(job, "--in", "model.json")
        edited = solidcraft._run(
            job,
            "--in",
            "model.json",
            "--param",
            "first_length=4",
            "--param",
            "second_length=9",
        )
    assert original["bodies"][0]["bbox"]["max"] == pytest.approx([10, 10, 7])
    assert edited["bodies"][0]["bbox"]["max"] == pytest.approx([9, 9, 4])


@pytest.mark.parametrize(
    ("geometry", "min_before", "max_before", "min_after", "max_after", "volume_after"),
    [
        pytest.param(
            """factor = max(1, pow(sx, 2) / 2);
            linear_extrude(4, center=true) translate([10,5])
                scale([factor,1,3]) translate([2,0]) circle(r=2);""",
            [10, 3, -2],
            [18, 7, 2],
            [10, 3, -2],
            [28, 7, 2],
            72 * math.pi,
            id="extruded-ellipse",
        ),
        pytest.param(
            """linear_extrude(4, center=true) translate([10,5]) scale([1,0.5]) hull() {
                translate([-6,0]) scale([sx,2]) circle(r=3);
                translate([6,0]) scale([sx,2]) circle(r=3);
            }""",
            [-2, 2, -2],
            [22, 8, 2],
            [-5, 2, -2],
            [25, 8, 2],
            288 + 108 * math.pi,
            id="hull-of-ellipses",
        ),
        pytest.param(
            "rotate_extrude() translate([10,0]) scale([sx,1]) circle(r=2);",
            [-14, -14, -2],
            [14, 14, 2],
            [-16, -16, -2],
            [16, 16, 2],
            240 * math.pi**2,
            id="revolved-ellipse",
        ),
        pytest.param(
            "translate([5,0,0]) scale([-sx,2,1]) cube([3,4,5]);",
            [-1, 0, 0],
            [5, 8, 5],
            [-4, 0, 0],
            [5, 8, 5],
            360,
            id="scaled-and-reflected-body",
        ),
    ],
)
def test_native_import_rebuilds_scaled_geometry(
    client: TestClient,
    native_cad_storage: None,
    monkeypatch: pytest.MonkeyPatch,
    geometry: str,
    min_before: list[int],
    max_before: list[int],
    min_after: list[int],
    max_after: list[int],
    volume_after: float,
) -> None:
    monkeypatch.setattr(settings, "openscad_enabled", False)
    auth = {"Authorization": f"Bearer {_login(client)}"}
    imported = client.post(
        "/api/v1/cad/from-scad", headers=auth, json={"scad_code": f"sx=2;\n{geometry}"}
    )
    assert imported.status_code == 201, imported.text
    revision = solidcraft.load_revision(UUID(imported.json()["id"]))
    assert not solidcraft._imported_features(json.loads(revision.document))

    with solidcraft._workdir() as job:
        (job / "model.json").write_text(revision.document, encoding="utf-8")
        original = solidcraft._run(job, "--in", "model.json")
        edited = solidcraft._run(job, "--in", "model.json", "--param", "sx=3")
    assert original["body_count"] == edited["body_count"] == 1
    assert original["bodies"][0]["bbox"]["min"] == pytest.approx(min_before)
    assert original["bodies"][0]["bbox"]["max"] == pytest.approx(max_before)
    assert edited["bodies"][0]["bbox"]["min"] == pytest.approx(min_after)
    assert edited["bodies"][0]["bbox"]["max"] == pytest.approx(max_after)
    assert edited["total"]["volume_mm3"] == pytest.approx(volume_after)


@pytest.mark.parametrize(
    ("geometry", "minimum", "maximum", "area"),
    [
        pytest.param(
            "mirror(v=[3,0,3]) translate([7,2,1]) cube([3,5,depth]);",
            [-5, 2, -10],
            [-1, 7, -7],
            15,
            id="oblique-solid",
        ),
        pytest.param(
            "linear_extrude(depth) mirror([1,1]) translate([4,8]) square([2,3]);",
            [-11, -6, 0],
            [-8, -4, 4],
            6,
            id="planar-profile",
        ),
        pytest.param(
            """difference() {
                cube([20,12,depth]);
                mirror([0,1,0]) translate([4,-3,-1]) cylinder(r=1, h=depth+2);
            }""",
            [0, 0, 0],
            [20, 12, 4],
            240 - math.pi,
            id="mirrored-cut",
        ),
        pytest.param(
            """linear_extrude(depth) mirror([0,2,1]) hull() {
                translate([5,4]) circle(r=2);
                translate([5,8]) circle(r=2);
            }""",
            [3, -6, 0],
            [7, -1.2, 4],
            0.6 * (16 + 4 * math.pi),
            id="projected-planar-hull",
        ),
        pytest.param(
            """hull() {
                mirror() cube([2,3,depth]);
                mirror([0,0,0]) cube([2,3,depth]);
            }""",
            [-2, 0, 0],
            [2, 3, 4],
            12,
            id="prismatic-hull-with-default-and-zero-normals",
        ),
        pytest.param(
            """hull() {
                translate([1,2,0]) cube([3,5,depth]);
                mirror([2,-2,0]) translate([2,6,0]) cube([5,3,depth]);
            }""",
            [1, 2, 0],
            [9, 7, 4],
            40,
            id="prismatic-hull-with-diagonal-normal",
        ),
    ],
)
def test_native_import_rebuilds_mirrored_geometry(
    client: TestClient,
    native_cad_storage: None,
    monkeypatch: pytest.MonkeyPatch,
    geometry: str,
    minimum: list[float],
    maximum: list[float],
    area: float,
) -> None:
    monkeypatch.setattr(settings, "openscad_enabled", False)
    auth = {"Authorization": f"Bearer {_login(client)}"}
    imported = client.post(
        "/api/v1/cad/from-scad",
        headers=auth,
        json={"scad_code": f"depth=4;\n{geometry}"},
    )
    assert imported.status_code == 201, imported.text
    revision = solidcraft.load_revision(UUID(imported.json()["id"]))
    assert revision.origin == "scad_parametric"
    assert not solidcraft._imported_features(json.loads(revision.document))

    with solidcraft._workdir() as job:
        (job / "model.json").write_text(revision.document, encoding="utf-8")
        original = solidcraft._run(job, "--in", "model.json")
        edited = solidcraft._run(job, "--in", "model.json", "--param", "depth=7")
    assert original["body_count"] == edited["body_count"] == 1
    assert original["bodies"][0]["bbox"]["min"] == pytest.approx(minimum)
    assert original["bodies"][0]["bbox"]["max"] == pytest.approx(maximum)
    assert original["total"]["volume_mm3"] == pytest.approx(4 * area)
    assert edited["total"]["volume_mm3"] == pytest.approx(7 * area)


@pytest.mark.parametrize(
    (
        "geometry",
        "minimum",
        "maximum",
        "edited_minimum",
        "edited_maximum",
        "area",
        "arcs",
    ),
    [
        pytest.param(
            """
            hull() {
                for (x = [-3, 3], y = [-5, 5])
                    translate([x, y, 1]) cylinder(h=span, r=2);
            }
            """,
            [-5, -7, 1],
            [5, 7, 9],
            [-5, -7, 1],
            [5, 7, 13],
            6 * 10 + 2 * 2 * (6 + 10) + math.pi * 4,
            4,
            id="rounded-plate",
        ),
        pytest.param(
            """
            hull() {
                translate([0, 0, 5]) rotate([0, -90, 0])
                    cylinder(h=span, r=2, center=true);
                cube([span, 4, 2], center=true);
            }
            """,
            [-4, -2, -1],
            [4, 2, 7],
            [-6, -2, -1],
            [6, 2, 7],
            4 * 6 + math.pi * 2,
            1,
            id="sideways-cylinder-and-box",
        ),
    ],
)
def test_native_import_rebuilds_prismatic_hulls(
    client: TestClient,
    native_cad_storage: None,
    monkeypatch: pytest.MonkeyPatch,
    geometry: str,
    minimum: list[int],
    maximum: list[int],
    edited_minimum: list[int],
    edited_maximum: list[int],
    area: float,
    arcs: int,
) -> None:
    monkeypatch.setattr(settings, "openscad_enabled", False)
    auth = {"Authorization": f"Bearer {_login(client)}"}
    imported = client.post(
        "/api/v1/cad/from-scad",
        headers=auth,
        json={"scad_code": f"$fn=96; span=8;\n{geometry}"},
    )
    assert imported.status_code == 201, imported.text
    revision = solidcraft.load_revision(UUID(imported.json()["id"]))
    assert revision.origin == "scad_parametric"
    assert not solidcraft._imported_features(json.loads(revision.document))

    with solidcraft._workdir() as job:
        (job / "model.json").write_text(revision.document, encoding="utf-8")
        original = solidcraft._run(job, "--in", "model.json")
        edited = solidcraft._run(job, "--in", "model.json", "--param", "span=12")
    assert original["body_count"] == edited["body_count"] == 1
    assert original["bodies"][0]["bbox"]["min"] == pytest.approx(minimum)
    assert original["bodies"][0]["bbox"]["max"] == pytest.approx(maximum)
    assert edited["bodies"][0]["bbox"]["min"] == pytest.approx(edited_minimum)
    assert edited["bodies"][0]["bbox"]["max"] == pytest.approx(edited_maximum)
    assert original["total"]["volume_mm3"] == pytest.approx(area * 8)
    assert edited["total"]["volume_mm3"] == pytest.approx(area * 12)
    for report in (original, edited):
        body = report["bodies"][0]
        assert body["closed"]
        assert body["face_types"]["cylinder"] == arcs


def test_native_import_rebuilds_extruded_offset_opening(
    client: TestClient, native_cad_storage: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "openscad_enabled", False)
    code = """
    $fn = 100;
    W = 90;
    R = 5;
    module pocket() {
        offset(r=R) offset(r=-R) difference() {
            translate([0, -30]) square([W, 60]);
            translate([W, 0]) circle(r=36);
        }
    }
    linear_extrude(4, center=true) translate([3, 5]) pocket();
    """
    auth = {"Authorization": f"Bearer {_login(client)}"}
    imported = client.post(
        "/api/v1/cad/from-scad", headers=auth, json={"scad_code": code}
    )
    assert imported.status_code == 201, imported.text
    revision = solidcraft.load_revision(UUID(imported.json()["id"]))
    document = json.loads(revision.document)
    assert revision.origin == "scad_parametric"
    assert {"sketch", "extrude", "combine", "fillet"} <= {
        feature["type"] for feature in document["features"]
    }
    assert not solidcraft._imported_features(document)
    assert not solidcraft._revision_path(revision.id).with_suffix(".stl").exists()

    with solidcraft._workdir() as job:
        (job / "model.json").write_text(revision.document, encoding="utf-8")
        original = solidcraft._run(job, "--in", "model.json")
        edited = solidcraft._run(
            job, "--in", "model.json", "--param", "R=7", "--param", "W=92"
        )
    assert original["body_count"] == edited["body_count"] == 1
    for report, width, radius in ((original, 90, 5), (edited, 92, 7)):
        body = report["bodies"][0]
        assert body["closed"]
        assert body["face_types"] == {"cylinder": 5, "plane": 5}
        # The corner fillet center is on the inset line and enlarged circle.
        right = 3 + width - math.sqrt((36 + radius) ** 2 - (30 - radius) ** 2) + radius
        assert body["bbox"]["min"] == pytest.approx([3, -25, -2])
        assert body["bbox"]["max"] == pytest.approx([right, 35, 2])


def test_archived_gear_keeps_stock_and_cost_after_cad_round_trip(
    client: TestClient, cad_storage: None
) -> None:
    auth = {"Authorization": f"Bearer {_login(client)}"}
    admin_login = client.post(
        "/api/v1/auth/login", json={"email": ADMIN_EMAIL, "password": PASSWORD}
    )
    admin = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}
    material = client.post(
        "/api/v1/materials",
        headers=admin,
        json={
            "grade": "Сталь 45",
            "iso_group": "P",
            "density_g_cm3": "7.85",
            "machinability_factor": "1",
            "cost_per_kg": "120.50",
            "scrap_price_per_kg": "15.00",
        },
    )
    assert material.status_code == 201, material.text
    material_id = material.json()["id"]

    shared = {
        "project_id": str(uuid4()),
        "batch_size": 20,
        "material": MATERIAL,
        "material_id": material_id,
        "blank_shape": "AUTO",
        "allowance_mm": 3,
    }
    scad_request = {
        **shared,
        "scad_code": GEAR,
        "base_template": {
            "type": "T4_PLATE",
            "dimensions": {"length": 228.82, "width": 228.82, "height": 66},
        },
    }
    legacy = client.post(
        "/api/v1/quotes",
        json={"name": "Архивное колесо", "request": scad_request},
        headers=auth,
    )
    assert legacy.status_code == 201, legacy.text
    compiled, _ = asyncio.run(scad_compiler.compile_and_measure(GEAR))
    owner_id = client.get("/api/v1/auth/me", headers=auth).json()["id"]
    archived = solidcraft.import_scad(
        GEAR, compiled.stl_bytes, owner_id, allow_legacy_mesh=True
    )
    source_id = str(archived.id)
    revision = client.get(f"/api/v1/cad/revisions/{source_id}", headers=auth).json()
    published = client.post(
        "/api/v1/cad/revisions",
        json={"document": revision["document"], "parent_id": source_id},
        headers=auth,
    )
    assert published.status_code == 201, published.text
    model = published.json()
    assert model["source_unchanged"] is True
    assert model["route_declarations"]["gear"]["module_mm"] == 2
    assert model["route_declarations"]["bore_tolerance"] == "H7"
    cad_request = {**shared, "model_stl_id": model["stl_id"]}
    calc_path = "/api/v1/calculate/25d-feature"

    def estimate(payload: dict[str, object]) -> CalculationResultDTO:
        response = client.post(calc_path, json=payload, headers=auth)
        assert response.status_code == 200, response.text
        return CalculationResultDTO.model_validate(response.json())

    before = estimate(scad_request)
    after = estimate(cad_request)
    assert before.standard_stock_diameter_mm == after.standard_stock_diameter_mm == 240
    assert before.round_stock == after.round_stock
    assert after.round_stock is not None
    assert after.round_stock.purchase.length_mm == 76
    assert after.round_stock.after_sawing.length_mm == 72
    for field in ("m_gross_kg", "machine_time_min", "price_per_part", "operations"):
        assert getattr(before, field) == getattr(after, field)
    gear = next(op for op in after.operations if op.code == "GEAR_HOBBING")
    assert gear.machine_rate_per_min is None
    assert gear.pending_reason
    scad_ladder = client.post(f"{calc_path}/ladder", json=scad_request, headers=auth)
    cad_ladder = client.post(f"{calc_path}/ladder", json=cad_request, headers=auth)
    assert scad_ladder.status_code == cad_ladder.status_code == 200
    keys = ("batch_size", "price_per_part", "batch_total_price")
    assert [tuple(row[key] for key in keys) for row in scad_ladder.json()] == [
        tuple(row[key] for key in keys) for row in cad_ladder.json()
    ]

    quote = {
        "name": "Зубчатое колесо",
        "request": cad_request,
        "expected_calculation_version": after.calculation_version,
    }
    final = client.post(
        "/api/v1/quotes", json={**quote, "status": "final"}, headers=auth
    )
    assert final.status_code == 422
    saved = client.post("/api/v1/quotes", json=quote, headers=auth)
    assert saved.status_code == 201, saved.text
    assert saved.json()["status"] == "draft"
    restored = client.post(
        f"/api/v1/scad/upload/{model['stl_id']}/restore", headers=auth
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["route_declarations"] == model["route_declarations"]

    for code in ("SAW_CUT", "DRILL_CNC", "GEAR_HOBBING"):
        normative = client.post(
            "/api/v1/operations",
            headers=admin,
            json={
                "code": code,
                "work_center_group": "TURNING_CNC",
                "setup_time_base_min": "25",
                "q_rough_cm3_min": "20",
                "s_finish_dm2_min": "2",
                "tool_set_cost": "100",
                "tool_life_min": "10",
            },
        )
        assert normative.status_code == 201, normative.text
    unassigned = estimate(cad_request)
    assert unassigned.price_per_part is None
    assert any(
        "совместимый станок" in reason for reason in unassigned.missing_normatives
    )
    centers = client.get("/api/v1/work-centers", headers=admin).json()
    center = next(row for row in centers if row["code"] == "TURN_CNC_01")
    tools = {
        "name": "Тестовый инструмент",
        "min_diameter_mm": 1,
        "max_diameter_mm": 300,
        "reach_mm": 150,
        "gear_module_mm": 2,
        "gear_pressure_angle_deg": 20,
    }
    passport = client.patch(
        f"/api/v1/work-centers/{center['id']}",
        headers=admin,
        json={
            "max_turning_diameter_mm": "300",
            "route_capabilities": [
                {
                    "process": process,
                    "workholding": "Контрольное закрепление",
                    "max_part_diameter_mm": 300,
                    "max_part_length_mm": 300,
                    "min_helix_deg": -60,
                    "max_helix_deg": 60,
                    "tools": [tools],
                }
                for process in (
                    "sawing",
                    "turning",
                    "boring",
                    "drilling",
                    "gear_cutting",
                )
            ],
        },
    )
    assert passport.status_code == 200, passport.text
    costed = estimate(cad_request)
    assert costed.operations == estimate(scad_request).operations
    gear = next(op for op in costed.operations if op.code == "GEAR_HOBBING")
    assert gear.cost > 0 and gear.tool_cost > 0
    assert gear.pending_reason is None
    assert not costed.missing_normatives
    final = client.post(
        "/api/v1/quotes",
        json={
            **quote,
            "status": "final",
            "expected_calculation_version": costed.calculation_version,
        },
        headers=auth,
    )
    assert final.status_code == 201, final.text
    replay = client.get(f"/api/v1/quotes/{final.json()['id']}/replay", headers=auth)
    assert replay.status_code == 200 and replay.json()["status"] == "matches", (
        replay.text
    )

    assortment_url = f"/api/v1/materials/{material_id}/round-assortment"
    for diameter in (240, 250):
        assortment = client.post(
            assortment_url,
            json={"size_mm": diameter, "standard": "ГОСТ 2590-2006"},
            headers=admin,
        )
        assert assortment.status_code == 201, assortment.text
    assert estimate(cad_request).standard_stock_diameter_mm == 240
    chosen = estimate({**cad_request, "stock_assortment_id": assortment.json()["id"]})
    assert chosen.standard_stock_diameter_mm == 250

    square_plate = estimate(
        {
            **scad_request,
            "scad_code": "difference() {"
            "cube([74,74,12], center=true); cylinder(d=25,h=14,center=true); }",
        }
    )
    assert square_plate.stock_box_mm == pytest.approx((80, 80, 18))
    assert square_plate.operations[0].code == "MILL_CNC_FACE"

    edited = client.post(
        "/api/v1/cad/from-scad",
        json={"scad_code": GEAR.replace("114.41", "115.5")},
        headers=auth,
    )
    assert edited.status_code == 201, edited.text
    edited_revision = solidcraft.load_revision(UUID(edited.json()["id"]))
    assert edited_revision.origin == "scad_parametric"
    assert not solidcraft._imported_features(json.loads(edited_revision.document))


def test_unsupported_saved_scad_reports_location_and_archived_step_opens(
    client: TestClient, cad_storage: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = {"Authorization": f"Bearer {_login(client)}"}
    code = "hull() { cube([40, 30, 8]); translate([2, 2, 2]) cube([20, 12, 4]); }"
    payload = {"scad_code": code}
    denied = client.post("/api/v1/cad/from-scad", headers=auth, json=payload)
    assert denied.status_code == 422, denied.text
    assert "SCAD 1:1" in denied.json()["detail"]
    assert "hull" in denied.json()["detail"]

    request = {
        "project_id": str(uuid4()),
        "batch_size": 5,
        "material": MATERIAL,
        "scad_code": code,
        "base_template": {
            "type": "T4_PLATE",
            "dimensions": {"length": 40, "width": 30, "height": 8},
        },
    }
    saved = client.post(
        "/api/v1/quotes", headers=auth, json={"name": "Архив", "request": request}
    )
    assert saved.status_code == 201, saved.text
    compiled, _ = asyncio.run(scad_compiler.compile_and_measure(code))
    owner_id = client.get("/api/v1/auth/me", headers=auth).json()["id"]
    archived = solidcraft.import_scad(
        code, compiled.stl_bytes, owner_id, allow_legacy_mesh=True
    )
    monkeypatch.setattr(settings, "openscad_enabled", False)
    rejected = client.post(
        "/api/v1/cad/from-scad",
        headers=auth,
        json=payload,
    )
    assert rejected.status_code == 422, rejected.text
    assert rejected.json() == denied.json()
    revision = client.get(f"/api/v1/cad/revisions/{archived.id}", headers=auth)
    assert revision.status_code == 200
    assert revision.json()["origin"] == "scad_step"
    feature = json.loads(revision.json()["document"])["features"][0]
    assert feature["step"].startswith("ISO-10303-21;")

    document = revision.json()["document"]
    fresh = client.post(
        "/api/v1/cad/revisions", headers=auth, json={"document": document}
    )
    assert fresh.status_code == 422, fresh.text
    edited = json.loads(document)
    edited["features"][0]["id"] += 1
    replacement = client.post(
        "/api/v1/cad/revisions",
        headers=auth,
        json={"document": json.dumps(edited), "parent_id": str(archived.id)},
    )
    assert replacement.status_code == 422, replacement.text


# Отчёт и документ, которые CLI возвращает для STEP-бруса 30 × 20 × 16 мм.
_STEP_BOX_REPORT = {
    "bodies": [
        {
            "name": "STEP body 1",
            "closed": True,
            "bbox": {"min": [0.0, 0.0, 0.0], "max": [30.0, 20.0, 16.0]},
            "volume_mm3": 9600.0,
            "faces": 6,
            "face_types": {"plane": 6},
        }
    ],
    "body_count": 1,
    "total": {"volume_mm3": 9600.0},
}
_STEP_DOCUMENT = {
    "format": "solidcraft/90",
    "name": "step",
    "units": "mm",
    "params": [],
    "features": [{"id": 1, "type": "import", "name": "STEP", "step": "ISO-10303-21;"}],
}


@requires_ocp
def test_step_opens_in_editor_once_and_only_with_the_imported_solid(
    client: TestClient,
    fake_cli: _FakeCli,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "stl_storage_dir", str(tmp_path / "stl"))
    auth = {"Authorization": f"Bearer {_login(client)}"}
    other_login = client.post(
        "/api/v1/auth/login", json={"email": TECHNOLOGIST_EMAIL, "password": PASSWORD}
    )
    other = {"Authorization": f"Bearer {other_login.json()['access_token']}"}
    files = {"file": ("block.step", _step_file(tmp_path / "block.step", "block"))}
    upload = client.post("/api/v1/scad/upload-step", headers=auth, files=files)
    assert upload.status_code == 200, upload.text
    stl_id = upload.json()["stl_id"]
    assert upload.json()["cad_revision_id"] is None

    fake_cli.report = _STEP_BOX_REPORT
    fake_cli.document = _STEP_DOCUMENT
    solidcraft._require_supported(solidcraft._binary())
    runs = fake_cli.runs
    opened = client.post(f"/api/v1/cad/from-step/{stl_id}", headers=auth)
    assert opened.status_code == 201, opened.text
    assert opened.json() == {"id": stl_id}
    assert fake_cli.runs == runs + 1
    source_path = f"/api/v1/cad/revisions/{stl_id}"
    assert client.get(source_path, headers=other).status_code == 404
    source = client.get(source_path, headers=auth).json()
    assert source["origin"] == "step"
    assert source["document"] == json.dumps(_STEP_DOCUMENT)
    revision = solidcraft.load_revision(UUID(stl_id))
    assert revision.source_unchanged
    assert revision.source_scad is None

    # Сохранённая версия возвращается без повторного запуска CLI.
    assert client.post(f"/api/v1/cad/from-step/{stl_id}", headers=auth).json() == {
        "id": stl_id
    }
    assert fake_cli.runs == runs + 1
    restored = client.post(f"/api/v1/scad/upload/{stl_id}/restore", headers=auth)
    assert restored.status_code == 200, restored.text
    assert restored.json()["cad_revision_id"] == stl_id

    # Тело, которое не совпадает с измерениями импорта, не сохраняется.
    plate = {"file": ("plate.step", _step_file(tmp_path / "plate.step", "plate"))}
    second = client.post("/api/v1/scad/upload-step", headers=auth, files=plate)
    fake_cli.report = _CLOSED_CYLINDER
    fake_cli.document = _NATIVE_CYLINDER
    rejected = client.post(
        f"/api/v1/cad/from-step/{second.json()['stl_id']}", headers=auth
    )
    assert rejected.status_code == 422, rejected.text
    assert "расходится" in rejected.json()["detail"]
    assert solidcraft.step_revision(UUID(second.json()["stl_id"])) is None

    box = trimesh.creation.box(extents=[10, 10, 10])
    plain = client.post(
        "/api/v1/scad/upload",
        headers=auth,
        files={"file": ("box.stl", trimesh.exchange.stl.export_stl(box))},
    )
    assert plain.status_code == 200, plain.text
    for missing in (plain.json()["stl_id"], str(uuid4())):
        absent = client.post(f"/api/v1/cad/from-step/{missing}", headers=auth)
        assert absent.status_code == 404, absent.text


@requires_ocp
def test_step_opens_in_editor_and_unchanged_publish_keeps_the_step(
    client: TestClient, native_cad_storage: None, tmp_path: Path
) -> None:
    auth = {"Authorization": f"Bearer {_login(client)}"}
    payload = _step_file(tmp_path / "plate.step", "plate")
    upload = client.post(
        "/api/v1/scad/upload-step",
        headers=auth,
        files={"file": ("plate.step", payload)},
    )
    assert upload.status_code == 200, upload.text
    imported = upload.json()
    stl_id = imported["stl_id"]
    opened = client.post(f"/api/v1/cad/from-step/{stl_id}", headers=auth)
    assert opened.status_code == 201, opened.text
    assert opened.json() == {"id": stl_id}
    source = client.get(f"/api/v1/cad/revisions/{stl_id}", headers=auth).json()
    assert source["origin"] == "step"
    document = json.loads(source["document"])
    assert [feature["type"] for feature in document["features"]] == ["import"]

    # Без CAD-правок переданная версия остаётся исходным импортом STEP.
    published = client.post(
        "/api/v1/cad/revisions",
        headers=auth,
        json={"document": source["document"], "parent_id": stl_id},
    )
    assert published.status_code == 201, published.text
    untouched = published.json()
    assert untouched["stl_id"] != stl_id
    assert untouched["cad_revision_id"] == untouched["stl_id"]
    assert untouched["source_unchanged"] is True
    assert untouched["mesh_sha256"] == imported["mesh_sha256"]
    assert untouched["stl_base64"] == imported["stl_base64"]
    recognition = untouched["recognition"]["source"]
    assert recognition["format"] == "step"
    assert recognition["revision_sha256"] == hashlib.sha256(payload).hexdigest()
    assert untouched["bbox_mm"] == imported["bbox_mm"]

    # Добавленная операция публикует новую сетку вместо снимка STEP.
    with solidcraft._workdir() as job:
        (job / "before.json").write_text(source["document"], encoding="utf-8")
        report = solidcraft._run(job, "--in", "before.json")
        solidcraft._script(
            job,
            [
                step(
                    "solid.cylinder",
                    base=[35, 25, -1],
                    diameter=8,
                    height=18,
                    operation="cut",
                    targets=[report["bodies"][0]["name"]],
                )
            ],
            "--in",
            "before.json",
            "--save",
            "cut.json",
        )
        edited = (job / "cut.json").read_text(encoding="utf-8")
    changed = client.post(
        "/api/v1/cad/revisions",
        headers=auth,
        json={"document": edited, "parent_id": stl_id},
    )
    assert changed.status_code == 201, changed.text
    cut = changed.json()
    assert cut["source_unchanged"] is False
    assert cut["recognition"]["source"]["format"] == "stl"
    assert cut["v_net_cm3"] == pytest.approx(
        untouched["v_net_cm3"] - math.pi * 16 * 16 / 1000, abs=0.01
    )


def test_publish_new_solidcraft_part(client: TestClient, cad_storage: None) -> None:
    auth = {"Authorization": f"Bearer {_login(client)}"}
    with solidcraft._workdir() as job:
        solidcraft._script(
            job,
            [
                step("parameters.add", name="diameter", expression="30 mm"),
                step("solid.cylinder", diameter="diameter", height=12),
            ],
            "--save",
            "part.json",
        )
        document = solidcraft._document(job, "part.json")
    response = client.post(
        "/api/v1/cad/revisions", headers=auth, json={"document": document}
    )
    assert response.status_code == 201, response.text
    revision = solidcraft.load_revision(UUID(response.json()["cad_revision_id"]))
    assert revision.origin == "native"
    assert response.json()["bbox_mm"] == pytest.approx([30, 30, 12], abs=0.05)

    mesh_doc = {"format": "solidcraft/74", "features": [{"type": "mesh_import"}]}
    rejected = client.post(
        "/api/v1/cad/revisions", headers=auth, json={"document": json.dumps(mesh_doc)}
    )
    assert rejected.status_code == 422, rejected.text
    assert "CAD-операций" in rejected.json()["detail"]


def test_step_compaction_keeps_edges_and_shared_surfaces(tmp_path: Path) -> None:
    path = tmp_path / "compact.step"
    path.write_text(
        """ISO-10303-21;
DATA;
#1=ADVANCED_FACE('',(#2),#3,.T.);
#2=EDGE_CURVE('',#4,#5,#6,.T.);
#3=PLANE('',#8);
#4=CARTESIAN_POINT('',(0.,0.,0.));
#5=CARTESIAN_POINT('',(1.,0.,0.));
#6=SURFACE_CURVE('',#7,(#9),.PCURVE_S1.);
#7=LINE('',#4,#8);
#8=DIRECTION('',(1.,0.,0.));
#9=PCURVE('',#3,#10);
#10=DEFINITIONAL_REPRESENTATION('',(#7),#8);
#11=PRODUCT('description #9','part','',());
ENDSEC;
END-ISO-10303-21;
""",
        encoding="ascii",
    )

    assert compact_planar_step(path)
    compact = path.read_text(encoding="ascii")
    assert "#2=EDGE_CURVE('',#4,#5,#7,.T.);" in compact
    assert "#3=PLANE('',#8);" in compact
    assert "#7=LINE('',#4,#8);" in compact
    assert "description #9" in compact
    assert all(f"#{tag}=" not in compact for tag in (6, 9, 10))


def test_open_mesh_remains_a_reference(cad_storage: None) -> None:
    mesh = trimesh.creation.box(extents=[40, 30, 8])
    mesh.update_faces(list(range(len(mesh.faces) - 1)))
    revision = solidcraft.import_scad(
        "cube([40, 30, 8]);", mesh.export(file_type="stl"), 1, allow_legacy_mesh=True
    )
    assert revision.origin == "scad_mesh"
    assert json.loads(revision.document)["features"]


def test_dense_shaft_import_keeps_parameters_and_accepts_a_cut(
    client: TestClient, cad_storage: None
) -> None:
    auth = {"Authorization": f"Bearer {_login(client)}"}
    imported = client.post(
        "/api/v1/cad/from-scad", headers=auth, json={"scad_code": SHAFT}
    )
    assert imported.status_code == 201, imported.text
    revision_id = imported.json()["id"]
    source = solidcraft.load_revision(UUID(revision_id))
    assert source.origin == "scad_parametric"
    assert not solidcraft._revision_path(source.id).with_suffix(".stl").exists()

    with solidcraft._workdir() as job:
        (job / "shaft.json").write_text(source.document, encoding="utf-8")
        report = solidcraft._run(job, "--in", "shaft.json")
        assert report["bodies"][0]["faces"] == 7
        adjusted = solidcraft._script(
            job,
            [
                {
                    "command": "parameters.change",
                    "params": {"changes": {"d1": "26", "l1": "25"}},
                },
                {
                    "command": "solid.cylinder",
                    "params": {
                        "base": [0, 0, 75],
                        "height": 15,
                        "diameter": 4,
                        "operation": "cut",
                        "targets": [report["bodies"][0]["name"]],
                    },
                },
            ],
            "--in",
            "shaft.json",
            "--save",
            "adjusted.json",
        )
        changed = (13**2 * 25 + 26**2 * 35 + 15**2 * 25 - 2**2 * 10) * math.pi
        assert adjusted["bodies"][0]["volume_mm3"] == pytest.approx(changed)
        document = solidcraft._document(job, "adjusted.json")

    published = client.post(
        "/api/v1/cad/revisions",
        headers=auth,
        json={"document": document, "parent_id": revision_id},
    )
    assert published.status_code == 201, published.text
    model = published.json()
    assert model["bbox_mm"] == pytest.approx([52, 52, 85], abs=0.05)
    assert model["source_unchanged"] is False
    calculation = client.post(
        "/api/v1/calculate/25d-feature",
        headers=auth,
        json={
            "project_id": str(uuid4()),
            "batch_size": 3,
            "material": MATERIAL,
            "model_stl_id": model["stl_id"],
            "blank_shape": "AUTO",
        },
    )
    assert calculation.status_code == 200, calculation.text


def test_dense_invalid_mesh_stops_before_solidcraft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_cad_call(*args: object) -> None:
        pytest.fail("Invalid mesh reached SolidCraft")

    monkeypatch.setattr(solidcraft, "_script", no_cad_call)
    count = solidcraft.MESH_TRIANGLE_LIMIT + 1
    stl = bytes(80) + struct.pack("<I", count) + bytes(50 * count)
    with pytest.raises(solidcraft.SolidCraftError, match=r"50\s001.*50\s000"):
        solidcraft._import_document(
            tmp_path, "sphere(r=20);", stl, allow_legacy_mesh=True
        )


def test_dense_scad_opens_as_step_and_keeps_original_stl(cad_storage: None) -> None:
    code = GEAR.replace(
        "height = 66, center = true",
        "height = 66, center = true, twist = -6, slices = 240",
    )
    compiled, measurement = asyncio.run(scad_compiler.compile_and_measure(code))
    stl = compiled.stl_bytes
    triangles = solidcraft._stl_triangles(stl)
    assert triangles is not None and triangles > solidcraft.MESH_TRIANGLE_LIMIT

    revision = solidcraft.import_scad(code, stl, owner_id=1, allow_legacy_mesh=True)
    assert revision.origin == "scad_step"
    assert revision.source_scad == code
    untouched = solidcraft.publish(revision.document, 1, revision)
    assert untouched.revision.source_unchanged
    assert untouched.stl == stl

    with solidcraft._workdir() as job:
        (job / "before.json").write_text(revision.document, encoding="utf-8")
        report = solidcraft._run(job, "--in", "before.json")
        body = report["bodies"][0]
        assert not body["face_types"].get("mesh")
        cut = solidcraft._script(
            job,
            [
                step(
                    "solid.cylinder",
                    base=[60, 0, -40],
                    diameter=6,
                    height=80,
                    operation="cut",
                    targets=[body["name"]],
                )
            ],
            "--in",
            "before.json",
        )
        assert solidcraft._has_closed_bodies(cut)
    assert cut["total"]["volume_mm3"] < measurement.volume_mm3


def test_helical_wheel_plan_links_dimensions_and_requires_matching_geometry() -> None:
    code = (Path(__file__).parent / "fixtures/helical_gear.scad").read_text(
        encoding="utf-8"
    )
    plan = gear_cad_plan(code.replace("29.0;", "30.0;"))
    assert plan is not None
    assert (
        step("parameters.add", name="d_hole", expression="30.0", unit="mm")
        in plan.commands
    )
    assert any(command["command"] == "solid.sweep" for command in plan.commands)
    assert gear_cad_plan(code.replace("complete_gear", "wheel_assembly")) is not None
    assert (
        gear_cad_plan(code.replace("circle(r = r_fillet)", "circle(r = r_fillet - 1)"))
        is None
    )


def test_helical_wheel_imports_and_publishes_native_history_without_openscad(
    client: TestClient, native_cad_storage: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = (Path(__file__).parent / "fixtures/helical_gear.scad").read_text(
        encoding="utf-8"
    )
    code = source.replace("complete_gear", "wheel_assembly").replace("29.0;", "30.0;")
    plan = gear_cad_plan(code)
    assert plan is not None
    reference = None
    if scad_compiler.is_available():
        _, reference = asyncio.run(scad_compiler.compile_and_measure(code))
    monkeypatch.setattr(settings, "openscad_enabled", False)

    auth = {"Authorization": f"Bearer {_login(client)}"}
    imported = client.post(
        "/api/v1/cad/from-scad", headers=auth, json={"scad_code": code}
    )
    assert imported.status_code == 201, imported.text
    revision = solidcraft.load_revision(UUID(imported.json()["id"]))
    assert revision.origin == "scad_gear"
    assert revision.source_scad == code
    assert not solidcraft._revision_path(revision.id).with_suffix(".stl").exists()
    document = json.loads(revision.document)
    assert not solidcraft._imported_features(document)
    assert {"revolve", "cylinder", "pattern", "sweep"} <= {
        feature["type"] for feature in document["features"]
    }

    published = client.post(
        "/api/v1/cad/revisions",
        headers=auth,
        json={"document": revision.document, "parent_id": str(revision.id)},
    )
    assert published.status_code == 201, published.text
    model = published.json()
    assert model["valid_for_calculation"]
    assert not model["source_unchanged"]
    assert model["route_declarations"]["gear"] is not None
    assert model["bbox_mm"] == pytest.approx([228.82, 228.82, 66.0], abs=0.02)
    if reference is not None:
        # The reference mesh can undershoot on both sides of a radial extent.
        radial_tol = 2 * plan.radial_tessellation_mm + 0.001
        assert model["bbox_mm"][:2] == pytest.approx(
            reference.extents_mm[:2], abs=radial_tol
        )
        assert model["bbox_mm"][2] == pytest.approx(reference.extents_mm[2], abs=0.05)
        assert 1000 * model["v_net_cm3"] == pytest.approx(
            reference.volume_mm3, rel=0.004
        )

    request = {
        "project_id": str(uuid4()),
        "batch_size": 3,
        "material": MATERIAL,
        "model_stl_id": model["stl_id"],
        "blank_shape": "AUTO",
    }
    saved = client.post(
        "/api/v1/quotes",
        headers=auth,
        json={"name": "Новое колесо", "request": request},
    )
    assert saved.status_code == 201, saved.text
    assert saved.json()["request"]["model_stl_id"] == model["cad_revision_id"]
    reopened = client.get(
        f"/api/v1/cad/revisions/{model['cad_revision_id']}", headers=auth
    )
    assert reopened.status_code == 200
    assert reopened.json()["document"] == revision.document


def test_worm_plan_accepts_new_dimensions_and_checks_the_scad_geometry() -> None:
    code = (Path(__file__).parent / "fixtures/worm_shaft.scad").read_text(
        encoding="utf-8"
    )
    commands = worm_cad_commands(
        code.replace("worm_module = 2.5", "worm_module = 2.75")
    )
    assert commands is not None
    assert (
        step("parameters.add", name="worm_module", expression="2.75", unit="mm")
        in commands
    )
    assert any(command["command"] == "solid.sweep" for command in commands)
    assert worm_cad_commands(code.replace("m * 0.95", "m * 0.8")) is None


def test_worm_import_builds_native_thread_and_exports_calculation_stl(
    client: TestClient, native_cad_storage: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "openscad_enabled", False)
    code = (Path(__file__).parent / "fixtures/worm_shaft.scad").read_text(
        encoding="utf-8"
    )
    auth = {"Authorization": f"Bearer {_login(client)}"}
    imported = client.post(
        "/api/v1/cad/from-scad", headers=auth, json={"scad_code": code}
    )
    assert imported.status_code == 201, imported.text
    revision = solidcraft.load_revision(UUID(imported.json()["id"]))
    assert revision.origin == "scad_worm"
    document = json.loads(revision.document)
    features = document["features"]
    assert any(feature["type"] == "sweep" for feature in features)
    assert {feature["name"] for feature in features}.issuperset(
        {"Keyway 1", "Keyway 2", "Groove 1", "Groove 2", "Groove 3"}
    )
    assert all(feature["type"] != "mesh_import" for feature in features)
    sketch_ids = {
        feature["id"]
        for feature in features
        if feature["name"] in {"Worm tooth profile", "Worm axis"}
    }
    assert len(sketch_ids) == 2
    assert sketch_ids <= set(document["visibility"]["hidden_sketches"])
    assert not solidcraft._revision_path(revision.id).with_suffix(".stl").exists()
    published = solidcraft.publish(revision.document, revision.owner_id, revision)
    assert not published.revision.source_unchanged
    assert published.mesh.valid_for_calculation


def test_module_shaft_import_has_cylindrical_faces_and_parametric_cuts(
    client: TestClient, native_cad_storage: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "openscad_enabled", False)
    code = MODULE_SHAFT.replace("$fn = 120;", "$fn = 24;").replace(
        "l3 = 42;", "l3 = 43;"
    )
    auth = {"Authorization": f"Bearer {_login(client)}"}
    imported = client.post(
        "/api/v1/cad/from-scad", headers=auth, json={"scad_code": code}
    )
    assert imported.status_code == 201, imported.text
    revision_id = imported.json()["id"]
    response = client.get(f"/api/v1/cad/revisions/{revision_id}", headers=auth)
    assert response.status_code == 200, response.text
    revision = response.json()
    assert revision["origin"] == "scad_parametric"
    assert not solidcraft._revision_path(UUID(revision_id)).with_suffix(".stl").exists()
    with solidcraft._workdir() as job:
        (job / "shaft.json").write_text(revision["document"], encoding="utf-8")
        report = solidcraft._run(job, "--in", "shaft.json")
        body = report["bodies"][0]
        assert body["closed"]
        assert body["face_types"]["cone"] == 2
        assert body["face_types"]["cylinder"] > 3
        assert body["faces"] < 50
        assert body["bbox"]["max"] == pytest.approx([121, 18, 18])

        adjusted = solidcraft._script(
            job,
            [step("parameters.change", changes={"l3": "44 mm", "slot_count": "3"})],
            "--in",
            "shaft.json",
            "--save",
            "adjusted.json",
        )
        rebuilt = adjusted["bodies"][0]
        assert rebuilt["bbox"]["max"] == pytest.approx([122, 18, 18])
        assert rebuilt["face_types"]["cylinder"] > body["face_types"]["cylinder"]
        cut = solidcraft._script(
            job,
            [
                step(
                    "solid.cylinder",
                    base=[40, 0, 16],
                    height=3,
                    diameter=3,
                    targets=["Shaft"],
                    operation="cut",
                )
            ],
            "--in",
            "adjusted.json",
            "--save",
            "cut.json",
        )
        assert 0 < cut["total"]["volume_mm3"] < adjusted["total"]["volume_mm3"]
        document = solidcraft._document(job, "cut.json")

    published = client.post(
        "/api/v1/cad/revisions",
        headers=auth,
        json={"parent_id": revision_id, "document": document},
    )
    assert published.status_code == 201, published.text
    assert published.json()["bbox_mm"] == pytest.approx([122, 36, 36], abs=0.05)


def test_publish_helical_document_uses_chord_tessellation(
    fake_cli: _FakeCli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Резьба и пружины: тесселяция по хорде и увеличенный бюджет перестроения.

    Многовитковая винтовая геометрия в режиме «shaped» (доводка кривых граней
    до 25°) не укладывается в таймаут перестроения.
    """
    monkeypatch.setattr(settings, "stl_storage_dir", str(tmp_path / "stl"))
    threaded = {
        "format": "solidcraft/96",
        "name": "threaded",
        "units": "mm",
        "params": [],
        "features": [
            {"id": 1, "type": "cylinder", "body_names": ["SCAD body 1"]},
            {"id": 2, "type": "thread", "name": "Thread1"},
        ],
    }
    assert solidcraft._helical_document(json.dumps(threaded))
    assert not solidcraft._helical_document(json.dumps(_NATIVE_CYLINDER))

    published = solidcraft.publish(json.dumps(threaded), 1, None)
    assert published.mesh.valid_for_calculation
    export_args = fake_cli.run_args[-1]
    assert export_args[export_args.index("--curved-faces") + 1] == "chord"
    assert fake_cli.run_timeouts[-1] == solidcraft._complex_rebuild_timeout()

    solidcraft.publish(json.dumps(_NATIVE_CYLINDER), 1, None)
    plain_args = fake_cli.run_args[-1]
    assert "--curved-faces" not in plain_args
    assert fake_cli.run_timeouts[-1] is None


def test_publish_modelled_thread_rebuilds_within_timeout(
    native_cad_storage: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Модельная резьба M30x0,5 передаётся в расчёт без таймаута перестроения."""
    monkeypatch.setattr(settings, "stl_storage_dir", str(tmp_path / "stl"))
    with solidcraft._workdir() as job:
        report = solidcraft._script(
            job,
            [
                step(
                    "solid.cylinder",
                    base=[0.0, 0.0, 0.0],
                    height=30.0,
                    diameter=30.0,
                    body_name="Rod",
                ),
                step(
                    "solid.thread",
                    faces=[{"body": "Rod", "point": [15.0, 0.0, 14.0]}],
                    designation="M30x0.5",
                    modeled=True,
                    **{"from": [0.0, 0.0, 14.0]},
                    length="2.5 mm",
                ),
            ],
            "--save",
            "threaded.json",
        )
        assert report["body_count"] == 1
        document = solidcraft._document(job, "threaded.json")
    assert solidcraft._helical_document(document)

    published = solidcraft.publish(document, 1, None)
    assert published.mesh.valid_for_calculation
    # Пруток Ø30×30 минус канавки пяти витков мелкой резьбы.
    assert published.mesh.volume_mm3 == pytest.approx(
        math.pi * 15.0**2 * 30.0, rel=0.005
    )

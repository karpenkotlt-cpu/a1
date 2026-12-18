import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date
from decimal import Decimal
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.adem90.common import sha256_text
from app.adem90.compare import (
    COMMON_SOURCE,
    REREZ_SOURCE,
    ProjectMachine,
    ProjectMaterial,
    compare_machines,
    compare_materials,
    grade_cores,
    model_key,
    number,
)
from app.adem90.forms import (
    FORM_ENCODING,
    PassportForm,
    parse_form,
    write_form,
)
from app.adem90.groups import GROUPS, REQUIRED_SOURCE_PATHS
from app.adem90.manifest import (
    Manifest,
    NormalizedFileDef,
    NormalizedTableDef,
    SourceSummary,
)
from app.adem90.mdb import (
    ColumnDef,
    DatabaseDump,
    TableDump,
    driver_available,
    read_database,
)
from app.adem90.normalize import dump_bytes, read_normalized, write_normalized
from app.adem90.package import (
    available_versions,
    load_manifest,
    package_dir,
    verify_package,
)
from app.adem90.passports import FORM_LINKS, PASSPORT_TABLES
from app.adem90.quality import missing_required, unknown_units
from app.adem90.source import INCLUDED_TREES
from tests.conftest import PASSWORD

BACKEND = Path(__file__).resolve().parents[1]
CNC = "Токарный ЧПУ 16А20Ф3"
FORM_TEXT = (
    "'','99'\n"
    "'rrobor','_rrobor','1730000','0',''\n"
    "'Добавить/удалить/редактировать паспорт токарного оборудования.',''\n"
    "'Паспорт токарного оборудования.',''\n"
    "'_cont_op',0\n"
    "'Модель станка','',c,'_rerezmodelstanka',40219,'',0,"
    "'Выбрать модель','menu.ico',0,0\n"
    "'Max D загот.над стан.','',c,'_Dmaxnadstanino',0,'',0,'','',0,0\n"
)


def _table(
    name: str,
    columns: list[tuple[str, str]],
    key: list[str],
    rows: list[list[Any]],
) -> TableDump:
    return TableDump(
        name=name,
        columns=tuple(
            ColumnDef(column, kind, None, None, True, position)
            for position, (column, kind) in enumerate(columns, start=1)
        ),
        key=tuple(key),
        rows=tuple(tuple(row) for row in rows),
    )


def _row_dicts(table: TableDump) -> list[dict[str, Any]]:
    names = [column.name for column in table.columns]
    return [dict(zip(names, row, strict=True)) for row in table.rows]


def _rows(dump: DatabaseDump) -> dict[str, list[dict[str, Any]]]:
    return {table.name: _row_dicts(table) for table in dump.tables}


COMMON = DatabaseDump(
    sha256="a" * 64,
    size=100,
    tables=(
        _table(
            "MATMAIN",
            [
                ("KOD_ID", "COUNTER"),
                ("MATMARKA", "INTEGER"),
                ("STANDARD", "INTEGER"),
                ("GRUPPA_MAT", "INTEGER"),
                ("RO", "DOUBLE"),
                ("TVERDOST", "REAL"),
                ("EDTVERDOST", "VARCHAR"),
                ("PROCHNOST", "REAL"),
                ("EDPROCHNOST", "VARCHAR"),
                ("MATKOEFOBR", "REAL"),
            ],
            ["KOD_ID"],
            [[10, 1, 440, 28, 7.8, None, "HB", 598.0, "Мпа", 1.0]],
        ),
        _table(
            "MATMARKA",
            [("KOD_ID", "COUNTER"), ("MATMARKA", "VARCHAR")],
            ["KOD_ID"],
            [[1, "45"]],
        ),
        _table(
            "GOST",
            [
                ("KOD_ID", "COUNTER"),
                ("DESCRIPTION", "VARCHAR"),
                ("STANDARD", "VARCHAR"),
            ],
            ["KOD_ID"],
            [[440, "Сталь углеродистая качественная", "ГОСТ 1050-88"]],
        ),
        _table(
            "NAMEGROUPMAT",
            [
                ("KOD_ID", "COUNTER"),
                ("NAMEGROUPMAT", "VARCHAR"),
                ("GROUPISO", "INTEGER"),
            ],
            ["KOD_ID"],
            [[28, "Сталь всех других марок", 0]],
        ),
        _table(
            "GROUPISO",
            [("KOD_ID", "COUNTER"), ("BASEGROUP", "INTEGER"), ("SIGN", "VARCHAR")],
            ["KOD_ID"],
            [],
        ),
        _table(
            "BASEGROUPISO",
            [("KOD_ID", "COUNTER"), ("SIGN", "VARCHAR")],
            ["KOD_ID"],
            [[1, "P"]],
        ),
    ),
)
RPM_ROW = (
    "12.5;16;20;25;31.5;40;50;63;80;100;125;200;250;315;400;500;630;800;1000;1250;1600"
)
REREZ = DatabaseDump(
    sha256="b" * 64,
    size=100,
    tables=(
        _table(
            "OBORPTOK",
            [
                ("KOD_ID", "COUNTER"),
                ("MODEL_TIP", "VARCHAR"),
                ("D_MAX_STAN", "VARCHAR"),
                ("D_MAX_SUP", "VARCHAR"),
                ("ND_MOSHNOS", "VARCHAR"),
                ("NSHPINDEL", "VARCHAR"),
                ("EDNSHPIND", "VARCHAR"),
            ],
            ["KOD_ID"],
            [
                [187, "16А20Ф3", "500", "200", "11", "бесступенчатая", "об/мин"],
                [211, "16К20", "400", "220", "10", RPM_ROW, "об/мин"],
            ],
        ),
        _table(
            "OBORPFREZ",
            [
                ("KOD_ID", "COUNTER"),
                ("MODEL_TIP", "VARCHAR"),
                ("ND_MOSHNOS", "VARCHAR"),
            ],
            ["KOD_ID"],
            [],
        ),
    ),
)


def _write_package(
    directory: Path,
    dumps: Mapping[str, DatabaseDump],
    *,
    version: str,
    content_sha256: str,
    forms: Sequence[PassportForm] = (),
) -> None:
    out = directory / "normalized"
    out.mkdir(parents=True)
    normalized = []
    for source, dump in dumps.items():
        entry = write_normalized(dump, source, out)
        normalized.append(
            NormalizedFileDef(
                file=entry.file,
                sha256=entry.sha256,
                size=entry.size,
                rows=entry.rows,
                tables=[
                    NormalizedTableDef(name=name, rows=rows)
                    for name, rows in entry.tables
                ],
                source_sha256=entry.source_sha256,
                sources=list(entry.sources),
            )
        )
    for form in forms:
        source_file = directory / "source" / form.source
        source_file.parent.mkdir(parents=True, exist_ok=True)
        source_file.write_bytes(FORM_TEXT.encode(FORM_ENCODING))
        entry = write_form(form, source_file, out)
        normalized.append(
            NormalizedFileDef(
                file=entry.file,
                sha256=entry.sha256,
                size=entry.size,
                rows=0,
                tables=[],
                source_sha256=entry.source_sha256,
                sources=list(entry.sources),
                kind="form",
                title=form.title,
            )
        )
    normalized.sort(key=lambda item: item.file)
    manifest = Manifest(
        version=version,
        created_on=date(2026, 12, 17),
        source_build="9.0.0.756",
        source_root="",
        source=SourceSummary(
            index="source/index.jsonl",
            files=0,
            bytes=0,
            sha256="0" * 64,
            databases=0,
            included=[],
            excluded={},
            skipped_suffixes=[],
        ),
        normalized=normalized,
        required_normalized=[item.file for item in normalized],
        groups=list(GROUPS[:1]),
        controls=[],
        content_sha256=content_sha256,
    )
    (directory / "manifest.json").write_text(
        manifest.model_dump_json(indent=1), encoding="utf-8"
    )


def _login(client: TestClient, email: str) -> dict[str, str]:
    login = client.post(
        "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
    )
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def _finding(
    package: dict[str, Any], entity: str, field: str, name: str
) -> dict[str, Any]:
    return next(
        finding
        for finding in package["findings"]
        if finding["entity"] == entity
        and finding["field"] == field
        and finding["project_name"] == name
    )


def test_normalized_dump_is_deterministic_and_readable(tmp_path: Path) -> None:
    dump = DatabaseDump(
        sha256="a" * 64,
        size=10,
        tables=(
            _table(
                "T",
                [("KOD_ID", "COUNTER"), ("NAME", "VARCHAR")],
                ["KOD_ID"],
                [[1, "Сталь 45"], [2, None]],
            ),
        ),
    )
    assert dump_bytes(dump) == dump_bytes(replace(dump))
    entry = write_normalized(dump, "GMD/BASE/Common Base/x.mdb", tmp_path)
    assert entry.file == "GMD_BASE_Common_Base_x.mdb-aaaaaaaaaaaa.json.gz"
    payload = read_normalized(tmp_path / entry.file)
    assert payload["tables"][0]["key"] == ["KOD_ID"]
    assert payload["tables"][0]["rows"] == [[1, "Сталь 45"], [2, None]]
    assert entry.rows == 2 and entry.tables == (("T", 2),)


def test_verify_package_reports_missing_changed_and_required_files(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "v1"
    _write_package(
        directory,
        {COMMON_SOURCE: COMMON, REREZ_SOURCE: REREZ},
        version="v1",
        content_sha256="1" * 64,
    )
    assert verify_package(directory).ok

    files = sorted((directory / "normalized").iterdir())
    manifest = load_manifest(directory)
    manifest.normalized.append(
        manifest.normalized[0].model_copy(
            update={"file": "absent.json.gz", "sha256": "2" * 64}
        )
    )
    manifest.required_normalized.append("absent.json.gz")
    (directory / "manifest.json").write_text(
        manifest.model_dump_json(indent=1), encoding="utf-8"
    )
    files[0].write_bytes(files[0].read_bytes() + b"x")

    check = verify_package(directory)
    assert not check.ok
    assert any("Отсутствует файл normalized/" in item for item in check.problems)
    assert any("Обязательный файл недоступен" in item for item in check.problems)
    assert any("Изменён размер файла" in item for item in check.problems)
    assert check.normalized_checked == len(files) - 1
    assert not check.source_available


def test_grade_cores_and_model_key_follow_adem_names() -> None:
    assert grade_cores("Ст3 / Сталь 20 / 09Г2С") == ["СТ3", "20", "09Г2С"]
    assert grade_cores("Сталь 45") == ["45"]
    assert grade_cores("12Х18Н10Т") == ["12Х18Н10Т"]
    assert model_key("16К20") == model_key("16k20") == "16K20"
    assert model_key("Z5045C/1") == "Z5045C1"
    assert number(0.4000000059604645) == Decimal("0.4")
    assert number("0,8") == Decimal("0.8")


def test_compare_materials_reports_density_standard_and_adem_only_data() -> None:
    common = _rows(COMMON)
    steel = ProjectMaterial(
        1, "Сталь 45", "ГОСТ 1050-2013", "P", Decimal("7.82"), Decimal("1.00")
    )
    unknown = ProjectMaterial(
        2, "Сталь 999", None, "P", Decimal("7.85"), Decimal("1.00")
    )
    findings = {
        finding.code: finding for finding in compare_materials([steel, unknown], common)
    }
    density = findings["material:1:density_g_cm3"]
    assert (density.status, density.project_value) == ("conflict", "7.82")
    assert (density.adem_value, density.adem_unit) == ("7.8", "г/см³")
    assert "KOD_ID 10" in density.adem_source
    standard = findings["material:1:gost"]
    assert (standard.status, standard.adem_value) == ("conflict", "ГОСТ 1050-88")
    assert standard.note == "Редакция стандарта отличается: ГОСТ 1050-88."
    iso = findings["material:1:iso_group"]
    assert iso.status == "project_only" and "ISO" in (iso.note or "")
    machinability = findings["material:1:machinability_factor"]
    assert (machinability.status, machinability.kind) == ("match", "mapping")
    strength = findings["material:1:PROCHNOST"]
    assert (strength.status, strength.adem_value) == ("adem_only", "598")
    assert findings["material:2:grade"].status == "project_only"
    assert findings["material:2:grade"].adem_value is None


def test_compare_machines_matches_model_and_reports_passport_gaps() -> None:
    rerez = _rows(REREZ)
    cnc = ProjectMachine(1, "TURN_CNC_01", CNC, Decimal("400"), None, None)
    manual = ProjectMachine(
        2,
        "TURN_MANUAL_01",
        "Токарный универсальный 16К20",
        Decimal("250"),
        Decimal("10"),
        1600,
    )
    other = ProjectMachine(
        3, "TURN_INT_01", "Токарный ЧПУ: расточной центр", None, None, None
    )
    findings = {
        finding.code: finding
        for finding in compare_machines([cnc, manual, other], rerez)
    }
    assert findings["machine:1:spindle_power_kw"].status == "adem_only"
    assert findings["machine:1:max_turning_diameter_mm"].status == "conflict"
    assert findings["machine:1:D_MAX_SUP"].adem_value == "200"
    assert findings["machine:1:max_rpm"].status == "project_only"
    assert findings["machine:2:spindle_power_kw"].status == "match"
    assert findings["machine:2:max_rpm"].status == "match"
    assert findings["machine:2:max_turning_diameter_mm"].status == "conflict"
    assert findings["machine:3:model"].status == "project_only"


def test_quality_reports_unknown_units_and_missing_required_values() -> None:
    matmain = COMMON.tables[0]
    tables = [
        (
            COMMON_SOURCE,
            "MATMAIN",
            [{"name": column.name} for column in matmain.columns],
            [[10, 1, 440, 28, None, 20.0, "микротвёрдость", None, "Мпа", None]],
        )
    ]
    units = unknown_units(tables)
    assert [(unit["column"], unit["unit"]) for unit in units] == [
        ("EDTVERDOST", "микротвёрдость")
    ]
    missing = missing_required(tables)
    assert sorted(item["column"] for item in missing) == [
        "MATKOEFOBR",
        "PROCHNOST",
        "RO",
    ]


def test_package_data_ships_manifest_and_normalized_but_not_source() -> None:
    data = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = data["tool"]["setuptools"]["package-data"]["app.adem90"]
    assert any(fnmatch("data/v/manifest.json", pattern) for pattern in patterns)
    assert any(fnmatch("data/v/normalized/x.json.gz", pattern) for pattern in patterns)
    assert any(fnmatch("data/v/source/index.jsonl", pattern) for pattern in patterns)
    assert not any(
        fnmatch("data/v/source/GMD/BASE/Service.mdb", pattern) for pattern in patterns
    )
    assert "adem" in data["project"]["optional-dependencies"]


def test_real_package_covers_full_adem_base() -> None:
    versions = available_versions()
    if not versions:
        pytest.skip("Пакет ADEM90 не собран: выполните scripts.adem90_prepare build")
    directory = package_dir(versions[-1])
    check = verify_package(directory)
    assert check.ok, check.problems
    assert check.broken_groups == {}
    manifest = load_manifest(directory)
    assert manifest.source.included == list(INCLUDED_TREES)
    assert manifest.source.databases > 60
    assert manifest.rows > 100_000
    sources = {entry.sources[0] for entry in manifest.normalized}
    assert set(REQUIRED_SOURCE_PATHS) <= sources
    working = [
        item.file
        for item in manifest.normalized
        if item.sources[0].startswith("GMD/BASE/")
    ]
    assert working and set(working) <= set(manifest.required_normalized)
    lines = "\n".join(f"{item.file} {item.sha256}" for item in manifest.normalized)
    assert manifest.content_sha256 == sha256_text(lines)


def test_mdb_reader_reproduces_committed_normalized_file(tmp_path: Path) -> None:
    versions = available_versions()
    if not (driver_available() and versions):
        pytest.skip("Нет драйвера Access или пакет ADEM90 не собран")
    directory = package_dir(versions[-1])
    rel = "GMD/BASE/NoticeOnChange/prich.mdb"
    source = directory / "source" / rel
    if not source.is_file():
        pytest.skip("Исходники ADEM не скопированы в пакет")
    manifest = load_manifest(directory)
    entry = next(item for item in manifest.normalized if item.sources[0] == rel)
    dump = read_database(source, tmp_path)
    assert dump.sha256 == entry.source_sha256
    assert dump.row_count == entry.rows
    reproduced = write_normalized(dump, rel, tmp_path / "out")
    assert reproduced.sha256 == entry.sha256
    leftovers = [path for path in tmp_path.iterdir() if path.name.startswith("mdb-")]
    assert leftovers == []


def test_passport_form_parses_fields_and_links_them_to_passport() -> None:
    form = parse_form(
        FORM_TEXT, kind="turning", source="GMD/INI/INI_REREZ/OborPasportTok.ini"
    )
    assert form.title == "Паспорт токарного оборудования"
    model, diameter = form.fields
    assert (model.key, model.reference, model.hint) == (
        "_rerezmodelstanka",
        40219,
        "Выбрать модель",
    )
    assert (diameter.label, diameter.key, diameter.control) == (
        "Max D загот.над стан.",
        "_Dmaxnadstanino",
        "c",
    )
    assert FORM_LINKS["turning"]["_Dmaxnadstanino"] == "max_part_diameter_mm"
    assert set(FORM_LINKS) == set(PASSPORT_TABLES)

"""Контрольные случаи этапа 3: заготовка и токарный переход ADEM.

Числа сверенны с планом «Модернизация ADEM90» (раздел 1, контрольные случаи
1–3) и с чтением строк баз пакета: припуск 2,13 → Ø52,13 → номинал Ø53,
длина 107, рез 4,5, зажим 60, 17 деталей из прутка 2000, масса 1,841 кг,
расход 2,024/1,919 кг; токарный пример — табличный и стандартный расчёты с
паспортной корректировкой по рядам 16К20.
"""

import gzip
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.adem90.blank import BlankRequest, select_round_blank
from app.adem90.groups import GROUPS
from app.adem90.manifest import (
    MANIFEST_NAME,
    NORMALIZED_DIR,
    Manifest,
    NormalizedFileDef,
    NormalizedTableDef,
    SourceSummary,
)
from app.adem90.mdb import DatabaseDump
from app.adem90.normalize import NormalizedEntry, write_normalized
from app.adem90.package import available_versions, load_manifest, package_dir
from app.adem90.passports import build_passport
from app.adem90.ref_tables import RefTable, read_ref_table, write_ref_table
from app.adem90.turning import (
    PassportSeries,
    find_diskr,
    standard_turning_mode,
    tabular_turning_mode,
)
from tests.conftest import ADMIN_EMAIL
from tests.test_adem90 import (
    COMMON_SOURCE,
    REREZ_SOURCE,
    RPM_ROW,
    _login,
    _table,
)

PI = Decimal("3.141592653589793")
FEED_ROW = (
    "0.05;0.06;0.075;0.09;0.1;0.125;0.15;0.175;0.2;0.25;0.3;0.35;0.4;0.5;"
    "0.6;0.7;0.8;1;1.2;1.4;1.6;2;2.4;2.8"
)
SERVICE_SOURCE = "GMD/BASE/Service.mdb"
REREZ_TABL_SOURCE = "GMD/BASE/CommonBase/rerez_tabl.mdb"


def _real_ref_tables() -> dict[str, RefTable]:
    versions = available_versions()
    if not versions:
        pytest.skip("Пакет ADEM90 не собран: выполните scripts.adem90_prepare build")
    directory = package_dir(versions[-1])
    manifest = load_manifest(directory)
    tables: dict[str, RefTable] = {}
    for entry in manifest.normalized:
        if entry.kind == "table":
            table = read_ref_table(directory / NORMALIZED_DIR / entry.file)
            tables[table.source] = table
    return tables


def _real_rows(source: str, names: list[str]) -> dict[str, list[dict[str, Any]]]:
    versions = available_versions()
    if not versions:
        pytest.skip("Пакет ADEM90 не собран: выполните scripts.adem90_prepare build")
    directory = package_dir(versions[-1])
    manifest = load_manifest(directory)
    payload: dict[str, Any] | None = None
    for entry in manifest.normalized:
        if entry.kind == "database" and entry.sources[0] == source:
            path = directory / NORMALIZED_DIR / entry.file
            payload = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
            break
    assert payload is not None, f"Нет выгрузки {source}"
    result: dict[str, list[dict[str, Any]]] = {}
    for table in payload["tables"]:
        if table["name"].casefold() in {name.casefold() for name in names}:
            columns = [column["name"] for column in table["columns"]]
            result[table["name"]] = [
                dict(zip(columns, row, strict=True)) for row in table["rows"]
            ]
    return result


def _passport_series_16k20() -> tuple[PassportSeries, PassportSeries]:
    rows = _real_rows(REREZ_SOURCE, ["OBORPTOK"])
    row = next(
        item for item in rows["OBORPTOK"] if str(item.get("MODEL_TIP")) == "16К20"
    )
    passport = build_passport("turning", row)
    assert passport.rpm is not None
    feed = passport.feeds["longitudinal"]
    assert feed is not None
    return (
        PassportSeries(values=passport.rpm.values, stepped=passport.rpm.stepped),
        PassportSeries(values=feed.values, stepped=feed.stepped),
    )


# ---- дискретные ряды паспорта (FindDiskr/CheckShpindle) ---------------------


def test_find_diskr_follows_adem_series_semantics() -> None:
    rpm, feed = _passport_series_16k20()
    # Контроль сверки: запрос 1200 об/мин даёт 1000 об/мин.
    assert find_diskr(rpm.values, Decimal("1200")) == Decimal("1000")
    # Точное совпадение сохраняется, ниже минимума — первая ступень.
    assert find_diskr(rpm.values, Decimal("800")) == Decimal("800")
    assert find_diskr(rpm.values, Decimal("5")) == Decimal("12.5")
    # Выше максимума — последняя ступень.
    assert find_diskr(rpm.values, Decimal("2000")) == Decimal("1600")
    # Подача 0,9 мм/об опускается к ступени 0,8.
    assert find_diskr(feed.values, Decimal("0.9")) == Decimal("0.8")


# ---- заготовка: контрольный случай плана ------------------------------------


def test_blank_control_case_matches_plan() -> None:
    tables = _real_rows(
        SERVICE_SOURCE,
        [
            "PripuskZagotovki",
            "PripuskZagotovkiShlif",
            "PripuskZagotovkiDlina",
            "PripuskZagotovkiDlina_el",
            "dopuskZagotovki",
        ],
    )
    ref = _real_ref_tables()
    request = BlankRequest(
        part_diameter_mm=Decimal("50"),
        part_length_mm=Decimal("100"),
        density_g_cm3=Decimal("7.8"),
        bar_length_mm=Decimal("2000"),
    )
    result = select_round_blank(
        request, tables, ref["GMD/INI/Service/diametr_prut.txt"].values()
    )
    assert result.allowance_mm == Decimal("2.13")
    assert result.min_diameter_mm == Decimal("52.13")
    assert result.sorted_diameter_mm == Decimal("53")
    assert result.end_allowance_mm == Decimal("7")
    assert result.length_mm == Decimal("107")
    assert result.length_tolerance_mm == Decimal("0.9")
    assert result.cut_width_mm == Decimal("4.5")
    assert result.clamp_allowance_mm == Decimal("60")
    assert result.pieces_per_bar == 17
    assert result.pieces_per_bar_no_clamp == 17
    assert result.total_remainder_mm == Decimal("104.5")
    assert result.free_remainder_mm == Decimal("44.5")
    assert result.section_area_cm2 == pytest.approx(
        Decimal("22.0618"), abs=Decimal("0.0005")
    )
    # Масса 1,841 кг; нормы 2,024 и 1,919 кг (округление до трёх знаков).
    assert round(result.blank_mass_kg, 3) == Decimal("1.841")
    assert round(result.norm_with_remainder_kg, 3) == Decimal("2.024")
    assert round(result.norm_without_remainder_kg, 3) == Decimal("1.919")
    assert (
        "PripuskZagotovki · KOD_ID 11"
        in result.sources["allowance_mm"]
    )
    assert (
        "PripuskZagotovkiDlina · KOD_ID 4"
        in result.sources["cut_width_mm"]
    )
    assert (
        "PripuskZagotovkiDlina_el · KOD_ID 4"
        in result.sources["end_allowance_mm"]
    )
    assert "diametr_prut.txt" in result.sources["sorted_diameter_mm"]


def test_blank_bar_1950_shows_clamp_effect() -> None:
    tables = _real_rows(
        SERVICE_SOURCE,
        [
            "PripuskZagotovki",
            "PripuskZagotovkiShlif",
            "PripuskZagotovkiDlina",
            "PripuskZagotovkiDlina_el",
            "dopuskZagotovki",
        ],
    )
    ref = _real_ref_tables()
    request = BlankRequest(
        part_diameter_mm=Decimal("50"),
        part_length_mm=Decimal("100"),
        density_g_cm3=Decimal("7.8"),
        bar_length_mm=Decimal("1950"),
    )
    result = select_round_blank(
        request, tables, ref["GMD/INI/Service/diametr_prut.txt"].values()
    )
    # Зажим 60 мм: 16 деталей вместо 17 без резерва — контроль плана.
    assert result.pieces_per_bar == 16
    assert result.pieces_per_bar_no_clamp == 17
    assert result.total_remainder_mm == Decimal("166")
    assert result.free_remainder_mm == Decimal("106")


# ---- токарный переход: два метода --------------------------------------------


def test_tabular_mode_control_case() -> None:
    tables = _real_rows(
        REREZ_TABL_SOURCE,
        [
            "rerez_turn",
            "poprav_koef_turn_mat",
            "poprav_koef_turn_vid_zag",
            "poprav_koef_turn_spid",
            "poprav_koef_turn_period_instr",
            "poprav_koef_turn_mat_instr",
            "poprav_koef_turn_ug_fi_instr",
        ],
    )
    rpm, feed = _passport_series_16k20()
    result = tabular_turning_mode(
        operation="черновое наружное точение",
        suboperation="наружная",
        diameter_mm=Decimal("53"),
        tables=tables,
        matmain_group_id=28,
        strength_mpa=Decimal("598"),
        hardness_hb=None,
        hardness_hrc=None,
        machinability=Decimal("1"),
        tool_material="Т15К6",
        tool_life_min=Decimal("60"),
        main_angle_deg=Decimal("90"),
        blank_kind="без корки (1)",
        rigidity="высокая (1)",
        feed_series=feed,
        rpm_series=rpm,
    )
    assert (result.group_id, result.group_title) == (1, "Черновое точение")
    # Наименьший диаметр ряда не меньше 53 — строка D=80, минимальные V и So.
    assert result.row_kod_id == 1833 and result.row_d_mm == Decimal("80")
    assert result.koeff == pytest.approx(Decimal("0.9"), abs=Decimal("0.0001"))
    assert result.recommended_so_mm == Decimal("0.12")
    assert result.recommended_v_m_min == Decimal("81")
    assert result.recommended_n_rpm == Decimal("486")
    # Паспортная корректировка: ступени подач и оборотов 16К20.
    assert result.accepted_so_mm == Decimal("0.1")
    assert result.accepted_n_rpm == Decimal("400")
    assert result.accepted_v_m_min == Decimal("67")
    assert any("соответствию" in note for note in result.notes)
    correction_names = {name for name, _, _ in result.corrections}
    assert "главный угол в плане" in correction_names


def test_standard_mode_control_case() -> None:
    rpm, feed = _passport_series_16k20()
    ref = _real_ref_tables()
    result = standard_turning_mode(
        diameter_mm=Decimal("53"),
        end_diameter_mm=Decimal("50"),
        length_mm=Decimal("100"),
        passes=1,
        material_group="Сталь всех других марок",
        strength_mpa=Decimal("598"),
        tool_type="Тв.сплав",
        tool_material="Т15К6",
        tool_life_min=Decimal("60"),
        main_angle_deg=Decimal("90"),
        overrun_mm=Decimal("2"),
        work_type="без удара (1)",
        blank_kind="без корки (1)",
        clamping="в центрах",
        s_lines=ref["GMD/ALG/REREZ/txt/rerezS1.txt"].lines,
        v_lines=ref["GMD/ALG/REREZ/txt/rerezV1.txt"].lines,
        kiv_lines=ref["GMD/ALG/REREZ/txt/rerezV7.txt"].lines,
        kfiv_lines=ref["GMD/ALG/REREZ/txt/rerezV8.txt"].lines,
        p_lines=ref["GMD/ALG/REREZ/txt/rerezP1.txt"].lines,
        kfip_lines=ref["GMD/ALG/REREZ/txt/rerezP8.txt"].lines,
        clamping_lines=ref["GMD/ALG/REREZ/txt/rerez10.txt"].lines,
        feed_series=feed,
        rpm_series=rpm,
        power_kw=Decimal("10"),
        efficiency=Decimal("0.75"),
    )
    # Глубина: (53 − 50) / 2 / 1 проход.
    assert result.depth_mm == Decimal("1.5")
    # Подача 0,9 из rerezS1 (строка D=60, столбец t до 3), ступень 0,8.
    assert result.feed_table_mm == Decimal("0.9")
    assert result.feed_correction == Decimal("1")
    assert result.feed_accepted_mm == Decimal("0.8")
    # Cv/Xv/Yv/Mv = 340/0,15/0,45/0,2; Kmv = 750/598; Kfiv(90°) = 0,7.
    assert (result.cv, result.xv, result.yv, result.mv) == (
        
        Decimal("340"),
        Decimal("0.15"),
        Decimal("0.45"),
        Decimal("0.2"),
    )
    assert result.kmv == pytest.approx(
        Decimal("1.2542"), abs=Decimal("0.0001")
    )
    assert (result.kpv, result.kiv, result.kfiv) == (
        Decimal("1"), Decimal("1"), Decimal("0.7")
    )
    # Скорость 136,9 м/мин → 822 об/мин → ступень 800 → 133,2 м/мин.
    assert result.v_calculated_m_min == pytest.approx(
        Decimal("136.93"), abs=Decimal("0.01")
    )
    assert result.n_requested_rpm == pytest.approx(
        Decimal("822.39"), abs=Decimal("0.01")
    )
    assert result.n_accepted_rpm == Decimal("800")
    assert result.v_accepted_m_min == pytest.approx(
        Decimal("133.20"), abs=Decimal("0.01")
    )
    # Мощность 2,99 кВт ≤ 7,5 кВт на шпинделе — корректировка не нужна.
    assert result.power_required_kw == pytest.approx(
        Decimal("2.99"), abs=Decimal("0.01")
    )
    assert result.power_spindle_kw == Decimal("7.5")
    assert result.power_ok
    # To = (100 + 0 + 2) / (0,8 · 800).
    assert result.approach_mm == Decimal("0")
    assert result.path_length_mm == Decimal("102")
    assert result.to_min == Decimal("0.159375")


def test_standard_mode_requires_cast_iron_hardness() -> None:
    rpm, feed = _passport_series_16k20()
    ref = _real_ref_tables()
    with pytest.raises(ValueError, match="твёрдость HB"):
        standard_turning_mode(
            diameter_mm=Decimal("53"),
            end_diameter_mm=Decimal("50"),
            length_mm=Decimal("100"),
            passes=1,
            material_group="Чугун серый",
            strength_mpa=Decimal("598"),
            tool_type="Тв.сплав",
            tool_material="Т15К6",
            tool_life_min=Decimal("60"),
            main_angle_deg=Decimal("90"),
            overrun_mm=Decimal("2"),
            work_type="без удара (1)",
            blank_kind="без корки (1)",
            clamping="в центрах",
            s_lines=ref["GMD/ALG/REREZ/txt/rerezS1.txt"].lines,
            v_lines=ref["GMD/ALG/REREZ/txt/rerezV1.txt"].lines,
            kiv_lines=ref["GMD/ALG/REREZ/txt/rerezV7.txt"].lines,
            kfiv_lines=ref["GMD/ALG/REREZ/txt/rerezV8.txt"].lines,
            p_lines=ref["GMD/ALG/REREZ/txt/rerezP1.txt"].lines,
            kfip_lines=ref["GMD/ALG/REREZ/txt/rerezP8.txt"].lines,
            clamping_lines=ref["GMD/ALG/REREZ/txt/rerez10.txt"].lines,
            feed_series=feed,
            rpm_series=rpm,
            power_kw=Decimal("10"),
            efficiency=Decimal("0.75"),
        )


# ---- API: контрольные случаи как вариант сравнения --------------------------

CALC_MATMAIN = _table(
    "MATMAIN",
    [
        ("KOD_ID", "COUNTER"),
        ("MATMARKA", "INTEGER"),
        ("STANDARD", "INTEGER"),
        ("GRUPPA_MAT", "INTEGER"),
        ("MARKA", "VARCHAR"),
        ("GRUPPA", "VARCHAR"),
        ("RO", "DOUBLE"),
        ("PROCHNOST", "REAL"),
        ("EDPROCHNOST", "VARCHAR"),
        ("MATKOEFOBR", "REAL"),
    ],
    ["KOD_ID"],
    [
        [10, 1, 440, 28, "45", "Сталь всех других марок", 7.8, 598.0, "Мпа", 1.0]
    ],
)
CALC_MATMARKA = _table(
    "MATMARKA",
    [("KOD_ID", "COUNTER"), ("MATMARKA", "VARCHAR")],
    ["KOD_ID"],
    [[1, "45"]],
)
CALC_COMMON_TABLES = (
    CALC_MATMAIN,
    CALC_MATMARKA,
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
)
CALC_MACHINE = _table(
    "OBORPTOK",
    [
        ("KOD_ID", "COUNTER"),
        ("MODEL_TIP", "VARCHAR"),
        ("GRUPPA", "VARCHAR"),
        ("D_MAX_STAN", "VARCHAR"),
        ("D_MAX_SUP", "VARCHAR"),
        ("ND_MOSHNOS", "VARCHAR"),
        ("KPD_DVIG", "VARCHAR"),
        ("NSHPINDEL", "VARCHAR"),
        ("EDNSHPIND", "VARCHAR"),
        ("SPRODOL", "VARCHAR"),
        ("EDSPRODOL", "VARCHAR"),
        ("SPOPEREK", "VARCHAR"),
        ("EDSPOPEREK", "VARCHAR"),
    ],
    ["KOD_ID"],
    [
        [
            211,
            "16К20",
            "токарные любые",
            "400",
            "220",
            "10",
            "0.75",
            RPM_ROW,
            "об/мин",
            FEED_ROW,
            "мм/об",
            FEED_ROW,
            "мм/об",
        ]
    ],
)


def _calc_dumps() -> dict[str, DatabaseDump]:
    service = DatabaseDump(
        sha256="c" * 64,
        size=200,
        tables=(
            _table(
                "PripuskZagotovki",
                [
                    ("kod_id", "COUNTER"),
                    ("tip_prokat", "INTEGER"),
                    ("Ust", "INTEGER"),
                    ("D", "INTEGER"),
                    ("L120", "VARCHAR"),
                    ("l260", "VARCHAR"),
                    ("L500", "VARCHAR"),
                    ("L800", "VARCHAR"),
                    ("L1250", "VARCHAR"),
                    ("L2000", "VARCHAR"),
                ],
                ["kod_id"],
                [
                    [11, 1, 0, 50, "2,13", "2,44", "3,16", None, None, None],
                    [12, 1, 1, 50, "1,87", "2,23", None, None, None, None],
                ],
            ),
            _table(
                "PripuskZagotovkiShlif",
                [
                    ("kod_id", "COUNTER"),
                    ("D", "INTEGER"),
                    ("L120", "VARCHAR"),
                    ("l260", "VARCHAR"),
                    ("tip_shlif", "INTEGER"),
                ],
                ["kod_id"],
                [[3, 50, "0,31", "0,56", 0]],
            ),
            _table(
                "PripuskZagotovkiDlina",
                [
                    ("kod_id", "COUNTER"),
                    ("A", "INTEGER"),
                    ("tip_reza", "INTEGER"),
                    ("B", "VARCHAR"),
                    ("Lzagh", "VARCHAR"),
                    ("vid_sort", "INTEGER"),
                ],
                ["kod_id"],
                [[4, 80, 0, "4,5", "60", 0]],
            ),
            _table(
                "PripuskZagotovkiDlina_el",
                [
                    ("kod_id", "COUNTER"),
                    ("A", "INTEGER"),
                    ("L", "INTEGER"),
                    ("2a", "VARCHAR"),
                    ("vid_sort", "INTEGER"),
                ],
                ["kod_id"],
                [[4, 80, 0, "7", 0]],
            ),
            _table(
                "dopuskZagotovki",
                [
                    ("kod_id", "COUNTER"),
                    ("D", "INTEGER"),
                    ("L300", "VARCHAR"),
                    ("L600", "VARCHAR"),
                    ("L1000", "VARCHAR"),
                    ("L5000", "VARCHAR"),
                ],
                ["kod_id"],
                [[2, 70, "0,9", "1,2", "1,5", "1,7"]],
            ),
        ),
    )
    rerez_tabl = DatabaseDump(
        sha256="d" * 64,
        size=200,
        tables=(
            _table(
                "rerez_turn",
                [
                    ("kod_id", "COUNTER"),
                    ("gruppa_obr_mater", "INTEGER"),
                    ("gr_name_perehod", "INTEGER"),
                    ("D", "DOUBLE"),
                    ("So", "DOUBLE"),
                    ("V", "DOUBLE"),
                    ("edn", "VARCHAR"),
                ],
                ["kod_id"],
                [
                    [1830, 38, 1, 50.0, 0.15, 80.0, "об/мин"],
                    [1831, 38, 1, 50.0, 0.2, 80.0, "об/мин"],
                    [1833, 38, 1, 80.0, 0.12, 90.0, "об/мин"],
                    [1834, 38, 1, 80.0, 0.2, 90.0, "об/мин"],
                ],
            ),
            _table(
                "poprav_koef_turn_mat",
                [
                    ("kod_id", "COUNTER"),
                    ("tverdost_hb", "DOUBLE"),
                    ("tverdost_hrc", "DOUBLE"),
                    ("prochnost_mpa", "DOUBLE"),
                    ("koeff", "DOUBLE"),
                ],
                ["kod_id"],
                [
                    [1, 210.0, 18.0, 800.0, 1.0],
                    [2, 300.0, 32.0, 1100.0, 0.85],
                ],
            ),
            _table(
                "poprav_koef_turn_vid_zag",
                [("kod_id", "COUNTER"), ("vid_zagot", "VARCHAR"), ("koeff", "DOUBLE")],
                ["kod_id"],
                [[5, "Без корки", 1.0]],
            ),
            _table(
                "poprav_koef_turn_spid",
                [("kod_id", "COUNTER"), ("spid", "VARCHAR"), ("koeff", "DOUBLE")],
                ["kod_id"],
                [[5, "Жесткость высокая", 1.0]],
            ),
            _table(
                "poprav_koef_turn_period_instr",
                [("kod_id", "COUNTER"), ("T", "DOUBLE"), ("koeff", "DOUBLE")],
                ["kod_id"],
                [
                    [1, 60.0, 1.0],
                    [3, 120.0, 0.75],
                ],
            ),
            _table(
                "poprav_koef_turn_mat_instr",
                [("kod_id", "COUNTER"), ("mat_instr", "VARCHAR"), ("koeff", "DOUBLE")],
                ["kod_id"],
                [
                    [9, "Т", 1.0],
                    [14, "ТК", 1.0],
                ],
            ),
            _table(
                "poprav_koef_turn_ug_fi_instr",
                [("kod_id", "COUNTER"), ("ugol_fi", "DOUBLE"), ("koeff", "DOUBLE")],
                ["kod_id"],
                [
                    [7, 90.0, 0.9],
                    [8, 93.0, 0.8],
                ],
            ),
        ),
    )
    rerez = DatabaseDump(
        sha256="e" * 64,
        size=200,
        tables=(CALC_MACHINE,),
    )
    common = DatabaseDump(
        sha256="f" * 64,
        size=200,
        tables=CALC_COMMON_TABLES,
    )
    return {
        SERVICE_SOURCE: service,
        REREZ_TABL_SOURCE: rerez_tabl,
        REREZ_SOURCE: rerez,
        COMMON_SOURCE: common,
    }


def _write_calc_package(directory: Path, dumps: dict[str, DatabaseDump]) -> None:
    ref = _real_ref_tables()
    out = directory / NORMALIZED_DIR
    out.mkdir(parents=True)
    normalized: list[NormalizedFileDef] = []
    for source, dump in dumps.items():
        entry: NormalizedEntry = write_normalized(dump, source, out)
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
    for source, table in sorted(ref.items()):
        source_file = directory / "source" / source
        source_file.parent.mkdir(parents=True, exist_ok=True)
        source_file.write_text("\r\n".join(table.lines), encoding="cp866")
        entry = write_ref_table(table, source_file, out)
        normalized.append(
            NormalizedFileDef(
                file=entry.file,
                sha256=entry.sha256,
                size=entry.size,
                rows=entry.rows,
                tables=[],
                source_sha256=entry.source_sha256,
                sources=list(entry.sources),
                kind="table",
            )
        )
    normalized.sort(key=lambda item: item.file)
    manifest = Manifest(
        version="calc1",
        created_on=date(2026, 12, 18),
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
        content_sha256="9" * 64,
    )
    (directory / MANIFEST_NAME).write_text(
        manifest.model_dump_json(indent=1), encoding="utf-8"
    )


def test_calc_endpoints_require_published_package(client: TestClient) -> None:
    admin = _login(client, ADMIN_EMAIL)
    blank = client.post(
        "/api/v1/adem90/calc/blank",
        headers=admin,
        json={"part_diameter_mm": "50", "part_length_mm": "100"},
    )
    assert blank.status_code == 409, blank.text
    assert "пакета" in blank.json()["detail"]


def _create_steel_45(client: TestClient, admin: dict[str, str]) -> int:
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
    return created.json()["id"]


def _import_calc_package(
    client: TestClient,
    admin: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dumps: dict[str, DatabaseDump] | None = None,
) -> None:
    from app.services import adem90_service

    _write_calc_package(tmp_path / "calc1", _calc_dumps() if dumps is None else dumps)
    monkeypatch.setattr(
        adem90_service, "package_directory", lambda version: tmp_path / "calc1"
    )
    imported = client.post(
        "/api/v1/adem90/import", params={"version": "calc1"}, headers=admin
    )
    assert imported.status_code == 201, imported.text
    package_id = imported.json()["package"]["id"]
    published = client.post(
        f"/api/v1/adem90/packages/{package_id}/publish", headers=admin
    )
    assert published.status_code == 200, published.text


def test_calc_blank_case_compares_project_and_adem(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = _login(client, ADMIN_EMAIL)
    material_id = _create_steel_45(client, admin)
    _import_calc_package(client, admin, tmp_path, monkeypatch)

    response = client.post(
        "/api/v1/adem90/calc/blank",
        headers=admin,
        json={
            "part_diameter_mm": "50",
            "part_length_mm": "100",
            "bar_length_mm": "2000",
            "density_g_cm3": "7.8",
            "material_id": material_id,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    adem = body["adem"]
    assert adem["min_diameter_mm"] == "52.130"
    assert adem["sorted_diameter_mm"] == "53.000"
    assert adem["length_mm"] == "107.000"
    assert adem["cut_width_mm"] == "4.500"
    assert adem["clamp_allowance_mm"] == "60.000"
    assert adem["pieces_per_bar"] == 17
    assert adem["pieces_per_bar_no_clamp"] == 17
    assert adem["blank_mass_kg"] == "1.841"
    assert adem["norm_with_remainder_kg"] == "2.024"
    assert adem["norm_without_remainder_kg"] == "1.919"
    project = body["project"]
    assert project["diameter_mm"] == "56.000"
    assert project["after_saw_length_mm"] == "102.000"
    assert project["purchase_length_mm"] == "106.000"
    assert project["saw_kerf_mm"] == "4.000"
    assert project["pieces_per_bar"] == 18
    assert project["blank_mass_kg"] == "1.960"
    fields = {item["field"]: item for item in body["comparison"]}
    assert "16 деталей вместо 17" in fields["припуск на зажим"]["note"]
    assert fields["деталей из прутка"]["adem"] == "17"


def test_calc_turning_case_shows_two_methods_and_passport_correction(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = _login(client, ADMIN_EMAIL)
    material_id = _create_steel_45(client, admin)
    _import_calc_package(client, admin, tmp_path, monkeypatch)

    response = client.post(
        "/api/v1/adem90/calc/turning",
        headers=admin,
        json={
            "d_mm": "53",
            "d_end_mm": "50",
            "length_mm": "100",
            "material_id": material_id,
            "machine_model": "16К20",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["material"]["marka"] == "45"
    assert body["material"]["table_group_match"] == "mapped"
    assert body["machine"]["model"] == "16К20"
    assert body["machine"]["rpm_stepped"] is True
    tabular = body["tabular"]
    assert tabular["row_kod_id"] == 1833
    assert tabular["koeff"] == "0.900"
    assert tabular["recommended_v_m_min"] == "81.000"
    assert tabular["recommended_n_rpm"] == "486.000"
    assert tabular["accepted_n_rpm"] == "400.000"
    assert tabular["accepted_so_mm"] == "0.100"
    standard = body["standard"]
    assert standard["depth_mm"] == "1.500"
    assert standard["feed_table_mm"] == "0.900"
    assert standard["feed_accepted_mm"] == "0.800"
    assert standard["cv"] == "340.000"
    assert standard["kfiv"] == "0.700"
    assert standard["n_accepted_rpm"] == "800.000"
    assert standard["power_ok"] is True
    assert standard["to_min"] == "0.159"
    # Сравнение: проект пропускает запрошенные обороты, ADEM даёт ступень.
    assert body["project"]["n_rpm"] == "822"
    fields = {item["field"]: item for item in body["comparison"]}
    assert "800" in fields["обороты шпинделя"]["adem"]

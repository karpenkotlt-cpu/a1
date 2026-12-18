"""Общие данные тестов ADEM90: паспорта четырёх групп, формы, инструмент."""

from dataclasses import replace

from app.adem90.forms import FormField, PassportForm
from app.adem90.materials import MAIN_SOURCE
from tests.test_adem90 import (
    COMMON,
    COMMON_SOURCE,
    REREZ,
    REREZ_SOURCE,
    RPM_ROW,
    _table,
)

TURNING_ROW = {
    "KOD_ID": 211,
    "MODEL_TIP": "16К20",
    "GRUPPA": "токарные любые",
    "D_MAX_STAN": "400",
    "D_MAX_SUP": "220",
    "L_MAX_IZD": "2000",
    "ND_MOSHNOS": "10",
    "KPD_DVIG": "0,75",
    "NSHPINDEL": RPM_ROW.replace(".", ","),
    "EDNSHPIND": "об/мин",
    "PX": "6000",
}
STEPLESS_ROW = {
    "KOD_ID": 187,
    "MODEL_TIP": "16А20Ф3",
    "ND_MOSHNOS": "11",
    "D_MAX_STAN": "500",
    "NSHPINDEL": "бесступенчатая",
    "DOWNSHP": "20",
    "UPSHP": "2500",
    "SPRODOL": "бесступенчатая",
    "EDSPRODOL": "мм/об",
    "DOWNPROD": "0,01",
    "UPPROD": "2",
}
MILLING_ROW = {
    "KOD_ID": 293,
    "MODEL_TIP": "6Т12",
    "GRUPPA": "Вертикально-фрезерные консольные",
    "ND_MOSHNOS": "7,5",
    "KPD_DVIG": "0,8",
    "NSHP_GOR": "16;20;25;31,5;40",
    "EDNSHP_GOR": "об/мин",
    "SPRODOL": "12,5;16;20",
    "EDSPRODOL": "мм/мин",
    "SVERT": "4,1;5,3",
    "EDSVERT": "мм/мин",
    "DISPLACEMENTX": 800.0,
    "DISPLACEMENTY": 400.0,
    "DISPLACEMENTZ": 400.0,
}
DRILLING_ROW = {
    "KOD_ID": 219,
    "MODEL_TIP": "2М112",
    "ND_MOSHNOS": "4",
    "KPD_DVIG": "0,8",
    "MAXD_DRILL": "35",
    "NSHP_GOR": "140;200;280;400;560;800;1120;1600",
    "EDNSHP_GOR": "об/мин",
    "SPRODOL": "0,1;0,2;0,3",
    "EDSPRODOL": "мм/об",
}
GRINDING_ROW = {
    "KOD_ID": 50,
    "MODEL_TIP": "3М131",
    "GRUPPA": "5 - Круглошлифовальные",
    "ND_MOSHNOS": "7,5",
    "DIZDMAX": "280",
    "LIZDMAX": "700",
    "NSHP_GOR": "1112;   1285",
    "NIZD": "40...400",
    "PRODPODACHI": "0,1...5",
    "EDPRODPODACHI": "м/мин",
}


def _rows_table(name: str, rows: list[dict]):
    keys: list[str] = []
    for row in rows:
        keys.extend(key for key in row if key not in keys)
    return _table(
        name,
        [(key, "VARCHAR") for key in keys],
        ["KOD_ID"],
        [[row.get(key) for key in keys] for row in rows],
    )


REREZ4 = replace(
    REREZ,
    sha256="f" * 64,
    tables=(
        _rows_table("OBORPTOK", [STEPLESS_ROW, TURNING_ROW]),
        _rows_table("OBORPFREZ", [MILLING_ROW]),
        _rows_table("OBORPDRIL", [DRILLING_ROW]),
        _rows_table("OBORPSHLIF", [GRINDING_ROW]),
    ),
)
MAIN_DUMP = replace(
    COMMON,
    sha256="e" * 64,
    tables=(
        _table(
            "INSTRREZH",
            [("KOD", "COUNTER"), ("FULLNAME", "VARCHAR")],
            ["KOD"],
            [[68, "Сверло спиральное"]],
        ),
        _table(
            "SVERLO",
            [
                ("KOD_ID", "COUNTER"),
                ("INSTRUMENT", "INTEGER"),
                ("OBOZ", "VARCHAR"),
                ("D", "REAL"),
                ("L", "REAL"),
            ],
            ["KOD_ID"],
            [[181, 68, "2301-0100", 29.0, 296.0], [182, 68, "2301-0203", 8.5, 80.0]],
        ),
    ),
)
ASSORTMENT = replace(
    COMMON,
    sha256="d" * 64,
    tables=(
        *COMMON.tables[:2],
        replace(
            COMMON.tables[2],
            rows=(*COMMON.tables[2].rows, (455, "Круг", "ГОСТ 2590-2006")),
        ),
        *COMMON.tables[3:],
        _table(
            "SORTAMENT_KRUG",
            [
                ("KOD_ID", "COUNTER"),
                ("PARENTID", "INTEGER"),
                ("OBOZ", "VARCHAR"),
                ("D", "DOUBLE"),
                ("MASSA", "DOUBLE"),
            ],
            ["KOD_ID"],
            [
                [1, 14, "8-В", 8.0, 0.395],
                [2, 14, "50-В", 50.0, 15.42],
                [3, 15, "50-В-Б", 50.0, 15.42],
                [4, 14, "80-В", 80.0, 39.46],
            ],
        ),
        _table(
            "SORTAMENTNAME",
            [
                ("KOD_ID", "COUNTER"),
                ("ADDMAT", "INTEGER"),
                ("STANDARD", "INTEGER"),
                ("PROFIL", "INTEGER"),
            ],
            ["KOD_ID"],
            [[14, 1, 455, 12]],
        ),
    ),
)
_FORM_DIR = "GMD/INI/INI_REREZ/"
FORMS = (
    PassportForm(
        "turning",
        "Паспорт токарного оборудования",
        _FORM_DIR + "OborPasportTok.ini",
        (
            FormField(
                "Модель станка", None, "c", "_rerezmodelstanka", 40219, "Выбрать модель"
            ),
            FormField("Max D загот.над стан.", None, "c", "_Dmaxnadstanino", 0, None),
        ),
    ),
    PassportForm(
        "milling",
        "Паспорт фрезерного оборудования",
        _FORM_DIR + "OborPasportFREZ.ini",
        (FormField("Max ширина стола", None, "c", "_Dmaxnadstanino", 0, None),),
    ),
    PassportForm(
        "drilling",
        "Паспорт сверлильного оборудования",
        _FORM_DIR + "OborPasportDril.ini",
        (FormField("max D сверления", None, "c", "_maxD_drill", 0, None),),
    ),
    PassportForm(
        "grinding",
        "Паспорт круглошлифовального оборудования",
        _FORM_DIR + "OborPasportShlif5.ini",
        (FormField("D изделия МАХ", None, "c", "_DizdMax", 0, None),),
    ),
)
DUMPS = {COMMON_SOURCE: ASSORTMENT, REREZ_SOURCE: REREZ4, MAIN_SOURCE: MAIN_DUMP}
__all__ = [
    "ASSORTMENT",
    "DRILLING_ROW",
    "DUMPS",
    "FORMS",
    "GRINDING_ROW",
    "MAIN_DUMP",
    "MILLING_ROW",
    "STEPLESS_ROW",
    "TURNING_ROW",
]

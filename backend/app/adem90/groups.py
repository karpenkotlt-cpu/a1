"""Расчётные группы пакета ADEM90 и контрольные образцы приёмки.

Группы повторяют таблицу состава плана модернизации: точки входа — пути
относительно корня исходников ADEM. Каталог означает все файлы под ним, «*» —
любой конец имени. Состояние ``awaiting_transfer`` — ветвь ещё не перенесена
в расчётный код проекта.
"""

from app.adem90.manifest import GroupDef

GROUPS: tuple[GroupDef, ...] = (
    GroupDef(
        code="materials",
        title="Материалы, сортаменты, оснастка",
        entries=[
            "GMD/BASE/CommonBase/ADEMGMD_COMMON.MDB",
            "GMD/BASE/ADEMGMD.MDB",
            "GMD/ALG/COMMON_ALG/SelectMaterial.alg",
        ],
        status="awaiting_transfer",
    ),
    GroupDef(
        code="machines",
        title="Паспорта и формы оборудования",
        entries=[
            "GMD/BASE/ademgmd_rerez.mdb",
            "GMD/INI/INI_REREZ/OborPasport.mnu",
            "GMD/INI/INI_REREZ/OborPasportTok.ini",
            "GMD/INI/INI_REREZ/OborPasportFREZ.ini",
            "GMD/INI/INI_REREZ/OborPasportDril.ini",
            "GMD/INI/INI_REREZ/OborPasportShlif*.ini",
            "adm/Machines",
        ],
        status="awaiting_transfer",
    ),
    GroupDef(
        code="table_modes",
        title="Табличный подбор режимов",
        entries=[
            "GMD/BASE/CommonBase/rerez_tabl.mdb",
            "GMD/ALG/REREZ CHOICE/RerezTurnSelect.alg",
            "GMD/ALG/REREZ CHOICE/RerezMillSelect.alg",
            "GMD/ALG/REREZ CHOICE/RerezDrillSelect.alg",
            "GMD/ALG/REREZ CHOICE/TestToolRez.alg",
            "GMD/ALG/COMMON_ALG/CNC/REREZ/rerez_select.alg",
            "GMD/ALG/COMMON_ALG/CNC/REREZ/RerezTurnSelect.alg",
            "GMD/ALG/COMMON_ALG/CNC/REREZ/RerezMillSelect.alg",
            "GMD/ALG/COMMON_ALG/CNC/REREZ/RerezDrllSelect.alg",
        ],
        status="awaiting_transfer",
    ),
    GroupDef(
        code="turning",
        title="Стандартное точение",
        entries=[
            "GMD/INI/rerez1.ini",
            "GMD/ALG/00000200.alg",
            "GMD/ALG/REREZ",
        ],
        status="awaiting_transfer",
    ),
    GroupDef(
        code="milling",
        title="Стандартное фрезерование",
        entries=[
            "GMD/INI/ini_RR_FREZ/rr_frez.ini",
            "GMD/ALG/00000303.alg",
            "GMD/ALG/ALG_RR_FREZ",
            "GMD/ALG/00000312.alg",
        ],
        status="awaiting_transfer",
    ),
    GroupDef(
        code="drilling",
        title="Стандартное сверление",
        entries=[
            "GMD/INI/ini_rr_dril/rr_dril.ini",
            "GMD/ALG/00000320.alg",
            "GMD/ALG/ALG_RR_DRIL",
        ],
        status="awaiting_transfer",
    ),
    GroupDef(
        code="grinding",
        title="Стандартное шлифование",
        entries=[
            "GMD/INI/ini_shlif",
            "GMD/ALG/00000330.alg",
            "GMD/ALG/ALG_RR_SHLIF",
        ],
        status="awaiting_transfer",
    ),
    GroupDef(
        code="aux_time",
        title="Нормы установки, измерения, вспомогательных работ и наладки",
        entries=[
            "GMD/BASE/auxiliary_time.mdb",
            "GMD/INI/AUXILIARY_TIME",
            "GMD/ALG/AUXILIARY_TIME",
        ],
        status="awaiting_transfer",
    ),
    GroupDef(
        code="op_time",
        title="Время перехода, операции и техпроцесса",
        entries=[
            "GMD/ALG/00000007.alg",
            "GMD/ALG/00000008.alg",
            "GMD/ALG/00000009.alg",
            "GMD/ALG/00000145.alg",
            "GMD/ALG/00000146.alg",
            "GMD/ALG/00000147.alg",
            "GMD/ALG/00000148.alg",
            "GMD/ALG/00000150.alg",
            "GMD/ALG/CalculateToAuto.alg",
            "GMD/ALG/FORMAT/ConvertTimeNorma.alg",
        ],
        status="awaiting_transfer",
    ),
    GroupDef(
        code="stock",
        title="Заготовка, масса и раскрой",
        entries=[
            "GMD/INI/Service",
            "GMD/BASE/Service.mdb",
            "GMD/ALG/00000341.alg",
            "GMD/ALG/00000342.alg",
            "GMD/ALG/00000343.alg",
            "GMD/ALG/CalculateMZ.alg",
            "GMD/ALG/00000015.alg",
            "GMD/ALG/00000082.ALG",
            "GMD/ALG/00000083.alg",
            "GMD/ALG/CalculateCountBlank.alg",
            "GMD/ALG/Nesting/NestingCAPP.alg",
        ],
        status="awaiting_transfer",
    ),
    GroupDef(
        code="cam_cldata",
        title="CLDATA и обмен XML",
        entries=[
            "GMD/Utl/timecalcByMachiningStep.vbs",
            "GMD/Utl/timecalcByTool.vbs",
            "GMD/ALG/COMMON_ALG/Repost/FCLDP.WRK",
            "ncm/script.vbs",
            "ncm/tdm_export.ini",
            "ncm/tdm_export_properties.ini",
            "ncm/tdm_import.ini",
            "GMD/ALG/00000880.alg",
        ],
        status="awaiting_transfer",
    ),
    GroupDef(
        code="settings",
        title="Настройки и условные зависимости",
        entries=[
            "GMD/data_source.ini",
            "GMD/ALG/COMMON_ALG/GetAdemMDB.alg",
            "GMD/ALG/Alg_User/isFile.alg",
            "GMD/ALG/NTR/Execute_NTR.alg",
        ],
        status="awaiting_transfer",
    ),
    GroupDef(
        code="aux_sources",
        title="Вспомогательные источники",
        entries=[
            "2-d/tolerance_gmd.mdb",
            "GMD/Utl/MillToolDatabase/mtb.mdb",
            "GMD/BASE/Trumpf Cutting Data.mdb",
        ],
        status="awaiting_transfer",
    ),
)

CONTROLS: tuple[str, ...] = (
    "GMD/GMD/Processing by cutting/The turning/"
    "Operation turning with modes of cutting of.gmd",
    "GMD/GMD/Processing by cutting/The turning/"
    "Main transition of the turning operation.gmd",
    "adm/Samples/TDM_models/Кольцо-техпроцесс.adm",
    "adm/Samples/TDM_models/Наконечник-техпроцесс.adm",
    "adm/Samples/TDM_models/Головка - техпроцесс.adm",
    "adm/Samples/CAM Expert/Turning-1.adm",
    "adm/Samples/CAM Expert/Milling-1.adm",
    "GMD/Utl/AdemFeatureRecognitionCAM/data/RouteEditor_rus.xls",
)

REQUIRED_SOURCE_PREFIXES = ("GMD/BASE/",)
REQUIRED_SOURCE_PATHS = (
    "2-d/tolerance_gmd.mdb",
    "GMD/Utl/MillToolDatabase/mtb.mdb",
)

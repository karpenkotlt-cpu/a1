"""Seed equipment purchase estimates and machine-hour benchmarks."""

import json
from datetime import date
from decimal import Decimal

import sqlalchemy as sa
from alembic import op

revision = "1b83ea7945c2"
down_revision = "7ec42cfa9136"
branch_labels = None
depends_on = None

REVIEWED_ON = date(2026, 12, 13)

TAPPING_PURCHASE = (
    200_000,
    "Аналог в комплекте. Манипулятор Partner DS16 M3–M16 за 109 440 ₽ и стол "
    "600×900 мм за 91 260 ₽. Округление до 200 000 ₽ за комплект.",
    {"Совснаб · манипулятор и стол": "https://sovsnab.ru/product-category/metalloobrabatyvayushhie-stanki/rezbonareznye-stanki/"},
)
TAPPING_RATE = (
    1_000,
    "Оценка для манипулятора между ручным нарезанием (от 900 ₽/ч) и токарной "
    "нарезкой с ЧПУ (от 1 100 ₽/ч).",
    {"ПКП Колибри · нарезка резьбы": "https://pkp-kolibri.ru/uslugi/narezka-rezby-na-zakaz"},
)
DK7763_RATE = (
    1_800,
    "Ориентир для крупного проволочно-вырезного станка. Открытые тарифы для "
    "проволочной резки начинаются от 1 400 и 2 000 ₽/ч у разных исполнителей.",
    {
        "UnitMaster · электроэрозионная резка": "https://unit-master.ru/elektroerozionnaya-obrabotka.html",
        "GrandMech · электроэрозионная резка": "https://grandmech.ru/",
    },
)
TURNING_PRICES = {
    "КоСПАС · нормочас токарных работ для Самары": "https://kospas.ru/samara/tokarnye-raboty",
}

ESTIMATES = (
    (
        "EQ_HBS_320",
        (310_000, "Два предложения на точную модель: 299 800–316 953 ₽.", {
            "Realrez · HBS 320": "https://realrez.ru/product/lentochnopilnyy-stanok-realrez-hbs-320",
            "Станкоторг · HBS 320": "https://stankotorg.ru/realrez-hbs-320.htm",
        }),
        (750, "Расчётный ориентир для серийной отрезки: 25 ₽ за рез прутка Ø22–40 мм "
              "при условных 30 резах за час. Пример для перевода цены в ₽/ч.", {
            "Волга-Сталь · резка прутка": "https://volgasteel.ru/rezka-metalla/",
        }),
    ),
    (
        "EQ_BMT55_GC",
        (380_000, "Оснастка точной серии BMT55-GC по предложениям 357 369–388 440 ₽.", {
            "CNC1 · BMT55-GC": "https://cnc1.ru/catalog/osnastka_dlya_tokarnykh_stankov_/instrumentalnye_bloki_bmt/bmt_gc/bmt55_gc_privodnoy_instrumentalnyy_zubofrezernyy_blok/",
            "SIZ-Инструмент · BMT55-GC": "https://murino.siz-instrument.ru/bmt55-gc-zubofrezernyj-privodnoj-blok/",
        }),
        (None, "Приводной блок относится к оснастке. Станко-час учитывается по станку, на котором он установлен.", {}),
    ),
    (
        "EQ_ZU52",
        (520_000, "Аналоги на вторичном рынке. 5К32 за 480 000 ₽ и 5Д32 за 560 000 ₽.", {
            "Оборудуй · 5К32 б/у": "https://oboruduy.com/zuboobrabatyvajushheje-oborudovanije/?page=2",
            "Станки Даром · 5Д32": "https://stanki-darom.ru/catalog/stanok-zubofrezernyj-5d32",
        }),
        (1_600, "Открытый ориентир нормочаса зубофрезерования для сравнения подрядчиков.", {
            "МеталлургПРО · зубофрезерные работы": "https://metallurgpro.ru/moscow/zubofrezernaya-obrabotka/",
        }),
    ),
    (
        "EQ_JSJD_V_1160",
        (6_500_000, "Аналоги VMC1160 с ходами 1100×600×600 мм: 5,49–7,80 млн ₽. "
                    "За ориентир взята медиана трёх предложений, 6 485 000 ₽.", {
            "Fresado · VMC1160": "https://fresado.ru/vmc-1160/",
            "ТЕХНО-СБ · DRC VMC1160": "https://techno-sb.ru/catalog/product/vertikalno-frezernyy-obrabatyvayushchiy-tsentr-chpu-vmc1160-drc-kitay/",
            "NVG Trade · VMC1160": "https://nvgtrade.ru/katalog/stanki-s-chpu/frezernye-chpu/vertikalno-frezernye-chpu-3-osi/vertikalnyy-mashinnyy-tsentr-s-chpu-vmc1160/",
        }),
        (2_100, "Оценка для вертикального центра по открытым тарифам фрезерования с ЧПУ "
                "в 1 800–2 420 ₽/ч.", {
            "КоСПАС · фрезерные работы": "https://kospas.ru/metalloobrabotka-na-chpu",
            "ЦРПР · нормочас производства": "https://robotic-center.ru/production-base/",
        }),
    ),
    (
        "EQ_CK6150V",
        (3_750_000, "Аналог CK6150/1500. Опубликованная начальная цена 3 730 669 ₽.", {
            "СПК-Станок · CK6150/1500": "https://spk-stanok.ru/catalog/metalloobrabatyvayushchie_stanki/tokarnye_stanki_po_metallu/tokarnye-stanki-s-chpu/ck6150-1500-cnc/",
        }),
        (1_800, "Токарные работы с ЧПУ по открытому прайсу для Самары.", TURNING_PRICES),
    ),
    (
        "EQ_DK7763_LNR",
        (2_020_000, "Оценка комплектации ЛНР по аналогам DK7763 и DK7763-LK.", {
            "Доминик · DK7763": "https://dominik-edm.ru/catalog/dk7763",
            "СТАНКОИНСТРУМЕНТ.РФ · DK7763-LK": "https://xn--80akihldccewegghem.xn--p1ai/catalog/elektroerozionnye_stanki/provolochno_vyreznye_stanki/",
        }),
        DK7763_RATE,
    ),
    *((f"EQ_TAPPING_M3_M16_{number:02}", TAPPING_PURCHASE, TAPPING_RATE) for number in (1, 2, 3)),
    (
        "EQ_DK7763",
        (2_020_000, "Предложение поставщика на DK7763 за 2 020 740 ₽. Округлено.", {
            "Доминик · DK7763": "https://dominik-edm.ru/catalog/dk7763",
        }),
        DK7763_RATE,
    ),
    (
        "EQ_FIND_TL3S",
        (4_100_000, "Ориентир по токарно-фрезерному аналогу CK46D-8 с приводным инструментом "
                    "и начальной ценой 4 070 000 ₽.", {
            "Кросс Экспорт · CK46D-8": "https://cross-export.ru/tokarnye-stanki/tokarnye-stanki-s-chpu/tokarno-frezernyy-stanok-s-naklonnoy-staninoy-ck46d-8/",
        }),
        (2_700, "Ориентир для многоцелевого токарно-фрезерного центра по прайсу подрядчика.", {
            "ПКП Колибри · расценки по типам центров": "https://pkp-kolibri.ru/uslugi/turning-work/tokarno-frezernye-raboty-na-zakaz",
        }),
    ),
    (
        "EQ_Z5045C_1",
        (260_000, "Оценка по российским предложениям на сверлильно-фрезерные аналоги "
                  "BF30G и BF45PF за 218–308 тыс. ₽.", {
            "JET · цены на BF30G и BF45PF": "https://jet-online.ru/category/metalloobrabotka/frezerno-sverlilnye-stanki/",
            "Metagalaxy · Z5045C-1, цена по запросу": "https://metaprostanok.ru/katalog/sverlilnye/",
        }),
        (1_080, "Расчётный ориентир: 36 ₽ за отверстие диаметром до 11 мм в стали толщиной 11–20 мм "
                "при условных 30 отверстиях за час. Пример для перевода цены в ₽/ч.", {
            "Металл-М · сверление отверстий": "https://met-m.com/services/",
        }),
    ),
    (
        "EQ_CA6240",
        (1_800_000, "Аналог CA6140 того же семейства и габарита за 1 769 700 ₽. "
                    "Выемка в станине зависит от модификации.", {
            "Кнави Групп · CA6140": "https://www.knavi.pro/ru/catalog/gorizontalnye-tokarnye-stanki-po-metallu/goods/541",
            "Все станки · варианты семейства CA": "https://up.vsestankirf.ru/machines/1185/pdf/",
        }),
        (1_500, "Ставка универсальной токарной обработки по открытому прайсу для Самары.", TURNING_PRICES),
    ),
    (
        "EQ_DD703",
        (1_250_000, "Оценка между последней опубликованной ценой DD703 в 1,30 млн ₽ "
                    "и предложением на сопоставимую D703S-400CNC от 1,13 млн ₽.", {
            "ВсеИнструменты · DD703, последняя цена": "https://www.vseinstrumenti.ru/product/elektroerozionnaya-superdrel-dd703-2100235/",
            "CNCPLUS · аналоги D703S": "https://cncplus.ru/catalog/elektro-erozionnye-stanki",
        }),
        (1_400, "Оценка по близкой электроэрозионной прошивной операции. "
                "Прайс на прошивку отверстий указывает договорную цену.", {
            "UnitMaster · электроэрозионная прошивка": "https://unit-master.ru/elektroerozionnaya-obrabotka.html",
        }),
    ),
    (
        "EQ_DK7735",
        (950_000, "Предложения на точную модель MetalTec DK7735M в диапазоне 839 тыс.–1,06 млн ₽.", {
            "MetalTec · DK7735M": "https://metaltec-stanki.ru/metaltec-dk-7735m-elektroerozionnyj-mnogoproxodnoj-provolochno-vyreznoj-stanok/",
            "Меркатор · DK7735M": "https://merkator-stanki.com/catalog/oborudovanie-metaltec/elektroerozionnye-stanki-elektroerozionnye-stanki/",
        }),
        (1_500, "Ориентир для проволочной резки по открытым ставкам 1 400–1 500 ₽/ч.", {
            "МЕТАЛЛ.WORLD · электроэрозионная обработка": "https://metall.world/service/elektroerozionnaya-obrabotka-metalla",
        }),
    ),
)


def upgrade() -> None:
    op.add_column("machine_financial_profiles", sa.Column("market_reference", sa.JSON()))
    for code, purchase, hourly_rate in ESTIMATES:
        cost, cost_basis, cost_sources = purchase
        hourly, rate_basis, rate_sources = hourly_rate
        minute_rate = (Decimal(hourly or 0) / 60).quantize(Decimal("0.0001"))
        reference = {
            "checked_on": REVIEWED_ON.isoformat(),
            "purchase": {"amount": cost, "basis": cost_basis, "sources": cost_sources},
            "rate_per_hour": {"amount": hourly, "basis": rate_basis, "sources": rate_sources},
        }
        op.execute(sa.text("""
            INSERT INTO machine_financial_profiles (
                work_center_id, machine_cost, machine_rate_per_min, valid_from,
                depreciation_years, energy_cost_per_hour, operator_rate_per_hour,
                multi_machine_factor, shop_overhead_percent, plant_overhead_percent,
                market_reference
            )
            SELECT id, :cost, :rate, :reviewed_on, 10, 0, 0, 1, 0, 0,
                   CAST(:reference AS JSON)
            FROM work_centers WHERE code = :code AND deleted_at IS NULL
            ON CONFLICT (work_center_id) DO UPDATE SET
                machine_cost = CASE WHEN machine_financial_profiles.machine_cost > 0
                                    THEN machine_financial_profiles.machine_cost
                                    ELSE excluded.machine_cost END,
                machine_rate_per_min = CASE WHEN machine_financial_profiles.machine_rate_per_min > 0
                                            THEN machine_financial_profiles.machine_rate_per_min
                                            ELSE excluded.machine_rate_per_min END,
                market_reference = excluded.market_reference
        """).bindparams(
            sa.bindparam("code", code, type_=sa.String),
            sa.bindparam("cost", cost, type_=sa.Numeric),
            sa.bindparam("rate", minute_rate, type_=sa.Numeric),
            sa.bindparam("reviewed_on", REVIEWED_ON, type_=sa.Date),
            sa.bindparam("reference", json.dumps(reference, ensure_ascii=False), type_=sa.Text),
        ))
    op.execute(sa.text("UPDATE nsi_revision SET revision = revision + 1 WHERE id = 1"))


def downgrade() -> None:
    op.drop_column("machine_financial_profiles", "market_reference")

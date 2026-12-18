from collections.abc import Sequence
from decimal import Decimal
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Border, Font, PatternFill, Side

from app.domain.dto.calculation import (
    HoleArrayFeature,
    RectPocketFeature,
    RouteLedgerDTO,
    StepDTO,
    T1Template,
    T2Template,
    T3Template,
    T5Template,
)
from app.domain.dto.capacity import BatchCapacityDTO
from app.domain.dto.procurement import StockProcurementReportDTO
from app.domain.dto.quote import QuoteDetailDTO
from app.domain.dto.resource_calendar import BatchCalendarLoadDTO
from app.domain.dto.route import SteppedShaftReportDTO
from app.domain.dto.separate_cost import SeparateCostReportDTO, ShaftTimePlanDTO
from app.domain.dto.stock import StockComparisonDTO
from app.domain.dto.time_norms import TimeSourceDTO
from app.domain.dto.tool_basket import TOOL_RESOURCE_LABELS
from app.domain.engine.resource_calendar import SHOP_TIME_ZONE

TEMPLATE_TITLES = {
    "T1_STEPPED_SHAFT": "Вал ступенчатый (T1)",
    "T2_BUSHING": "Втулка / стакан (T2)",
    "T3_FLANGE": "Фланец / диск (T3)",
    "T4_PLATE": "Плита / блок (T4)",
    "T5_HOUSING": "Корпус (T5)",
}
TIME_SOURCE_TITLES = {
    "trajectory": "Траектория CAM",
    "measurement": "Замер",
    "published_norm": "Опубликованная норма",
    "q_s_estimate": "Оценка по Q/S",
    "manual_confirmation": "Ручное подтверждение",
    "rule_estimate": "Расчётное правило",
}


def _time_source_label(source: TimeSourceDTO | None) -> str | None:
    if source is None:
        return None
    title = TIME_SOURCE_TITLES[source.kind]
    return ILLEGAL_CHARACTERS_RE.sub("", f"{title} · {source.reference}")


THIN = Side(style="thin", color="9CA3AF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
HEADER_FILL = PatternFill("solid", fgColor="1F2937")
HEADER_FONT = Font(bold=True, color="FFFFFF")
TOTAL_FILL = PatternFill("solid", fgColor="E5E7EB")
MONEY_FORMAT = "#,##0.00"

PURCHASE_TITLES = {
    "bar": "Хлысты, резка в цехе",
    "bar_with_cutting": "Хлысты и резка поставщика",
    "cut_piece": "Готовые отрезки",
}
OFFCUT_TITLES = {
    "reuse": "Деловой остаток",
    "scrap": "Отходы",
    "supplier": "У поставщика",
    "unvalued": "Без зачёта",
}


def _add_procurement_sheet(
    workbook: Workbook, report: StockProcurementReportDTO
) -> None:
    sheet = workbook.create_sheet("Раскрой и закупка")
    sheet.append(["Длина детали по 3D-модели, мм", report.part_length_mm])
    sheet.append(["Суммарный припуск на торцы, мм", report.facing_allowance_mm])
    sheet.append(["Длина готовой заготовки, мм", report.blank_length_mm])
    sheet.append(["Пропил хлыста, мм", report.saw_kerf_mm])
    if report.clamp_allowance_mm:
        sheet.append(["Зажим на хлыст, мм", report.clamp_allowance_mm])
    sheet.append(["Порог зачёта остатка, мм", report.reusable_from_mm])
    sheet.append(
        [
            "Способ закупки",
            "Длина, мм",
            "Количество",
            "Выход из хлыста",
            "Резы",
            "Цена, ₽/ед.",
            "Закупка, ₽",
            "Тариф, ₽/рез",
            "Резка, ₽",
            "Зачёт остатка, ₽",
            "Итого с зачётом, ₽",
            "В смете",
            "Прокат",
            "Услуга резки",
        ]
    )
    for cell in sheet[sheet.max_row]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
    for variant in report.variants:
        selection = variant.selection
        sheet.append(
            [
                PURCHASE_TITLES[selection.mode],
                selection.length_mm,
                variant.quantity,
                variant.max_pieces_per_bar,
                variant.cuts,
                variant.price,
                variant.purchase_cost,
                variant.cutting_price,
                variant.cutting_cost,
                variant.reusable_credit,
                variant.total_cost,
                "Да" if selection == report.selected else None,
            ]
        )
        for cell in sheet[sheet.max_row][5:11]:
            cell.number_format = MONEY_FORMAT
        for column, url in (
            (13, variant.supplier_url),
            (14, variant.cutting_service_url),
        ):
            if url is not None:
                link = sheet.cell(sheet.max_row, column, "Предложение")
                link.hyperlink = str(url)
                link.style = "Hyperlink"
    sheet.append([])
    includes_clamp = bool(report.clamp_allowance_mm)
    sheet.append(
        [
            "Способ закупки",
            "Длина хлыста, мм",
            "Хлысты",
            "Отрезков из каждого",
            "Остаток каждого, мм",
            "Учёт остатка",
            *(["Остаток без зажима, мм"] if includes_clamp else []),
        ]
    )
    for cell in sheet[sheet.max_row]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
    for variant in report.variants:
        for pattern in variant.patterns:
            sheet.append(
                [
                    PURCHASE_TITLES[variant.selection.mode],
                    variant.selection.length_mm,
                    pattern.bar_count,
                    pattern.pieces_per_bar,
                    pattern.offcut_per_bar_mm,
                    OFFCUT_TITLES[pattern.offcut_use] if pattern.offcut_use else None,
                    *([pattern.free_offcut_per_bar_mm] if includes_clamp else []),
                ]
            )
    for letter in "BCDEFGHIJKLMN":
        sheet.column_dimensions[letter].width = 22
    sheet.column_dimensions["A"].width = 34


def _add_capacity_sheet(workbook: Workbook, projection: BatchCapacityDTO) -> None:
    sheet = workbook.create_sheet("Загрузка APS")
    sheet.append(["Горизонт сравнения, дней", projection.horizon_days])
    sheet.append(["Узкое место", projection.bottleneck_group])
    for title in projection.unassigned:
        sheet.append(["Требуется назначение ресурса", title])
    sheet.append(
        [
            "Группа",
            "Станки маршрута",
            "Горизонт НСИ, дней",
            "Фонд, мин",
            "Занято, мин",
            "Добавка партии, мин",
            "Известная часть, мин",
            "До партии",
            "После партии",
            "Условия",
            "Данные НСИ на дату",
        ]
    )
    for cell in sheet[sheet.max_row]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
    for row in projection.groups:
        notes = []
        if row.fund_status == "missing":
            notes.append("Нет фонда APS.")
        elif row.fund_status == "different_horizon":
            notes.append("Данные APS на другой горизонт.")
        if row.missing_times:
            notes.append(
                "Нет норм времени для «" + "», «".join(row.missing_times) + "»."
            )
        sheet.append(
            [
                row.work_center_group,
                ", ".join(row.center_codes),
                row.source_horizon_days,
                row.fund_minutes,
                row.scheduled_minutes,
                row.added_minutes,
                row.known_batch_minutes,
                row.before_percent / 100 if row.before_percent is not None else None,
                row.after_percent / 100 if row.after_percent is not None else None,
                " ".join(notes) or None,
                row.source_updated_at.isoformat() if row.source_updated_at else None,
            ]
        )
        for cell in sheet[sheet.max_row][7:9]:
            cell.number_format = "0.00%"
    for column, width in {
        "A": 35,
        "B": 31,
        "C": 23,
        "D": 16,
        "E": 16,
        "F": 21,
        "G": 23,
        "H": 16,
        "I": 16,
        "J": 62,
        "K": 31,
    }.items():
        sheet.column_dimensions[column].width = width
    if projection.calendar is not None:
        _add_calendar_load_sheet(workbook, projection.calendar)


def _add_calendar_load_sheet(
    workbook: Workbook, calendar: BatchCalendarLoadDTO
) -> None:
    sheet = workbook.create_sheet("Календарь станков")
    sheet.append(
        [
            "Начало периода",
            calendar.period.starts_at.astimezone(SHOP_TIME_ZONE).isoformat(),
        ]
    )
    sheet.append(
        [
            "Окончание периода",
            calendar.period.ends_at.astimezone(SHOP_TIME_ZONE).isoformat(),
        ]
    )
    sheet.append(
        [
            "Станок",
            "Группа",
            "Фонд смен, мин",
            "Занято, мин",
            "Партия, мин",
            "Известная часть, мин",
            "До партии",
            "После партии",
            "Требуются нормы",
        ]
    )
    for cell in sheet[3]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
    sheet.freeze_panes = "C4"
    for row in calendar.centers:
        sheet.append(
            [
                row.center_code,
                row.work_center_group,
                row.fund_minutes,
                row.occupied_minutes,
                row.added_minutes,
                row.known_batch_minutes,
                row.before_percent / 100 if row.before_percent is not None else None,
                row.after_percent / 100 if row.after_percent is not None else None,
                " · ".join(row.missing_times) or None,
            ]
        )
        for cell in sheet[sheet.max_row][6:8]:
            cell.number_format = "0.00%"
    for column, width in zip(
        "ABCDEFGHI", (27, 29, 17, 17, 18, 24, 16, 16, 64), strict=True
    ):
        sheet.column_dimensions[column].width = width


def _add_stock_sheet(workbook: Workbook, comparison: StockComparisonDTO) -> None:
    sheet = workbook.create_sheet("Варианты заготовки")
    sheet.append(
        [
            "Закупка круга до зачёта отходов",
            {
                "material_only": "Сравнение по закупке",
                "production": "Сравнение по себестоимости партии",
                "calendar": "Себестоимость вариантов со станочным планом",
            }[comparison.recommendation_basis],
        ]
    )
    sheet.append(
        [
            "Стандарт или источник",
            "Диаметр, мм",
            "Длина закупки, мм",
            "Длина после реза, мм",
            "Масса, кг/шт",
            "КИМ",
            "₽/кг",
            "₽/шт",
            "₽/партия",
            "По паспортам",
            "Выбран",
            "Рекомендован",
            "Условия",
            "Себестоимость, ₽/партия",
            "Расчётный цикл, раб. дн.",
            "Станочный план до",
        ]
    )
    for cell in sheet[2]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
    for row in comparison.variants:
        stock = row.stock
        label = (
            f"НСИ · {row.standard or 'стандарт не указан'}"
            if row.assortment_id is not None
            else "Расчётный ряд"
        )
        sheet.append(
            [
                label,
                stock.purchase.diameter_mm,
                stock.purchase.length_mm,
                stock.after_sawing.length_mm,
                stock.purchase.mass_kg,
                row.kim,
                row.cost_per_kg,
                row.purchase_cost_unit,
                row.purchase_cost_batch,
                {
                    "compatible": "Подходит",
                    "needs_data": "Требуются данные",
                    "incompatible": "Нет совместимого ресурса",
                }[row.applicability],
                "Да" if stock.variant_id == comparison.selected_variant_id else None,
                "Да" if stock.variant_id == comparison.recommended_variant_id else None,
                " ".join(row.notes) or None,
                row.production_cost_batch,
                row.estimated_working_days,
                row.machining_ends_at.isoformat() if row.machining_ends_at else None,
            ]
        )
        sheet.cell(sheet.max_row, 6).number_format = "0.0%"
        for cell in sheet[sheet.max_row][6:9]:
            cell.number_format = MONEY_FORMAT
        sheet.cell(sheet.max_row, 14).number_format = MONEY_FORMAT
    for column, width in {
        "A": 34,
        "B": 15,
        "C": 21,
        "D": 23,
        "E": 17,
        "G": 13,
        "H": 13,
        "I": 16,
        "J": 29,
        "K": 12,
        "L": 16,
        "M": 69,
        "N": 26,
        "O": 24,
        "P": 28,
    }.items():
        sheet.column_dimensions[column].width = width


def _add_tooling_sheet(workbook: Workbook, report: SeparateCostReportDTO) -> None:
    total = report.tooling_total
    if total is None:
        return
    sheet = workbook.create_sheet("Инструмент и оснастка")
    sheet.freeze_panes = "C2"
    sheet.append(
        [
            "Переход",
            "Позиция или способ списания",
            "Типоразмер",
            "Корзина или источник",
            "Количество",
            "Цена, ₽",
            "Ресурс",
            "Ед. ресурса",
            "Расход ресурса",
            "Ед. расхода",
            "Ставка",
            "Ед. ставки",
            "₽/партия",
            "₽/шт",
            "Пояснение",
            "Коэфф. износа",
            "Коэфф. запаса",
            "Переточки, коэфф. цены",
            "Переточки, коэфф. ресурса",
        ]
    )
    step_titles = {
        line.step_id: line.title for line in report.time if not line.is_setup
    }
    for line in report.lines:
        if line.code != "tools":
            continue
        charge = line.tool_item
        item = charge.item if charge else None
        factors = charge.factors if item and charge else None
        title = (
            ILLEGAL_CHARACTERS_RE.sub("", line.title)
            if charge
            else "Нулевой расход" if line.rate == 0 else "Минутная ставка корзины"
        )
        sheet.append(
            [
                step_titles.get(line.step_id, line.step_id),
                title,
                (
                    ILLEGAL_CHARACTERS_RE.sub("", item.designation)
                    if item and item.designation
                    else None
                ),
                line.source,
                charge.quantity if charge else None,
                item.price if item else None,
                item.resource if item else None,
                TOOL_RESOURCE_LABELS[item.resource_unit] if item else None,
                line.basis,
                line.basis_unit,
                line.rate,
                line.rate_unit,
                line.amount.batch,
                line.amount.unit,
                line.missing_reason,
                factors.material_wear if factors else None,
                factors.replacement if factors else None,
                factors.regrind_cost if factors else None,
                factors.regrind_resource if factors else None,
            ]
        )
        row = sheet.max_row
        for column in ("B", "C"):
            cell = sheet[f"{column}{row}"]
            if cell.data_type == "f":
                cell.data_type = "s"
        for column in ("F", "M", "N"):
            sheet[f"{column}{row}"].number_format = MONEY_FORMAT
    sheet.append(
        ["Итого по инструментальным корзинам", *([None] * 11), total.batch, total.unit]
    )
    for column in ("M", "N"):
        sheet[f"{column}{sheet.max_row}"].number_format = MONEY_FORMAT
    for column, width in {
        "A": 41,
        "B": 28,
        "C": 22,
        "D": 27,
        "E": 13,
        "F": 14,
        "G": 14,
        "H": 14,
        "I": 18,
        "J": 13,
        "K": 16,
        "L": 14,
        "M": 16,
        "N": 16,
        "O": 65,
        "P": 17,
        "Q": 17,
        "R": 26,
        "S": 29,
    }.items():
        sheet.column_dimensions[column].width = width


def _add_cost_sheets(
    workbook: Workbook, report: SeparateCostReportDTO, batch_size: int
) -> None:
    ledger = workbook.create_sheet("Ведомость")
    ledger.append(["Режим", "Раздельный"])
    ledger.append(["Версия политики", report.policy.version if report.policy else None])
    ledger.append(
        ["Версия норм времени", report.norms.version if report.norms else None]
    )
    ledger.append(["Итог", "₽/партия", "₽/шт"])
    for label, amount in (
        ("Технологическая себестоимость", report.technology),
        ("Цеховая себестоимость", report.shop),
        ("Производственная себестоимость", report.production),
        ("Полная себестоимость", report.full),
        ("Цена отсечения", report.floor),
        ("Цена КП", report.price),
    ):
        ledger.append([label, amount.batch, amount.unit])
        for cell in ledger[ledger.max_row][1:3]:
            cell.number_format = MONEY_FORMAT
    ledger.append(
        [
            "Статья",
            "₽/партия",
            "₽/шт",
            "Основание",
            "Ед.",
            "Ставка",
            "Ед. ставки",
            "Источник",
            "Переход",
            "Установ",
            "Наладка",
            "Пропуск",
        ]
    )
    for line in report.lines:
        ledger.append(
            [
                (
                    ILLEGAL_CHARACTERS_RE.sub("", line.title)
                    if line.tool_item
                    else line.title
                ),
                line.amount.batch,
                line.amount.unit,
                line.basis,
                line.basis_unit,
                line.rate,
                line.rate_unit,
                line.source,
                line.step_id,
                line.setup_number,
                "Да" if line.is_setup else None,
                line.missing_reason,
            ]
        )
        for cell in ledger[ledger.max_row][1:3]:
            cell.number_format = MONEY_FORMAT
        title_cell = ledger[f"A{ledger.max_row}"]
        if line.tool_item and title_cell.data_type == "f":
            title_cell.data_type = "s"
    for note in report.missing:
        ledger.append([note])
    for column, width in {
        "A": 43,
        "B": 16,
        "C": 16,
        "D": 14,
        "F": 14,
        "H": 33,
        "I": 36,
        "L": 65,
    }.items():
        ledger.column_dimensions[column].width = width

    _add_tooling_sheet(workbook, report)
    energy = workbook.create_sheet("Энергия")
    energy.append(
        [
            "Переход",
            "Установ",
            "Наладка",
            "Ресурс",
            "Мощность",
            "кВт",
            "Часы на партию",
            "Коэфф. нагрузки",
            "₽/кВт·ч",
            "кВт·ч",
            "₽/партия",
            "₽/шт",
        ]
    )
    for item in report.energy:
        energy.append(
            [
                item.step_id,
                item.setup_number,
                "Да" if item.is_setup else None,
                item.center_code,
                "Электрическая",
                item.power_kw,
                item.hours,
                item.load_factor,
                item.tariff_per_kwh,
                item.kwh,
                item.amount.batch,
                item.amount.unit,
            ]
        )
        for cell in energy[energy.max_row][10:12]:
            cell.number_format = MONEY_FORMAT
    for column, width in {
        "A": 35,
        "D": 21,
        "E": 18,
        "G": 17,
        "H": 20,
        "K": 15,
        "L": 15,
    }.items():
        energy.column_dimensions[column].width = width

    timing = workbook.create_sheet("Нормы времени")
    timing.append(
        [
            "Переход или наладка",
            "Переход",
            "Установ",
            "Ресурс",
            "Тшт, мин/шт",
            "Тпз, мин/партия",
            "Доля оператора",
            "Источник времени",
            "Станок, мин/партия",
            "Оператор, мин/партия",
        ]
    )
    for event in report.time:
        machine_minutes = (
            event.minutes_per_batch
            if event.is_setup
            else (
                event.minutes_per_part * batch_size
                if event.minutes_per_part is not None
                else None
            )
        )
        timing.append(
            [
                event.title,
                event.step_id,
                event.setup_number,
                event.center_code,
                event.minutes_per_part,
                event.minutes_per_batch,
                event.operator_fraction,
                _time_source_label(event.time_source),
                machine_minutes if event.setup_number is not None else Decimal(0),
                event.operator_minutes_per_batch(batch_size),
            ]
        )
    for column, width in {
        "A": 57,
        "B": 35,
        "D": 23,
        "F": 25,
        "H": 45,
        "I": 24,
        "J": 25,
    }.items():
        timing.column_dimensions[column].width = width
    if report.time_plan is not None:
        _add_time_plan_sheet(workbook, report.time_plan)


def _add_time_plan_sheet(workbook: Workbook, plan: ShaftTimePlanDTO) -> None:
    sheet = workbook.create_sheet("Гантт и срок")
    for label, value in (
        ("Тшк с долей наладки, мин/шт", plan.time_per_unit_with_setup_min),
        ("Срок партии по APS, раб. дней", plan.working_days),
        ("Работа партии, мин", plan.work_minutes_batch),
        ("Наладка партии, мин", plan.setup_minutes_batch),
        ("Смена, мин", plan.workday_minutes),
        ("Смен ресурсов", plan.work_center_transitions),
        ("Пауза при смене ресурса, мин", plan.pause_per_transition_minutes),
        ("Межоперационные паузы, мин", plan.inter_operation_minutes),
        ("Кооперация, раб. дней", plan.cooperation_lead_days),
    ):
        sheet.append([label, value])
    sheet.append([])
    sheet.append(
        [
            "Переход",
            "Код перехода",
            "Ресурс",
            "Начало, мин/шт",
            "Конец, мин/шт",
            "Тшк, мин/шт",
        ]
    )
    for interval in plan.intervals:
        sheet.append(
            [
                interval.title,
                interval.step_id,
                interval.center_code,
                interval.start_min,
                interval.end_min,
                interval.duration_min,
            ]
        )
    for column, width in {"A": 57, "B": 35, "C": 23, "D": 19, "E": 19, "F": 20}.items():
        sheet.column_dimensions[column].width = width


def _add_shaft_sheet(workbook: Workbook, shaft: SteppedShaftReportDTO) -> None:
    sheet = workbook.create_sheet("Техмаршрут")

    def header(*labels: str) -> None:
        sheet.append(labels)
        for cell in sheet[sheet.max_row]:
            cell.fill = HEADER_FILL
            cell.font = HEADER_FONT

    header("Состояние заготовки", "Диаметр, мм", "Длина, мм", "Масса, кг")
    stock = shaft.stock
    for label, state in (
        ("Закупочная заготовка", stock.purchase),
        ("После отрезки", stock.after_sawing),
    ):
        sheet.append([label, state.diameter_mm, state.length_mm, state.mass_kg])
    sheet.append(["Ширина реза, мм", stock.saw_kerf_mm])
    sheet.append(["Суммарный припуск на торцы, мм", stock.facing_allowance_mm])
    sheet.append(["Общий съём, см³", shaft.total_removed_mm3 / 1000])
    if shaft.allocated_removed_mm3 is not None:
        sheet.append(["Распределено, см³", shaft.allocated_removed_mm3 / 1000])
    if shaft.remaining_removed_mm3 is not None:
        sheet.append(["Остаток, см³", shaft.remaining_removed_mm3 / 1000])
    for diagnostic in shaft.diagnostics:
        sheet.append([diagnostic])
    header("Переход", "Установ", "Ресурс", "Подбор", "Источник времени", "Съём, см³")
    for step in shaft.steps:
        resource = step.assigned_resource
        sheet.append(
            [
                step.title,
                step.setup_number or "Подготовка",
                (
                    f"{resource.center_code} · {resource.center_name} "
                    f"· {resource.workholding}"
                    if resource
                    else step.resources.reason or "Ресурс не назначен"
                ),
                {"automatic": "Автоподбор", "manual": "Вручную"}.get(
                    step.resource_source or ""
                ),
                {
                    "grouped": f"Группа {step.norm_code}",
                    "confirmed": f"Норма маршрута {step.norm_code}",
                    "missing": "Нет нормы времени",
                }[step.time_status],
                None if step.removed_mm3 is None else step.removed_mm3 / 1000,
            ]
        )
    for column, width in {"A": 66, "B": 18, "C": 65, "D": 16, "E": 28, "F": 14}.items():
        sheet.column_dimensions[column].width = width


def _add_route_ledger_sheet(workbook: Workbook, ledger: RouteLedgerDTO) -> None:
    sheet = workbook.create_sheet("Ведомость переходов")
    has_selected_tool = any(
        row.resource and row.resource.selected_tool for row in ledger.rows
    )
    sheet.append(
        [
            "ID перехода",
            "Переход",
            "Установ",
            "Съём, см³",
            "Площадь, дм²",
            "Станок",
            "Закрепление",
            "Норма",
            "Мин/шт",
            "Наладка, мин/партию",
            "Строки операций",
            "Строки затрат",
            "Проверка",
            "Источник Тшт",
            "Источник Тпз",
            "Оператор, мин/партия",
        ]
        + (["Выбранный инструмент"] if has_selected_tool else [])
    )
    for cell in sheet[1]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
    for row_index, row in enumerate(ledger.rows, start=2):
        values = [
            row.step_id,
            row.title,
            row.setup_number,
            row.removed_mm3 / 1000 if row.removed_mm3 is not None else None,
            row.finish_area_mm2 / 10000 if row.finish_area_mm2 is not None else None,
            row.resource.center_code if row.resource else None,
            row.resource.workholding if row.resource else None,
            row.norm_source,
            row.minutes_per_part,
            row.setup_minutes_per_batch,
            ", ".join(str(index + 1) for index in row.operation_indices),
            ", ".join(str(index + 1) for index in row.cost_line_indices),
            row.review_reason,
            _time_source_label(row.time_source),
            _time_source_label(row.setup_time_source),
            row.operator_minutes_per_batch,
        ]
        if has_selected_tool:
            values.append(row.resource.selected_tool if row.resource else None)
        sheet.append(
            [
                (
                    ILLEGAL_CHARACTERS_RE.sub("", value)
                    if isinstance(value, str)
                    else value
                )
                for value in values
            ]
        )
        for cell in sheet[row_index]:
            if cell.data_type in {"f", "e"}:
                cell.data_type = "s"
    if ledger.unallocated_mm3 is not None:
        sheet.append(
            [None, "Нераспределённый съём", None, ledger.unallocated_mm3 / 1000]
        )
    sheet.freeze_panes = "C2"
    last_column = "Q" if has_selected_tool else "M"
    sheet.auto_filter.ref = f"A1:{last_column}{len(ledger.rows) + 1}"
    sheet.column_dimensions["A"].width = 28
    sheet.column_dimensions["B"].width = 47
    sheet.column_dimensions["G"].width = 24
    sheet.column_dimensions["M"].width = 55
    if has_selected_tool:
        sheet.column_dimensions["Q"].width = 42


def _add_cutting_modes_sheet(
    workbook: Workbook, shaft: SteppedShaftReportDTO, report: SeparateCostReportDTO
) -> None:
    norms = report.norms
    if norms is None:
        return
    rows = []
    for step in shaft.steps:
        norm = norms.steps.get(step.step_id)
        if norm is None or norm.cutting_mode is None:
            continue
        mode = norm.cutting_mode
        check = step.cutting_mode_check
        resource = step.assigned_resource
        status = "Требуется проверка"
        if check is not None:
            status = " ".join(check.issues) or "Соответствует заданным пределам"
        source = f"Нормы маршрута №{norms.version}"
        if mode.source:
            source = f"{source} · {mode.source}"
        rows.append(
            [
                step.step_order,
                step.title,
                resource.center_code if resource else None,
                mode.tool_name,
                mode.cutting_speed_m_min,
                mode.spindle_rpm,
                mode.feed_mm_per_rev,
                mode.depth_of_cut_mm,
                check.max_rpm if check else None,
                source,
                status,
                mode.working_diameter_mm,
                check.calculated_speed_m_min if check else None,
                check.calculated_feed_mm_min if check else None,
            ]
        )
    if not rows:
        return
    sheet = workbook.create_sheet("Режимы резания")
    sheet.append(
        [
            "№",
            "Переход",
            "Станок",
            "Инструмент",
            "Скорость, м/мин",
            "Обороты, об/мин",
            "Подача, мм/об",
            "Глубина, мм",
            "Предел станка, об/мин",
            "Источник",
            "Проверка",
            "Рабочий диаметр, мм",
            "Скорость по диаметру и оборотам, м/мин",
            "Подача, мм/мин",
        ]
    )
    for cell in sheet[1]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
    for row in rows:
        sheet.append(
            [
                ILLEGAL_CHARACTERS_RE.sub("", cell) if isinstance(cell, str) else cell
                for cell in row
            ]
        )
        for cell in sheet[sheet.max_row]:
            if cell.data_type in {"f", "e"}:
                cell.data_type = "s"
    widths = (8, 50, 20, 26, 19, 19, 17, 15, 25, 38, 45, 24, 42, 18)
    for column, width in zip("ABCDEFGHIJKLMN", widths, strict=True):
        sheet.column_dimensions[column].width = width


def _steps_text(steps: Sequence[StepDTO]) -> str:
    return " + ".join(f"Ø{step.diameter}×{step.length}" for step in steps)


def _template_rows(detail: QuoteDetailDTO) -> list[tuple[str, object]]:
    template = detail.request.base_template
    if template is None:
        # MODEL-режим: шаблона нет, геометрия — из 3D-модели
        return [("Источник геометрии", "3D-модель (MODEL-режим)")]
    rows: list[tuple[str, object]] = [
        ("Шаблон", TEMPLATE_TITLES.get(template.type, template.type))
    ]
    if isinstance(template, T1Template):
        rows.append(("Ступени, мм", _steps_text(template.dimensions.steps)))
    elif isinstance(template, T2Template):
        rows.append(
            ("Наружные ступени, мм", _steps_text(template.dimensions.outer_steps))
        )
        if template.dimensions.inner_steps:
            inner = _steps_text(template.dimensions.inner_steps)
            rows.append(("Расточка, мм", inner))
    elif isinstance(template, T3Template):
        outer = f"{template.dimensions.outer_diameter}×{template.dimensions.thickness}"
        rows.append(("Ø внешний × толщина, мм", outer))
        rows.append(("Ø центральный, мм", template.dimensions.center_hole_diameter))
    elif isinstance(template, T5Template):
        dims5 = template.dimensions
        rows.append(
            (
                "Габариты, мм",
                f"{dims5.length}×{dims5.width}×{dims5.height}",
            )
        )
        rows.append(("Kвыб (доля в стружку)", dims5.removal_ratio))
    else:
        dims4 = template.dimensions
        rows.append(
            (
                "Габариты, мм",
                f"{dims4.length}×{dims4.width}×{dims4.height}",
            )
        )
    return rows


def _template_marks(detail: QuoteDetailDTO) -> dict[int, str]:
    """Пометки шаблонных элементов по позиции в request.features.

    Сопоставление с моделью идёт в порядке шаблонных элементов запроса;
    элемент вне модели исключается из расчёта и помечается в КП.
    """
    marks: dict[int, str] = {}
    matches = detail.result.template_elements or []
    index = 0
    for position, feature in enumerate(detail.request.features):
        if feature.type not in ("HOLE_ARRAY", "RECT_POCKET"):
            continue
        if index < len(matches):
            match = matches[index]
            if match.status == "outside_model":
                marks[position] = " — вне модели, исключено из расчёта"
            elif match.status == "partial":
                marks[position] = (
                    f" — в модели {match.found_count} из {match.declared_count}"
                )
        index += 1
    return marks


def _feature_rows(detail: QuoteDetailDTO) -> list[tuple[str, object]]:
    rows: list[tuple[str, object]] = []
    marks = _template_marks(detail)
    for position, feature in enumerate(detail.request.features):
        mark = marks.get(position, "")
        if isinstance(feature, HoleArrayFeature):
            through = "сквозные" if feature.is_through else f"гл. {feature.depth}"
            cb = ""
            if feature.counterbore_diameter and feature.counterbore_depth:
                cb = (
                    f", цек. Ø{feature.counterbore_diameter}"
                    f"×{feature.counterbore_depth}"
                )
            thread = f", {feature.thread}" if feature.thread else ""
            rows.append(
                (
                    "Группа отверстий",
                    f"{feature.count}×Ø{feature.diameter} {through} · "
                    f"{feature.tolerance}{thread}{cb}{mark}",
                )
            )
        elif isinstance(feature, RectPocketFeature):
            rows.append(
                (
                    "Карман",
                    f"{feature.count}× {feature.length}×{feature.width}"
                    f"×{feature.depth} · {feature.tolerance}{mark}",
                )
            )
    return rows


def build_quote_xlsx(
    detail: QuoteDetailDTO, *, include_stock_options: bool = False
) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = (
        "Черновик расчёта" if detail.status == "draft" else "Коммерческое предложение"
    )

    sheet.merge_cells("A1:D1")
    title = sheet["A1"]
    title.value = sheet.title
    title.font = Font(bold=True, size=14)
    sheet.merge_cells("A2:D2")
    sheet["A2"].value = detail.name
    sheet["A2"].font = Font(bold=True, size=12)

    row = 4
    meta: list[tuple[str, object]] = [
        ("Дата", detail.created_at.strftime("%d.%m.%Y %H:%M")),
        ("Автор", detail.author_email),
        ("Партия, шт", detail.batch_size),
    ]
    if detail.result.calculation_version is not None:
        meta.append(("Версия расчёта", detail.result.calculation_version))
    rates = detail.rates_snapshot or {}
    if isinstance(revision := rates.get("nsi_revision"), int):
        meta.append(("Ревизия НСИ", revision))
    norms = rates.get("machining_norms")
    if isinstance(norms, dict) and isinstance(norms.get("version"), int):
        meta.append(("Версия набора норм", norms["version"]))
        if norms.get("calibration_status") == "unverified":
            meta.append(("Калибровка", "Требуется производственное подтверждение"))
    if detail.request.special_tool_basis:
        basis = detail.request.special_tool_basis
        title = "Изготовление" if basis.kind == "manufacture" else "Амортизация"
        meta.append(("Оснастка", f"{title} · {basis.reference}"))
    if rates.get("material_source") == "manual":
        reason = detail.request.material_override_reason
        meta.append(
            (
                "Источник материала",
                f"Ручной ввод — {reason}" if reason else "Ручной ввод",
            )
        )
    if detail.result.report is not None:
        meta.append(("Версия детализации отчёта", detail.result.report.schema_version))
    for label, value in meta:
        sheet.cell(row=row, column=1, value=label)
        sheet.cell(row=row, column=2, value=value)
        row += 1

    def section(title: str, rows: list[tuple[str, object]]) -> None:
        nonlocal row
        sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=4)
        header = sheet.cell(row=row, column=1, value=title)
        header.fill = HEADER_FILL
        header.font = HEADER_FONT
        row += 1
        for label, value in rows:
            label_cell = sheet.cell(row=row, column=1, value=label)
            value_cell = sheet.cell(row=row, column=2, value=value)
            label_cell.border = BORDER
            value_cell.border = BORDER
            if isinstance(value, int | float | Decimal) and "₽" in label:
                value_cell.number_format = MONEY_FORMAT
            row += 1

    section("Деталь", _template_rows(detail) + _feature_rows(detail))
    selection = detail.result.calculation_selection
    if selection is not None:
        sources = {
            "template": "Шаблон",
            "scad": "OpenSCAD",
            "stl": "STL / CAD",
            "step": "STEP",
        }
        methods = {
            "template": "Аналитика шаблона",
            "scad_override": "SCAD и шаблонные операции",
            "model": "Геометрия по модели",
        }
        section(
            "Модель расчёта",
            [
                ("Источник геометрии", sources[selection.geometry_source]),
                ("Метод", methods[selection.geometry_method]),
                (
                    "Начисление",
                    (
                        "Раздельное"
                        if selection.calculation_mode == "separate"
                        else "Интегральное"
                    ),
                ),
                ("Основание выбора", selection.reason),
                ("Операции", ", ".join(selection.operation_codes)),
                *(("Требует проверки", reason) for reason in selection.review_reasons),
            ],
        )

    # Этап 4: вердикт и материальный баланс Go/No-Go
    section(
        "Решение (Go / No-Go)",
        [
            ("Вердикт", detail.decision.title),
            *[
                (f"Фактор {index + 1}", reason)
                for index, reason in enumerate(detail.decision.reasons)
            ],
            (
                "Узкое место / загрузка",
                (
                    f"{detail.result.bottleneck_group} · "
                    f"{detail.result.capacity_utilization_percent:.1f}%"
                    if detail.result.bottleneck_group
                    and detail.result.capacity_utilization_percent is not None
                    else "—"
                ),
            ),
            (
                "Производственный цикл, раб. дн.",
                detail.result.production_cycle_working_days,
            ),
        ],
    )
    if detail.result.kim is not None:
        stock = (
            f"Круг Ø{detail.result.standard_stock_diameter_mm} мм, "
            f"L={detail.result.blank_length_mm} мм"
            if detail.result.standard_stock_diameter_mm is not None
            and detail.result.blank_length_mm is not None
            else "Плита / заготовка по припуску"
        )
        section(
            "Материальный баланс (КИМ)",
            [
                ("Прокат (ГОСТ)", stock),
                ("Масса заготовки, кг", detail.result.blank_weight_kg),
                ("Чистая масса, кг", detail.result.net_weight_kg),
                ("Стружка, кг", detail.result.chip_weight_kg),
                ("КИМ, %", round(detail.result.kim * 100, 1)),
            ],
        )
    mass = detail.result.mass_balance
    if mass is not None:
        section(
            "Распределение массы на деталь",
            [
                ("Купленный материал, кг", mass.purchased_kg),
                ("Исходная деталь заказчика, кг", mass.customer_part_kg),
                ("До мехобработки, кг", mass.before_machining_kg),
                ("Готовая деталь, кг", mass.finished_part_kg),
                ("Пропил, кг", mass.saw_kerf_kg),
                ("Стружка, кг", mass.chips_kg),
                ("Деловой остаток, кг", mass.reusable_offcut_kg),
                ("Остаток в лом, кг", mass.scrap_offcut_kg),
                ("Прочий остаток, кг", mass.other_offcut_kg),
            ],
        )

    material = detail.request.material
    section(
        "Материал",
        [
            ("ISO-группа", material.iso_group),
            ("Kq (черновой)", float(material.k_mach_rough)),
            ("Ks (чистовой)", float(material.k_mach_finish)),
            ("Плотность, г/см³", float(material.density_g_cm3)),
            ("Цена, ₽/кг", float(material.cost_per_kg)),
            ("Стружка, ₽/кг", float(material.scrap_price_per_kg)),
        ],
    )
    result = detail.result
    separate = result.report.separate_cost if result.report is not None else None
    result_rows: list[tuple[str, object]] = [
        ("Чистая масса, кг", detail.result.m_net_kg),
        ("Масса заготовки, кг", detail.result.m_gross_kg),
        ("Съём Vrem, см³", detail.result.v_removed_cm3),
        ("Материал, ₽/дет", detail.result.material_cost),
        (
            "Машинное время Tшт, мин",
            (
                result.machine_time_per_unit_min
                if separate is not None
                else result.machine_time_min
            ),
        ),
        (
            "Наладка Tпз, мин",
            (
                result.setup_time_total_min
                if separate is not None
                else result.setup_time_min
            ),
        ),
    ]
    if separate is not None or (result.tool_cost is not None and result.tool_cost > 0):
        result_rows.append(("Инструмент, ₽/дет", result.tool_cost))
    if detail.result.setup_cost_share_per_unit is not None:
        result_rows.append(
            (
                "Доля наладки в 1 детали, ₽",
                float(detail.result.setup_cost_share_per_unit),
            )
        )
    if result.floor_price_per_part is not None:
        result_rows.append(
            (
                (
                    "Цена отсечения, ₽/дет"
                    if separate is not None
                    else "Цена отсечения (безубыточность), ₽/дет"
                ),
                result.floor_price_per_part,
            )
        )
    section("Результаты расчёта", result_rows)

    if detail.result.cooperations:
        coop_rows: list[tuple[str, object]] = [
            (
                line.name,
                f"{line.qty} {line.unit} × {line.unit_price} = {line.cost} ₽",
            )
            for line in detail.result.cooperations
        ]
        coop_rows.append(
            ("ИТОГО кооперация, ₽/дет", float(detail.result.cooperation_cost))
        )
        section("Кооперация", coop_rows)
    section(
        "Цена",
        [
            ("Цена за деталь, ₽", detail.result.price_per_part),
            ("ИТОГО за партию, ₽", detail.result.batch_total_price),
        ],
    )
    label_total = sheet.cell(row=row - 1, column=1)
    value_total = sheet.cell(row=row - 1, column=2)
    label_total.fill = TOTAL_FILL
    value_total.fill = TOTAL_FILL
    value_total.font = Font(bold=True, size=12)

    sheet.column_dimensions["A"].width = 32
    sheet.column_dimensions["B"].width = 40
    sheet.column_dimensions["C"].width = 16
    sheet.column_dimensions["D"].width = 16

    shaft = result.report.stepped_shaft if result.report else None
    if shaft is not None:
        _add_shaft_sheet(workbook, shaft)
    if result.report is not None and result.report.route_ledger is not None:
        _add_route_ledger_sheet(workbook, result.report.route_ledger)

    if separate is not None:
        _add_cost_sheets(workbook, separate, detail.batch_size)
        if shaft is not None:
            _add_cutting_modes_sheet(workbook, shaft, separate)
    if result.report and result.report.capacity_load:
        _add_capacity_sheet(workbook, result.report.capacity_load)
    if result.report and result.report.stock_procurement:
        _add_procurement_sheet(workbook, result.report.stock_procurement)
    stock_comparison = result.report.stock_comparison if result.report else None
    if include_stock_options and stock_comparison:
        _add_stock_sheet(workbook, stock_comparison)

    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()

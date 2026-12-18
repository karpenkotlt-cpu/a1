"""Стандартный расчёт сверления и концевого фрезерования стали по ADEM."""

import math
from collections.abc import Mapping, Sequence
from decimal import Decimal

from app.adem90.compare import number
from app.adem90.machining import (
    MachiningDataError,
    _feed_mm_min,
    _mode_values,
    _passport_source,
    _passport_value,
    cutting_rpm_series,
)
from app.adem90.passports import MachinePassport
from app.adem90.ref_tables import (
    DRILL_FEED_TABLE,
    MILL_PLANE_FEED_TABLE,
    MILL_SLOT_FEED_TABLE,
    TXT_DIR,
    RefTable,
)
from app.adem90.turning import (
    TurningDataError,
    _plate_coefficient,
    choice_digit_from_table,
)
from app.domain.dto.adem90 import (
    AdemDrillingRequestDTO,
    AdemMachiningCaseDTO,
    AdemMillingRequestDTO,
    AdemSteelCuttingConditionsDTO,
    AdemTabularCorrectionDTO,
)

D = Decimal
ADEM_PI = D("3.14")
STEEL = "Сталь всех других марок"
DRILL_ALG = "ADEM · ALG_RR_DRIL"
MILL_ALG = "ADEM · ALG_RR_FREZ"
TOOL_SPEED_TABLE = f"{TXT_DIR}/rerezV7.txt"
BLANK_SPEED_TABLE = f"{TXT_DIR}/rerez4.txt"
BLANK_SURFACES = {"clean": 0, "rolled": 1, "forged": 2, "cast": 3, "rough_cast": 4}


def _lines(ref: Mapping[str, RefTable], path: str) -> tuple[str, ...]:
    entry = ref.get(path)
    if entry is None:
        raise MachiningDataError(f"В версии пакета отсутствует таблица {path}.")
    return entry.lines


def _feed_range(
    ref: Mapping[str, RefTable],
    path: str,
    diameter: Decimal,
    column: Decimal,
    first: int,
    last: int,
) -> tuple[Decimal, Decimal, str]:
    lines = _lines(ref, path)
    row = next(
        (
            i
            for i in range(first, min(last, len(lines)) + 1)
            if (limit := number(lines[i - 1].split("|")[0])) is not None
            and diameter <= limit
        ),
        None,
    )
    if row is None:
        raise MachiningDataError(f"Диаметр выходит за пределы таблицы {path}.")
    try:
        cell = choice_digit_from_table(
            lines,
            row_value=diameter,
            column_value=column,
            first_row=row,
            last_row=row,
        )
    except TurningDataError as exc:
        raise MachiningDataError(f"{path}: {exc}") from exc
    low, _, high = cell.partition("-")
    lo, hi = number(low), number(high)
    source = f"ADEM · {path} · строка {row}"
    if lo is None or hi is None or not 0 < lo <= hi:
        raise MachiningDataError(
            f"В таблице подач нет допустимого диапазона · {source}."
        )
    return lo, hi, source


def _factor(name: str, value: Decimal, source: str) -> AdemTabularCorrectionDTO:
    return AdemTabularCorrectionDTO(name=name, value=value, source=source)


def _steel_factor(
    conditions: AdemSteelCuttingConditionsDTO,
    *,
    carbide: bool,
    milling: bool,
) -> Decimal:
    grade = conditions.steel_grade.upper()
    kr = D(1)
    exponent = (
        D(1) if carbide else D("-0.9" if conditions.strength_mpa <= 550 else "0.9")
    )
    if "Х" in grade and carbide:
        kr = D("0.8" if "Н" in grade or ("С" in grade and "Г" in grade) else "0.95")
    elif "Х" in grade:
        kr = D("0.85")
        exponent = D("1.45" if milling else "0.9")
        if "Н" in grade:
            kr = D("0.8")
            exponent = D("1.35") if milling else exponent
        if "С" in grade and "Г" in grade:
            kr = D("0.7")
            exponent = D(1) if milling else exponent
    return kr * (D(750) / conditions.strength_mpa) ** exponent


def _diameter_factor(
    ratio: Decimal,
    values: Sequence[tuple[int, str]],
) -> Decimal:
    for limit, value in values:
        if ratio <= limit:
            return D(value)
    raise MachiningDataError(
        "Глубина отверстия свыше 10 диаметров требует другой нормы."
    )


def _available_power(passport: MachinePassport) -> Decimal:
    if passport.power_kw is None or passport.power_kw.value <= 0:
        raise MachiningDataError("В паспорте отсутствует мощность двигателя.")
    efficiency = passport.efficiency.value if passport.efficiency else D(0)
    if not 0 <= efficiency <= 1:
        raise MachiningDataError("Паспортный КПД должен быть задан долей единицы.")
    return passport.power_kw.value * (efficiency or D(1))


def standard_drilling(
    request: AdemDrillingRequestDTO,
    ref: Mapping[str, RefTable],
    passport: MachinePassport,
    version: str,
) -> AdemMachiningCaseDTO:
    conditions = request.standard_conditions
    assert conditions is not None
    rpm_series = cutting_rpm_series(request, passport)
    diameter = request.diameter_mm
    available_power = _available_power(passport)
    ratio = conditions.hole_depth_mm / diameter
    depth_feed = _diameter_factor(
        ratio, ((3, "1"), (5, "0.9"), (7, "0.8"), (10, "0.75"))
    )
    depth_speed = _diameter_factor(
        ratio,
        ((3, "1"), (4, "0.85"), (5, "0.75"), (6, "0.7"), (8, "0.6"), (10, "0.5")),
    )
    low, high, feed_source = _feed_range(
        ref, DRILL_FEED_TABLE, diameter, conditions.hardness_hb, 8, 18
    )
    carbide = conditions.tool_type == "carbide"
    material_factor = _steel_factor(conditions, carbide=carbide, milling=False)
    feed_algorithm = f"{DRILL_ALG}/Raschet_S.alg"
    speed_algorithm = f"{DRILL_ALG}/Raschet_V.alg"
    tool_speed = _plate_coefficient(
        _lines(ref, TOOL_SPEED_TABLE), STEEL, request.tool_material
    )
    sharpening = D(1) if carbide or conditions.sharpening == "standard" else D("0.75")
    feed_factors = [
        _factor("KLS · глубина отверстия", depth_feed, feed_algorithm),
        _factor(
            "KOS · квалитет",
            D("0.5") if conditions.tolerance_grade < 12 else D(1),
            feed_algorithm,
        ),
        _factor(
            "KWS · жёсткость",
            {"high": D(1), "normal": D("0.75"), "low": D("0.5")}[conditions.rigidity],
            feed_algorithm,
        ),
        _factor("KIS · режущая часть", D("0.6") if carbide else D(1), feed_algorithm),
    ]
    speed_factors = [
        _factor(
            "Kmv · материал детали", material_factor, f"{DRILL_ALG}/Choice_Kr_nv.alg"
        ),
        _factor("Kiv · марка инструмента", tool_speed, f"ADEM · {TOOL_SPEED_TABLE}"),
        _factor(
            "Заточка сверла", sharpening, "ADEM · INI/ini_rr_dril/Zatochka_Sverla.txt"
        ),
        _factor(
            "Охлаждение", D(1) if conditions.coolant else D("0.8"), speed_algorithm
        ),
        _factor("KLV · глубина отверстия", depth_speed, speed_algorithm),
    ]
    factor = math.prod(item.value for item in speed_factors)

    def revolutions(per_rev: Decimal) -> Decimal:
        if carbide:
            cv, qv, yv, mv = D("5.4"), D("0.6"), D("0.3"), D("0.25")
        elif per_rev <= D("0.2"):
            cv, qv, yv, mv = D(7), D("0.4"), D("0.7"), D("0.2")
        else:
            cv, qv, yv, mv = D("9.8"), D("0.4"), D("0.5"), D("0.2")
        speed = cv * diameter**qv * factor / (request.tool_life_min**mv * per_rev**yv)
        return speed * 1000 / (ADEM_PI * diameter)

    per_rev = (low + high) / 2 * math.prod(item.value for item in feed_factors)
    requested_rpm = revolutions(per_rev)
    feed_series = passport.feeds.get("longitudinal")
    notes: list[str] = []
    if feed_series is None:
        if (
            not str(passport.raw.get("SPRODOL") or "")
            .strip()
            .casefold()
            .startswith("ручн")
        ):
            raise MachiningDataError("В паспорте отсутствует продольная подача.")
        notes.append("Подача ручная. Расчётную величину следует подтвердить на станке.")
        feed_source_passport = _passport_source(passport, "SPRODOL")
    else:
        feed_source_passport = _passport_source(passport, *feed_series.columns)

    if feed_series is not None and feed_series.unit.strip().casefold() == "мм/об":
        # ADEM корректирует подачу в мм/об до расчёта скорости.
        rpm_for_passport = revolutions(_passport_value(per_rev, feed_series, "подача"))
    else:
        rpm_for_passport = requested_rpm
    rpm = _passport_value(rpm_for_passport, rpm_series, "обороты")

    def accepted_feed(final_rpm: Decimal) -> Decimal:
        feed = per_rev * final_rpm
        return _feed_mm_min(feed, feed_series, final_rpm) if feed_series else feed

    # При минутном ряде ADEM пересчитывает скорость после перевода подачи в мм/об.
    if feed_series is not None and feed_series.unit.strip().casefold() != "мм/об":
        rpm = _passport_value(
            revolutions(accepted_feed(rpm) / rpm), rpm_series, "обороты"
        )
    feed = accepted_feed(rpm)
    approach = diameter * D("0.3")
    overrun = D(0)
    if conditions.hole_type == "through":
        assert conditions.point_angle_deg is not None
        approach = diameter * D("0.4")
        angle = math.radians(float(conditions.point_angle_deg) / 2)
        overrun = diameter / 2 / D(str(math.tan(angle))) + 2
    travel = conditions.hole_depth_mm + approach + overrun

    def required_power(final_rpm: Decimal, final_feed: Decimal) -> Decimal:
        torque = (
            D("9.81")
            * D("0.0345")
            * diameter**2
            * (final_feed / final_rpm) ** D("0.8")
            * material_factor
        )
        return torque * final_rpm / 9750

    power = required_power(rpm, feed)
    if power > available_power:
        if travel / feed <= 1:
            if power > available_power * D("1.25"):
                rpm = _passport_value(
                    rpm * available_power / power, rpm_series, "обороты"
                )
                feed = accepted_feed(rpm)
                power = required_power(rpm, feed)
            if (
                power > available_power
                and power <= available_power * D("1.25")
                and travel / feed <= 1
            ):
                notes.append(
                    "По ADEM допустима кратковременная перегрузка на одном отверстии."
                )
        if power > available_power and (
            power > available_power * D("1.25") or travel / feed > 1
        ):
            raise MachiningDataError(
                "Мощности шпинделя недостаточно для рассчитанного сверления."
            )
    time = travel * request.passes / feed
    return AdemMachiningCaseDTO(
        package_version=version,
        kind="drilling",
        method="standard",
        machine_model=passport.model,
        depth_mm=diameter / 2,
        passes=request.passes,
        recommended=_mode_values(
            requested_rpm, per_rev * requested_rpm, diameter, None, pi=ADEM_PI
        ),
        accepted=_mode_values(rpm, feed, diameter, None, pi=ADEM_PI),
        to_min=time,
        work_travel_mm=travel,
        approach_mm=approach,
        overrun_mm=overrun,
        power_required_kw=power,
        spindle_power_kw=available_power,
        formula="(l + y + Δ) · i / (Sоб · n)",
        corrections=feed_factors + speed_factors,
        notes=notes,
        sources={
            "feed_recommendation": feed_source,
            "speed_recommendation": (
                f"{DRILL_ALG}/Choice_V_Tabl28_L16.alg · {speed_algorithm}"
            ),
            "rpm": _passport_source(passport, *rpm_series.columns),
            "feed": feed_source_passport,
            "power_required_kw": f"{DRILL_ALG}/Choice_M_Tabl32_L16.alg · Raschet_M.alg",
            "spindle_power_kw": _passport_source(passport, "ND_MOSHNOS", "KPD_DVIG"),
            "to_min": f"{DRILL_ALG}/Raschet_To.alg",
        },
        project_time_min=request.project_time_min,
        delta_min=None
        if request.project_time_min is None
        else time - request.project_time_min,
    )


def standard_milling(
    request: AdemMillingRequestDTO,
    ref: Mapping[str, RefTable],
    passport: MachinePassport,
    version: str,
) -> AdemMachiningCaseDTO:
    conditions = request.standard_conditions
    travel = request.work_travel_mm
    assert conditions is not None and travel is not None
    diameter = request.diameter_mm
    if request.width_mm > diameter or (
        conditions.surface == "slot" and request.width_mm != diameter
    ):
        raise MachiningDataError(
            "Укажите ширину резания одного прохода. Для паза она равна диаметру фрезы."
        )
    rpm_series = cutting_rpm_series(request, passport)
    available_power = _available_power(passport)
    assert passport.power_kw is not None
    motor_power = passport.power_kw.value
    table_path = (
        MILL_SLOT_FEED_TABLE if conditions.surface == "slot" else MILL_PLANE_FEED_TABLE
    )
    low, high, feed_source = _feed_range(
        ref, table_path, diameter, request.depth_mm, 8, 13
    )
    # При ровно 5 кВт в исходном алгоритме пробел между условиями.
    per_tooth = (
        low if motor_power <= 5 else high if motor_power > 10 else (low + high) / 2
    )
    material_factor = _steel_factor(conditions, carbide=False, milling=True)
    stock_lines = _lines(ref, BLANK_SPEED_TABLE)
    position = BLANK_SURFACES[conditions.blank_surface]
    stock_line = stock_lines[position] if position < len(stock_lines) else ""
    stock_factor = number(stock_line.rpartition("(")[-1].rstrip(")"))
    if stock_factor is None or not 0 < stock_factor <= 1:
        raise MachiningDataError(
            "В таблице rerez4 отсутствует допустимая поправка заготовки."
        )
    tool_speed = _plate_coefficient(
        _lines(ref, TOOL_SPEED_TABLE), STEEL, request.tool_material
    )
    corrections = [
        _factor(
            "Kmv · материал детали", material_factor, f"{MILL_ALG}/Choice_Kr_nv.alg"
        ),
        _factor(
            "Knv · поверхность заготовки", stock_factor, f"ADEM · {BLANK_SPEED_TABLE}"
        ),
        _factor("Kiv · марка инструмента", tool_speed, f"ADEM · {TOOL_SPEED_TABLE}"),
        _factor(
            "Охлаждение",
            D(1) if conditions.coolant else D("0.8"),
            f"{MILL_ALG}/Raschet_V.alg",
        ),
    ]
    teeth = request.teeth
    depth, width = request.depth_mm, request.width_mm
    speed = (
        D("46.7")
        * diameter ** D("0.45")
        * math.prod(item.value for item in corrections)
        / (
            request.tool_life_min ** D("0.33")
            * depth ** D("0.5")
            * per_tooth ** D("0.5")
            * width ** D("0.1")
            * D(teeth) ** D("0.1")
        )
    )
    requested_rpm = speed * 1000 / (ADEM_PI * diameter)
    rpm = _passport_value(requested_rpm, rpm_series, "обороты")
    feed_series = passport.feeds.get(request.feed_axis)
    if feed_series is None:
        raise MachiningDataError("В паспорте отсутствует ряд подач выбранной оси.")
    feed = _feed_mm_min(per_tooth * teeth * rpm, feed_series, rpm)
    accepted = _mode_values(rpm, feed, diameter, teeth, pi=ADEM_PI)
    # В поставленной версии Raschet_P завершается до расчёта мощности.
    # Проверяем нагрузку отдельно по выражению и коэффициентам таблицы 41.
    actual_per_tooth = feed / (teeth * rpm)
    force_kgf = (
        D("68.2")
        * depth ** D("0.86")
        * actual_per_tooth ** D("0.72")
        * width ** D("0.1")
        * teeth
        * material_factor
        / diameter ** D("0.86")
    )
    power = force_kgf * accepted.speed / (60 * 102)
    if power > available_power:
        raise MachiningDataError(
            "Мощности шпинделя недостаточно для рассчитанного фрезерования."
        )
    time = travel * request.passes / feed
    return AdemMachiningCaseDTO(
        package_version=version,
        kind="milling",
        method="standard",
        machine_model=passport.model,
        recommended=_mode_values(
            requested_rpm,
            per_tooth * teeth * requested_rpm,
            diameter,
            teeth,
            pi=ADEM_PI,
        ),
        accepted=accepted,
        depth_mm=depth,
        width_mm=width,
        passes=request.passes,
        to_min=time,
        work_travel_mm=travel,
        power_required_kw=power,
        spindle_power_kw=available_power,
        formula="L · i / (Sz · z · n)",
        corrections=corrections,
        notes=[
            "Потребная мощность проверена отдельно по формуле таблицы 41."
        ],
        sources={
            "feed_recommendation": feed_source,
            "speed_recommendation": (
                f"{MILL_ALG}/Choice_V_Tabl39_L16_1.alg · Raschet_V.alg"
            ),
            "rpm": _passport_source(passport, *rpm_series.columns),
            "feed": _passport_source(passport, *feed_series.columns),
            "power_required_kw": (
                f"{MILL_ALG}/Choice_P_Tabl41_L16_1.alg · формула Raschet_P.alg"
            ),
            "spindle_power_kw": _passport_source(passport, "ND_MOSHNOS", "KPD_DVIG"),
            "to_min": "ADEM · 00000007.alg",
        },
        project_time_min=request.project_time_min,
        delta_min=None
        if request.project_time_min is None
        else time - request.project_time_min,
    )

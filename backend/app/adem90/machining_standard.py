"""Стандартный расчёт обработки отверстий и концевого фрезерования по ADEM."""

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
    COUNTERSINK_FEED_TABLE,
    DRILL_FEED_TABLE,
    MILL_PLANE_FEED_TABLE,
    MILL_SLOT_FEED_TABLE,
    REAM_FEED_TABLE,
    TXT_DIR,
    RefTable,
)
from app.adem90.turning import (
    TurningDataError,
    _plate_coefficient,
    choice_digit_from_table,
)
from app.domain.dto.adem90 import (
    AdemBlankSurface,
    AdemDrillingRequestDTO,
    AdemMachiningCaseDTO,
    AdemMillingRequestDTO,
    AdemStandardDrillingDTO,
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
BLIND_FINISH_FEED_MAX = D("0.5")


def _lines(ref: Mapping[str, RefTable], path: str) -> tuple[str, ...]:
    entry = ref.get(path)
    if entry is None:
        raise MachiningDataError(f"В версии пакета отсутствует таблица {path}.")
    return entry.lines


def _reference_cell(
    ref: Mapping[str, RefTable],
    path: str,
    row_value: Decimal,
    column: Decimal,
    first: int,
    last: int,
) -> tuple[str, str]:
    lines = _lines(ref, path)
    row = next(
        (
            i
            for i in range(first, min(last, len(lines)) + 1)
            if (limit := number(lines[i - 1].split("|")[0])) is not None
            and row_value <= limit
        ),
        None,
    )
    if row is None:
        raise MachiningDataError(f"Значение выходит за пределы таблицы {path}.")
    try:
        cell = choice_digit_from_table(
            lines,
            row_value=row_value,
            column_value=column,
            first_row=row,
            last_row=row,
        )
    except TurningDataError as exc:
        raise MachiningDataError(f"{path}: {exc}") from exc
    return cell, f"ADEM · {path} · строка {row}"


def _feed_range(
    ref: Mapping[str, RefTable],
    path: str,
    row_value: Decimal,
    column: Decimal,
    first: int,
    last: int,
) -> tuple[Decimal, Decimal, str]:
    cell, source = _reference_cell(ref, path, row_value, column, first, last)
    low, _, high = cell.partition("-")
    lo, hi = number(low), number(high)
    if lo is None or hi is None or not 0 < lo <= hi:
        raise MachiningDataError(
            f"В таблице подач нет допустимого диапазона · {source}."
        )
    return lo, hi, source


def _factor(name: str, value: Decimal, source: str) -> AdemTabularCorrectionDTO:
    return AdemTabularCorrectionDTO(name=name, value=value, source=source)


def _blank_speed_factor(
    ref: Mapping[str, RefTable], surface: AdemBlankSurface
) -> Decimal:
    lines = _lines(ref, BLANK_SPEED_TABLE)
    position = BLANK_SURFACES[surface]
    line = lines[position] if position < len(lines) else ""
    factor = number(line.rpartition("(")[-1].rstrip(")"))
    if factor is None or not 0 < factor <= 1:
        raise MachiningDataError(
            "В таблице rerez4 отсутствует допустимая поправка заготовки."
        )
    return factor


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


def _hole_feed(
    request: AdemDrillingRequestDTO,
    conditions: AdemStandardDrillingDTO,
    ref: Mapping[str, RefTable],
) -> tuple[Decimal, list[AdemTabularCorrectionDTO], str]:
    diameter = request.diameter_mm
    carbide = conditions.tool_type == "carbide"
    grade = conditions.tolerance_grade
    algorithm = f"{DRILL_ALG}/Raschet_S.alg"
    if request.operation == "drill":
        assert conditions.hardness_hb is not None and conditions.rigidity is not None
        low, high, source = _feed_range(
            ref, DRILL_FEED_TABLE, diameter, conditions.hardness_hb, 8, 18
        )
        base = (low + high) / 2
        depth = _diameter_factor(
            conditions.hole_depth_mm / diameter,
            ((3, "1"), (5, "0.9"), (7, "0.8"), (10, "0.75")),
        )
        rigidity = {"high": D(1), "normal": D("0.75"), "low": D("0.5")}
        factors = [
            _factor("KLS · глубина отверстия", depth, algorithm),
            _factor("KOS · квалитет", D("0.5") if grade < 12 else D(1), algorithm),
            _factor("KWS · жёсткость", rigidity[conditions.rigidity], algorithm),
            _factor("KIS · режущая часть", D("0.6") if carbide else D(1), algorithm),
        ]
    elif request.operation == "countersink":
        low, high, source = _feed_range(
            ref, COUNTERSINK_FEED_TABLE, D(1), diameter, 8, 8
        )
        base = (low + high) / 2
        factors = [
            _factor("KOS · квалитет", D("0.7") if grade < 12 else D(1), algorithm)
        ]
    else:
        cell, source = _reference_cell(ref, REAM_FEED_TABLE, D(1), diameter, 8, 8)
        base = number(cell) or D(0)
        if base <= 0:
            raise MachiningDataError(
                f"В таблице развёртывания нет допустимой подачи · {source}."
            )
        accuracy = D(1) if grade >= 12 else D("0.8") if grade >= 9 else D("0.7")
        factors = [
            _factor("KOS · квалитет", accuracy, algorithm),
            _factor("KIS · режущая часть", D("0.7") if carbide else D(1), algorithm),
        ]
    per_rev = base * math.prod(item.value for item in factors)
    if (
        request.operation != "drill"
        and conditions.hole_type == "blind"
        and per_rev > BLIND_FINISH_FEED_MAX
    ):
        factors.append(
            _factor(
                "Ограничение подачи в глухом отверстии",
                BLIND_FINISH_FEED_MAX / per_rev,
                source,
            )
        )
        per_rev = BLIND_FINISH_FEED_MAX
    return per_rev, factors, source


def _hole_speed_coefficients(
    operation: str,
    carbide: bool,
    per_rev: Decimal,
) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal]:
    if operation == "countersink":
        values = (
            ("18.0", "0.6", "0.2", "0.3", "0.25")
            if carbide
            else ("16.3", "0.3", "0.2", "0.5", "0.3")
        )
    elif operation == "ream":
        values = (
            ("100.6", "0.3", "0", "0.65", "0.4")
            if carbide
            else ("10.5", "0.3", "0.2", "0.65", "0.4")
        )
    elif carbide:
        values = ("5.4", "0.6", "0", "0.3", "0.25")
    elif per_rev <= D("0.2"):
        values = ("7", "0.4", "0", "0.7", "0.2")
    else:
        values = ("9.8", "0.4", "0", "0.5", "0.2")
    cv, qv, xv, yv, mv = values
    return D(cv), D(qv), D(xv), D(yv), D(mv)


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
    drilling = request.operation == "drill"
    available_power = (
        None if request.operation == "ream" else _available_power(passport)
    )
    depth = (diameter - (conditions.initial_diameter_mm or D(0))) / 2
    per_rev, feed_factors, feed_source = _hole_feed(request, conditions, ref)
    carbide = conditions.tool_type == "carbide"
    material_factor = _steel_factor(conditions, carbide=carbide, milling=False)
    speed_algorithm = f"{DRILL_ALG}/Raschet_V.alg"
    tool_speed = _plate_coefficient(
        _lines(ref, TOOL_SPEED_TABLE), STEEL, request.tool_material
    )
    speed_factors = [
        _factor(
            "Kmv · материал детали", material_factor, f"{DRILL_ALG}/Choice_Kr_nv.alg"
        ),
        _factor("Kiv · марка инструмента", tool_speed, f"ADEM · {TOOL_SPEED_TABLE}"),
        _factor(
            "Охлаждение", D(1) if conditions.coolant else D("0.8"), speed_algorithm
        ),
    ]
    if drilling:
        depth_speed = _diameter_factor(
            conditions.hole_depth_mm / diameter,
            ((3, "1"), (4, "0.85"), (5, "0.75"), (6, "0.7"), (8, "0.6"), (10, "0.5")),
        )
        sharpening = (
            D(1) if carbide or conditions.sharpening == "standard" else D("0.75")
        )
        speed_factors.extend(
            [
                _factor(
                    "Заточка сверла",
                    sharpening,
                    "ADEM · INI/ini_rr_dril/Zatochka_Sverla.txt",
                ),
                _factor("KLV · глубина отверстия", depth_speed, speed_algorithm),
            ]
        )
    elif request.operation == "countersink":
        assert conditions.blank_surface is not None
        speed_factors.append(
            _factor(
                "Knv · поверхность заготовки",
                _blank_speed_factor(ref, conditions.blank_surface),
                f"ADEM · {BLANK_SPEED_TABLE}",
            )
        )
    factor = math.prod(item.value for item in speed_factors)

    def revolutions(feed_per_rev: Decimal) -> Decimal:
        cv, qv, xv, yv, mv = _hole_speed_coefficients(
            request.operation, carbide, feed_per_rev
        )
        speed = (
            cv
            * diameter**qv
            * factor
            / (request.tool_life_min**mv * depth**xv * feed_per_rev**yv)
        )
        return speed * 1000 / (ADEM_PI * diameter)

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
    through = conditions.hole_type == "through"
    point = conditions.point_angle_deg
    cotangent = (
        D(1)
        if point is None or point == 90
        else D(1) / D(str(math.tan(math.radians(float(point / 2)))))
    )
    approach = (
        diameter * D("0.4" if through else "0.3") if drilling else depth * cotangent
    )
    overrun = diameter / 2 * cotangent + 2 if through else D(0)
    travel = conditions.hole_depth_mm + approach + overrun

    def required_power(final_rpm: Decimal, final_feed: Decimal) -> Decimal:
        depth_factor = diameter**2 if drilling else diameter * depth ** D("0.9")
        torque = (
            D("9.81")
            * D("0.0345" if drilling else "0.09")
            * depth_factor
            * (final_feed / final_rpm) ** D("0.8")
            * material_factor
        )
        return torque * final_rpm / 9750

    power = None if available_power is None else required_power(rpm, feed)
    if available_power is not None and power is not None and power > available_power:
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
                "Мощности шпинделя недостаточно для рассчитанного перехода."
            )
    if not drilling and not through and feed / rpm > BLIND_FINISH_FEED_MAX:
        raise MachiningDataError(
            "Паспортная подача превышает 0,5 мм/об для глухого отверстия."
        )
    time = travel * request.passes / feed
    return AdemMachiningCaseDTO(
        package_version=version,
        kind="drilling",
        operation=request.operation,
        method="standard",
        machine_model=passport.model,
        depth_mm=depth,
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
                f"{DRILL_ALG}/Choice_V_Tabl{28 if drilling else 29}_L16.alg"
                f" · {speed_algorithm}"
            ),
            "rpm": _passport_source(passport, *rpm_series.columns),
            "feed": feed_source_passport,
            **(
                {
                    "power_required_kw": (
                        f"{DRILL_ALG}/Choice_M_Tabl32_L16.alg · Raschet_M.alg"
                    ),
                    "spindle_power_kw": _passport_source(
                        passport, "ND_MOSHNOS", "KPD_DVIG"
                    ),
                }
                if available_power is not None
                else {}
            ),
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
    stock_factor = _blank_speed_factor(ref, conditions.blank_surface)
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
        notes=["Потребная мощность проверена отдельно по формуле таблицы 41."],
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

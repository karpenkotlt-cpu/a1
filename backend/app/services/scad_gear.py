"""Перенос поддерживаемой SCAD-модели косозубого колеса в историю SolidCraft."""

import math
import re
from dataclasses import dataclass
from hashlib import sha256

from app.services.scad_commands import (
    MAX_POLYGON_SIDES,
    CadStep,
    UnsupportedScad,
    clean_source,
    numeric_expression,
    step,
)

# Сигнатура SCAD-функций и операций колеса. Размеры проверяются отдельно.
_GEOMETRY_MARKER = "function polar_to_xy"
_GEOMETRY_SHA256 = "7a9f071bc9eb6cfd6d7153b8e9aff47ff1bc30af6f1382764452096bbfa51aec"
_WHEEL_CALL = re.compile(r"\b([A-Za-z_]\w*)\s*\(\s*\)\s*;\s*$")
_ASSIGNMENT = re.compile(r"(\$?[a-zA-Z_]\w*)\s*=\s*([^;]+);\s*")
_INPUTS = {
    "m_n": "mm",
    "z": "",
    "beta": "deg",
    "alpha_n": "deg",
    "x_shift": "",
    "d_pitch": "mm",
    "d_a": "mm",
    "b_rim": "mm",
    "d_rim_in": "mm",
    "d_web_hole": "mm",
    "d_hole": "mm",
    "n_holes": "",
    "b_web": "mm",
    "d_hub_out": "mm",
    "d_bore": "mm",
    "b_hub": "mm",
    "key_w": "mm",
    "key_total": "mm",
    "key_r_max": "mm",
    "r_fillet": "mm",
    "ch_rim": "mm",
    "ch_hub_od": "mm",
    "ch_bore": "mm",
}
_SCAD_DERIVED = {
    "m_t": "m_n/cos(beta)",
    "alpha_t": "atan(tan(alpha_n)/cos(beta))",
    "d_f": "d_pitch-2.5*m_n",
    "d_b": "d_pitch*cos(alpha_t)",
    "twist_angle": "-(b_rim*tan(beta)*360)/(PI*d_pitch)",
}
_CAD_DERIVED = {
    "bore_radius": "d_bore / 2",
    "hub_radius": "d_hub_out / 2",
    "rim_inner_radius": "d_rim_in / 2",
    "rim_root_radius": "(d_pitch - 2.5 * m_n) / 2 + 0.5 mm",
    "tip_radius": "d_a / 2",
    "hub_half_width": "b_hub / 2",
    "rim_half_width": "b_rim / 2",
    "web_half_width": "b_web / 2",
    "fillet_mid": "r_fillet * (1 - sqrt(0.5))",
    # Треугольники фасок в исходном осевом сечении выступают на 0,1 мм.
    "hub_chamfer": "ch_hub_od - 0.1 mm",
    "bore_chamfer": "ch_bore - 0.1 mm",
    "alpha_t": "atan(tan(alpha_n) / cos(beta))",
    "base_radius": "d_pitch * cos(alpha_t) / 2",
    "pitch_angle": "(360 deg) / z",
    "base_half_angle": "(90 deg) / z + (360 deg) * x_shift * tan(alpha_n) / (pi * z)"
    " + tan(alpha_t) * (1 rad) - alpha_t",
    # Направление закрутки OpenSCAD противоположно повороту сечения SolidCraft.
    "rim_twist": "(360 deg) * b_rim / d_pitch * tan(beta) / pi",
}
_WHEEL = "Wheel"
_AXIAL_PLANE = {"x_dir": [1, 0, 0], "y_dir": [0, 0, 1]}


@dataclass(frozen=True)
class GearCadPlan:
    commands: list[CadStep]
    radial_tessellation_mm: float


def _assignments(header: str) -> dict[str, str]:
    result: dict[str, str] = {}
    while match := _ASSIGNMENT.match(header):
        if match[1] in result:
            raise UnsupportedScad(match[1])
        result[match[1]] = match[2].strip()
        header = header[match.end() :]
    if header or result.keys() != {
        *_INPUTS,
        *_SCAD_DERIVED,
        "$fn",
        "extrude_slices",
        "cutaway_section",
    }:
        raise UnsupportedScad(header)
    if any(
        "".join(result[name].split()) != expected
        for name, expected in _SCAD_DERIVED.items()
    ):
        raise UnsupportedScad("gear formulas")
    if result["cutaway_section"] not in {"true", "false"}:
        raise UnsupportedScad("cutaway_section")
    return result


def _point(radius: str, angle: str) -> list[str]:
    return [f"({radius}) * cos({angle})", f"({radius}) * sin({angle})"]


def _blank() -> list[CadStep]:
    bore_bottom = ["bore_radius + bore_chamfer", "-hub_half_width"]
    bore_top = ["bore_radius + bore_chamfer", "hub_half_width"]
    hub_bottom = ["hub_radius", "-web_half_width - r_fillet"]
    hub_top = ["hub_radius", "web_half_width + r_fillet"]
    disk_bottom = ["hub_radius + r_fillet", "-web_half_width"]
    disk_top = ["hub_radius + r_fillet", "web_half_width"]
    disk_rim_bottom = ["rim_inner_radius - r_fillet", "-web_half_width"]
    disk_rim_top = ["rim_inner_radius - r_fillet", "web_half_width"]
    rim_bottom = ["rim_inner_radius", "-web_half_width - r_fillet"]
    rim_top = ["rim_inner_radius", "web_half_width + r_fillet"]
    # Перекрытие с венцом. Зазор до наружного профиля исключает совпадение
    # цилиндрических стенок при объединении двух тел.
    blank_edge = "rim_root_radius - 0.35 mm"
    sketch = "Осевое сечение"
    return [
        step("sketch.create", plane=_AXIAL_PLANE, name=sketch),
        step(
            "sketch.line",
            infer=False,
            points=[
                bore_bottom,
                ["hub_radius - hub_chamfer", "-hub_half_width"],
                ["hub_radius", "-hub_half_width + hub_chamfer"],
                hub_bottom,
            ],
        ),
        step(
            "sketch.arc.three_point",
            start=hub_bottom,
            end=disk_bottom,
            through=["hub_radius + fillet_mid", "-web_half_width - fillet_mid"],
        ),
        step("sketch.line", infer=False, points=[disk_bottom, disk_rim_bottom]),
        step(
            "sketch.arc.three_point",
            start=disk_rim_bottom,
            end=rim_bottom,
            through=["rim_inner_radius - fillet_mid", "-web_half_width - fillet_mid"],
        ),
        step(
            "sketch.line",
            infer=False,
            points=[
                rim_bottom,
                ["rim_inner_radius", "-rim_half_width + hub_chamfer"],
                ["rim_inner_radius + hub_chamfer", "-rim_half_width"],
                [blank_edge, "-rim_half_width"],
                [blank_edge, "rim_half_width"],
                ["rim_inner_radius + hub_chamfer", "rim_half_width"],
                ["rim_inner_radius", "rim_half_width - hub_chamfer"],
                rim_top,
            ],
        ),
        step(
            "sketch.arc.three_point",
            start=rim_top,
            end=disk_rim_top,
            through=["rim_inner_radius - fillet_mid", "web_half_width + fillet_mid"],
        ),
        step("sketch.line", infer=False, points=[disk_rim_top, disk_top]),
        step(
            "sketch.arc.three_point",
            start=disk_top,
            end=hub_top,
            through=["hub_radius + fillet_mid", "web_half_width + fillet_mid"],
        ),
        step(
            "sketch.line",
            infer=False,
            points=[
                hub_top,
                ["hub_radius", "hub_half_width - hub_chamfer"],
                ["hub_radius - hub_chamfer", "hub_half_width"],
                bore_top,
                ["bore_radius", "hub_half_width - bore_chamfer"],
                ["bore_radius", "-hub_half_width + bore_chamfer"],
                bore_bottom,
            ],
        ),
        step("sketch.finish"),
        step(
            "solid.revolve",
            sketch=sketch,
            axis="Z",
            operation="new",
            name="Вращение ступицы, диска и обода",
            body_name=_WHEEL,
        ),
    ]


def _holes_and_keyway() -> list[CadStep]:
    hole = "Отверстие в диске"
    key = "Сечение шпоночного паза"
    return [
        step(
            "solid.cylinder",
            base=["d_web_hole / 2", 0, "-hub_half_width - 1 mm"],
            height="b_hub + 2 mm",
            diameter="d_hole",
            operation="cut",
            name=hole,
            targets=[_WHEEL],
        ),
        step("solid.pattern.circular", features=[hole], axis="Z", count="n_holes"),
        step("sketch.create", plane="XY", offset="-hub_half_width - 1 mm", name=key),
        step(
            "sketch.rectangle.rounded",
            p0=["-key_w / 2", 0],
            p1=["key_w / 2", "key_total - bore_radius"],
            radius="key_r_max",
        ),
        step("sketch.finish"),
        step(
            "solid.extrude",
            sketch=key,
            distance="b_hub + 2 mm",
            operation="cut",
            name="Шпоночный паз",
            targets=[_WHEEL],
        ),
    ]


def _rim() -> list[CadStep]:
    radii = (
        ["rim_root_radius"]
        + [
            f"rim_root_radius + (tip_radius - rim_root_radius) * {fraction} / 4"
            for fraction in (1, 2, 3)
        ]
        + ["tip_radius"]
    )
    angles = []
    for radius in radii:
        alpha = f"acos(base_radius / ({radius}))"
        angles.append(f"base_half_angle - (tan({alpha}) * (1 rad) - {alpha})")
    left = [
        _point(radius, f"-({angle})")
        for radius, angle in zip(radii, angles, strict=True)
    ]
    right = [_point(radius, angle) for radius, angle in zip(radii, angles, strict=True)]
    profile = "Профиль и массив зубьев"
    path = "Ось винтового венца"
    return [
        step("sketch.create", plane="XY", offset="-rim_half_width", name=profile),
        step("sketch.spline.fit_point", points=left),
        step(
            "sketch.arc.three_point",
            start=left[-1],
            through=["tip_radius", 0],
            end=right[-1],
        ),
        step("sketch.spline.fit_point", points=right[::-1]),
        step(
            "sketch.arc.three_point",
            start=right[0],
            through=_point("rim_root_radius", "pitch_angle / 2"),
            end=_point("rim_root_radius", f"pitch_angle - ({angles[0]})"),
        ),
        step(
            "sketch.pattern.circular",
            entities=["s1", "a1", "s2", "a2"],
            center=[0, 0],
            count="z",
        ),
        step("sketch.circle.center", center=[0, 0], radius="rim_inner_radius + 1 mm"),
        step("sketch.finish"),
        step("sketch.create3d", name=path),
        step(
            "sketch.line3d",
            points=[[0, 0, "-rim_half_width"], [0, 0, "rim_half_width"]],
        ),
        step("sketch.finish"),
        step(
            "solid.sweep",
            sketch=profile,
            path_sketch=path,
            path=["w1"],
            twist="rim_twist",
            operation="join",
            targets=[_WHEEL],
            name="Винтовой зубчатый венец",
        ),
    ]


def _rim_chamfers() -> list[CadStep]:
    name = "Сечение фасок венца"
    steps = [step("sketch.create", plane=_AXIAL_PLANE, name=name)]
    for sign in ("-", ""):
        inside = f"{sign}(rim_half_width - ch_rim - 1 mm)"
        outside = f"{sign}(rim_half_width + 1 mm)"
        steps.append(
            step(
                "sketch.line",
                closed=True,
                infer=False,
                points=[
                    ["tip_radius + 1 mm", inside],
                    ["tip_radius + 3 mm", inside],
                    ["tip_radius + 3 mm", outside],
                    ["tip_radius - ch_rim - 1 mm", outside],
                ],
            )
        )
    return [
        *steps,
        step("sketch.finish"),
        step(
            "solid.revolve",
            sketch=name,
            axis="Z",
            operation="cut",
            targets=[_WHEEL],
            name="Фаски венца",
        ),
    ]


def gear_cad_plan(code: str) -> GearCadPlan | None:
    header, marker, body = clean_source(code).partition(_GEOMETRY_MARKER)
    if not marker or not (module := _WHEEL_CALL.search(body)):
        return None
    body = re.sub(rf"\b{re.escape(module[1])}\b", "complete_gear", body)
    if (
        sha256("".join((marker + body).split()).encode()).hexdigest()
        != _GEOMETRY_SHA256
    ):
        return None
    try:
        source = _assignments(header)
        numbers: dict[str, float] = {}
        parameters: list[CadStep] = []
        for name, unit in _INPUTS.items():
            # В исходных независимых параметрах допускается только арифметика.
            numbers[name] = numeric_expression(source[name], {})
            parameters.append(
                step("parameters.add", name=name, expression=source[name], unit=unit)
            )
        facets = numeric_expression(source["$fn"], {})
        slices = numeric_expression(source["extrude_slices"], {})
        if not (
            facets.is_integer()
            and facets > MAX_POLYGON_SIDES
            and slices.is_integer()
            and slices > 0
        ):
            return None
        if not all(
            numbers[name].is_integer() and 2 <= numbers[name] <= 500
            for name in ("z", "n_holes")
        ):
            return None
        beta = math.radians(numbers["beta"])
        alpha = math.radians(numbers["alpha_n"])
        if not (abs(beta) < math.pi / 2 and 0 < alpha < math.pi / 2):
            return None
        alpha_t = math.atan(math.tan(alpha) / math.cos(beta))
        base = numbers["d_pitch"] * math.cos(alpha_t) / 2
        root = (numbers["d_pitch"] - 2.5 * numbers["m_n"]) / 2 + 0.5
        tip = numbers["d_a"] / 2
        if not 0 < base < root < tip or root - 0.35 <= numbers["d_rim_in"] / 2 + 1:
            return None
    except (UnsupportedScad, SyntaxError, ArithmeticError, RecursionError):
        return None

    parameters.extend(
        step("parameters.add", name=name, expression=value)
        for name, value in _CAD_DERIVED.items()
    )
    commands = [*parameters, *_blank(), *_holes_and_keyway(), *_rim(), *_rim_chamfers()]
    if source["cutaway_section"] == "true":
        commands.append(
            step(
                "solid.box",
                corner=[0, 0, "-b_hub"],
                length="d_a",
                width="d_a",
                height="2 * b_hub",
                operation="cut",
                targets=[_WHEEL],
                name="Четвертной разрез",
            )
        )
    sagitta = tip * 2 * math.sin(math.pi / (2 * facets)) ** 2
    return GearCadPlan(commands, sagitta + 0.001)

"""Перенос размеров простой пластины из исходного SCAD в команды SolidCraft."""

import math
import re

from app.services.scad_commands import (
    CIRCLE_HELPER,
    GRID_HELPER,
    NUMBER,
    VECTOR3,
    CadStep,
    UnsupportedScad,
    clean_source,
    expression,
    has_polygonal_resolution,
    parameter_steps,
    read_parameters,
    step,
)

_BASE = re.compile(
    rf"(?:translate\s*\(\s*{VECTOR3}\s*\)\s*)?"
    rf"cube\s*\(\s*{VECTOR3}\s*(?:,\s*center\s*=\s*(true|false))?\s*\)\s*;\s*"
)
_HOLE = re.compile(rf"translate\s*\(\s*{VECTOR3}\s*\)\s*cylinder\s*\(([^;]+)\)\s*;\s*")
_GRID = re.compile(
    r"for \(i = \[0 : (\d+) - 1\]\) "
    rf"let \(p = grid_pos\(\1, i, ({NUMBER}), ({NUMBER})\)\) "
    rf"translate\(\[p\[0\], p\[1\], -1\]\) "
    rf"cylinder\(h = ({NUMBER}), d = ({NUMBER}), \$fn = 48\);\s*"
)


def _hole_args(source: str, names: set[str]) -> tuple[str, str, bool]:
    args: dict[str, str] = {}
    for item in source.split(","):
        key, separator, value = item.strip().partition("=")
        key = key.strip()
        if not separator or key in args or key not in {"h", "d", "r", "center", "$fn"}:
            raise UnsupportedScad(item)
        args[key] = value.strip()
    if "h" not in args or len({"d", "r"} & args.keys()) != 1:
        raise UnsupportedScad(source)
    center = args.get("center", "false")
    if center not in {"true", "false"}:
        raise UnsupportedScad(center)
    height = expression(args["h"], names)
    diameter = (
        expression(args["d"], names)
        if "d" in args
        else f"2 * ({expression(args['r'], names)})"
    )
    return height, diameter, center == "true"


def _cut(index: int, base: list[str], height: str, diameter: str) -> CadStep:
    return step(
        "solid.cylinder",
        name=f"Hole {index}",
        operation="cut",
        targets=["Plate"],
        base=base,
        height=height,
        diameter=diameter,
    )


def _translate(code: str) -> list[CadStep]:
    source = clean_source(code)
    if has_polygonal_resolution(source):
        raise UnsupportedScad("$fn")
    header, body = re.split(r"difference\s*\(\s*\)\s*\{", source, maxsplit=1)
    body = body.rstrip()
    if not body.endswith("}"):
        raise UnsupportedScad
    body = body[:-1].strip()
    has_grid = GRID_HELPER in header
    header = header.replace(CIRCLE_HELPER, "").replace(GRID_HELPER, "").strip()
    parameters, remainder = read_parameters(header)
    if remainder:
        raise UnsupportedScad(remainder)
    steps = parameter_steps(parameters)

    base = _BASE.match(body)
    if base is None:
        raise UnsupportedScad(body)
    names = set(parameters)
    origin = [expression(value or "0", names) for value in base.groups()[:3]]
    sizes = [expression(value, names) for value in base.groups()[3:6]]
    if base[7] == "true":
        origin = [
            f"({offset}) - ({size}) / 2"
            for offset, size in zip(origin, sizes, strict=True)
        ]
    steps.append(
        step(
            "solid.box",
            name="Plate blank",
            body_name="Plate",
            length=sizes[0],
            width=sizes[1],
            height=sizes[2],
            corner=origin,
        )
    )
    body = body[base.end() :]
    hole_index = 1
    while body:
        if match := _HOLE.match(body):
            position = [expression(value, names) for value in match.groups()[:3]]
            height, diameter, centered = _hole_args(match[4], names)
            if centered:
                position[2] = f"({position[2]}) - ({height}) / 2"
            steps.append(_cut(hole_index, position, height, diameter))
            hole_index += 1
        elif has_grid and (match := _GRID.match(body)):
            count = int(match[1])
            if sizes != ["p_l", "p_w", "p_h"] or not 1 <= count <= 200:
                raise UnsupportedScad
            length, width, thickness = (float(parameters[size]) for size in sizes)
            span_x, span_y, height0, diameter0 = (float(x) for x in match.groups()[1:])
            if min(length, width, thickness) <= 0 or not math.isclose(
                height0, thickness + 2, abs_tol=0.001
            ):
                raise UnsupportedScad
            cols = math.ceil(math.sqrt(count))
            rows = math.ceil(count / cols)
            diameter_var = f"hole_diameter_{hole_index}"
            if diameter_var in names:
                raise UnsupportedScad(diameter_var)
            steps.append(
                step("parameters.add", name=diameter_var, expression=f"{diameter0} mm")
            )
            for i in range(count):
                row, col = divmod(i, cols)
                x = (col - (cols - 1) / 2) * (span_x / length) / cols
                y = (row - (rows - 1) / 2) * (span_y / width) / rows
                position = [f"p_l * {x:.12g}", f"p_w * {y:.12g}", "-1"]
                steps.append(_cut(hole_index, position, "p_h + 2", diameter_var))
                hole_index += 1
        else:
            raise UnsupportedScad(body)
        body = body[match.end() :]
    return steps


def plate_commands(code: str) -> list[CadStep] | None:
    try:
        return _translate(code)
    except (ValueError, SyntaxError, OverflowError, KeyError, RecursionError):
        return None

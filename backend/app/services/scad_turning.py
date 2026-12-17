"""Перенос ступеней, расточек и простых профилей вращения из SCAD."""

import ast
import math
import re
from collections.abc import Collection

from app.services.scad_commands import (
    CIRCLE_HELPER,
    GRID_HELPER,
    NUMBER,
    VECTOR3,
    CadStep,
    UnsupportedScad,
    axial_profile_steps,
    clean_source,
    expression,
    has_polygonal_resolution,
    parameter_steps,
    read_parameters,
    step,
)

_TRANSLATE = rf"(?:translate\s*\(\s*{VECTOR3}\s*\)\s*)?"
_CYLINDER = re.compile(_TRANSLATE + r"cylinder\s*\(([^;{}]+)\)\s*;\s*")
_BOX = re.compile(
    _TRANSLATE + rf"cube\s*\(\s*{VECTOR3}\s*"
    r"(?:,\s*center\s*=\s*(true|false))?\s*\)\s*;\s*"
)
_PROFILE = re.compile(
    r"rotate_extrude\s*\(\s*(?:angle\s*=\s*360\s*)?\)\s*"
    r"polygon\s*\(\s*(?:points\s*=\s*)?(\[(?:\s*\[[^\[\]]+\]\s*,?)+\s*\])\s*\)\s*;\s*"
)
_DIFFERENCE = re.compile(r"difference\s*\(\s*\)\s*\{\s*")
_UNION = re.compile(r"union\s*\(\s*\)\s*\{\s*")
_HOLE_ARRAY = re.compile(
    r"for \(i = \[0 : (\d+) - 1\]\) "
    rf"let \(p = circle_pos\(\1, i, ({NUMBER})\)\) "
    rf"translate\(\[p\[0\], p\[1\], (-?{NUMBER})\]\) "
    rf"cylinder\(h = ({NUMBER}), d = ({NUMBER}), \$fn = 48\);\s*"
)
_BODY = "Shaft"


def _position(match: re.Match[str], names: Collection[str]) -> list[str]:
    return [expression(value or "0", names) for value in match.groups()[:3]]


def _form(name: str, operation: str) -> dict[str, object]:
    if operation == "new":
        return {"name": name, "body_name": _BODY, "operation": operation}
    return {"name": name, "targets": [_BODY], "operation": operation}


def _cylinder(
    match: re.Match[str], names: Collection[str], name: str, operation: str
) -> CadStep:
    args: dict[str, str] = {}
    for item in match[4].split(","):
        key, separator, value = item.strip().partition("=")
        key = key.strip()
        if not separator or key in args:
            raise UnsupportedScad(item)
        args[key] = value.strip()
    height = expression(args.pop("h"), names)
    center = args.pop("center", "false")
    if center not in {"true", "false"}:
        raise UnsupportedScad(center)
    for resolution in ("$fn", "$fa", "$fs"):
        if resolution in args:
            expression(args.pop(resolution), names)

    base = _position(match, names)
    if center == "true":
        base[2] = f"({base[2]}) - ({height}) / 2"
    options = _form(name, operation)
    if args.keys() == {"d"} or args.keys() == {"r"}:
        key, value = next(iter(args.items()))
        return step(
            "solid.cylinder",
            base=base,
            height=height,
            **{"diameter" if key == "d" else "radius": expression(value, names)},
            **options,
        )
    if args.keys() not in ({"d1", "d2"}, {"r1", "r2"}):
        raise UnsupportedScad(match[4])
    lower, upper = (
        ("diameter", "top_diameter") if "d1" in args else ("radius", "top_radius")
    )
    sizes = {
        lower: expression(args[lower[0] + "1"], names),
        upper: expression(args[lower[0] + "2"], names),
    }
    return step("solid.cone", base=base, height=height, **sizes, **options)


def _profile(match: re.Match[str], names: Collection[str]) -> list[CadStep]:
    outline = ast.parse(match[1], mode="eval").body
    if not isinstance(outline, ast.List) or len(outline.elts) < 3:
        raise UnsupportedScad(match[1])
    points: list[list[str]] = []
    for point in outline.elts:
        if not isinstance(point, ast.List) or len(point.elts) != 2:
            raise UnsupportedScad(match[1])
        points.append([expression(ast.unparse(value), names) for value in point.elts])
    return axial_profile_steps("Axial profile", points, **_form("Revolve", "new"))


def _box_cut(match: re.Match[str], names: Collection[str], name: str) -> CadStep:
    sizes = [expression(value, names) for value in match.groups()[3:6]]
    corner = _position(match, names)
    if match[7] == "true":
        corner = [
            f"({value}) - ({size}) / 2"
            for value, size in zip(corner, sizes, strict=True)
        ]
    return step(
        "solid.box",
        corner=corner,
        length=sizes[0],
        width=sizes[1],
        height=sizes[2],
        **_form(name, "cut"),
    )


def _hole_array(match: re.Match[str], index: int) -> list[CadStep]:
    count = int(match[1])
    if not 1 <= count <= 200:
        raise UnsupportedScad(match[0])
    result = []
    radius = float(match[2])
    for offset in range(count):
        angle = math.tau * offset / count
        result.append(
            step(
                "solid.cylinder",
                base=[radius * math.cos(angle), radius * math.sin(angle), match[3]],
                height=match[4],
                diameter=match[5],
                **_form(f"Hole {index}.{offset + 1}", "cut"),
            )
        )
    return result


def _translate(code: str) -> list[CadStep]:
    source = clean_source(code)
    if has_polygonal_resolution(source):
        # При малом $fn грани могут быть частью геометрии, например шестигранника.
        raise UnsupportedScad
    circle_helper = CIRCLE_HELPER in source
    source = source.replace(CIRCLE_HELPER, "").replace(GRID_HELPER, "").strip()
    parameters, source = read_parameters(source)
    steps = parameter_steps(parameters)

    difference = _DIFFERENCE.match(source)
    if difference:
        if not source.endswith("}"):
            raise UnsupportedScad(source)
        source = source[difference.end() : -1].strip()
    if union := _UNION.match(source):
        primary, closing, cuts = source[union.end() :].partition("}")
        if not closing:
            raise UnsupportedScad(source)
        primary, cuts = primary.strip(), cuts.strip()
        index = 1
        while match := _CYLINDER.match(primary):
            steps.append(
                _cylinder(
                    match, parameters, f"Step {index}", "new" if index == 1 else "join"
                )
            )
            index += 1
            primary = primary[match.end() :]
        if index == 1 or primary:
            raise UnsupportedScad(source)
    elif profile := _PROFILE.match(source):
        steps.extend(_profile(profile, parameters))
        cuts = source[profile.end() :]
    elif first := _CYLINDER.match(source):
        steps.append(_cylinder(first, parameters, "Step 1", "new"))
        cuts = source[first.end() :]
    else:
        raise UnsupportedScad(source)

    if cuts and not difference:
        raise UnsupportedScad(cuts)
    index = 1
    while cuts:
        if cylinder := _CYLINDER.match(cuts):
            steps.append(_cylinder(cylinder, parameters, f"Bore {index}", "cut"))
            cuts = cuts[cylinder.end() :]
        elif box := _BOX.match(cuts):
            steps.append(_box_cut(box, parameters, f"Slot {index}"))
            cuts = cuts[box.end() :]
        elif circle_helper and (array := _HOLE_ARRAY.match(cuts)):
            steps.extend(_hole_array(array, index))
            cuts = cuts[array.end() :]
        else:
            raise UnsupportedScad(cuts)
        index += 1
    return steps


def turning_commands(code: str) -> list[CadStep] | None:
    try:
        return _translate(code)
    except (ValueError, SyntaxError, OverflowError, KeyError, RecursionError):
        return None

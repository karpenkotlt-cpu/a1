"""Перенос валов из SCAD с модулями ступени, канавки и шпоночного паза."""

import math
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import count

from app.services.scad_commands import (
    MAX_POLYGON_SIDES,
    CadStep,
    UnsupportedScad,
    axial_profile_steps,
    clean_source,
    expression,
    has_polygonal_resolution,
    numeric_expression,
    read_parameters,
    step,
)

_IDENTIFIER = r"[a-zA-Z_]\w*"
_MODULE = re.compile(rf"\bmodule\s+({_IDENTIFIER})\s*\(")
_ECHO = re.compile(r'\becho\s*\((?:"(?:\\.|[^"\\])*"|[^";])*?\)\s*;')
_SWITCH = re.compile(rf"\b({_IDENTIFIER})\s*=\s*(true|false)\s*;\s*")
_ORIENTATION = re.compile(rf"rotate\(\[0,({_IDENTIFIER})\?90:0,0\]\)")
_IF = re.compile(rf"if\(({_IDENTIFIER})\)")
_ASSIGN = re.compile(rf"({_IDENTIFIER})=([^;{{}}]+);")
_STEPPED = re.compile(r"step_cylinder\(([^;{}]+)\);")
_GROOVE = re.compile(r"relief_groove\(([^;{}]+)\);")
_KEYWAY = re.compile(r"keyway_slot\(([^;{}]+)\);")
_SLOT_PATTERN = re.compile(
    rf"for\((?P<index>{_IDENTIFIER})=\[0:(?P<count>{_IDENTIFIER})-1\]\)"
    r"\{rotate\(\[0,0,(?P=index)\*\(360/(?P=count)\)\]\)"
    r"keyway_slot\((?P<slot>[^;{}]+)\);\}"
)
_TRIPLE = r"\[([^,\[\]]+),([^,\[\]]+),([^,\[\]]+)\]"
_RADIAL = re.compile(
    r"translate\(\[0,0,([^,\[\]]+)\]\)rotate\(\[([^,\[\]]+),0,0\]\)"
    r"translate\(\[0,0,([^,\[\]]+)\]\)cylinder\(([^;{}]+)\);"
)
_BOX = re.compile(rf"translate\({_TRIPLE}\)cube\({_TRIPLE}\);")
_BODY = "Shaft"

# Каждый модуль распознаётся по его геометрии. Совпадения имени недостаточно.
_MODULES = {
    "step_cylinder": """
        module step_cylinder(z_start, length, d, ch_left = 0, ch_right = 0) {
            translate([0, 0, z_start])
            union() {
                if (ch_left > 0) {
                    cylinder(h = ch_left, d1 = d - 2*ch_left, d2 = d);
                }
                translate([0, 0, ch_left - (ch_left > 0 ? eps : 0)])
                    cylinder(
                        h = length - ch_left - ch_right
                            + (ch_left > 0 ? eps : 0) + (ch_right > 0 ? eps : 0),
                        d = d
                    );
                if (ch_right > 0) {
                    translate([0, 0, length - ch_right])
                        cylinder(h = ch_right, d1 = d, d2 = d - 2*ch_right);
                }
            }
        }
    """,
    "keyway_slot": """
        module keyway_slot(z_start, z_end, r_shaft, width, depth, open_right = false) {
            r_slot = width / 2;
            x_pos = r_shaft - depth;
            actual_z_end = open_right ? (z_end + r_slot + 5) : z_end;
            if (actual_z_end - z_start > width) {
                hull() {
                    translate([x_pos, 0, z_start + r_slot])
                        rotate([0, 90, 0])
                        cylinder(h = depth + 10, r = r_slot);
                    translate([x_pos, 0, actual_z_end - r_slot])
                        rotate([0, 90, 0])
                        cylinder(h = depth + 10, r = r_slot);
                }
            }
        }
    """,
    "relief_groove": """
        module relief_groove(z_pos, d_shaft, width, depth) {
            translate([0, 0, z_pos])
            difference() {
                cylinder(h = width, d = d_shaft + 2);
                translate([0, 0, -eps])
                    cylinder(h = width + 2*eps, d = d_shaft - 2*depth);
            }
        }
    """,
}


def _compact(text: str) -> str:
    return "".join(text.split())


@dataclass
class _Parameters:
    dimensions: dict[str, str]
    switches: dict[str, bool]
    numbers: dict[str, float]
    units: dict[str, str] = field(default_factory=dict)

    def cad_expression(self, text: str, unit: str) -> str:
        expr = expression(text, self.dimensions)
        if expr not in self.dimensions:
            return expr
        if self.units.setdefault(expr, unit) != unit:
            raise UnsupportedScad(expr)
        return expr

    def steps(self) -> list[CadStep]:
        result = []
        for name, expr in self.dimensions.items():
            units = {"unit": self.units[name]} if name in self.units else {}
            result.append(step("parameters.add", name=name, expression=expr, **units))
        return result


def _parse_header(text: str) -> _Parameters:
    switches: dict[str, bool] = {}

    def read_switch(match: re.Match[str]) -> str:
        name, value = match.groups()
        if name in switches:
            raise UnsupportedScad(name)
        switches[name] = value == "true"
        return ""

    header = _SWITCH.sub(read_switch, _ECHO.sub("", text))
    dimensions, rest = read_parameters(header.strip())
    if rest or dimensions.keys() & switches.keys():
        raise UnsupportedScad(text)
    values: dict[str, float] = {}
    for name, expr in dimensions.items():
        values[name] = numeric_expression(expr, values)
    if values["eps"] < 0:
        raise UnsupportedScad("eps")
    return _Parameters(dimensions, switches, values)


def _block(text: str) -> tuple[str, str]:
    if not text.startswith("{"):
        raise UnsupportedScad(text)
    depth = 1
    for index, char in enumerate(text[1:], 1):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[1:index], text[index + 1 :]
    raise UnsupportedScad(text)


def _arguments(
    text: str,
    required: tuple[str, ...],
    *,
    resolve: Callable[[str], str] | None = None,
    **defaults: str,
) -> dict[str, str]:
    allowed = (*required, *defaults)
    assigned: dict[str, str] = {}
    named = False
    for index, argument in enumerate(text.split(",")):
        name, separator, value = argument.partition("=")
        if separator:
            named = True
        elif not named and index < len(allowed):
            name, value = allowed[index], name
        else:
            raise UnsupportedScad(text)
        if name not in allowed or name in assigned:
            raise UnsupportedScad(text)
        assigned[name] = resolve(value) if resolve else value
    if not assigned.keys() >= set(required):
        raise UnsupportedScad(text)
    return {**defaults, **assigned}


def _journal(
    index: int, args: dict[str, str], params: _Parameters, *, overlap: str = "eps"
) -> list[CadStep]:
    z, length, diameter, left, right = (
        expression(args[key], params.dimensions)
        for key in ("z_start", "length", "d", "ch_left", "ch_right")
    )
    left_cut = numeric_expression(left, params.numbers)
    right_cut = numeric_expression(right, params.numbers)
    if min(left_cut, right_cut) < 0:
        raise UnsupportedScad("chamfer")
    result: list[CadStep] = []

    def add(command: str, label: str, base: str, height: str, **sizes: str) -> None:
        operation: dict[str, object]
        if index == 1 and not result:
            operation = {"operation": "new", "body_name": _BODY}
        else:
            operation = {"operation": "join", "targets": [_BODY]}
        result.append(
            step(
                command,
                name=label,
                base=[0, 0, base],
                height=height,
                **operation,
                **sizes,
            )
        )

    base, height = z, length
    if left_cut > 0:
        add(
            "solid.cone",
            f"Left chamfer {index}",
            z,
            left,
            diameter=f"({diameter}) - 2*({left})",
            top_diameter=diameter,
        )
        base = f"({z}) + ({left}) - ({overlap})"
        height = f"({height}) - ({left}) + ({overlap})"
    if right_cut > 0:
        height = f"({height}) - ({right}) + ({overlap})"
    add("solid.cylinder", f"Journal {index}", base, height, diameter=diameter)
    if right_cut > 0:
        add(
            "solid.cone",
            f"Right chamfer {index}",
            f"({z}) + ({length}) - ({right})",
            right,
            diameter=diameter,
            top_diameter=f"({diameter}) - 2*({right})",
        )
    return result


def _groove(name: str, args: dict[str, str], params: _Parameters) -> list[CadStep]:
    z, diameter, width, depth = (
        expression(args[key], params.dimensions)
        for key in ("z_pos", "d_shaft", "width", "depth")
    )
    inner = f"({diameter}) / 2 - ({depth})"
    outer = f"({diameter}) / 2 + 1"
    end = f"({z}) + ({width})"
    return axial_profile_steps(
        f"{name} profile",
        [[inner, z], [outer, z], [outer, end], [inner, end]],
        name=name,
        operation="cut",
        targets=[_BODY],
    )


def _keyway(name: str, args: dict[str, str], params: _Parameters) -> list[CadStep]:
    start, end, radius, width, depth = (
        expression(args[key], params.dimensions)
        for key in ("z_start", "z_end", "r_shaft", "width", "depth")
    )
    opened = args["open_right"]
    open_right = (
        params.switches[opened] if opened not in {"true", "false"} else opened == "true"
    )
    r = f"({width}) / 2"
    first = f"({start}) + {r}"
    last = f"({end}) + 5" if open_right else f"({end}) - {r}"
    if numeric_expression(first, params.numbers) >= numeric_expression(
        last, params.numbers
    ):
        return []
    return _capsule_keyway(
        name,
        first,
        last,
        r,
        f"({depth}) + 10",
        origin=[f"({radius}) - ({depth})", 0, 0],
        x_dir=[0, 1, 0],
    )


def _capsule_keyway(
    name: str,
    first: str,
    last: str,
    r: str,
    distance: str,
    *,
    origin: list[int | str],
    x_dir: list[int],
) -> list[CadStep]:
    sketch = f"{name} profile"
    return [
        step(
            "sketch.create",
            name=sketch,
            plane={
                "origin": origin,
                "x_dir": x_dir,
                "y_dir": [0, 0, 1],
            },
        ),
        step("sketch.line", ids=["l1"], points=[[r, first], [r, last]], infer=False),
        step(
            "sketch.line",
            ids=["l2"],
            points=[[f"-({r})", last], [f"-({r})", first]],
            infer=False,
        ),
        step(
            "sketch.arc.three_point",
            start="l1.end",
            through=[0, f"({last}) + {r}"],
            end="l2.start",
        ),
        step(
            "sketch.arc.three_point",
            start="l2.end",
            through=[0, f"({first}) - {r}"],
            end="l1.start",
        ),
        step("sketch.finish"),
        step(
            "solid.extrude",
            name=name,
            sketch=sketch,
            distance=distance,
            operation="cut",
            targets=[_BODY],
        ),
    ]


def _cuts(
    source: str,
    params: _Parameters,
    modules: set[str],
    indexes: Iterator[int],
    locals_: dict[str, str] | None = None,
) -> list[CadStep]:
    local = dict(locals_ or {})
    result: list[CadStep] = []

    def inline(text: str) -> str:
        return re.sub(rf"\b{_IDENTIFIER}\b", lambda m: local.get(m[0], m[0]), text)

    while variable := _ASSIGN.match(source):
        name, raw = variable.groups()
        if name in local or name in params.dimensions or name in params.switches:
            raise UnsupportedScad(name)
        local[name] = f"({expression(inline(raw), params.dimensions)})"
        source = source[variable.end() :]

    while source:
        if condition := _IF.match(source):
            body, source = _block(source[condition.end() :])
            if params.switches[condition[1]]:
                result.extend(_cuts(body, params, modules, indexes, local))
            continue
        index = next(indexes)
        if "relief_groove" in modules and (match := _GROOVE.match(source)):
            args = _arguments(
                match[1], ("z_pos", "d_shaft", "width", "depth"), resolve=inline
            )
            result.extend(_groove(f"Groove {index}", args, params))
        elif "keyway_slot" in modules and (
            match := _SLOT_PATTERN.match(source) or _KEYWAY.match(source)
        ):
            raw = match.groupdict().get("slot") or match[1]
            name = f"Keyway {index}"
            args = _arguments(
                raw,
                ("z_start", "z_end", "r_shaft", "width", "depth"),
                resolve=inline,
                open_right="false",
            )
            keyway = _keyway(name, args, params)
            result.extend(keyway)
            if keyway and (count_name := match.groupdict().get("count")):
                copies = params.numbers[count_name]
                if not copies.is_integer() or not 1 <= copies <= 200:
                    raise UnsupportedScad(count_name)
                result.append(
                    step(
                        "solid.pattern.circular",
                        features=[name],
                        axis="Z",
                        count=params.cad_expression(count_name, ""),
                    )
                )
        elif match := _RADIAL.match(source):
            z, raw_angle, radial_offset = (
                inline(value) for value in match.groups()[:3]
            )
            z, radial_offset = (
                expression(value, params.dimensions) for value in (z, radial_offset)
            )
            angle = params.cad_expression(raw_angle, "deg")
            args = _arguments(match[4], ("h", "d"), resolve=inline)
            height, diameter = (
                expression(args[x], params.dimensions) for x in ("h", "d")
            )
            result.append(
                step(
                    "solid.cylinder",
                    name=f"Radial hole {index}",
                    operation="cut",
                    targets=[_BODY],
                    base=[
                        0,
                        f"-({radial_offset}) * sin({angle})",
                        f"({z}) + ({radial_offset}) * cos({angle})",
                    ],
                    axis=[0, f"-sin({angle})", f"cos({angle})"],
                    height=height,
                    diameter=diameter,
                )
            )
        elif match := _BOX.match(source):
            sizes = [
                expression(inline(value), params.dimensions) for value in match.groups()
            ]
            result.append(
                step(
                    "solid.box",
                    name=f"Section {index}",
                    corner=sizes[:3],
                    length=sizes[3],
                    width=sizes[4],
                    height=sizes[5],
                    operation="cut",
                    targets=[_BODY],
                )
            )
        else:
            raise UnsupportedScad(source)
        source = source[match.end() :]
    return result


def _translate(source: str, start: int) -> list[CadStep]:
    params = _parse_header(source[:start])
    body = _compact(source[start:])
    modules: set[str] = set()
    while body.startswith("module"):
        name = body[6 : body.index("(")]
        module = _compact(_MODULES[name])
        if name in modules or not body.startswith(module):
            raise UnsupportedScad(name)
        modules.add(name)
        body = body[len(module) :]
    if "step_cylinder" not in modules:
        raise UnsupportedScad
    orientation = _ORIENTATION.match(body)
    if orientation:
        body = body[orientation.end() :]

    if not body.startswith("difference(){"):
        raise UnsupportedScad(body)
    body, tail = _block(body[len("difference()") :])
    if tail or not body.startswith("union(){"):
        raise UnsupportedScad(body)
    journals, cuts = _block(body[len("union()") :])
    geometry: list[CadStep] = []
    index = 1
    while match := _STEPPED.match(journals):
        args = _arguments(
            match[1], ("z_start", "length", "d"), ch_left="0", ch_right="0"
        )
        geometry.extend(_journal(index, args, params))
        journals = journals[match.end() :]
        index += 1
    if journals or not geometry:
        raise UnsupportedScad

    geometry.extend(_cuts(cuts, params, modules, count(1)))
    parameters = params.steps()
    if orientation:
        flag = orientation[1]
        parameters.append(
            step(
                "parameters.add",
                name=flag,
                unit="",
                expression="1" if params.switches[flag] else "0",
            )
        )
        geometry.append(
            step(
                "solid.move",
                name="Shaft orientation",
                axis=[0, 1, 0],
                bodies=[_BODY],
                angle=f"{flag} * 90 deg",
            )
        )
    return parameters + geometry


def shaft_module_commands(code: str) -> list[CadStep] | None:
    source = clean_source(code)
    if not (start := _MODULE.search(source)):
        return None
    try:
        if has_polygonal_resolution(source):
            return None
        return _translate(source, start.start())
    except (ValueError, SyntaxError, ArithmeticError, KeyError, RecursionError):
        return None


# Геометрия шаблона червяка, включая сборку. Размеры и переключатели читаются
# независимо, как при переносе винтового колеса.
_WORM_GEOMETRY_SHA256 = (
    "252d3a46cc88cb22b4c2eb05bb1eb9faa2461da8f3aa5f4abff8f8f63c9476b6"
)
_WORM_JOURNALS = (
    ("l1_left", "d1_left", "ch_default", "0"),
    ("l2_neck", "d2_neck", "ch_default", "0"),
    ("l3_m24", "d3_m24", "ch_m24", "ch_m24"),
    ("l4_bearing", "d4_bearing", "ch_m24", "0"),
    ("l5_collar", "d5_collar", "ch_default", "ch_default"),
    ("l6_worm_neck", "d6_worm_neck", "0", "0"),
    ("l7_worm", "d7_worm", "ch_worm", "ch_worm"),
    ("l8_right_shoulder", "d8_right_shoulder", "0", "ch_default"),
    ("l9_right_bearing", "d9_right_bearing", "0", "0"),
    ("l10_m14", "d10_m14", "0", "ch_default"),
)
_WORM_MIN_LENGTHS = {
    "l2_neck": ("0.5", "l23_total - l3_m24"),
    "l8_right_shoulder": ("0.5", "l678_total - l6_worm_neck - l7_worm"),
    "l9_right_bearing": (
        "1.0",
        "total_length_target - "
        "(l1_left + l23_total + l4_bearing + l5_collar + l678_total + l10_m14)",
    ),
}
_WORM_INPUTS = {
    value for journal in _WORM_JOURNALS for value in journal if value != "0"
} - _WORM_MIN_LENGTHS.keys() | {
    "total_length_target",
    "l23_total",
    "l678_total",
    "worm_module",
    "worm_h",
    "worm_starts",
    "worm_alpha",
    "worm_slices",
    "grind_groove_w",
    "grind_groove_d",
    "groove_a_d",
    "groove_a_w",
    "kw1_width",
    "kw1_depth",
    "kw1_offset_right",
    "kw2_width",
    "kw2_depth",
}


def _worm_parameters(header: str) -> _Parameters:
    flags = {name: value == "true" for name, value in _SWITCH.findall(header)}
    if flags.keys() != {"rotate_horizontal", "cross_section", "show_worm_thread"}:
        raise UnsupportedScad("worm switches")
    dimensions: dict[str, str] = {}
    source = _compact(_ECHO.sub("", _SWITCH.sub("", header)))
    raw: dict[str, str] = {}
    while match := re.match(r"(\$?[a-zA-Z_]\w*)=([^;]+);", source):
        if match[1] in raw:
            raise UnsupportedScad(match[1])
        raw[match[1]] = match[2]
        source = source[match.end() :]

    derived = {
        name: f"max({minimum}, {formula})"
        for name, (minimum, formula) in _WORM_MIN_LENGTHS.items()
    }
    derived["z0"] = "0"
    for index, (length, *_) in enumerate(_WORM_JOURNALS, 1):
        derived[f"z{index}"] = f"z{index - 1} + {length}"
    if (
        source
        or raw.keys() != _WORM_INPUTS | derived.keys() | {"$fn"}
        or any(raw[name] != _compact(formula) for name, formula in derived.items())
    ):
        raise UnsupportedScad("worm dimensions")

    facets = numeric_expression(raw["$fn"], {})
    if not facets.is_integer() or facets <= MAX_POLYGON_SIDES:
        raise UnsupportedScad("$fn")

    numbers: dict[str, float] = {}
    units: dict[str, str] = {}
    for name in raw:
        if name in _WORM_INPUTS:
            dimensions[name] = expression(raw[name], {})
            numbers[name] = numeric_expression(raw[name], {})
            units[name] = {
                "worm_starts": "",
                "worm_slices": "",
                "worm_alpha": "deg",
            }.get(name, "mm")
    for name, (minimum, formula) in _WORM_MIN_LENGTHS.items():
        dimensions[name] = f"max({minimum} mm, {formula})"
        numbers[name] = max(float(minimum), numeric_expression(formula, numbers))
    for name, formula in derived.items():
        if name not in dimensions:
            numbers[name] = numeric_expression(formula, numbers)
            dimensions[name] = formula
            units[name] = "mm"
    return _Parameters(dimensions, flags, numbers, units)


def _worm_thread(params: _Parameters) -> list[CadStep]:
    starts = params.numbers["worm_starts"]
    module = params.numbers["worm_module"]
    length = params.numbers["l7_worm"]
    if (
        not starts.is_integer()
        or not 1 <= starts <= 4
        or (module <= 0 or not 0 < length <= 4 * math.pi * module * starts)
    ):
        raise UnsupportedScad("worm lead")

    body = "Worm thread"
    profile = "Worm tooth profile"
    axis = "Worm axis"
    outer = "d7_worm / 2"
    root = "d7_worm / 2 - worm_h"
    steps = [
        step(
            "solid.cylinder",
            base=[0, 0, "z6"],
            height="l7_worm",
            radius=root,
            body_name=body,
        ),
        step("sketch.create", plane="XY", offset="z6", name=profile),
        step(
            "sketch.line",
            closed=True,
            infer=False,
            points=[
                [f"{root} - 0.5 mm", "-worm_module * 0.95"],
                [f"{outer} + 0.5 mm", "-worm_module * 0.45"],
                [f"{outer} + 0.5 mm", "worm_module * 0.45"],
                [f"{root} - 0.5 mm", "worm_module * 0.95"],
            ],
        ),
    ]
    if starts > 1:
        steps.append(
            step(
                "sketch.pattern.circular",
                entities=["l1", "l2", "l3", "l4"],
                center=[0, 0],
                count="worm_starts",
            )
        )
    steps.extend(
        [
            step("sketch.finish"),
            step("sketch.create3d", name=axis),
            step("sketch.line3d", points=[[0, 0, "z6"], [0, 0, "z7"]]),
            step("sketch.finish"),
            step(
                "solid.sweep",
                sketch=profile,
                path_sketch=axis,
                path=["w1"],
                # В OpenSCAD знак twist противоположен повороту профиля в SolidCraft.
                twist="(360 deg) * l7_worm / (pi * worm_module * worm_starts)",
                name="Helical worm teeth",
                operation="join",
                targets=[body],
            ),
            step("browser.visibility", items=[profile, axis], visible=False),
        ]
    )
    outside = f"{outer} + worm_module + 1 mm"
    if params.numbers["ch_worm"] > 0:
        for side, inside_z, outside_z in (
            ("Left", "z6 + ch_worm", "z6 - 1 mm"),
            ("Right", "z7 - ch_worm", "z7 + 1 mm"),
        ):
            steps.extend(
                axial_profile_steps(
                    f"{side} worm chamfer profile",
                    [
                        [outer, inside_z],
                        [outside, inside_z],
                        [outside, outside_z],
                        [f"{outer} - ch_worm - 1 mm", outside_z],
                    ],
                    name=f"{side} worm chamfer",
                    operation="cut",
                    targets=[body],
                )
            )
    steps.extend(
        axial_profile_steps(
            "Worm tip profile",
            [
                [outer, "z6 - 1 mm"],
                [outside, "z6 - 1 mm"],
                [outside, "z7 + 1 mm"],
                [outer, "z7 + 1 mm"],
            ],
            name="Worm outside diameter",
            operation="cut",
            targets=[body],
        )
    )
    steps.append(step("solid.combine", target=_BODY, tools=[body], operation="join"))
    return steps


def worm_cad_commands(code: str) -> list[CadStep] | None:
    source = clean_source(code)
    if "module worm_gear_section" not in source or not (
        start := _MODULE.search(source)
    ):
        return None
    if (
        sha256(_compact(source[start.start() :]).encode()).hexdigest()
        != _WORM_GEOMETRY_SHA256
    ):
        return None
    try:
        params = _worm_parameters(source[: start.start()])
        steps = params.steps()
        for index, (length, diameter, left, right) in enumerate(_WORM_JOURNALS, 1):
            if length == "l7_worm" and params.switches["show_worm_thread"]:
                steps.extend(_worm_thread(params))
            else:
                steps.extend(
                    _journal(
                        index,
                        {
                            "z_start": f"z{index - 1}",
                            "length": length,
                            "d": diameter,
                            "ch_left": left,
                            "ch_right": right,
                        },
                        params,
                        overlap="0 mm",
                    )
                )
        for index, end, radius in (
            (1, "z1 - kw1_offset_right", "d1_left / 2"),
            (2, "z3", "d3_m24 / 2"),
        ):
            depth = f"kw{index}_depth"
            r = f"kw{index}_width / 2"
            keyway_start = "z0" if index == 1 else "z2"
            first = f"{keyway_start} - {r}"
            last = f"{end} - {r}"
            if numeric_expression(first, params.numbers) >= numeric_expression(
                last, params.numbers
            ):
                raise UnsupportedScad("worm keyway")
            steps.extend(
                _capsule_keyway(
                    f"Keyway {index}",
                    first,
                    last,
                    r,
                    f"{depth} + 2 mm",
                    origin=[0, f"{radius} - {depth}", 0],
                    x_dir=[-1, 0, 0],
                )
            )
        for index, (z, diameter, width, depth) in enumerate(
            (
                (
                    "z4 - grind_groove_w",
                    "d4_bearing",
                    "grind_groove_w",
                    "grind_groove_d",
                ),
                ("z8", "d9_right_bearing", "grind_groove_w", "grind_groove_d"),
                ("z9", "d10_m14", "groove_a_w", "(d10_m14 - groove_a_d) / 2"),
            ),
            1,
        ):
            if (
                min(
                    numeric_expression(value, params.numbers)
                    for value in (width, depth)
                )
                > 0
            ):
                steps.extend(
                    _groove(
                        f"Groove {index}",
                        {
                            "z_pos": z,
                            "d_shaft": diameter,
                            "width": width,
                            "depth": depth,
                        },
                        params,
                    )
                )
        steps.append(
            step(
                "parameters.add",
                name="rotate_horizontal",
                unit="",
                expression="1" if params.switches["rotate_horizontal"] else "0",
            )
        )
        steps.append(
            step(
                "solid.move",
                name="Shaft orientation",
                axis=[0, 1, 0],
                bodies=[_BODY],
                angle="rotate_horizontal * 90 deg",
            )
        )
        if params.switches["cross_section"]:
            steps.append(
                step(
                    "solid.box",
                    corner=[-10, -100, -100],
                    length="z10 + 20 mm",
                    width=100,
                    height=200,
                    name="Longitudinal section",
                    operation="cut",
                    targets=[_BODY],
                )
            )
        return steps
    except (ValueError, SyntaxError, ArithmeticError, KeyError, RecursionError):
        return None

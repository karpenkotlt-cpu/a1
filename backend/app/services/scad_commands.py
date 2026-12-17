"""Общие выражения и команды для параметрического переноса SCAD."""

import ast
import math
import operator
import re
from collections.abc import Callable, Collection, Mapping

CadStep = dict[str, object]

# Explicit low segment counts describe common regular polygon profiles in SCAD.
MAX_POLYGON_SIDES = 8
VECTOR3 = r"\[\s*([^,\[\]]+),\s*([^,\[\]]+),\s*([^,\[\]]+)\]"
NUMBER = r"(?:\d+(?:\.\d*)?|\.\d+)"
CIRCLE_HELPER = (
    "function circle_pos(count, i, radius) = "
    "[radius * cos(360 * i / count), radius * sin(360 * i / count)];"
)
GRID_HELPER = (
    "function grid_pos(count, i, span_a, span_b) = "
    "let (cols = ceil(sqrt(count)), rows = ceil(count / cols), "
    "col = i % cols, row = floor(i / cols)) "
    "[ cols == 1 ? 0 : (col - (cols - 1) / 2) * (span_a / cols), "
    "rows == 1 ? 0 : (row - (rows - 1) / 2) * (span_b / rows) ];"
)
_COMMENTS = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)
_ASSIGNMENT = re.compile(r"(\$?[a-zA-Z_]\w*)\s*=\s*([^;]+);\s*")
_FRAGMENTS = re.compile(r"\$fn\s*=\s*([^,;)]+)")
_OPERATORS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}


class UnsupportedScad(ValueError):
    pass


def clean_source(code: str) -> str:
    return " ".join(_COMMENTS.sub(" ", code).split())


def has_polygonal_resolution(source: str) -> bool:
    """Check explicit $fn values before using an analytic adapter."""
    return any(
        0 < float(value) < MAX_POLYGON_SIDES + 1 for value in _FRAGMENTS.findall(source)
    )


def expression(text: str, names: Collection[str]) -> str:
    expr = text.strip()
    syntax = ast.parse(expr, mode="eval")
    for node in ast.walk(syntax):
        if isinstance(node, ast.Name) and node.id in names:
            continue
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, (int, float))
            and not isinstance(node.value, bool)
            and math.isfinite(node.value)
        ):
            continue
        if isinstance(
            node,
            (
                ast.Expression,
                ast.BinOp,
                ast.UnaryOp,
                ast.Add,
                ast.Sub,
                ast.Mult,
                ast.Div,
                ast.UAdd,
                ast.USub,
                ast.Load,
            ),
        ):
            continue
        raise UnsupportedScad(expr)
    return expr


def _eval_node(node: ast.expr, values: Mapping[str, float]) -> float:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.Name):
        return values[node.id]
    if isinstance(node, ast.UnaryOp):
        value = _eval_node(node.operand, values)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BinOp):
        return _OPERATORS[type(node.op)](
            _eval_node(node.left, values), _eval_node(node.right, values)
        )
    raise UnsupportedScad


def numeric_expression(text: str, values: Mapping[str, float]) -> float:
    result = _eval_node(ast.parse(expression(text, values), mode="eval").body, values)
    if not math.isfinite(result):
        raise UnsupportedScad(text)
    return result


def step(command: str, **params: object) -> CadStep:
    return {"command": command, "params": params}


def axial_profile_steps(
    sketch: str, points: list[list[str]], **revolve: object
) -> list[CadStep]:
    return [
        step(
            "sketch.create",
            name=sketch,
            plane={"x_dir": [1, 0, 0], "y_dir": [0, 0, 1]},
        ),
        step("sketch.line", points=points, closed=True, infer=False),
        step("sketch.finish"),
        step("solid.revolve", sketch=sketch, axis="Z", **revolve),
    ]


def read_parameters(source: str) -> tuple[dict[str, str], str]:
    parameters: dict[str, str] = {}
    while assignment := _ASSIGNMENT.match(source):
        name, raw = assignment.groups()
        expr = expression(raw, parameters)
        if name not in {"$fn", "$fa", "$fs"}:
            if name.startswith("$") or name in parameters:
                raise UnsupportedScad(name)
            parameters[name] = expr
        source = source[assignment.end() :]
    return parameters, source


def parameter_steps(parameters: dict[str, str]) -> list[CadStep]:
    return [
        step("parameters.add", name=name, expression=expr)
        for name, expr in parameters.items()
    ]

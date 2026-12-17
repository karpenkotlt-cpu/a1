"""Expand OpenSCAD modules and retain the expressions used by their geometry."""

from __future__ import annotations

import json
import math
import operator
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import TypeAlias

from app.services.scad_commands import CadStep, UnsupportedScad, step
from app.services.scad_syntax import Argument, Expression, Statement, Token

_ARITHMETIC = {
    "+": operator.add,
    "-": operator.sub,
    "*": operator.mul,
    "/": operator.truediv,
    "%": math.fmod,
    "^": math.pow,
}
_COMPARISONS = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}
_MATH: dict[str, Callable[[float], float]] = {
    "abs": abs,
    "sqrt": math.sqrt,
    "floor": math.floor,
    "ceil": math.ceil,
    "sin": lambda x: math.sin(math.radians(x)),
    "cos": lambda x: math.cos(math.radians(x)),
    "tan": lambda x: math.tan(math.radians(x)),
}
_IDENTIFIER = re.compile(r"\b[A-Za-z_]\w*\b")
_SPECIAL = {"$fn", "$fa", "$fs"}


@dataclass(frozen=True, slots=True)
class Scalar:
    value: float
    formula: str = ""
    references: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not math.isfinite(self.value):
            raise ValueError("ожидалось конечное число.")
        if len(self.formula) > 16_000:
            raise ValueError("слишком длинное выражение для SolidCraft.")

    @property
    def text(self) -> str:
        return self.formula or format(self.value, ".16g")

    def calculate(self, operation: str, other: Scalar) -> Scalar:
        value = _ARITHMETIC[operation](self.value, other.value)
        references = self.references | other.references
        if not references:
            return Scalar(value)
        if not other.references and (
            (other.value == 0 and operation in {"+", "-"})
            or (other.value == 1 and operation in {"*", "/"})
        ):
            return self
        if not self.references and self.value == 0 and operation == "+":
            return other
        if operation == "*" and (
            (not self.references and self.value == 0)
            or (not other.references and other.value == 0)
        ):
            return Scalar(0.0)
        left = self.text
        if operation == "^" and not self.references and self.value < 0:
            left = f"({left})"
        return Scalar(value, f"({left} {operation} {other.text})", references)

    def __add__(self, other: Scalar) -> Scalar:
        return self.calculate("+", other)

    def __sub__(self, other: Scalar) -> Scalar:
        return self.calculate("-", other)

    def __mul__(self, other: Scalar) -> Scalar:
        return self.calculate("*", other)

    def __truediv__(self, other: Scalar) -> Scalar:
        return self.calculate("/", other)

    def __neg__(self) -> Scalar:
        if not self.references:
            return Scalar(-self.value)
        return Scalar(-self.value, f"(-{self.text})", self.references)

    def function(self, name: str) -> Scalar:
        value = float(_MATH[name](self.value))
        if not self.references:
            return Scalar(value)
        argument = (
            f"({self.text}) * 1 deg" if name in {"sin", "cos", "tan"} else self.text
        )
        return Scalar(value, f"{name}({argument})", self.references)


Value: TypeAlias = Scalar | bool | str | tuple["Value", ...] | None
Arguments: TypeAlias = tuple[tuple[str | None, Value], ...]


@dataclass(frozen=True, slots=True)
class Shape:
    token: Token
    arguments: Arguments = ()
    children: tuple[Shape, ...] = ()
    fragments: int = 0

    @property
    def kind(self) -> str:
        return self.token.text


@dataclass
class Parameters:
    definitions: dict[str, Scalar] = field(default_factory=dict)
    fixed: set[str] = field(default_factory=set)
    used: set[str] = field(default_factory=set)

    def fix(self, value: Value) -> None:
        if isinstance(value, tuple):
            for item in value:
                self.fix(item)
        if isinstance(value, Scalar):
            for name in value.references - self.fixed:
                self.fixed.add(name)
                self.fix(self.definitions[name])

    def _render(self, value: Scalar) -> str:
        def substitute(match: re.Match[str]) -> str:
            name = match[0]
            if name in self.fixed and name in value.references:
                return f"({self.definitions[name].value:.16g})"
            return name

        return _IDENTIFIER.sub(substitute, value.text)

    def field(self, value: Scalar, unit: str) -> float | str:
        editable = value.references - self.fixed
        if not editable:
            return value.value
        self.used.update(editable)
        expression = self._render(value)
        return f"({expression}) * 1 {unit}" if unit else expression

    def commands(self) -> list[CadStep]:
        used = self.used.copy()
        commands = []
        for name, value in reversed(self.definitions.items()):
            if name in used:
                used.update(value.references - self.fixed)
                commands.append(
                    step(
                        "parameters.add",
                        name=name,
                        expression=self._render(value),
                        unit="",
                    )
                )
        return commands[::-1]


def scalar(value: Value, token: Token) -> Scalar:
    if not isinstance(value, Scalar):
        raise token.error("ожидалось число.")
    return value


def vector(value: Value, token: Token) -> tuple[Value, ...]:
    if not isinstance(value, tuple):
        raise token.error("ожидался вектор.")
    return value


def bind(
    token: Token, arguments: Arguments, names: tuple[str, ...]
) -> dict[str, Value]:
    bound: dict[str, Value] = {}
    position = 0
    for name, value in arguments:
        if name is None:
            if position >= len(names):
                raise token.error(f"лишний аргумент «{token.text}».")
            name = names[position]
            position += 1
        if name not in names or name in bound:
            raise token.error(f"недопустимый аргумент «{name}» в «{token.text}».")
        bound[name] = value
    return bound


def _truth(value: Value) -> bool:
    return bool(value.value if isinstance(value, Scalar) else value)


@dataclass
class _Scope:
    parent: _Scope | None = None
    values: dict[str, Value] = field(default_factory=dict)
    definitions: dict[tuple[str, str], Statement] = field(default_factory=dict)

    def lookup(self, name: str) -> Value:
        if name in self.values:
            return self.values[name]
        return self.parent.lookup(name) if self.parent else None

    def definition(self, name: str, kind: str) -> tuple[_Scope, Statement] | None:
        if definition := self.definitions.get((name, kind)):
            return self, definition
        return self.parent.definition(name, kind) if self.parent else None


class _Evaluator:
    def __init__(self) -> None:
        self.parameters = Parameters()
        self.budget = 30_000

    def count(self, token: Token) -> None:
        self.budget -= 1
        if self.budget < 0:
            raise token.error("превышен лимит развёртки SCAD.")

    def arguments(self, arguments: tuple[Argument, ...], scope: _Scope) -> Arguments:
        return tuple((arg.name, self.expression(arg.value, scope)) for arg in arguments)

    def call_scope(
        self,
        token: Token,
        arguments: Arguments,
        caller: _Scope,
        defining: _Scope,
        definition: Statement,
    ) -> _Scope:
        names = tuple(parameter.token.text for parameter in definition.parameters)
        supplied = bind(token, arguments, names)
        scope = _Scope(defining, {name: caller.lookup(name) for name in _SPECIAL})
        for parameter in definition.parameters:
            name = parameter.token.text
            if name in supplied:
                scope.values[name] = supplied[name]
            elif parameter.default is not None:
                scope.values[name] = self.expression(parameter.default, scope)
            else:
                scope.values[name] = None
        return scope

    def let(
        self, token: Token, arguments: tuple[Argument, ...], parent: _Scope
    ) -> _Scope:
        scope = _Scope(parent)
        for arg in arguments:
            if arg.name is None:
                raise token.error("в let требуется имя переменной.")
            scope.values[arg.name] = self.expression(arg.value, scope)
        return scope

    def constant(self, expr: Expression, scope: _Scope) -> Value:
        value = self.expression(expr, scope)
        self.parameters.fix(value)
        return value

    def compare(self, token: Token, left: Value, right: Value) -> bool:
        self.parameters.fix(left)
        self.parameters.fix(right)
        if token.text in _COMPARISONS:
            return bool(
                _COMPARISONS[token.text](
                    scalar(left, token).value, scalar(right, token).value
                )
            )
        a = left.value if isinstance(left, Scalar) else left
        b = right.value if isinstance(right, Scalar) else right
        equal = type(a) is type(b) and a == b
        return equal if token.text == "==" else not equal

    def number_call(self, token: Token, arguments: Arguments, scope: _Scope) -> Value:
        if found := scope.definition(token.text, "function"):
            defining, definition = found
            assert definition.expression is not None
            return self.expression(
                definition.expression,
                self.call_scope(token, arguments, scope, defining, definition),
            )
        if token.text in _MATH and len(arguments) == 1 and arguments[0][0] is None:
            return scalar(arguments[0][1], token).function(token.text)
        if token.text == "pow":
            if len(arguments) != 2:
                raise token.error("pow требует два числовых аргумента.")
            # OpenSCAD uses argument order for this builtin, even with labels.
            base, exponent = (scalar(value, token) for _, value in arguments)
            return base.calculate("^", exponent)
        if token.text in {"min", "max"}:
            values = tuple(value for _, value in arguments)
            if len(values) == 1 and isinstance(values[0], tuple):
                values = values[0]
            if not values:
                raise token.error(f"{token.text} требует хотя бы одно число.")
            numbers = [scalar(value, token) for value in values]
            select = min if token.text == "min" else max
            result = select(number.value for number in numbers)
            references = frozenset(
                ref for number in numbers for ref in number.references
            )
            if not references:
                return Scalar(result)
            operands = ", ".join(number.text for number in numbers)
            return Scalar(result, f"{token.text}({operands})", references)
        if token.text == "len" and len(arguments) == 1 and arguments[0][0] is None:
            value = arguments[0][1]
            if isinstance(value, (tuple, str)):
                return Scalar(float(len(value)))
        raise token.error(f"функция «{token.text}» пока не поддерживается.")

    def expression(self, expr: Expression, scope: _Scope) -> Value:
        token = expr.token
        self.count(token)
        try:
            return self._expression(expr, scope)
        except UnsupportedScad:
            raise
        except (ArithmeticError, ValueError) as exc:
            raise token.error(f"ошибка в выражении «{token.text}» ({exc}).") from exc

    def _expression(self, expr: Expression, scope: _Scope) -> Value:
        token, operands = expr.token, expr.operands
        match expr.kind:
            case "number":
                return Scalar(float(token.text))
            case "string":
                return str(json.loads(token.text))
            case "name":
                if token.text in {"true", "false", "undef"}:
                    return {"true": True, "false": False, "undef": None}[token.text]
                if token.text == "PI":
                    return Scalar(math.pi)
                return scope.lookup(token.text)
            case "array":
                return tuple(
                    value
                    for item in operands
                    for value in self.list_values(item, scope)
                )
            case "range":
                values = [
                    scalar(self.constant(item, scope), token).value for item in operands
                ]
                start, end = values[0], values[-1]
                stride = values[1] if len(values) == 3 else 1.0
                if stride == 0:
                    raise token.error("шаг диапазона не может быть нулём.")
                count = max(0, math.floor((end - start) / stride + 1e-10) + 1)
                if count > 2_000:
                    raise token.error("диапазон содержит больше 2000 элементов.")
                return tuple(Scalar(start + i * stride) for i in range(count))
            case "index":
                items = vector(self.expression(operands[0], scope), token)
                index = scalar(self.constant(operands[1], scope), token).value
                if float(index).is_integer() and 0 <= index < len(items):
                    return items[int(index)]
                raise token.error("индекс вне вектора.")
            case "unary":
                value = self.expression(operands[0], scope)
                if token.text == "!":
                    self.parameters.fix(value)
                    return not _truth(value)
                number = scalar(value, token)
                return -number if token.text == "-" else number
            case "binary":
                left = self.expression(operands[0], scope)
                if token.text in {"&&", "||"}:
                    self.parameters.fix(left)
                    if _truth(left) == (token.text == "||"):
                        return _truth(left)
                    return _truth(self.constant(operands[1], scope))
                right = self.expression(operands[1], scope)
                if token.text in _ARITHMETIC:
                    return scalar(left, token).calculate(
                        token.text, scalar(right, token)
                    )
                return self.compare(token, left, right)
            case "conditional":
                branch = 1 if _truth(self.constant(operands[0], scope)) else 2
                return self.expression(operands[branch], scope)
            case "let":
                return self.expression(
                    operands[0], self.let(token, expr.arguments, scope)
                )
            case "call":
                return self.number_call(
                    token, self.arguments(expr.arguments, scope), scope
                )
        raise token.error("выражение пока не поддерживается.")

    def list_values(self, expr: Expression, scope: _Scope) -> Iterator[Value]:
        token, operands = expr.token, expr.operands
        match expr.kind:
            case "list_for":
                for local in self.for_scopes(token, expr.arguments, scope):
                    yield from self.list_values(operands[0], local)
            case "list_if":
                self.count(token)
                branch = 1 if _truth(self.constant(operands[0], scope)) else 2
                if branch < len(operands):
                    yield from self.list_values(operands[branch], scope)
            case "let":
                self.count(token)
                local = self.let(token, expr.arguments, scope)
                yield from self.list_values(operands[0], local)
            case _:
                yield self.expression(expr, scope)

    def block(
        self, statements: tuple[Statement, ...], scope: _Scope, *, root: bool = False
    ) -> tuple[Shape, ...]:
        assignments: dict[str, Statement] = {}
        for statement in statements:
            name = statement.token.text
            if statement.kind in {"function", "module"}:
                scope.definitions[(name, statement.kind)] = statement
            if statement.kind == "assignment":
                assignments[name] = statement
        for name, assignment in assignments.items():
            assert assignment.expression is not None
            value = self.expression(assignment.expression, scope)
            if root and isinstance(value, Scalar) and not name.startswith("$"):
                self.parameters.definitions[name] = value
                value = Scalar(value.value, name, frozenset({name}))
            scope.values[name] = value
        return tuple(
            shape for stmt in statements if (shape := self.statement(stmt, scope))
        )

    def for_scopes(
        self,
        token: Token,
        arguments: tuple[Argument, ...],
        scope: _Scope,
        index: int = 0,
    ) -> Iterator[_Scope]:
        if index == len(arguments):
            self.count(token)
            yield scope
            return
        arg = arguments[index]
        if not arg.name:
            raise token.error("в for требуется имя переменной.")
        for value in vector(self.expression(arg.value, scope), token):
            yield from self.for_scopes(
                token, arguments, _Scope(scope, {arg.name: value}), index + 1
            )

    def group(self, token: Token, children: tuple[Shape, ...]) -> Shape | None:
        if not children:
            return None
        op = Token(token.kind, "union", token.line, token.column)
        return Shape(op, children=children)

    def statement(self, stmt: Statement, scope: _Scope) -> Shape | None:
        token = stmt.token
        self.count(token)
        if stmt.kind in {"empty", "assignment", "function", "module"}:
            return None
        if stmt.kind == "block":
            return self.group(token, self.block(stmt.children, _Scope(scope)))
        if stmt.kind == "if":
            assert stmt.expression is not None
            selected = (
                stmt.children
                if _truth(self.constant(stmt.expression, scope))
                else stmt.otherwise
            )
            return self.group(token, self.block(selected, _Scope(scope)))
        if token.text == "for":
            children = tuple(
                child
                for local in self.for_scopes(token, stmt.arguments, scope)
                for child in self.block(stmt.children, _Scope(local))
            )
            return self.group(token, children)
        if token.text == "let":
            return self.group(
                token, self.block(stmt.children, self.let(token, stmt.arguments, scope))
            )
        if token.text in {"echo", "color", "render"}:
            return self.group(token, self.block(stmt.children, _Scope(scope)))
        arguments = self.arguments(stmt.arguments, scope)
        if found := scope.definition(token.text, "module"):
            if stmt.children:
                raise token.error(
                    "передача дочерней геометрии в module пока не поддерживается."
                )
            defining, definition = found
            local = self.call_scope(token, arguments, scope, defining, definition)
            return self.group(token, self.block(definition.children, local))
        fn = next(
            (value for name, value in arguments if name == "$fn"), scope.lookup("$fn")
        )
        fragments = (
            max(3, int(fn.value)) if isinstance(fn, Scalar) and fn.value > 0 else 0
        )
        if isinstance(fn, Scalar):
            self.parameters.fix(fn)
        return Shape(
            token,
            tuple((name, value) for name, value in arguments if name not in _SPECIAL),
            self.block(stmt.children, _Scope(scope)),
            fragments,
        )


def evaluate(statements: tuple[Statement, ...]) -> tuple[tuple[Shape, ...], Parameters]:
    evaluator = _Evaluator()
    shapes = evaluator.block(statements, _Scope(), root=True)
    return shapes, evaluator.parameters

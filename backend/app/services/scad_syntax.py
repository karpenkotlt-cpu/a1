"""Parser for the OpenSCAD source accepted by the native CAD importer."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from app.services.scad_commands import UnsupportedScad

_TOKEN = re.compile(
    r"(?P<space>\s+|//[^\n]*|/\*.*?\*/)"
    r"|(?P<number>(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)"
    r'|(?P<string>"(?:[^"\\]|\\.)*")'
    r"|(?P<name>\$?[A-Za-z_]\w*)"
    r"|(?P<symbol>\|\||&&|==|!=|<=|>=|.)",
    re.DOTALL,
)
_PRECEDENCE = {
    "||": 1,
    "&&": 2,
    "==": 3,
    "!=": 3,
    "<": 4,
    "<=": 4,
    ">": 4,
    ">=": 4,
    "+": 5,
    "-": 5,
    "*": 6,
    "/": 6,
    "%": 6,
    "^": 7,
}


@dataclass(frozen=True, slots=True)
class Token:
    kind: str
    text: str
    line: int
    column: int

    def error(self, message: str) -> UnsupportedScad:
        return UnsupportedScad(f"SCAD {self.line}:{self.column} — {message}")


def _tokens(source: str) -> Iterator[Token]:
    line, column = 1, 1
    for match in _TOKEN.finditer(source.removeprefix("\ufeff")):
        kind, text = match.lastgroup, match[0]
        if kind is not None and kind != "space":
            yield Token(kind, text, line, column)
        lines = text.count("\n")
        line += lines
        column = len(text) - text.rfind("\n") if lines else column + len(text)
    yield Token("end", "", line, column)


@dataclass(frozen=True, slots=True)
class Expression:
    token: Token
    kind: str
    operands: tuple[Expression, ...] = ()
    arguments: tuple[Argument, ...] = ()


@dataclass(frozen=True, slots=True)
class Argument:
    name: str | None
    value: Expression


@dataclass(frozen=True, slots=True)
class Parameter:
    token: Token
    default: Expression | None


@dataclass(frozen=True, slots=True)
class Statement:
    token: Token
    kind: str
    children: tuple[Statement, ...] = ()
    arguments: tuple[Argument, ...] = ()
    parameters: tuple[Parameter, ...] = ()
    expression: Expression | None = None
    otherwise: tuple[Statement, ...] = ()


class _Parser:
    def __init__(self, source: str) -> None:
        self.tokens = iter(_tokens(source))
        self.token = next(self.tokens)
        self.following = next(self.tokens, self.token)

    def take(self) -> Token:
        previous = self.token
        self.token, self.following = self.following, next(self.tokens, self.following)
        return previous

    def accept(self, text: str) -> Token | None:
        return self.take() if self.token.text == text else None

    def expect(self, text: str) -> Token:
        if token := self.accept(text):
            return token
        raise self.token.error(f"ожидалось «{text}».")

    def name(self) -> Token:
        if self.token.kind == "name":
            return self.take()
        raise self.token.error("ожидалось имя.")

    def arguments(self) -> tuple[Argument, ...]:
        self.expect("(")
        result: list[Argument] = []
        while self.token.text != ")":
            name = None
            if self.token.kind == "name" and self.following.text == "=":
                name = self.take().text
                self.take()
            result.append(Argument(name, self.expression()))
            if not self.accept(","):
                break
        self.expect(")")
        return tuple(result)

    def parameters(self) -> tuple[Parameter, ...]:
        self.expect("(")
        result: list[Parameter] = []
        while self.token.text != ")":
            token = self.name()
            default = self.expression() if self.accept("=") else None
            result.append(Parameter(token, default))
            if not self.accept(","):
                break
        self.expect(")")
        return tuple(result)

    def array(self, token: Token) -> Expression:
        if self.accept("]"):
            return Expression(token, "array")
        parts = [self.list_element()]
        if self.accept(":"):
            parts.append(self.expression())
            if self.accept(":"):
                parts.append(self.expression())
            self.expect("]")
            return Expression(token, "range", tuple(parts))
        while self.accept(",") and self.token.text != "]":
            parts.append(self.list_element())
        self.expect("]")
        return Expression(token, "array", tuple(parts))

    def list_element(self) -> Expression:
        token = self.token
        if token.text in {"for", "let"} and self.following.text == "(":
            self.take()
            arguments = self.arguments()
            kind = "list_for" if token.text == "for" else "let"
            return Expression(token, kind, (self.list_element(),), arguments)
        if self.accept("if"):
            self.expect("(")
            condition = self.expression()
            self.expect(")")
            branches: tuple[Expression, ...] = (condition, self.list_element())
            if self.accept("else"):
                branches = (*branches, self.list_element())
            return Expression(token, "list_if", branches)
        return self.expression()

    def atom(self) -> Expression:
        token = self.take()
        if token.kind in {"number", "string"}:
            return Expression(token, token.kind)
        if token.text in {"-", "+", "!"}:
            return Expression(token, "unary", (self.expression(7),))
        if token.text == "(":
            result = self.expression()
            self.expect(")")
            return result
        if token.text == "[":
            return self.array(token)
        if token.kind == "name":
            if self.token.text != "(":
                return Expression(token, "name")
            arguments = self.arguments()
            if token.text == "let":
                return Expression(token, "let", (self.expression(),), arguments)
            return Expression(token, "call", arguments=arguments)
        raise token.error("ожидалось выражение.")

    def expression(self, minimum: int = 0) -> Expression:
        result = self.atom()
        while True:
            token = self.token
            if self.accept("["):
                result = Expression(token, "index", (result, self.expression()))
                self.expect("]")
                continue
            precedence = _PRECEDENCE.get(token.text, -1)
            if precedence < minimum:
                break
            self.take()
            right = self.expression(precedence if token.text == "^" else precedence + 1)
            result = Expression(token, "binary", (result, right))
        if minimum == 0 and (question := self.accept("?")):
            yes = self.expression()
            self.expect(":")
            return Expression(question, "conditional", (result, yes, self.expression()))
        return result

    def block(self, end: str) -> tuple[Statement, ...]:
        statements = []
        while self.token.text != end:
            if self.token.kind == "end":
                raise self.token.error(f"ожидалось «{end}».")
            statements.append(self.statement())
        self.take()
        return tuple(statements)

    def children(self) -> tuple[Statement, ...]:
        if self.accept("{"):
            return self.block("}")
        return (self.statement(),)

    def statement(self) -> Statement:
        token = self.token
        if self.accept(";"):
            return Statement(token, "empty")
        if self.accept("{"):
            return Statement(token, "block", self.block("}"))
        if self.accept("#"):
            return self.statement()
        if token.text in {"*", "%"}:
            self.take()
            self.statement()
            return Statement(token, "empty")
        if self.accept("!"):
            raise token.error("выбор корня через «!» пока не поддерживается.")
        name = self.name()
        if name.text in {"module", "function"}:
            token = self.name()
            parameters = self.parameters()
            if name.text == "module":
                return Statement(
                    token, "module", self.children(), parameters=parameters
                )
            self.expect("=")
            result = self.expression()
            self.expect(";")
            return Statement(
                token, "function", parameters=parameters, expression=result
            )
        if self.accept("="):
            result = self.expression()
            self.expect(";")
            return Statement(name, "assignment", expression=result)
        if name.text == "if":
            self.expect("(")
            condition = self.expression()
            self.expect(")")
            children = self.children()
            otherwise = self.children() if self.accept("else") else ()
            return Statement(
                name, "if", children, expression=condition, otherwise=otherwise
            )
        if self.token.text != "(":
            raise name.error(f"конструкция «{name.text}» пока не поддерживается.")
        arguments = self.arguments()
        children = () if self.accept(";") else self.children()
        return Statement(name, "call", children, arguments)


def parse(source: str) -> tuple[Statement, ...]:
    return _Parser(source).block("")

"""Whitelist-валидация primitive-кода CSG-фичи (антиинъекция SCAD-скрипта).

Допустимы ТОЛЬКО два примитива с числовыми литералами:
- ``cylinder(h=30, d=8.5)`` / ``cylinder(h=10, d1=8, d2=12)`` / ``cylinder(h=5, r=3)``
- ``cube([40, 12, 5])``

Размещение (translate/rotate) и массивы задаются отдельными полями DTO,
``$fn`` проставляет конвейер — всё остальное отвергается по построению
(полное.match строки, никаких частичных совпадений).
"""

import re

MAX_PRIMITIVE_LENGTH = 500

_NUM = r"\d+(?:\.\d+)?"
_CYL_ARG = rf"(?:d1|d2|h|d|r)\s*=\s*{_NUM}"
# \Z вместо $: $ матчится и перед финальным \n — якорим строго конец строки
_CYLINDER = re.compile(rf"cylinder\s*\(\s*{_CYL_ARG}(?:\s*,\s*{_CYL_ARG})*\s*\)\Z")
_CUBE = re.compile(rf"cube\s*\(\s*\[\s*{_NUM}\s*,\s*{_NUM}\s*,\s*{_NUM}\s*\]\s*\)\Z")
_CYL_HEIGHT = re.compile(r"[(,\s]h\s*=")
_CYL_HEIGHT_VALUE = re.compile(rf"[(,\s]h\s*=\s*({_NUM})")


class PrimitiveValidationError(ValueError):
    """primitive не прошёл whitelist (потенциальная инъекция в SCAD-скрипт)."""


def cylinder_height_mm(code: str) -> float | None:
    if not code.startswith("cylinder"):
        return None
    return max(map(float, _CYL_HEIGHT_VALUE.findall(code)), default=None)


def validate_primitive(code: str) -> str:
    """Возвращает нормализованный primitive (без ``;``) или бросает ошибку."""
    text = code.strip()
    while text.endswith(";"):
        text = text[:-1].strip()
    if not text:
        raise PrimitiveValidationError("primitive пуст")
    if len(code) > MAX_PRIMITIVE_LENGTH:
        raise PrimitiveValidationError(
            f"primitive длиннее {MAX_PRIMITIVE_LENGTH} символов"
        )
    matched = _CYLINDER.fullmatch(text) or _CUBE.fullmatch(text)
    if matched is None:
        raise PrimitiveValidationError(
            "primitive должен быть cylinder(h=, d=/r=/d1=/d2=) или cube([L,W,H]) "
            "с числовыми аргументами; translate/rotate/import и прочее запрещено — "
            "размещение задаётся полями translate_xyz/rotate_xyz"
        )
    if text.startswith("cylinder") and _CYL_HEIGHT.search(text) is None:
        raise PrimitiveValidationError(
            "cylinder требует высоту h= (без неё вырез вырожден)"
        )
    return text

"""Сокращение STEP, созданного SolidCraft из сетки с плоскими гранями."""

import re
from pathlib import Path

_ENTITY = re.compile(r"#(\d+)=(.*);")
_REFERENCE = re.compile(r"'(?:[^']|'')*'|#(\d+)")
_SURFACE_CURVE = re.compile(r"SURFACE_CURVE\('',#(\d+),")
_ADVANCED_FACE = re.compile(r"ADVANCED_FACE\(.*,#(\d+),\.[TF]\.\)")


def _references(value: str) -> list[str]:
    return [tag for tag in _REFERENCE.findall(value) if tag]


def compact_planar_step(path: Path) -> bool:
    """Оставляет пространственные прямые рёбер и общую топологию граней.

    SolidCraft записывает для рёбер также кривые в координатах поверхности.
    Для прямых рёбер плоских граней их можно восстановить из 3D-геометрии.
    Обрабатываем только однострочные сущности STEP из этого экспортёра.
    """
    document = path.read_text(encoding="ascii")
    header, data_marker, contents = document.partition("\nDATA;\n")
    data, end_marker, footer = contents.partition("\nENDSEC;\n")
    if not data_marker or not end_marker:
        return False

    entities: dict[str, str] = {}
    for line in data.splitlines():
        entity = _ENTITY.fullmatch(line)
        if entity is None:
            return False
        entities[entity[1]] = entity[2]

    replacements: dict[str, str] = {}
    for tag, value in entities.items():
        if value.startswith("ADVANCED_FACE("):
            face = _ADVANCED_FACE.fullmatch(value)
            if face is None or not entities.get(face[1], "").startswith("PLANE("):
                return False
        if (surface_curve := _SURFACE_CURVE.match(value)) and entities.get(
            surface_curve[1], ""
        ).startswith("LINE("):
            replacements[tag] = surface_curve[1]

    redirected: set[str] = set()

    def use_spatial_curve(match: re.Match[str]) -> str:
        tag = match[1]
        if tag in replacements:
            redirected.add(tag)
            return f"#{replacements[tag]}"
        return match[0]

    for tag, value in entities.items():
        if value.startswith("EDGE_CURVE("):
            entities[tag] = _REFERENCE.sub(use_spatial_curve, value)
    if not redirected:
        return False

    # Исключаем только сущности, которые стали недостижимыми после замены.
    removable: set[str] = set()
    pending = list(redirected)
    while pending:
        tag = pending.pop()
        if tag not in removable:
            removable.add(tag)
            pending.extend(_references(entities[tag]))

    keep: set[str] = set()
    pending = [tag for tag in entities if tag not in removable]
    while pending:
        tag = pending.pop()
        if tag not in keep:
            keep.add(tag)
            pending.extend(_references(entities[tag]))

    with path.open("w", encoding="ascii", newline="\n") as output:
        output.write(header + data_marker)
        for tag, value in entities.items():
            if tag in keep:
                output.write(f"#{tag}={value};\n")
        output.write(end_marker.removeprefix("\n") + footer)
    return True

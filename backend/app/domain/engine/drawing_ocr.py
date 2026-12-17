import csv
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from io import StringIO

from pydantic import ValidationError

from app.domain.dto.drawing import (
    MAX_DRAWING_ZONES,
    DrawingBoxDTO,
    DrawingOcrSourceDTO,
    DrawingRecognitionDTO,
    DrawingRequirementDTO,
)

_NUMBER = r"\d{1,6}(?:[.,]\d{1,4})?"
_SIGNED = rf"[+−-]\s*{_NUMBER}"
_BOUND = rf"(?:{_SIGNED}|0(?:[.,]0{{1,4}})?)"
_TOLERANCE = (
    rf"\s*(?:(?:±|\+\s*/\s*[-−])\s*(?P<symmetric>{_NUMBER})"
    rf"|(?P<first>{_BOUND})\s*/\s*(?P<second>{_BOUND})"
    rf"|(?P<single>{_SIGNED}))"
)
_SIZE = re.compile(
    rf"(?<![\w.,+−-])(?:(?P<mark>[Ø⌀∅Φ@])\s*)?"
    rf"(?P<nominal>{_NUMBER})(?:{_TOLERANCE})?(?:\s*(?P<unit>mm|мм))?"
    rf"(?![\w.,])",
    re.IGNORECASE,
)
_RA = re.compile(
    rf"(?<!\w)[RР][aа]\s*[:=]?\s*(?P<value>{_NUMBER})(?![\w.,])", re.IGNORECASE
)
_HARDNESS_VALUE = rf"{_NUMBER}(?:\s*(?:[-−–—]|…|\.\.\.)\s*{_NUMBER})?"
_SCALE = r"(?:HRC|HBW?|HV)"
_HARDNESS = re.compile(
    rf"(?<![\w.,])(?:{_SCALE}\s*[:=]?\s*{_HARDNESS_VALUE}"
    rf"|{_HARDNESS_VALUE}\s*{_SCALE})(?![\w.,])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _Word:
    text: str
    left: int
    top: int
    right: int
    bottom: int


def _decimal(value: str) -> Decimal:
    return Decimal("".join(value.split()).replace(",", ".").replace("−", "-"))


def _size_fields(match: re.Match[str]) -> dict[str, str | Decimal | None]:
    nominal = match["nominal"]
    mark = match["mark"]
    title = "Диаметр" if mark and mark != "@" else "Размер"
    lower = upper = None
    if symmetric := match["symmetric"]:
        upper = _decimal(symmetric)
        lower = -upper
    elif match["first"] is not None:
        lower, upper = sorted((_decimal(match["first"]), _decimal(match["second"])))
    elif single := match["single"]:
        value = _decimal(single)
        if single.startswith("+"):
            upper = value
        else:
            lower = value
    return {
        "zone": f"{title} {nominal}",
        "nominal_mm": _decimal(nominal),
        "lower_deviation_mm": lower,
        "upper_deviation_mm": upper,
    }


def _matches(
    text: str,
) -> list[tuple[re.Match[str], dict[str, str | Decimal | None]]]:
    matches: list[tuple[re.Match[str], dict[str, str | Decimal | None]]] = []
    for match in _RA.finditer(text):
        matches.append(
            (match, {"zone": "Шероховатость", "roughness_ra": _decimal(match["value"])})
        )
    for match in _HARDNESS.finditer(text):
        matches.append((match, {"zone": "Твёрдость", "hardness": match[0]}))
    for match in _SIZE.finditer(text):
        has_dimension = any(
            match[key] is not None
            for key in ("mark", "unit", "symmetric", "first", "single")
        )
        if has_dimension or match[0] == text:
            matches.append((match, _size_fields(match)))
    return sorted(matches, key=lambda item: item[0].start())


def _line_zones(
    words: list[_Word], width: int, height: int
) -> list[DrawingRequirementDTO]:
    text = " ".join(word.text for word in words)
    spans: list[tuple[int, int, _Word]] = []
    position = 0
    for word in words:
        end = position + len(word.text)
        spans.append((position, end, word))
        position = end + 1

    zones = []
    last_end = 0
    for match, fields in _matches(text):
        if match.start() < last_end:
            continue
        matched_words = [
            word
            for start, end, word in spans
            if start < match.end() and match.start() < end
        ]
        box = DrawingBoxDTO(
            left=min(word.left for word in matched_words) / width,
            top=min(word.top for word in matched_words) / height,
            right=max(word.right for word in matched_words) / width,
            bottom=max(word.bottom for word in matched_words) / height,
        )
        try:
            source = DrawingOcrSourceDTO(text=match[0], box=box)
            zones.append(
                DrawingRequirementDTO.model_validate({**fields, "source": source})
            )
        except ValidationError:
            continue
        last_end = match.end()
    return zones


def read_drawing_annotations(
    tsv: str, width: int, height: int
) -> DrawingRecognitionDTO:
    lines: dict[tuple[str, ...], list[_Word]] = defaultdict(list)
    rows = csv.DictReader(StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE)
    for row in rows:
        if row.get("level") != "5" or not (text := (row.get("text") or "").strip()):
            continue
        left = int(row["left"])
        top = int(row["top"])
        right = min(width, left + int(row["width"]))
        bottom = min(height, top + int(row["height"]))
        left = max(0, left)
        top = max(0, top)
        if right > left and bottom > top:
            group = tuple(
                row[key] for key in ("page_num", "block_num", "par_num", "line_num")
            )
            lines[group].append(_Word(text, left, top, right, bottom))

    zones: list[DrawingRequirementDTO] = []
    for words in lines.values():
        zones.extend(_line_zones(words, width, height))
        if len(zones) >= MAX_DRAWING_ZONES:
            break
    return DrawingRecognitionDTO(zones=zones[:MAX_DRAWING_ZONES])

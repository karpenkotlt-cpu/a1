"""Формы паспортов оборудования ADEM — ``OborPasport*.ini`` (кодировка CP866).

Форма описывает поля карточки станка: подпись, ключ переменной алгоритма,
тип элемента, ссылку на справочник, значение или единицу по умолчанию и
подсказку. Формы нормализуются при сборке пакета и читаются из ``normalized``
на машине без установленного ADEM.
"""

import csv
import gzip
import json
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app.adem90.common import sha256_file, slug
from app.adem90.normalize import NormalizedEntry

SCHEMA = "adem90.form/1"
FORMS_DIR = "GMD/INI/INI_REREZ"
FORM_ENCODING = "cp866"
KIND_TITLES: dict[str, str] = {
    "turning": "Токарные станки",
    "milling": "Фрезерные станки",
    "drilling": "Сверлильные станки",
    "grinding": "Шлифовальные станки",
    "blank": "Заготовка из сортового проката",
}
FORM_FILES: dict[str, tuple[str, ...]] = {
    "turning": ("OborPasportTok.ini",),
    "milling": ("OborPasportFREZ.ini",),
    "drilling": ("OborPasportDril.ini",),
    "grinding": tuple(f"OborPasportShlif{number}.ini" for number in range(1, 14)),
}
# Формы вне папки паспортов: сценарий заготовки из сортового проката
# (Service_zagatovka.ini, входы 00000341–00000343).
EXTRA_FORMS: dict[str, tuple[str, str]] = {
    "blank": ("GMD/INI/Service", "Service_zagatovka.ini"),
}
SERVICE_KEYS = frozenset({"_cont_op", "_param", "_objID"})


@dataclass(frozen=True)
class FormField:
    label: str
    default: str | None
    control: str
    key: str
    reference: int | None
    hint: str | None


@dataclass(frozen=True)
class PassportForm:
    kind: str
    title: str
    source: str
    fields: tuple[FormField, ...]


def _rows(text: str) -> Iterator[list[str]]:
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("'"):
            yield from csv.reader([line], quotechar="'", skipinitialspace=True)


def _int(text: str) -> int | None:
    return int(text) if text.strip().isdigit() else None


def _cell(cells: list[str], index: int) -> str | None:
    return cells[index].strip() or None if len(cells) > index else None


def parse_form(text: str, *, kind: str, source: str) -> PassportForm:
    title = KIND_TITLES.get(kind, kind)
    fields: list[FormField] = []
    for cells in _rows(text):
        label = cells[0].strip() if cells else ""
        default_title = KIND_TITLES.get(kind, kind)
        titled = title == default_title and label.endswith("оборудования.")
        if titled and not label.startswith("Добавить"):
            title = label.rstrip(".")
        key = _cell(cells, 3) or ""
        if not key.startswith("_") or key in SERVICE_KEYS:
            continue
        fields.append(
            FormField(
                label=label,
                default=_cell(cells, 1),
                control=_cell(cells, 2) or "",
                key=key,
                reference=_int(cells[4]) if len(cells) > 4 else None,
                hint=_cell(cells, 7),
            )
        )
    return PassportForm(kind=kind, title=title, source=source, fields=tuple(fields))


def load_form(path: Path, *, kind: str, source: str) -> PassportForm:
    text = path.read_bytes().decode(FORM_ENCODING, errors="replace")
    return parse_form(text, kind=kind, source=source)


def form_payload(form: PassportForm) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "kind": form.kind,
        "title": form.title,
        "source": form.source,
        "fields": [asdict(field) for field in form.fields],
    }


def dump_form(form: PassportForm) -> bytes:
    text = json.dumps(form_payload(form), ensure_ascii=False, separators=(",", ":"))
    return gzip.compress(text.encode("utf-8"), compresslevel=9, mtime=0)


def read_form(path: Path) -> PassportForm:
    payload: dict[str, Any] = json.loads(
        gzip.decompress(path.read_bytes()).decode("utf-8")
    )
    if payload.get("schema") != SCHEMA:
        raise ValueError(
            f"{path.name}: неизвестная схема формы {payload.get('schema')!r}"
        )
    return PassportForm(
        kind=str(payload["kind"]),
        title=str(payload["title"]),
        source=str(payload["source"]),
        fields=tuple(
            FormField(
                label=str(field["label"]),
                default=field.get("default"),
                control=str(field.get("control") or ""),
                key=str(field["key"]),
                reference=field.get("reference"),
                hint=field.get("hint"),
            )
            for field in payload["fields"]
        ),
    )


def write_form(form: PassportForm, source: Path, out_dir: Path) -> NormalizedEntry:
    """Пишет нормализованную форму; сумма берётся из исходного INI."""
    data = dump_form(form)
    digest = sha256_file(source)
    name = f"form-{slug(form.source)}-{digest[:12]}.json.gz"
    target = out_dir / name
    if not target.is_file() or target.read_bytes() != data:
        out_dir.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return NormalizedEntry(
        file=name,
        sha256=sha256_file(target),
        size=len(data),
        rows=len(form.fields),
        tables=(),
        source_sha256=digest,
        sources=(form.source,),
    )

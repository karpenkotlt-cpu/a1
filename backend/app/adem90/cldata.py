"""CLDATA ADEM, расчёт интервалов по timecalcByMachiningStep.vbs."""

import math
import re
import struct
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from pathlib import PureWindowsPath

from app.domain.dto.adem90_cldata import (
    AdemClDataComparisonDTO,
    AdemClDataComparisonStepDTO,
    AdemClDataDTO,
    AdemClDataIssueDTO,
    AdemClDataMachiningDTO,
    AdemClDataStepDTO,
    AdemClDataToolDTO,
)
from app.domain.dto.adem90_tdm import AdemTdmDocumentDTO
from app.domain.dto.time_norms import TrajectorySegmentDTO

MAX_CLDATA_BYTES = 16 * 1024 * 1024
MAX_RECORDS = 100_000
RAPID_FEED = 10_000.0
SPINDLE_START_SECONDS = 0.5
TOOL_CHANGE_SECONDS = 2.0
HEADER = struct.Struct("<4h")
ORIGIN = (0.0, 0.0, 0.0)
METADATA = {
    1,
    2,
    3,
    7,
    9,
    10,
    11,
    26,
    28,
    50,
    51,
    130,
    401,
    402,
    405,
    406,
    410,
    451,
    452,
    900,
    10123,
}


class AdemClDataError(ValueError):
    """Некорректная структура двоичной выгрузки."""


@dataclass(frozen=True)
class _Record:
    offset: int
    code: int
    object_index: int
    parameter: int
    data: memoryview

    def unpack(self, layout: str, offset: int) -> tuple[float, ...]:
        try:
            values = struct.unpack_from(layout, self.data, offset)
        except struct.error as exc:
            raise AdemClDataError(
                f"Недостаточно данных команды {self.code} на {self.offset}."
            ) from exc
        if any(not math.isfinite(value) or abs(value) > 1e15 for value in values):
            raise AdemClDataError(
                f"Некорректное число команды {self.code} на {self.offset}."
            )
        return values

    def text(self, start: int, length: int) -> str:
        if length < 0 or start + length > len(self.data):
            raise AdemClDataError(
                f"Некорректная строка команды {self.code} на {self.offset}."
            )
        return (
            bytes(self.data[start : start + length])
            .split(b"\0", 1)[0]
            .decode("cp866")
            .strip()
        )


def _records(data: bytes) -> Iterator[_Record]:
    if not data or len(data) > MAX_CLDATA_BYTES:
        raise AdemClDataError("Ожидается непустая выгрузка CLDATA до 16 МБ.")
    view = memoryview(data)
    position = 0
    count = 0
    while position + HEADER.size <= len(data):
        size, code, obj, parameter = HEADER.unpack_from(view, position)
        end = position + size * HEADER.size
        count += 1
        if count > MAX_RECORDS or size < 1 or end > len(data):
            raise AdemClDataError(f"Повреждён заголовок записи CLDATA на {position}.")
        yield _Record(position, code, obj, parameter, view[position:end])
        if code == 4:
            if size != 1 or end != len(data):
                raise AdemClDataError(
                    "После завершающей записи CLDATA остались данные."
                )
            return
        position = end
    raise AdemClDataError("В CLDATA отсутствует полная завершающая запись с кодом 4.")


def _programs(
    records: tuple[_Record, ...],
) -> dict[str, tuple[int, tuple[_Record, ...]]]:
    result: dict[str, tuple[int, tuple[_Record, ...]]] = {}
    start = None
    name = None
    for index, record in enumerate(records):
        if record.code != 252:
            continue
        if len(record.data) > 8:
            name = record.text(8, len(record.data) - 8).casefold()
            if start is not None or not name or name in result:
                raise AdemClDataError("Некорректный заголовок подпрограммы CLDATA.")
            start = index + 1
        else:
            if start is None or name is None:
                raise AdemClDataError("В CLDATA нет начала блока подпрограммы.")
            result[name] = (len(result) + 1, records[start:index])
            start = None
            name = None
    if start is not None:
        raise AdemClDataError("В CLDATA нет конца блока подпрограммы.")
    return result


@dataclass
class _State:
    point: tuple[float, float, float] | None = ORIGIN
    spindle_rpm: float = 0.0
    feed_mm_min: float = 0.0
    feed_active: bool = False
    tool: int | None = None
    tool_radius: float = 0.0
    correction: bool = False
    metal_side: int = 0

    def invalidate_motion(self) -> None:
        self.point = None
        self.feed_mm_min = 0.0
        self.feed_active = True
        self.spindle_rpm = 0.0
        self.tool = None


@dataclass
class _Time:
    feed_motion: float = 0.0
    feed_dwell: float = 0.0
    feed_travel_mm: float = 0.0
    rapid: float = 0.0
    rapid_travel_mm: float = 0.0
    idle: float = 0.0
    thread: float = 0.0
    thread_travel_mm: float = 0.0
    thread_pass_count: int = 0

    @property
    def feed_min(self) -> float:
        return self.feed_motion + self.feed_dwell + self.thread

    def add(self, other: "_Time") -> None:
        self.feed_motion += other.feed_motion
        self.feed_dwell += other.feed_dwell
        self.feed_travel_mm += other.feed_travel_mm
        self.rapid += other.rapid
        self.rapid_travel_mm += other.rapid_travel_mm
        self.idle += other.idle
        self.thread += other.thread
        self.thread_travel_mm += other.thread_travel_mm
        self.thread_pass_count += other.thread_pass_count

    def dto(self) -> AdemClDataMachiningDTO:
        legacy = self.feed_motion + self.feed_dwell + self.rapid + self.idle
        return AdemClDataMachiningDTO(
            feed_min=self.feed_min,
            feed_motion_min=self.feed_motion + self.thread,
            feed_dwell_min=self.feed_dwell,
            feed_travel_mm=self.feed_travel_mm,
            rapid_min=self.rapid,
            rapid_travel_mm=self.rapid_travel_mm,
            idle_min=self.idle,
            threading_min=self.thread,
            thread_travel_mm=self.thread_travel_mm,
            thread_pass_count=self.thread_pass_count,
            adem_machine_min=legacy,
            machine_min=legacy + self.thread,
        )


def _segment_min(length: float, feed: float, cutting: bool) -> float:
    if length == 0:
        return 0.0
    segment = TrajectorySegmentDTO(
        kind="cutting" if cutting else "rapid",
        length_mm=Decimal(str(length)),
        feed_mm_min=Decimal(str(feed)),
    )
    return float(segment.minutes())


def _motion(record: _Record, state: _State) -> float | None:
    x, y, z = record.unpack("<3d", 8)
    target = (x, y, z)
    start = state.point
    state.point = target
    if start is None:
        return None
    if record.code != 183:
        return math.dist(start, target)
    xc, yc, radius = record.unpack("<3d", 32)
    angle = math.atan2(y - yc, x - xc) - math.atan2(start[1] - yc, start[0] - xc)
    if angle * radius <= 0:
        angle += math.copysign(math.tau, radius)
    adjusted = (
        radius + state.tool_radius * state.metal_side if state.correction else radius
    )
    return abs(adjusted * angle)


class _Reader:
    def __init__(self, programs: dict[str, tuple[int, tuple[_Record, ...]]]) -> None:
        self.programs = programs
        self.steps: dict[tuple[int, int, int | None], _Time] = defaultdict(_Time)
        self.labels: dict[int, str] = {}
        self.issues: list[AdemClDataIssueDTO] = []
        self.operation_number: str | None = None
        self.expanded_count = 0

    def issue(self, record: _Record, program: int, obj: int, reason: str) -> None:
        self.issues.append(
            AdemClDataIssueDTO(
                program_index=program,
                object_index=obj,
                record_offset=record.offset,
                command=record.code,
                reason=reason,
            )
        )

    def run(
        self,
        records: tuple[_Record, ...],
        state: _State,
        *,
        program: int = 0,
        caller: int | None = None,
        scale: int = 1,
        stack: tuple[str, ...] = (),
    ) -> None:
        for r in records:
            obj = r.object_index if caller is None else caller
            code = r.code
            self.expanded_count += scale
            if self.expanded_count > MAX_RECORDS:
                raise AdemClDataError("Превышен предел исполненных записей CLDATA.")
            if code == 4:
                break
            if code == 1 and program == 0:
                for entry in bytes(r.data[24:]).decode("cp866").split("\0"):
                    header = re.match(r"^\s*(\d{3,})\s+\D", entry)
                    if header:
                        self.operation_number = header[1]
            elif code == 583:
                if program == 0 and r.parameter in {1, 3}:
                    self.labels[obj] = r.text(8, len(r.data) - 8)
            elif code == 23:
                (feed,) = r.unpack("<f", 8)
                state.feed_active = True
                state.feed_mm_min = feed if r.data[7] == 1 else feed * state.spindle_rpm
            elif code == 24:
                if r.data[6] in {2, 3}:
                    (rpm,) = r.unpack("<f", 12)
                    state.spindle_rpm = abs(rpm)
                else:
                    self.issue(
                        r, program, obj, "Режим вращения шпинделя не поддерживается."
                    )
                self.steps[program, obj, state.tool].idle += (
                    scale * SPINDLE_START_SECONDS / 60
                )
            elif code == 25:
                state.feed_active = False
            elif code == 27:
                (dwell,) = r.unpack("<f", 8)
                divisor = 60 if r.data[7] == 0 else state.spindle_rpm
                if divisor <= 0 or dwell < 0:
                    self.issue(
                        r, program, obj, "Недостаточно данных для времени выдержки."
                    )
                    continue
                time = self.steps[program, obj, state.tool]
                if state.feed_active:
                    time.feed_dwell += scale * dwell / divisor
                else:
                    time.idle += scale * dwell / divisor
            elif code == 35:
                state.tool = r.parameter
                (state.tool_radius,) = r.unpack("<f", 36)
                self.steps[program, obj, state.tool].idle += (
                    scale * TOOL_CHANGE_SECONDS / 60
                )
            elif code == 39:
                (side,) = r.unpack("<B", 11)
                state.metal_side = {1: -1, 2: 1}.get(int(side), 0)
            elif 301 <= code <= 316:
                state.correction = code == 301 and r.unpack("<B", 18)[0] == 1
            elif code in {41, 181, 182, 183}:
                length = _motion(r, state)
                if length is None:
                    continue
                feed = state.feed_mm_min if state.feed_active else RAPID_FEED
                if feed <= 0 and length > 0:
                    self.issue(r, program, obj, "Рабочий ход без положительной подачи.")
                    continue
                elapsed = scale * _segment_min(length, feed, state.feed_active)
                time = self.steps[program, obj, state.tool]
                if state.feed_active:
                    time.feed_motion += elapsed
                    time.feed_travel_mm += scale * length
                else:
                    time.rapid += elapsed
                    time.rapid_travel_mm += scale * length
            elif code == 94:
                pitch, travel = r.unpack("<2f", 12)
                (angle,) = r.unpack("<d", 24)
                if not pitch or not state.spindle_rpm or abs(math.cos(angle)) < 1e-12:
                    self.issue(r, program, obj, "Недостаточно данных резьбового хода.")
                    continue
                length = abs(travel / math.cos(angle))
                elapsed = _segment_min(length, state.spindle_rpm * abs(pitch), True)
                time = self.steps[program, obj, state.tool]
                time.thread += scale * elapsed
                time.thread_travel_mm += scale * length
                time.thread_pass_count += scale
                time.feed_travel_mm += scale * length
            elif code == 223:
                self.call(r, state, program, obj, scale, stack)
            elif code not in METADATA:
                reason = (
                    "Цикл требует раскрытой траектории ADEM."
                    if code == 36
                    else "Команда CLDATA не поддерживается."
                )
                self.issue(r, program, obj, reason)
                state.invalidate_motion()

    def call(
        self,
        record: _Record,
        state: _State,
        program: int,
        obj: int,
        scale: int,
        stack: tuple[str, ...],
    ) -> None:
        (length,) = record.unpack("<i", 12)
        (additional_repeats,) = record.unpack("<h", 8)
        name = record.text(24, int(length)).casefold()
        if name in stack or len(stack) >= 16:
            self.issue(
                record,
                program,
                obj,
                f"Вложенные вызовы подпрограммы «{name}» ограничены.",
            )
        elif additional_repeats < 0:
            self.issue(record, program, obj, "Некорректная кратность подпрограммы.")
        elif name not in self.programs:
            self.issue(record, program, obj, f"Подпрограмма «{name}» отсутствует.")
        else:
            index, records = self.programs[name]
            child = _State(spindle_rpm=state.spindle_rpm, tool=state.tool)
            self.run(
                records,
                child,
                program=index,
                caller=obj,
                scale=scale * (1 + int(additional_repeats)),
                stack=(*stack, name),
            )
            state.spindle_rpm, state.tool = child.spindle_rpm, child.tool
            return
        state.invalidate_motion()


def _compare(reader: _Reader, document: AdemTdmDocumentDTO) -> AdemClDataComparisonDTO:
    by_object: dict[int, _Time] = defaultdict(_Time)
    for (_, obj, _), row in reader.steps.items():
        if obj > 0 and row.feed_min > 0:
            by_object[obj].add(row)
    result = AdemClDataComparisonDTO(
        xml_sha256=document.sha256,
        operation_number=reader.operation_number,
        steps=[],
        unmatched_objects=sorted(by_object),
        unmatched_xml_positions=[],
    )
    operations = [
        (process, operation)
        for process in document.processes
        for operation in process.operations
        if reader.operation_number and operation.number == reader.operation_number
    ]
    if len(operations) != 1:
        result.note = "Номер операции из CLDATA должен однозначно находиться в XML."
        return result
    process, operation = operations[0]
    result.process_position = process.position
    result.operation_position = operation.position
    if process.time_unit.status == "unsupported":
        result.note = "Сравнение времени требует поддерживаемой единицы времени XML."
        return result

    cnc_steps = [
        step
        for step in operation.steps
        if step.kind
        and step.kind.startswith("cnc_")
        and step.kind not in {"cnc_tool", "cnc_zone", "cnc_subprogram"}
    ]
    for obj, row in sorted(by_object.items()):
        if obj > len(cnc_steps) or obj not in reader.labels:
            continue
        step = cnc_steps[obj - 1]
        if " ".join((step.description or "").casefold().split()) != " ".join(
            reader.labels[obj].casefold().split()
        ):
            continue
        saved = step.norms.cutting_time
        feed = row.feed_min
        result.steps.append(
            AdemClDataComparisonStepDTO(
                object_index=obj,
                xml_position=step.position,
                xml_number=step.number,
                xml_object_id=step.object_id,
                xml_cutting_min=float(saved) if saved is not None else None,
                trajectory_feed_min=feed,
                delta_min=feed - float(saved)
                if saved is not None and not reader.issues
                else None,
            )
        )
    matched_objects = {step.object_index for step in result.steps}
    matched_positions = {step.xml_position for step in result.steps}
    result.unmatched_objects = sorted(by_object.keys() - matched_objects)
    result.unmatched_xml_positions = [
        step.position
        for step in cnc_steps
        if step.norms.cutting_time is not None
        and step.position not in matched_positions
    ]
    if reader.issues:
        result.note = "В CLDATA есть записи с неподтверждённым временем."
    return result


def calculate_cldata(
    data: bytes,
    filename: str,
    companion: bytes | None = None,
    document: AdemTdmDocumentDTO | None = None,
) -> AdemClDataDTO:
    records = tuple(_records(data))
    programs = _programs(tuple(_records(companion))) if companion is not None else {}
    reader = _Reader(programs)
    reader.run(records, _State())
    tools: dict[int | None, _Time] = defaultdict(_Time)
    total = _Time()
    steps = []
    for (program, obj, tool), time in reader.steps.items():
        total.add(time)
        tools[tool].add(time)
        steps.append(
            AdemClDataStepDTO(
                program_index=program,
                object_index=obj,
                tool_position=tool,
                description=reader.labels.get(obj),
                time=time.dto(),
            )
        )
    return AdemClDataDTO(
        filename=PureWindowsPath(filename).name or "fcld.wrk",
        sha256=sha256(data).hexdigest(),
        subprogram_sha256=sha256(companion).hexdigest()
        if companion is not None
        else None,
        operation_number=reader.operation_number,
        record_count=len(records),
        complete=bool(steps) and not reader.issues,
        rapid_feed_mm_min=RAPID_FEED,
        spindle_start_seconds=SPINDLE_START_SECONDS,
        tool_change_seconds=TOOL_CHANGE_SECONDS,
        time=total.dto(),
        steps=steps,
        tools=[
            AdemClDataToolDTO(tool_position=tool, time=time.dto())
            for tool, time in tools.items()
        ],
        issues=reader.issues,
        comparison=_compare(reader, document) if document is not None else None,
    )

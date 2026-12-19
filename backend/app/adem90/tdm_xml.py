"""Чтение XML техпроцесса ADEM по именам полей из ncm/tdm_export.ini."""

from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import PureWindowsPath
from xml.etree import ElementTree as ET

from app.domain.dto.adem90_tdm import (
    AdemTdmCuttingDTO,
    AdemTdmDocumentDTO,
    AdemTdmIssueDTO,
    AdemTdmNormsDTO,
    AdemTdmOperationDTO,
    AdemTdmProcessDTO,
    AdemTdmStepDTO,
    AdemTdmTimeUnitDTO,
)
from app.domain.dto.time_norms import TrajectorySegmentDTO

MAX_XML_BYTES = 16 * 1024 * 1024
MINUTES_LABELS = {"мин", "мин.", "min"}
LINEAR_MODE_OPERATIONS = {
    "tu_op",
    "ml_op",
    "dr_op",
    "cnc_oper_turn",
    "cnc_oper_mill",
    "cnc_oper_drill",
}
CNC_CUTTING_STEPS = {"cnc_turn", "cnc_drill", "cnc_mill"}


class AdemTdmXmlError(ValueError):
    """XML не соответствует поддерживаемой структуре выгрузки."""


class _TdmTreeBuilder(ET.TreeBuilder):
    def __init__(self) -> None:
        super().__init__()
        self.depth = 0
        self.count = 0

    def start(self, tag: str, attrs: dict[str, str]) -> ET.Element:
        self.depth += 1
        self.count += 1
        if self.depth > 64 or self.count > 200_000:
            raise AdemTdmXmlError("Превышен допустимый размер дерева XML ADEM.")
        return super().start(tag.rsplit("}", 1)[-1], attrs)

    def end(self, tag: str) -> ET.Element:
        self.depth -= 1
        return super().end(tag.rsplit("}", 1)[-1])

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise AdemTdmXmlError("Объявление DTD в XML ADEM недопустимо.")


def _text(node: ET.Element, path: str) -> str | None:
    return (node.findtext(path) or "").strip() or None


class _Reader:
    def __init__(self) -> None:
        self.issues: list[AdemTdmIssueDTO] = []

    def issue(self, location: str, field: str, value: str, reason: str) -> None:
        self.issues.append(
            AdemTdmIssueDTO(location=location, field=field, value=value, reason=reason)
        )

    def decimal(self, node: ET.Element, path: str, location: str) -> Decimal | None:
        raw = _text(node, path)
        if raw is None:
            return None
        try:
            value = Decimal(raw.replace(",", "."))
            if value.is_finite() and value >= 0 and abs(value.adjusted()) <= 100:
                return value
        except InvalidOperation:
            pass
        self.issue(location, path, raw, "Ожидается неотрицательное число.")
        return None

    def norms(self, node: ET.Element, location: str) -> AdemTdmNormsDTO:
        def time(name: str) -> Decimal | None:
            return self.decimal(node, f"labor_rationing/{name}", location)

        return AdemTdmNormsDTO(
            cutting_time=time("time_manufacturing"),
            auxiliary_time=time("time_auxiliare"),
            setup_time=time("time_starting_up_final"),
            piece_time=time("time_piece"),
            piece_calculation_time=time("time_piece_calc"),
        )

    def cutting(self, node: ET.Element, location: str) -> AdemTdmCuttingDTO:
        def value(field: str) -> Decimal | None:
            return self.decimal(node, f"modes_cutting_{field}", location)

        def unit(field: str) -> str | None:
            return _text(node, f"modes_cutting_{field}_dimention")

        return AdemTdmCuttingDTO(
            diameter_or_width_mm=value("D_B"),
            travel_mm=value("L"),
            depth_mm=value("t"),
            passes=value("i"),
            feed=value("S"),
            feed_unit=unit("S"),
            spindle_speed=value("n"),
            spindle_speed_unit=unit("n"),
            cutting_speed=value("Vc"),
            cutting_speed_unit=unit("Vc"),
        )

    def step(
        self, node: ET.Element, position: int, parent: str, operation_kind: str | None
    ) -> AdemTdmStepDTO:
        location = f"{parent}/machining_step[{position}]"
        modes = node.find("modes_cutting")
        kind = (node.get("machining_step_type") or "").strip() or None
        cutting = self.cutting(modes, location) if modes is not None else None
        return AdemTdmStepDTO(
            position=position,
            number=_text(node, "npp_machining_step"),
            object_id=_text(node, "obj_id"),
            kind=kind,
            description=_text(node, "machining_step_str"),
            norms=self.norms(node, location),
            cutting=cutting,
            cutting_estimate_min=(
                self.estimate(cutting, location)
                if cutting is not None
                and kind == "ossv"
                and operation_kind in LINEAR_MODE_OPERATIONS
                else None
            ),
        )

    def estimate(self, cutting: AdemTdmCuttingDTO, location: str) -> Decimal | None:
        feed, travel, passes = cutting.feed, cutting.travel_mm, cutting.passes
        if not feed or not travel or not passes or passes != passes.to_integral_value():
            return None
        if cutting.feed_unit == "мм/мин":
            feed_mm_min = feed
        elif cutting.feed_unit == "мм/об":
            if not cutting.spindle_speed or cutting.spindle_speed_unit != "об/мин":
                self.issue(
                    location,
                    "modes_cutting_n_dimention",
                    cutting.spindle_speed_unit or "",
                    "Требуются обороты в об/мин.",
                )
                return None
            feed_mm_min = feed * cutting.spindle_speed
        else:
            self.issue(
                location,
                "modes_cutting_S_dimention",
                cutting.feed_unit or "",
                "Неизвестная единица рабочей подачи.",
            )
            return None
        return TrajectorySegmentDTO(
            kind="cutting",
            length_mm=travel,
            feed_mm_min=feed_mm_min,
            passes=int(passes),
        ).minutes()

    def operation(
        self, node: ET.Element, position: int, parent: str, unit: AdemTdmTimeUnitDTO
    ) -> AdemTdmOperationDTO:
        location = f"{parent}/operation[{position}]"
        kind = (node.get("nop") or "").strip() or None
        norms = self.norms(node, location)
        steps = [
            self.step(step, index, location, kind)
            for index, step in enumerate(node.findall("machining_step"), start=1)
        ]
        saved = [
            step.norms.cutting_time
            for step in steps
            if step.norms.cutting_time is not None
        ]
        expected = [
            step
            for step in steps
            if step.cutting is not None or step.kind in CNC_CUTTING_STEPS
        ]
        complete = bool(saved) and all(
            step.norms.cutting_time is not None for step in expected
        )
        total = (
            sum(saved, Decimal(0)) if saved and unit.status != "unsupported" else None
        )
        delta = (
            total - norms.cutting_time
            if total is not None and norms.cutting_time is not None and complete
            else None
        )
        return AdemTdmOperationDTO(
            position=position,
            number=_text(node, "oper_number"),
            object_id=_text(node, "obj_id"),
            kind=kind,
            name=_text(node, "oper_name"),
            machine_model=_text(node, "machine_tool/model"),
            batch_size=self.decimal(node, "labor_rationing/op", location),
            simultaneous_parts=self.decimal(node, "labor_rationing/koid", location),
            piece_factor=self.decimal(node, "labor_rationing/Ksht", location),
            rationing_units=_text(node, "labor_rationing/rationing_units_time_piece"),
            norms=norms,
            steps=steps,
            saved_step_time_count=len(saved),
            step_times_complete=complete,
            steps_cutting_sum_min=total,
            steps_minus_operation_min=delta,
        )

    def process(
        self, node: ET.Element, position: int, variant: str | None
    ) -> AdemTdmProcessDTO:
        location = f"manufacturing_process[{position}]"
        label = _text(node, "units_value_time")
        code = _text(node, "units_value_time_code")
        unit = AdemTdmTimeUnitDTO(label=label, code=code, status="unsupported")
        if label is None and code is None:
            unit.status = "default_minutes"
        elif (label is None or label.casefold() in MINUTES_LABELS) and code in {
            None,
            "355",
        }:
            unit.status = "minutes"
        else:
            self.issue(
                location,
                "units_value_time",
                " / ".join(x for x in (label, code) if x),
                "Единица времени выгрузки не поддерживается.",
            )
        return AdemTdmProcessDTO(
            position=position,
            variant=variant,
            object_id=_text(node, "obj_id"),
            part_name=_text(node, "part_name"),
            part_designation=_text(node, "part_designation"),
            blank_mass=self.decimal(node, "blank_massa", location),
            material_consumption=self.decimal(node, "norm_expense", location),
            material_utilization=self.decimal(node, "koeff_ratio_material", location),
            material_unit=_text(node, "units_value"),
            material_unit_code=_text(node, "units_value_code"),
            time_unit=unit,
            norms=AdemTdmNormsDTO(
                piece_time=self.decimal(
                    node, "time_piece_manufacturing_process", location
                ),
                piece_calculation_time=self.decimal(
                    node, "time_piece_calc_manufacturing_process", location
                ),
            ),
            operations=[
                self.operation(operation, index, location, unit)
                for index, operation in enumerate(node.findall("operation"), start=1)
            ],
        )


def parse_tdm_xml(data: bytes, filename: str) -> AdemTdmDocumentDTO:
    if len(data) > MAX_XML_BYTES:
        raise AdemTdmXmlError("Размер XML ADEM превышает 16 МБ.")
    try:
        root = ET.fromstring(data, parser=ET.XMLParser(target=_TdmTreeBuilder()))
    except AdemTdmXmlError:
        raise
    except (ET.ParseError, LookupError, ValueError) as exc:
        raise AdemTdmXmlError("Не удалось прочитать XML выгрузку ADEM.") from exc
    if root.tag != "AdemDocument_Info":
        raise AdemTdmXmlError("В XML отсутствует корневой элемент AdemDocument_Info.")
    processes = [
        (node, variant.get("variant"))
        for variant in root.findall("infoTDM")
        for node in variant.iter("manufacturing_process")
    ]
    if not processes:
        raise AdemTdmXmlError("В выгрузке ADEM отсутствует техпроцесс.")
    reader = _Reader()
    parsed = [
        reader.process(node, index, variant)
        for index, (node, variant) in enumerate(processes, start=1)
    ]
    return AdemTdmDocumentDTO(
        filename=PureWindowsPath(filename).name or "technological-process.xml",
        sha256=sha256(data).hexdigest(),
        processes=parsed,
        issues=reader.issues,
    )

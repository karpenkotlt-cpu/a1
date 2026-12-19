from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from app.adem90.time_norms import piece_calculation_time
from app.domain.dto.time_norms import TrajectorySegmentDTO

FIXTURES = Path(__file__).parent / "fixtures" / "adem90" / "stage4"


def _operation(sample: str, number: str, kind: str) -> ET.Element:
    operations = ET.parse(FIXTURES / f"{sample}.xml").findall(
        "./infoTDM/manufacturing_process/operation"
    )
    (operation,) = [
        item
        for item in operations
        if item.findtext("oper_number") == number and item.get("nop") == kind
    ]
    return operation


def _decimal(node: ET.Element, path: str) -> Decimal:
    text = node.findtext(path)
    assert text
    return Decimal(text.replace(",", "."))


def _cutting_segment(step: ET.Element) -> TrajectorySegmentDTO:
    modes = step.find("modes_cutting")
    assert modes is not None
    assert modes.findtext("modes_cutting_S_dimention") == "мм/об"
    assert modes.findtext("modes_cutting_n_dimention") == "об/мин"
    return TrajectorySegmentDTO(
        kind="cutting",
        length_mm=_decimal(modes, "modes_cutting_L"),
        feed_mm_min=_decimal(modes, "modes_cutting_S")
        * _decimal(modes, "modes_cutting_n"),
        passes=int(_decimal(modes, "modes_cutting_i")),
    )


@pytest.mark.parametrize(
    ("number", "kind", "model", "expected_steps", "expected_piece_calculation"),
    [
        ("060", "dr_op", "2Н125Л", ("0.168", "1.2"), "2.397"),
        ("065", "ml_op", "6Р10", ("0.176",), "2.27"),
    ],
)
def test_head_saved_cutting_modes_and_piece_calculation(
    number: str,
    kind: str,
    model: str,
    expected_steps: tuple[str, ...],
    expected_piece_calculation: str,
) -> None:
    operation = _operation("head", number, kind)
    assert operation.findtext("machine_tool/model") == model
    steps = operation.findall("./machining_step[modes_cutting]")
    assert len(steps) == len(expected_steps)
    for step, expected in zip(steps, expected_steps, strict=True):
        stored = _decimal(step, "labor_rationing/time_manufacturing")
        assert _cutting_segment(step).minutes() == stored == Decimal(expected)

    norms = operation.find("labor_rationing")
    assert norms is not None
    stored = _decimal(norms, "time_piece_calc")
    calculated = piece_calculation_time(
        _decimal(norms, "time_piece"),
        _decimal(norms, "time_starting_up_final"),
        int(_decimal(norms, "op")),
    )
    assert calculated == stored == Decimal(expected_piece_calculation)


def test_head_retains_the_saved_operation_discrepancy_and_grinding_gaps() -> None:
    drilling = _operation("head", "060", "dr_op")
    steps = drilling.findall("./machining_step[modes_cutting]")
    total = sum((_cutting_segment(step).minutes() for step in steps), Decimal(0))
    operation_time = _decimal(drilling, "labor_rationing/time_manufacturing")
    assert operation_time == Decimal("0.648")
    assert total == Decimal("1.368")
    assert total - operation_time == Decimal("0.720")

    grinding = _operation("head", "060", "cnc_oper_shlif")
    (step,) = grinding.findall("./machining_step[modes_cutting]")
    assert grinding.findtext("machine_tool/model") == "3М152МВФ-2"
    assert _decimal(step, "labor_rationing/time_manufacturing") == Decimal("0.485")
    assert step.findtext("modes_cutting/modes_cutting_L") == ""
    assert grinding.findtext("labor_rationing/op") == ""
    assert grinding.findtext("labor_rationing/time_piece_calc") == ""


@pytest.mark.parametrize(
    ("sample", "number", "kind", "model"),
    [
        ("ring", "015", "dr_op", "2М112"),
        ("ring", "020", "shl_op", "3Е180"),
        ("tip", "045", "cnc_oper_mill", "6Р11Ф3"),
        ("tip", "065", "dr_op", "2118А"),
        ("tip", "070", "cnc_oper_mill", "6Р11Ф3"),
    ],
)
def test_sample_xml_keeps_unfinished_norms_empty(
    sample: str, number: str, kind: str, model: str
) -> None:
    operation = _operation(sample, number, kind)
    assert operation.findtext("machine_tool/model") == model
    assert _decimal(operation, "labor_rationing/time_manufacturing") == 0
    assert operation.findtext("labor_rationing/time_piece_calc") == ""
    steps = operation.findall("./machining_step[modes_cutting]")
    assert steps
    for step in steps:
        assert step.findtext("labor_rationing/time_manufacturing") == ""
        assert step.findtext("modes_cutting/modes_cutting_S_dimention") == "0"

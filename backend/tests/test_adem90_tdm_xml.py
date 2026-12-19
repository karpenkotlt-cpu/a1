from decimal import Decimal
from hashlib import sha256
from pathlib import Path

import pytest

from app.adem90.tdm_xml import AdemTdmXmlError, parse_tdm_xml

FIXTURES = Path(__file__).parent / "fixtures" / "adem90"


def test_tdm_xml_keeps_duplicate_operation_numbers_and_separate_time_levels() -> None:
    data = (FIXTURES / "stage4" / "head.xml").read_bytes()
    document = parse_tdm_xml(data, "head.xml")
    (process,) = document.processes
    drilling, milling, grinding = process.operations
    assert process.time_unit.status == "default_minutes"
    assert document.sha256 == sha256(data).hexdigest()
    assert drilling.number == grinding.number == "060"
    assert (drilling.position, drilling.kind) == (1, "dr_op")
    assert (grinding.position, grinding.kind) == (3, "cnc_oper_shlif")
    assert drilling.norms.cutting_time == Decimal("0.648")
    assert drilling.steps_cutting_sum_min == Decimal("1.368")
    assert drilling.steps_minus_operation_min == Decimal("0.720")
    assert drilling.saved_step_time_count == 2 and drilling.step_times_complete
    for step, expected in zip(drilling.steps[1:], ("0.168", "1.2"), strict=True):
        assert step.norms.cutting_time == Decimal(expected)
        assert step.cutting_estimate_min == Decimal(expected)
        assert step.cutting is not None and step.cutting.feed_unit == "мм/об"
    assert milling.steps_minus_operation_min == 0
    assert milling.norms.piece_calculation_time == Decimal("2.27")
    assert grinding.steps[1].norms.cutting_time == Decimal("0.485")
    assert grinding.steps[1].cutting_estimate_min is None
    assert grinding.norms.piece_calculation_time is None


def test_tdm_xml_keeps_absent_times_and_saved_zero() -> None:
    data = (FIXTURES / "stage4" / "ring.xml").read_bytes()
    (process,) = parse_tdm_xml(data, "ring.xml").processes
    drilling = process.operations[0]
    assert drilling.norms.cutting_time == 0
    assert drilling.steps[0].norms.cutting_time is None
    assert drilling.steps[0].cutting is not None
    assert drilling.steps[0].cutting.feed_unit == "0"
    assert drilling.steps_cutting_sum_min is None
    assert drilling.steps_minus_operation_min is None
    assert not drilling.step_times_complete


def test_tdm_xml_reports_unrecognized_units_and_non_numeric_time() -> None:
    source = """
    <AdemDocument_Info xmlns="http://adem/schemas/mp.xsd">
      <infoTDM variant="1"><manufacturing_process>
        <units_value_time>сек</units_value_time>
        <operation nop="ml_op"><obj_id>op-42</obj_id><oper_number>007</oper_number>
          <labor_rationing><time_manufacturing>1,5</time_manufacturing></labor_rationing>
          <machining_step machining_step_type="ossv">
            <obj_id>step-100</obj_id><npp_machining_step>04</npp_machining_step>
            <labor_rationing><time_manufacturing>1-30</time_manufacturing></labor_rationing>
            <modes_cutting>
              <modes_cutting_L>30</modes_cutting_L><modes_cutting_S>1.5</modes_cutting_S>
              <modes_cutting_S_dimention>неизвестно</modes_cutting_S_dimention>
              <modes_cutting_i>1</modes_cutting_i>
            </modes_cutting>
          </machining_step>
        </operation>
      </manufacturing_process></infoTDM>
    </AdemDocument_Info>
    """
    document = parse_tdm_xml(source.encode("utf-16"), "test.xml")
    (process,) = document.processes
    (operation,) = process.operations
    (step,) = operation.steps
    assert process.time_unit.status == "unsupported"
    assert operation.norms.cutting_time == Decimal("1.5")
    assert operation.steps_minus_operation_min is None
    assert (operation.object_id, step.object_id, step.number) == (
        "op-42",
        "step-100",
        "04",
    )
    assert step.norms.cutting_time is None and step.cutting_estimate_min is None
    assert {issue.value for issue in document.issues} == {"сек", "1-30", "неизвестно"}


def test_tdm_xml_rejects_doctype() -> None:
    document = "<!DOCTYPE AdemDocument_Info><AdemDocument_Info/>"
    with pytest.raises(AdemTdmXmlError, match="DTD"):
        parse_tdm_xml(document.encode("utf-16"), "document.xml")


def test_tdm_xml_reads_original_control_file() -> None:
    data = (FIXTURES / "stage5" / "tp.xml").read_bytes()
    document = parse_tdm_xml(data, "tp.xml")
    assert document.sha256 == sha256(data).hexdigest()
    (process,) = document.processes
    assert process.time_unit.model_dump() == {
        "label": "МИН",
        "code": "355",
        "status": "minutes",
    }
    first, second = process.operations
    assert (first.number, second.number) == ("005", "010")
    assert second.norms.cutting_time is None
    assert first.steps_cutting_sum_min == Decimal("1.37528")
    assert second.steps_cutting_sum_min == Decimal("1.13540")
    assert (first.saved_step_time_count, second.saved_step_time_count) == (9, 7)
    with pytest.raises(AdemTdmXmlError, match="корневой элемент"):
        parse_tdm_xml(b"<other/>", "wrong.xml")

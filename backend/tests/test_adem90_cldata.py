import json
import struct
import sys
from pathlib import Path

import pytest

from app.adem90.cldata import AdemClDataError, calculate_cldata
from app.adem90.tdm_xml import parse_tdm_xml
from scripts.calibrate_machining import main

FIXTURES = Path(__file__).parent / "fixtures" / "adem90" / "stage5"
MAIN = "fcld00010005.tmp"
PROGRAMS = "fcldp00010005.tmp"
# Вывод класса fcld.Processing из timecalcByMachiningStep.vbs для операции 010.
NATIVE_STEPS = (
    (6, 1, 0.530883574214281, 0.585877414121331),
    (7, 1, 0.187680545659715, 0.220383441804393),
    (8, 2, 0.227780976878252, 0.277971998297047),
    (9, 5, 0.0347951116005936, 0.0901718677622556),
    (10, 5, 0.0400440183327206, 0.0584406847863034),
    (11, 8, 0.0342424242424242, 0.0846652490307778),
    (12, 9, 0.08, 0.0537180606267215),
)


def _record(code: int, obj: int = 0, flag: int = 0, payload: bytes = b"") -> bytes:
    words = (len(payload) + 7) // 8
    return struct.pack("<4h", 1 + words, code, obj, flag) + payload.ljust(
        words * 8, b"\0"
    )


def test_original_cldata_matches_native_adem_report_and_tdm() -> None:
    xml = parse_tdm_xml((FIXTURES / "tp.xml").read_bytes(), "tp.xml")
    result = calculate_cldata(
        (FIXTURES / MAIN).read_bytes(), MAIN, (FIXTURES / PROGRAMS).read_bytes(), xml
    )
    assert result.operation_number == "010"
    assert result.record_count == 305
    assert result.complete and not result.issues
    assert result.time.feed_min == pytest.approx(1.13542665092799, abs=2e-8)
    assert result.time.adem_machine_min == pytest.approx(1.37122871642883, abs=2e-8)
    assert result.time.threading_min == pytest.approx(0.08)
    assert result.time.thread_pass_count == 4
    assert result.time.thread_travel_mm == pytest.approx(20)
    assert result.time.machine_min == pytest.approx(1.45122871642883, abs=2e-8)
    assert result.time.feed_min == pytest.approx(
        result.time.feed_motion_min + result.time.feed_dwell_min
    )
    assert result.time.feed_dwell_min == 0
    assert result.time.feed_travel_mm == pytest.approx(375.044095, abs=0.00001)
    assert result.time.rapid_travel_mm == pytest.approx(908.020655, abs=0.00001)
    assert result.time.feed_travel_mm == pytest.approx(
        sum(step.time.feed_travel_mm for step in result.steps)
    )
    assert result.time.rapid_travel_mm == pytest.approx(
        sum(tool.time.rapid_travel_mm for tool in result.tools)
    )
    for step, (obj, position, feed, machine) in zip(
        result.steps,
        NATIVE_STEPS,
        strict=True,
    ):
        assert (step.program_index, step.object_index, step.tool_position) == (
            0,
            obj,
            position,
        )
        assert step.time.feed_min == pytest.approx(feed, abs=2e-8)
        assert step.time.adem_machine_min == pytest.approx(machine, abs=2e-8)
        assert step.time.thread_pass_count == (4 if obj == 12 else 0)
    assert [tool.tool_position for tool in result.tools] == [1, 2, 5, 8, 9]
    assert sum(tool.time.machine_min for tool in result.tools) == pytest.approx(
        result.time.machine_min
    )
    comparison = result.comparison
    assert comparison is not None
    assert comparison.operation_position == 2
    assert comparison.unmatched_objects == comparison.unmatched_xml_positions == []
    assert [step.xml_position for step in comparison.steps] == list(range(6, 13))
    assert sum(step.xml_cutting_min or 0 for step in comparison.steps) == pytest.approx(
        1.13540
    )
    assert all(
        step.delta_min is not None and abs(step.delta_min) < 0.000011
        for step in comparison.steps
    )


def test_cldata_preserves_subprogram_order_repeats_and_parent_object() -> None:
    move = struct.pack("<3d", 60.0, 0.0, 0.0)
    mm_per_min = struct.pack("<f", 60.0)
    library = (
        _record(252, payload=b"UNUSED")
        + _record(252)
        + _record(252, payload=b"PASS")
        + _record(23, flag=256, payload=mm_per_min)
        + _record(181, payload=move)
        + _record(252)
        + _record(4)
    )
    call = struct.pack("<hhi8x", 1, 0, 4) + b"PASS"
    main = _record(223, obj=3, payload=call) + _record(4)
    result = calculate_cldata(main, "fcld.wrk", library)
    assert result.complete
    (step,) = result.steps
    assert (step.program_index, step.object_index) == (2, 3)
    assert step.time.feed_min == 2
    assert step.time.feed_travel_mm == 120

    missing = calculate_cldata(main, "fcld.wrk", _record(4))
    assert not missing.complete
    assert missing.issues[0].reason == "Подпрограмма «pass» отсутствует."
    assert missing.time.feed_min == 0


def test_cldata_separates_feed_motion_from_dwell_and_rapid() -> None:
    data = (
        _record(23, obj=2, flag=256, payload=struct.pack("<f", 60))
        + _record(181, obj=2, payload=struct.pack("<3d", 60, 0, 0))
        + _record(27, obj=2, payload=struct.pack("<f", 30))
        + _record(25, obj=2)
        + _record(181, obj=2, payload=struct.pack("<3d", 160, 0, 0))
        + _record(27, obj=2, payload=struct.pack("<f", 6))
        + _record(4)
    )
    result = calculate_cldata(data, "fcld.wrk")
    assert result.complete
    assert result.time.feed_motion_min == 1
    assert result.time.feed_dwell_min == 0.5
    assert result.time.feed_travel_mm == 60
    assert result.time.feed_min == 1.5
    assert result.time.rapid_travel_mm == 100
    assert result.time.rapid_min == pytest.approx(0.01)
    assert result.time.idle_min == pytest.approx(0.1)
    assert result.time.machine_min == pytest.approx(1.61)


def test_cldata_reports_uncovered_cycles_missing_feed_and_empty_program() -> None:
    empty = calculate_cldata(_record(4), "fcldp.wrk")
    assert not empty.complete and empty.steps == []
    assert empty.time.machine_min == 0
    data = (
        _record(23, obj=2, payload=struct.pack("<f", 0.25))
        + _record(181, obj=2, payload=struct.pack("<3d", 1, 2, 3))
        + _record(36, obj=2)
        + _record(4)
    )
    result = calculate_cldata(data, "fcld.wrk")
    assert not result.complete
    assert [issue.command for issue in result.issues] == [181, 36]
    assert result.time.feed_min == 0
    with pytest.raises(AdemClDataError, match="завершающая запись"):
        calculate_cldata(data[:-8], "fcld.wrk")


def test_cldata_does_not_invent_a_start_point_after_an_uncovered_cycle() -> None:
    data = (
        _record(36, obj=2)
        + _record(25, obj=2)
        + _record(181, obj=2, payload=struct.pack("<3d", 100, 0, 0))
        + _record(181, obj=2, payload=struct.pack("<3d", 110, 0, 0))
        + _record(4)
    )
    result = calculate_cldata(data, "fcld.wrk")
    assert not result.complete
    assert result.time.rapid_min == pytest.approx(10 / result.rapid_feed_mm_min)
    assert [issue.command for issue in result.issues] == [36]


def test_cldata_does_not_match_an_xml_step_by_position_alone() -> None:
    raw = (
        (FIXTURES / "tp.xml")
        .read_bytes()
        .replace(
            "Точить внешнюю поверхность начисто".encode(), "Сверлить отверстие".encode()
        )
    )
    result = calculate_cldata(
        (FIXTURES / MAIN).read_bytes(), MAIN, document=parse_tdm_xml(raw, "tp.xml")
    )
    assert result.comparison is not None
    assert 8 in result.comparison.unmatched_objects
    assert 8 in result.comparison.unmatched_xml_positions
    assert 8 not in {step.object_index for step in result.comparison.steps}


def test_calibration_reads_adem_control_files(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "calibrate_machining",
            "--adem-xml",
            str(FIXTURES / "tp.xml"),
            "--adem-cldata",
            str(FIXTURES / MAIN),
            "--adem-subprograms",
            str(FIXTURES / PROGRAMS),
        ],
    )
    main()
    report = json.loads(capsys.readouterr().out)
    assert len(report["xml"]["processes"]) == 1
    result = report["cldata"]
    assert result["comparison"]["operation_number"] == "010"
    assert result["comparison"]["unmatched_objects"] == []
    assert result["time"]["feed_min"] == pytest.approx(1.13542665092799, abs=2e-8)

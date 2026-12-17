import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.domain.setup_reference import SetupReference
from scripts.setup_card import (
    CARD_FORMAT,
    SetupCard,
    cam_family,
    compare_card,
    operation_template,
    parse_card,
    render_markdown,
    to_setup_reference,
)

_FIXTURES = Path(__file__).parent / "fixtures"
# SHA-256 исходника STEP эталонного образца NVR262904209AA.
_SAMPLE_SHA256 = "4f49654bda181ae7b0fce071f8a3100f49b18f959bc6c8a5e074d9f336eea83f"


def _ops_row(
    kind: str, name: str, tool: str, number: str, time: str, **cells: str
) -> str:
    values = {
        "name": f"<button class='operation-grip'>⋮⋮</button>{name}",
        "zmin": "",
        "change": "",
        "tool": tool,
        "number": number,
        "cutcom": "",
        "time": time,
        "feed": "",
        "speed": "",
        "stock": "",
        "floor_stock": "",
        "mcs": "",
    } | cells
    tag = ' data-operation-tag="7"' if kind == "operation" else ""
    body = "".join(
        f'<td data-column-id="{column}">{text}</td>' for column, text in values.items()
    )
    return f'<tr data-kind="{kind}"{tag}>{body}</tr>'


def _tool_row(number: str, name: str, cutcom: str = "") -> str:
    return (
        f'<tr data-kind="tool"><td data-tool-column-id="number">{number}</td>'
        f'<td data-tool-column-id="cutcom">{cutcom}</td>'
        f'<td data-tool-column-id="name">{name}</td></tr>'
    )


_SETUP_TOOLS = (
    _tool_row("6", "MILL63R6")
    + _tool_row("4", "MILL8", "D4 / D11")
    + _tool_row("1", "CHAMFER10", "D1")
)
CARD = f"""<!doctype html><html><head>
<style>.setup-document{{display:block}}</style></head>
<body><main id="setup-documents">
<section class="setup-document" data-setup-id="s1"
 data-nx-setup-identity='{{"mcs": "U1",
 "folder": ["NC_PROGRAM", "PROGRAM", "УСТАНОВ1"]}}'>
<article><header><table class="metadata"><tbody>
<tr><th>Деталь:</th><td>ДЕТАЛЬ-ТЕСТ</td></tr>
<tr><th>Установ:</th><td>U1/2</td></tr>
<tr><th>Дата:</th><td>03.12.2026 14:45</td></tr>
<tr><th>ЗАГОТОВКА</th><td>Д×Ш×В 110 × 155 × 80 мм</td></tr>
<tr><th>X</th><td><input class="datum-input" value="10"></td></tr>
</tbody></table></header>
<section class="gallery"><table class="metadata"><tbody>
<tr><th>Деталь:</th><td>ФОТО-ЛОВУШКА</td></tr></tbody></table></section>
<table class="catalog-table"><tbody>
{_SETUP_TOOLS}{_tool_row("10", "S12.2")}{_tool_row("7", "MILL20R08")}
{_tool_row("15", "THREAD1.5")}{_tool_row("1", "SPOT10")}{_tool_row("17", "BALL8")}
</tbody></table>
<table class="tools"><tbody>{_SETUP_TOOLS}</tbody></table>
<table class="ops"><tbody>
{_ops_row("group", "УСТАНОВ1", "", "", "00:03:00")}
{_ops_row(
    "operation", "01_FACE_MILL_ZIGZAG_COPY", "MILL63R6", "6", "00:01:42",
    feed="800 мм/мин", speed="600 об/мин", mcs="U1",
)}
{_ops_row(
    "operation", "02_CAVITY_MILL_COPY_1_COPY_2", "MILL8", "4", "00:01:00",
    zmin="-40", stock="0.3", floor_stock="0.1", cutcom="D4", mcs="U1",
)}
{_ops_row("operation", "03_PLANAR_DEBURRING", "CHAMFER10", "1", "00:00:18", mcs="U1")}
</tbody></table>
</article>
<template id="s1-source"><table class="ops"><tbody>
{_ops_row("operation", "99_TEMPLATE_DECOY", "BALL8", "17", "00:30:00")}
</tbody></table><table class="catalog-table"><tbody>
{_tool_row("99", "DECOY_TOOL")}</tbody></table></template>
<script id="nx-project-model" type="application/json">
{{"rows":[{{"name":"01_SCRIPT_DECOY"}}]}}</script>
</section>
<section class="setup-document" data-setup-id="s2"
 data-nx-setup-identity='{{"mcs": "U2",
 "folder": ["NC_PROGRAM", "PROGRAM", "УСТАНОВ2"]}}'>
<article><header><table class="metadata"><tbody>
<tr><th>Деталь:</th><td>ДЕТАЛЬ-ТЕСТ</td></tr>
<tr><th>Установ:</th><td>U2/2</td></tr>
</tbody></table></header>
<table class="ops"><tbody>
{_ops_row("group", "УСТАНОВ2", "", "", "00:02:00")}
{_ops_row(
    "operation", "01_DRILLING_COPY_1", "S12.2", "10", "00:01:54",
    feed="60.5 мм/мин", speed="470 об/мин", mcs="U2",
)}
</tbody></table></article></section>
</main></body></html>
"""


def test_it_reads_setups_operations_and_tool_catalog() -> None:
    card = parse_card(CARD)

    assert card.format == CARD_FORMAT
    assert card.designation == "ДЕТАЛЬ-ТЕСТ"
    assert card.date == "03.12.2026 14:45"
    assert card.stock_lwh_mm == (110.0, 155.0, 80.0)
    assert card.total_time_s == 102 + 60 + 18 + 114
    assert [(setup.id, setup.label, setup.time_s) for setup in card.setups] == [
        ("U1", "УСТАНОВ1", 180),
        ("U2", "УСТАНОВ2", 120),
    ]
    first, second = card.setups
    assert first.datum == {"X": "10"}
    assert first.tool_names == ["CHAMFER10", "MILL63R6", "MILL8"]
    assert second.tool_names == []
    assert [
        (operation.id, operation.template, operation.family, operation.tool_change)
        for operation in first.operations
    ] == [
        ("U1/01", "FACE_MILL_ZIGZAG", "face_milling", True),
        ("U1/02", "CAVITY_MILL", "cavity_roughing", True),
        ("U1/03", "PLANAR_DEBURRING", "deburring", True),
    ]
    cavity = first.operations[1]
    assert (cavity.tool_number, cavity.tool_name, cavity.cutcom, cavity.tag) == (
        4,
        "MILL8",
        "D4",
        "7",
    )
    assert (cavity.z_min_mm, cavity.time_s) == (-40.0, 60)
    assert (cavity.stock_wall_mm, cavity.stock_floor_mm) == (0.3, 0.1)
    facing = first.operations[0]
    assert (facing.feed_mm_min, facing.rpm) == (800.0, 600.0)
    assert second.operations[0].name == "01_DRILLING_COPY_1"


def test_it_describes_tools_by_their_names() -> None:
    tools = {tool.name: tool for tool in parse_card(CARD).tools}

    # Номер T может повторяться: каталог хранит все инструменты проекта.
    assert len(tools) == 8
    assert tools["MILL63R6"].model_dump(exclude={"cutcom"}) == {
        "number": 6,
        "name": "MILL63R6",
        "kind": "end",
        "diameter_mm": 63.0,
        "corner_radius_mm": 6.0,
        "pitch_mm": None,
    }
    assert (tools["MILL8"].kind, tools["MILL8"].diameter_mm) == ("end", 8.0)
    assert (tools["MILL20R08"].diameter_mm, tools["MILL20R08"].corner_radius_mm) == (
        20.0,
        0.8,
    )
    assert (tools["S12.2"].kind, tools["S12.2"].diameter_mm) == ("drill", 12.2)
    assert (tools["SPOT10"].kind, tools["CHAMFER10"].kind) == ("spot", "chamfer")
    assert (tools["BALL8"].kind, tools["BALL8"].diameter_mm) == ("ball", 8.0)
    assert (tools["THREAD1.5"].kind, tools["THREAD1.5"].pitch_mm) == ("thread", 1.5)
    assert tools["THREAD1.5"].diameter_mm is None


@pytest.mark.parametrize(
    ("name", "template", "family"),
    [
        ("05_CAVITY_MILL_COPY_1_COPY_COPY_2", "CAVITY_MILL", "cavity_roughing"),
        (
            "02_ZLEVEL_PROFILE_STEEP_COPY_COPY_1",
            "ZLEVEL_PROFILE_STEEP",
            "wall_finishing",
        ),
        ("06_PLANAR_PROFILING_1", "PLANAR_PROFILING", "wall_finishing"),
        ("07_FLOW_MILL_REF_TOOL", "FLOW_MILL_REF_TOOL", "surface_3d"),
        ("01_HOLE_MILLING", "HOLE_MILLING", "hole_milling"),
        ("03_DRILLING_COPY_1", "DRILLING", "drilling"),
        ("02_SPOT_DRILLING_COPY", "SPOT_DRILLING", "spot_drilling"),
        ("04_THREAD_MILLING_COPY", "THREAD_MILLING", "thread_milling"),
        ("01_PLANAR_DEBURRING", "PLANAR_DEBURRING", "deburring"),
        ("CUSTOM_OP", "CUSTOM_OP", "other"),
    ],
)
def test_it_names_the_nx_template_and_its_family(
    name: str, template: str, family: str
) -> None:
    assert operation_template(name) == template
    assert cam_family(template) == family


def test_it_refuses_a_card_without_stock_or_with_an_unknown_tool() -> None:
    with pytest.raises(ValueError, match="размер заготовки"):
        parse_card(CARD.replace("Д×Ш×В 110 × 155 × 80 мм", "—"))
    with pytest.raises(ValidationError, match="отсутствует в каталоге"):
        parse_card(
            CARD.replace('data-column-id="tool">S12.2', 'data-column-id="tool">S99')
        )


def test_it_builds_a_route_reference_with_linked_faces() -> None:
    reference = SetupReference.model_validate(
        to_setup_reference(
            parse_card(CARD),
            step_sha256="a" * 64,
            geometry_links=[
                {
                    "operation_id": "U2/01",
                    "step_face_ids": [9, 3, 5],
                    "diameter_mm": 12.2,
                    "review_status": "candidate",
                    "evidence": "Тест",
                }
            ],
            manual_links=[
                {
                    "operation_id": "U1/02",
                    "step_face_ids": [20],
                    "status": "candidate",
                    "evidence": "Тест",
                }
            ],
        )
    )

    assert reference.part.designation == "ДЕТАЛЬ-ТЕСТ"
    assert reference.stock.length_width_height_mm == (110.0, 155.0, 80.0)
    assert [
        [operation.id for operation in setup.operations] for setup in reference.setups
    ] == [
        ["U1/01", "U1/02", "U1/03"],
        ["U2/01"],
    ]
    assert reference.setups[0].operations[1].cam_name == "02_CAVITY_MILL_COPY_1_COPY_2"
    assert reference.geometry_links[0].step_face_ids == (3, 5, 9)
    assert reference.manual_links[0].operation_id == "U1/02"


def test_it_compares_card_time_with_the_quote_route() -> None:
    def step(
        step_id: str,
        code: str,
        volume: float,
        area: float,
        status: str,
        **extra: object,
    ) -> dict[str, Any]:
        candidates = (
            [
                {
                    "center_code": "MC1",
                    "center_name": "Станок",
                    "selected_tool": "Фреза Ø63",
                    "machine_rate_per_min": "35.0",
                }
            ]
            if status != "incompatible"
            else []
        )
        return {
            "feature_id": step_id,
            "operation_code": code,
            "volume_mm3": volume,
            "finish_area_mm2": area,
            "requirements": {},
            "resources": {"status": status, "candidates": candidates},
        } | extra

    quote = {
        "id": 7,
        "name": "Эталон",
        "request": {"plate_dimensions_mm": [108.0, 124.0, 72.0]},
        "result": {
            "stock_box_mm": [108.0, 124.0, 72.0],
            "machine_time_min": 40.0,
            "setup_time_min": 10.0,
            "price_per_part": None,
            "operations": [
                {
                    "code": "MILL_CNC_FACE",
                    "execution": "machine",
                    "route_step_ids": ["exterior-1"],
                    "time_lines": [
                        {"phase": "cutting", "minutes": 2.0},
                        {"phase": "auxiliary", "minutes": 1.0},
                    ],
                },
                {
                    "code": "MILL_CNC_D16",
                    "execution": "machine",
                    "route_step_ids": ["exterior-2", "prismatic-1"],
                    "time_lines": [{"phase": "cutting", "minutes": 5.0}],
                },
            ],
            "report": {
                "mesh_route": {
                    "chip_volume_balance": {
                        "exact_removed_mm3": 30000.0,
                        "residual_mm3": 5000.0,
                    },
                    "features": [
                        step(
                            "exterior-1",
                            "face_milling",
                            12000.0,
                            2000.0,
                            "compatible",
                            requirements={"min_tool_diameter_mm": 50.0},
                        ),
                        step(
                            "exterior-2",
                            "profile_milling",
                            8000.0,
                            1000.0,
                            "incompatible",
                        ),
                        step(
                            "prismatic-1",
                            "face_milling",
                            10000.0,
                            500.0,
                            "setup_review",
                        ),
                        step("review", "review", 5000.0, 3000.0, "none"),
                    ],
                },
                "recognition": {"setups": [{"setup_id": "S-01"}, {"setup_id": "S-02"}]},
                "setup_reference": {
                    "status": "compared",
                    "comparison": {
                        "setup_counts": {"sheet": 2, "calculation": 2},
                        "operation_counts": {"sheet": 4, "calculation": 4},
                        "unlinked_sheet_operations": ["U1/02"],
                    },
                },
            },
        },
    }
    report = compare_card(parse_card(CARD), quote)

    assert report["totals"] == {
        "card_setups": 2,
        "card_operations": 4,
        "card_cycle_min": 4.9,
        "route_setups": 2,
        "route_steps": 4,
        "route_cutting_min": 2.0,
        "route_machine_min": 40.0,
        "route_setup_min": 10.0,
        "removed_cm3": 30.0,
        "residual_cm3": 5.0,
        "price_per_part": None,
    }
    families = {row["family"]: row for row in report["families"]}
    assert list(families) == [
        "face_milling",
        "cavity_roughing",
        "drilling",
        "deburring",
        "review",
    ]
    assert (
        families["face_milling"]["card_time_min"],
        families["face_milling"]["implied_rate"],
    ) == (1.7, 7.06)
    # Боковая плоскость без запаса места относится к черновой выборке.
    assert (
        families["cavity_roughing"]["route_steps"],
        families["cavity_roughing"]["route_removed_cm3"],
    ) == (2, 18.0)
    # Групповая норма не делится между переходами.
    assert families["cavity_roughing"]["route_time_min"] == 0.0
    assert (
        families["drilling"]["card_operations"],
        families["drilling"]["route_steps"],
    ) == (1, 0)
    assert (
        families["review"]["route_steps"],
        families["review"]["route_removed_cm3"],
    ) == (1, 5.0)
    assert report["tools"]["route"] == [
        {
            "center": "MC1",
            "tool": "Фреза Ø63",
            "steps": 1,
            "families": {"face_milling": 1},
        }
    ]
    assert report["equipment"]["steps_without_resource"] == {
        "incompatible": 1,
        "none": 1,
        "setup_review": 1,
    }
    assert report["reference"] == {
        "status": "compared",
        "setup_counts": {"sheet": 2, "calculation": 2},
        "operation_counts": {"sheet": 4, "calculation": 4},
        "unlinked": 1,
    }
    markdown = render_markdown(report)
    assert "| Установы | 2 | 2 |" in markdown
    assert "| Переходы | 4 | 4 |" in markdown
    assert "| Сверление | 1 | 1.9 | 0 | 0.0 | 0.0 | 0.0 | — |" in markdown


def test_reference_sample_card_keeps_its_control_numbers() -> None:
    card = SetupCard.model_validate_json(
        (_FIXTURES / "setup-card-nvr262904209AA.json").read_bytes()
    )

    assert card.source and card.source.file_name == "расчет-NVR262904209AA_stp.html"
    assert card.designation == "расчет-NVR262904209AA_stp"
    assert card.stock_lwh_mm == (110.0, 155.0, 80.0)
    assert [setup.id for setup in card.setups] == ["U1", "U2", "U3", "U4", "U5"]
    assert [len(setup.operations) for setup in card.setups] == [12, 8, 8, 4, 10]
    assert card.total_time_s == 30196
    assert sum(operation.tool_change for operation in card.setups[0].operations) == 9
    templates: dict[str, int] = {}
    for setup in card.setups:
        for operation in setup.operations:
            templates[operation.template] = templates.get(operation.template, 0) + 1
    assert templates == {
        "FACE_MILL_ZIGZAG": 2,
        "SPOT_DRILLING": 2,
        "DRILLING": 3,
        "CAVITY_MILL": 9,
        "ZLEVEL_PROFILE_STEEP": 4,
        "CURVE_DRIVE": 8,
        "PLANAR_DEBURRING": 2,
        "HOLE_MILLING": 1,
        "THREAD_MILLING": 2,
        "FLOW_MILL_REF_TOOL": 1,
        "AXIS_DEBURRING": 2,
        "PLANAR_PROFILING": 6,
    }
    assert len(card.tools) == 18
    links = json.loads(
        (_FIXTURES / "setup-card-nvr262904209AA-links.json").read_text(encoding="utf-8")
    )
    reference = SetupReference.model_validate(
        to_setup_reference(card, step_sha256=_SAMPLE_SHA256, **links)
    )
    assert [link.operation_id for link in reference.geometry_links] == ["U2/03"]
    assert reference.geometry_links[0].step_face_ids == (3, 5, 7, 9)
    assert [
        (link.operation_id, link.step_face_ids) for link in reference.manual_links
    ] == [("U4/01", (20,))]
    assert sum(len(setup.operations) for setup in reference.setups) == 42

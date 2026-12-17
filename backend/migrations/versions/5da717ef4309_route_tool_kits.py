"""Link existing machines and stock tooling for costed route selection."""

import json

import sqlalchemy as sa
from alembic import op

revision = "5da717ef4309"
down_revision = "0e8461bb731d"
branch_labels = None
depends_on = None

# Narrow costing envelopes for standard fixtures, not machine travel limits.
# CK6150: https://www.schmz.ru/ck6150
# PCLNR 2525M12: https://eshop.boehlerit.com/products/6406235/
# Z5045C/1 and supplied chuck/vice:
# https://www.bhavyamachinetools.com/products/all-geared-pillar-z5045-c-z5045-c-1
CHUCK = "Трёхкулачковый патрон, штатные кулачки CK6150V"
CAPABILITIES = {
    "EQ_CK6150V": [
        {
            "process": "turning",
            "workholding": CHUCK,
            "max_part_diameter_mm": 160,
            "max_part_length_mm": 120,
            "tools": [{
                "name": "PCLNR 2525M12 + CNMG 120408-PM",
                "iso_groups": ["P"],
                "registry_item_ids": [1, 4],
            }],
        },
    ],
    "EQ_Z5045C_1": [
        {
            "process": "drilling",
            "workholding": "Штатные тиски и сверлильный патрон Z5045C/1",
            "max_part_diameter_mm": 80,
            "max_part_length_mm": 80,
            "tools": [{
                "name": "Спиральное сверло HSS-Co Ø5",
                "iso_groups": ["P"],
                "registry_item_ids": [13],
                "min_diameter_mm": 5,
                "max_diameter_mm": 5,
                "reach_mm": 15,
            }],
        },
    ],
}
TOOL_GROUPS = {1: ["P"], 2: ["M", "S"], 9: ["P"], 11: ["N"], 12: ["P"], 13: ["P"]}
MILL_GEOMETRY = {
    9: {"milling_diameter_mm": 10, "max_milling_depth_mm": 22},
    10: {"milling_diameter_mm": 6},
    11: {"milling_diameter_mm": 12, "max_milling_depth_mm": 30},
}


def upgrade() -> None:
    for code, capabilities in CAPABILITIES.items():
        op.execute(sa.text("""
            UPDATE work_centers SET route_capabilities = CAST(:capabilities AS JSON)
            WHERE code = :code AND deleted_at IS NULL AND route_capabilities IS NULL
        """).bindparams(
            code=code, capabilities=json.dumps(capabilities, ensure_ascii=False)
        ))
    # The seeded S and blade life for SAW_CUT are for structural steel.
    op.execute(sa.text("""
        UPDATE work_centers
        SET route_capabilities = CAST(
            jsonb_set(
                CAST(route_capabilities AS JSONB), '{0,tools,0,iso_groups}', '["P"]'
            ) AS JSON
        )
        WHERE code = 'EQ_HBS_320' AND deleted_at IS NULL
          AND route_capabilities -> 1 IS NULL
          AND route_capabilities -> 0 ->> 'process' = 'sawing'
          AND route_capabilities -> 0 -> 'tools' -> 0 ->> 'name' = :blade
          AND route_capabilities -> 0 -> 'tools' -> 0 -> 'iso_groups' IS NULL
    """).bindparams(blade="Биметаллическое полотно M42 2740×27×0,9 мм"))
    for item_id, groups in TOOL_GROUPS.items():
        op.execute(sa.text("""
            UPDATE tool_registry_items
            SET data = CAST(CAST(data AS JSONB) || CAST(:groups AS JSONB) AS JSON)
            WHERE id = :item_id AND NOT jsonb_exists(CAST(data AS JSONB), 'iso_groups')
        """).bindparams(item_id=item_id, groups=json.dumps({"iso_groups": groups})))
    for item_id, geometry in MILL_GEOMETRY.items():
        op.execute(sa.text("""
            UPDATE tool_registry_items
            SET data = CAST(CAST(:geometry AS JSONB) || CAST(data AS JSONB) AS JSON)
            WHERE id = :item_id
        """).bindparams(item_id=item_id, geometry=json.dumps(geometry)))
    op.execute(sa.text("UPDATE nsi_revision SET revision = revision + 1 WHERE id = 1"))


def downgrade() -> None:
    # Equipment passports and registry entries may have been edited in the catalog.
    pass

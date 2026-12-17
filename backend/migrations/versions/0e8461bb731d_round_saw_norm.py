"""Add the reference band-saw rate and equipment limits for round stock."""

import json

import sqlalchemy as sa
from alembic import op

revision = "0e8461bb731d"
down_revision = "f31c8e194a26"
branch_labels = None
depends_on = None

# Realrez HBS 320: straight cut Ø260, quick-clamping vice, stop up to 250 mm.
# https://realrez.ru/product/lentochnopilnyy-stanok-realrez-hbs-320
CAPABILITY = {
    "process": "sawing",
    "workholding": "Штатные быстрозажимные тиски и упор HBS 320",
    "max_part_diameter_mm": 260,
    "max_part_length_mm": 250,
    "tools": [{"name": "Биметаллическое полотно M42 2740×27×0,9 мм"}],
}


def upgrade() -> None:
    op.execute(sa.text("""
        UPDATE work_centers SET route_capabilities = CAST(:capabilities AS JSON)
        WHERE code = 'EQ_HBS_320' AND deleted_at IS NULL AND route_capabilities IS NULL
    """).bindparams(capabilities=json.dumps([CAPABILITY], ensure_ascii=False)))
    # 40 см²/мин и 820 резов Ø100 для сталей 20–45 дают ~1610 минут полотна.
    # https://stankotorg.ru/rekomendacii-saw.htm
    # S = 0,40 дм²/мин. Q = 16 см³/мин при учётном пропиле 4 мм.
    # Тпз 12 мин — расчётное допущение из пресета t1-costing-v1.
    # https://realrez.ru/product/pila-lentochnaya-realrez-m42-27-mm-2740-mm-shag-23
    op.execute(sa.text("""
        WITH new_operation AS (
            INSERT INTO operations (
                code, name, operation_type, work_center_group, setup_time_base_min
            )
            SELECT 'SAW_CUT', 'Отрезка круглого проката', 'SAWING', group_code, 12.0
            FROM work_centers WHERE code = 'EQ_HBS_320' AND deleted_at IS NULL
            ON CONFLICT (code) DO NOTHING
            RETURNING id
        ), new_rate AS (
            INSERT INTO operation_performance_rates (
                operation_id, material_iso_group, q_rough_cm3_min, s_finish_dm2_min
            ) SELECT id, 'P', 16.0, 0.4 FROM new_operation
        )
        INSERT INTO tool_baskets (
            operation_group, material_iso_group, tool_set_cost, tool_life_min,
            regrindable
        ) SELECT 'SAW_CUT', 'P', 3471.00, 1610.00, false FROM new_operation
        ON CONFLICT DO NOTHING
    """))
    op.execute(sa.text("UPDATE nsi_revision SET revision = revision + 1 WHERE id = 1"))


def downgrade() -> None:
    # Нормы и паспорт редактируются в НСИ и могут содержать изменения технолога.
    pass

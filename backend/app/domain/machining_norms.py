from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict


class MachiningNormsV1(BaseModel):
    """Исходные параметры проекта для оценки без производственной калибровки."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1] = 1
    source: Literal["Исходные правила расчёта проекта"] = (
        "Исходные правила расчёта проекта"
    )
    calibration_status: Literal["unverified"] = "unverified"
    auxiliary_time_multiplier: float = 1.08
    reinstallation_min_per_part: float = 15.0
    drill_approach_mm: float = 2.0
    drill_medium_ld: float = 3.0
    drill_critical_ld: float = 5.0
    drill_medium_multiplier: float = 1.35
    drill_critical_multiplier: float = 1.75
    template_radial_allowance_mm: float = 2.5
    template_face_allowance_mm: float = 2.5
    template_cut_width_mm: float = 3.0
    model_allowance_mm: float = 3.0
    round_allowance_limits_mm: tuple[float, float] = (50.0, 120.0)
    round_diameter_allowances_mm: tuple[float, float, float] = (2.0, 3.0, 4.0)
    round_saw_kerf_mm: float = 4.0
    round_end_facing_mm: float = 2.0
    scrap_recovery_fraction: Decimal = Decimal("0.7")
    tool_regrind_replacement_fraction: Decimal = Decimal("0.6")
    tool_regrind_count: int = 2
    tool_replacement_multiplier: Decimal = Decimal("1.05")
    phase_split_kim: float = 0.60
    phase_split_diameter_delta_mm: float = 30.0
    finish_ra_limit_um: float = 1.6
    round_axis_relative_tolerance: float = 0.05
    rotational_inertia_relative_tolerance: float = 0.04
    rotational_section_cv_limit: float = 0.03
    approach_vector_round_digits: int = 2
    approach_axis_aligned_cos: float = 0.995
    axial_bore_origin_tolerance_mm: float = 0.5
    turning_speed_relative_tolerance: Decimal = Decimal("0.02")
    turning_speed_absolute_tolerance_m_min: Decimal = Decimal("1")


MACHINING_NORMS_V1 = MachiningNormsV1()

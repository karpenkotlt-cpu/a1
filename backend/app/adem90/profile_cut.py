"""Раскрой круглых и квадратных профилей по 00000343.alg."""

import math
from decimal import Decimal

from app.domain.dto.adem90 import (
    AdemProfileCutDTO,
    AdemProfileCutRequestDTO,
    AdemProfileCutVariantDTO,
)
from app.domain.engine.stock_procurement import bar_piece_capacity


def profile_cut_case(
    request: AdemProfileCutRequestDTO, version: str
) -> AdemProfileCutDTO:
    inner = (
        Decimal(0)
        if request.wall_mm is None
        else request.outer_mm - 2 * request.wall_mm
    )
    area = request.outer_mm**2 - inner**2
    if request.profile.startswith("round"):
        area *= Decimal(str(math.pi)) / 4
    density_kg_mm = (
        None
        if request.density_g_cm3 is None
        else area * request.density_g_cm3 / 1_000_000
    )
    if request.linear_kg_m is not None:
        kg_mm = request.linear_kg_m / 1000
        method = "linear"
    else:
        assert density_kg_mm is not None
        kg_mm = density_kg_mm
        method = "density"

    pitch = request.blank_length_mm + request.cut_width_mm
    blank_mass = request.blank_length_mm * kg_mm
    density_blank = (
        None if density_kg_mm is None else request.blank_length_mm * density_kg_mm
    )
    variants = []
    for length in sorted(request.bar_lengths_mm):
        pieces = bar_piece_capacity(length, pitch, request.clamp_allowance_mm)
        total = length - pieces * pitch
        variants.append(
            AdemProfileCutVariantDTO(
                bar_length_mm=length,
                pieces_per_bar=pieces,
                total_remainder_mm=total,
                free_remainder_mm=max(Decimal(0), total - request.clamp_allowance_mm),
                norm_with_remainder_kg=length * kg_mm / pieces if pieces else None,
            )
        )
    return AdemProfileCutDTO(
        package_version=version,
        section_area_mm2=area,
        mass_method=method,
        blank_mass_kg=blank_mass,
        density_blank_mass_kg=density_blank,
        mass_difference_kg=(
            blank_mass - density_blank
            if method == "linear" and density_blank is not None
            else None
        ),
        norm_without_remainder_kg=pitch * kg_mm,
        variants=variants,
        sources={
            "section_area_mm2": "ADEM · 00000343.alg",
            "blank_mass_kg": "ADEM · CalculateMZ.alg",
            "variants": "ADEM · 00000343.alg",
        },
    )

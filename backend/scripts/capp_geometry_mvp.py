"""Stand-alone quotation geometry example. Run with --help for input options."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from app.domain.engine.step_brep import box_stock, removal_volume
from app.services.step_worker import read_step_report


def finite_number(value: str) -> float:
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise argparse.ArgumentTypeError("expected a finite nonnegative number")
    return result


def stl_report(path: Path, unit: str, allowance: float) -> dict:
    import numpy as np
    import trimesh

    scale = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "inch": 25.4}[unit]
    mesh = trimesh.load_mesh(path, process=False)
    mesh.apply_scale(scale)
    if not np.isfinite(mesh.vertices).all():
        raise ValueError("STL contains nonfinite coordinates")
    mesh.process(validate=True)
    if not mesh.is_volume or mesh.body_count != 1:
        raise ValueError("expected one watertight oriented mesh body")
    part_volume = float(mesh.volume)
    stock = box_stock(mesh.bounds, allowance)
    return {
        "part_family": "undetermined",
        "input_unit": unit,
        "bounds_mm": mesh.bounds.tolist(),
        "stock": stock,
        "part_volume_mm3": part_volume,
        "nominal_removal_mm3": removal_volume(stock["volume_mm3"], part_volume),
        "features": [],
        "operation_candidates": [],
        "review": ["stl_volume_only", "mesh_self_intersections_not_checked"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument(
        "--allowance-mm",
        type=finite_number,
        default=0.0,
        help="assumed stock allowance per side (default: 0)",
    )
    parser.add_argument("--stl-unit", choices=["mm", "cm", "m", "inch"])
    args = parser.parse_args()
    try:
        suffix = args.model.suffix.lower()
        if suffix in (".step", ".stp"):
            result = read_step_report(args.model, args.allowance_mm)
        elif suffix == ".stl" and args.stl_unit:
            result = stl_report(args.model, args.stl_unit, args.allowance_mm)
        else:
            raise ValueError("expected .step, .stp, or .stl with --stl-unit")
        print(json.dumps({"units": "mm", **result}, indent=2, allow_nan=False))
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        parser.exit(2, f"error: {exc}\n")


if __name__ == "__main__":
    main()

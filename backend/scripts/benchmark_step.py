"""Measure STEP geometry latency under a fixed number of parallel requests."""

import argparse
import hashlib
import json
import os
import platform
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from functools import partial
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from time import perf_counter
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.core.config import settings
from app.domain.dto.recognition import StepAssemblyCatalog
from app.services.mesh_route import analyze_prismatic, route_to_dto, suggest_route
from app.services.model_pipeline import StlValidationError
from app.services.part_recognition import recognize_part
from app.services.step_import import (
    StepImportError,
    StepWorkerTiming,
    prepare_step_upload,
)
from scripts.benchmark_metrics import FULL_TARGET_SECONDS, summarize

Profile = Literal["fast", "route"]
Positive = Annotated[float, Field(gt=0)]
FAST_TARGET_SECONDS = 1.2


class BenchCase(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    name: str = Field(min_length=1)
    step: Path
    revision_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    occurrence_id: str | None = Field(
        default=None, max_length=128, pattern=r"^[1-9][0-9]*(\.[1-9][0-9]*)*$"
    )
    plate_dimensions_mm: tuple[Positive, Positive, Positive] | None = None


Manifest = Annotated[list[BenchCase], Field(min_length=1)]


@dataclass(frozen=True)
class Sample:
    case: str
    seconds: float
    status: str
    volume_balance_status: str | None = None
    residual_ratio_pct: float | None = None
    review_required: bool | None = None
    detail: str | None = None
    preparation_seconds: float | None = None
    worker_timings: tuple[StepWorkerTiming, ...] = ()


def load_inputs(manifest: Path) -> tuple[str, list[tuple[BenchCase, bytes]]]:
    raw = manifest.read_bytes()
    cases = TypeAdapter(Manifest).validate_json(raw.decode("utf-8-sig"))
    if len({case.name for case in cases}) != len(cases):
        raise ValueError("Имена сценариев должны быть уникальны.")
    inputs = []
    for case in cases:
        data = (manifest.parent / case.step).read_bytes()
        if hashlib.sha256(data).hexdigest() != case.revision_sha256:
            raise ValueError(f"{case.name}: SHA-256 исходного STEP изменился.")
        inputs.append((case, data))
    return hashlib.sha256(raw).hexdigest(), inputs


def measure(item: tuple[BenchCase, bytes], *, profile: Profile) -> Sample:
    case, data = item
    started = perf_counter()
    timings: list[StepWorkerTiming] = []
    try:
        prepared = prepare_step_upload(
            data,
            case.occurrence_id,
            case.revision_sha256 if case.occurrence_id else None,
            timings=timings,
        )
        preparation_seconds = perf_counter() - started
        if isinstance(prepared, StepAssemblyCatalog):
            raise StepImportError(
                "assembly_selection_required", "Укажите позицию сборки в манифесте."
            )
        stl, mesh, step = prepared
        if not mesh.valid_for_calculation:
            raise StlValidationError("Сетка не пригодна для расчёта.")
        route = None
        plate = case.plate_dimensions_mm if profile == "route" else None
        if plate is not None:
            if any(
                size + 1e-6 < part
                for size, part in zip(plate, step.brep.extents_mm, strict=True)
            ):
                raise ValueError("Габариты заготовки меньше габаритов STEP.")
            if analysis := analyze_prismatic(stl, mesh, plate):
                route = route_to_dto(
                    analysis.plan, analysis.balance, stl=stl, step_source=step.source
                )
        elif profile == "route":
            route = suggest_route(stl, mesh, step_source=step.source)

        model = recognize_part(
            uuid4(), stl, mesh, route, step=step, plate_dimensions_mm=plate
        )
        balance = model.volume_balance
        return Sample(
            case.name,
            perf_counter() - started,
            "route_unmeasured"
            if profile == "route"
            and (balance is None or balance.status == "unmeasured")
            else "ok",
            balance.status if balance else None,
            balance.residual_ratio_pct if balance else None,
            model.review_required,
            preparation_seconds=preparation_seconds,
            worker_timings=tuple(timings),
        )
    except StepImportError as exc:
        return Sample(
            case.name,
            perf_counter() - started,
            exc.code,
            detail=str(exc),
            worker_timings=tuple(timings),
        )
    except (OSError, ValueError, StlValidationError) as exc:
        return Sample(
            case.name,
            perf_counter() - started,
            type(exc).__name__,
            detail=str(exc),
            worker_timings=tuple(timings),
        )


def package_version(package: str) -> str | None:
    try:
        return version(package)
    except PackageNotFoundError:
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--profile", choices=["fast", "route"], default="fast")
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--warmups", type=int, default=1, help="Warm-up passes")
    parser.add_argument("--repeats", type=int, default=10, help="Measured passes")
    parser.add_argument("--output", type=Path, help="Write the JSON report to a file")
    args = parser.parse_args()
    if args.concurrency < 1 or args.repeats < 1 or args.warmups < 0:
        parser.error("concurrency and repeats must be positive, warmups non-negative")
    try:
        manifest_hash, inputs = load_inputs(args.manifest)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    worker = partial(measure, profile=args.profile)
    with ThreadPoolExecutor(max_workers=args.concurrency) as executor:
        warmups = list(executor.map(worker, inputs * args.warmups))
        samples = list(executor.map(worker, inputs * args.repeats))
    statistics = summarize(samples)
    complete = all(sample.status == "ok" for sample in [*warmups, *samples])
    p95 = statistics["p95_success_seconds"]
    fast_threshold = None
    if args.profile == "fast":
        fast_threshold = "not_evaluable"
        if complete and isinstance(p95, float):
            fast_threshold = "met" if p95 <= FAST_TARGET_SECONDS else "exceeded"

    output = {
        "status": "complete" if complete else "incomplete",
        "profile": args.profile,
        "manifest_sha256": manifest_hash,
        "cases": [case.model_dump(mode="json") for case, _ in inputs],
        "load": {
            "concurrency": args.concurrency,
            "warmup_passes": args.warmups,
            "measured_passes": args.repeats,
        },
        "environment": {
            "system": platform.platform(),
            "machine": platform.machine(),
            "logical_cpu_count": os.cpu_count(),
            "python": platform.python_version(),
            "packages": {
                name: package_version(name)
                for name in ("cadquery-ocp-novtk", "trimesh", "manifold3d", "numpy")
            },
            "step_worker_timeout_seconds": settings.step_timeout_s,
            "step_worker_memory_mb": settings.step_worker_memory_mb,
        },
        "summary": statistics,
        "by_case": {
            case.name: summarize(
                [sample for sample in samples if sample.case == case.name]
            )
            for case, _ in inputs
        },
        "fast_threshold": {
            "target_seconds": FAST_TARGET_SECONDS,
            "status": fast_threshold,
        },
        "full_cycle_with_collisions": {
            "target_seconds": FULL_TARGET_SECONDS,
            "status": "blocked",
            "reason": "full_cam_benchmark_pending",
        },
        "warmups": [asdict(sample) for sample in warmups],
        "samples": [asdict(sample) for sample in samples],
    }
    report = json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False)
    if args.output is None:
        print(report)
    else:
        try:
            args.output.write_text(f"{report}\n", encoding="utf-8")
        except OSError as exc:
            parser.exit(2, f"{exc}\n")
    if not complete or fast_threshold == "exceeded":
        raise SystemExit(1)


if __name__ == "__main__":
    main()

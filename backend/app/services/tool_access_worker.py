"""Check fixed-axis tool approaches against revision-bound STL geometry."""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.config import settings
from app.domain.dto.recognition import PartRecognitionResult
from app.domain.dto.tool_access import AxialMotion, ToolAssembly

if TYPE_CHECKING:
    from manifold3d import Manifold

NonEmpty = Annotated[str, Field(min_length=1)]


class MeshFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stl: Path
    revision_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class AccessCase(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: NonEmpty
    setup_id: NonEmpty
    operation_id: NonEmpty
    source_reference: NonEmpty
    finished_part: MeshFile
    workpiece: MeshFile
    fixtures: dict[NonEmpty, MeshFile]
    allowed_removal: MeshFile | None = None
    motion: AxialMotion
    tool: ToolAssembly


class AccessManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    cases: list[AccessCase] = Field(min_length=1)

    @model_validator(mode="after")
    def distinct_names(self) -> AccessManifest:
        if len({case.name for case in self.cases}) != len(self.cases):
            raise ValueError("Имена сценариев должны быть уникальны.")
        return self


def evaluate_manifest(
    manifest: AccessManifest,
    root: Path,
    recognition: PartRecognitionResult | None = None,
) -> dict[str, object]:
    from app.domain.engine.tool_access import (
        VOLUME_TOLERANCE_MM3,
        check_tool_access,
        read_closed_stl,
    )

    @lru_cache(maxsize=12)
    def load_mesh(path: Path, sha256: str) -> Manifold:
        limit = settings.scad_max_stl_mb * 1024 * 1024
        try:
            with path.open("rb") as file:
                data = file.read(limit + 1)
        except OSError as exc:
            raise ValueError(f"{path.name}: файл STL недоступен.") from exc
        if len(data) > limit:
            raise ValueError(f"{path.name}: STL больше лимита.")
        if hashlib.sha256(data).hexdigest() != sha256:
            raise ValueError(f"{path.name}: SHA-256 исходной сетки изменился.")
        try:
            return read_closed_stl(data)
        except ValueError as exc:
            raise ValueError(f"{path.name}: {exc}") from exc

    def load(reference: MeshFile) -> Manifold:
        return load_mesh(root / reference.stl, reference.revision_sha256)

    operations: set[tuple[str, str]] = set()
    if recognition is not None:
        operations = {
            (setup.setup_id, operation.op_id)
            for setup in recognition.setups
            for operation in setup.operations
        }
    cases: list[dict[str, object]] = []
    for case in manifest.cases:
        started = perf_counter()
        row = case.model_dump(mode="json")
        try:
            if recognition is not None:
                if case.finished_part.revision_sha256 != recognition.source.mesh_sha256:
                    raise ValueError(
                        "Сетка готовой детали отличается от снимка расчёта."
                    )
                if (case.setup_id, case.operation_id) not in operations:
                    raise ValueError("Переход отсутствует в указанном установе снимка.")
            collisions = check_tool_access(
                case.motion,
                case.tool,
                finished_part=load(case.finished_part),
                workpiece=load(case.workpiece),
                fixtures={
                    key: load(reference) for key, reference in case.fixtures.items()
                },
                allowed_removal=load(case.allowed_removal)
                if case.allowed_removal
                else None,
            )
        except (OSError, ValueError, RuntimeError, ArithmeticError) as exc:
            row.update(status="incomplete", detail=str(exc), collisions=[])
        else:
            row.update(
                status="blocked" if collisions else "clear",
                collisions=[asdict(collision) for collision in collisions],
            )
        row["seconds"] = perf_counter() - started
        cases.append(row)
    statuses = {row["status"] for row in cases}
    status = (
        "incomplete"
        if "incomplete" in statuses
        else "blocked"
        if "blocked" in statuses
        else "clear"
    )
    return {
        "status": status,
        "scope": "fixed_axis_axial_sweep",
        "calculation_source": (
            recognition.source.model_dump(mode="json", exclude={"face_triangle_ranges"})
            if recognition is not None
            else None
        ),
        "intersection_tolerance_mm3": VOLUME_TOLERANCE_MM3,
        "cases": cases,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, nargs="?")
    parser.add_argument(
        "--schema", action="store_true", help="Print the input JSON schema"
    )
    parser.add_argument(
        "--calculation",
        type=Path,
        help="Verify model and operation against a calculation JSON",
    )
    parser.add_argument("--output", type=Path, help="Write the JSON result to a file")
    parser.add_argument("--memory-mb", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.schema and args.manifest is None:
        parser.error("Provide a manifest or --schema.")

    try:
        if args.memory_mb is not None:
            from app.services.step_worker import _limit_memory

            _limit_memory(args.memory_mb * 1024 * 1024)
        if args.schema:
            report = AccessManifest.model_json_schema()
        else:
            raw = args.manifest.read_bytes()
            manifest = AccessManifest.model_validate_json(raw.decode("utf-8-sig"))
            recognition = None
            if args.calculation is not None:
                payload = json.loads(args.calculation.read_bytes())
                result = payload.get("result", payload)
                recognition = PartRecognitionResult.model_validate(
                    result["report"]["recognition"]
                )
            report = evaluate_manifest(manifest, args.manifest.parent, recognition)
            report["manifest_sha256"] = hashlib.sha256(raw).hexdigest()
        encoded = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
        if args.output is None:
            print(encoded)
        else:
            args.output.write_text(f"{encoded}\n", encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        parser.exit(2, f"{exc}\n")
    if not args.schema and report["status"] != "clear":
        raise SystemExit(1)


if __name__ == "__main__":
    main()

"""Time STEP upload and calculation with axial tool checks through the HTTP API."""

import argparse
import hashlib
import json
import math
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from functools import partial
from pathlib import Path
from time import perf_counter
from typing import Annotated, Literal
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.domain.dto.calculation import CalculateRequestDTO
from app.domain.dto.recognition import PartRecognitionResult, RecognitionBalance
from app.domain.dto.tool_access import (
    AccessMeshReference,
    StepToolAccessCase,
    StepToolAccessPlan,
    ToolAccessReport,
)
from app.services.step_tool_access import tool_access_review_reasons
from app.services.tool_access_worker import AccessCase, AccessManifest, MeshFile
from scripts.benchmark_metrics import FULL_TARGET_SECONDS, p95_seconds, summarize

ExpectedStatus = Literal["clear", "blocked"]


class BenchCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    step: Path
    calculation: Path
    access: Path
    expected_checks: dict[str, ExpectedStatus]


@dataclass(frozen=True)
class PreparedCase:
    config: BenchCase
    step_data: bytes
    request: CalculateRequestDTO
    recognition: PartRecognitionResult
    access_cases: tuple[AccessCase, ...]
    calculation_sha256: str
    access_manifest_sha256: str


@dataclass(frozen=True)
class Sample:
    case: str
    seconds: float
    status: str
    phase: str
    upload_seconds: float | None = None
    calculation_seconds: float | None = None
    balance_status: str | None = None
    access_status: str | None = None
    draft_required: bool | None = None
    detail: str | None = None


class ApiFailure(ValueError):
    def __init__(self, response: httpx.Response) -> None:
        self.status = f"http_{response.status_code}"
        reason = response.headers.get("X-Recognition-Reason")
        super().__init__(
            f"HTTP {response.status_code}" + (f" ({reason})" if reason else "")
        )


def _object(response: httpx.Response) -> dict[str, object]:
    if not response.is_success:
        raise ApiFailure(response)
    value = response.json()
    if not isinstance(value, dict):
        raise ValueError("API вернул ответ без JSON-объекта.")
    return value


def load_inputs(
    manifest_path: Path,
) -> tuple[str, list[PreparedCase], dict[str, tuple[str, bytes]]]:
    raw = manifest_path.read_bytes()
    manifest = TypeAdapter(Annotated[list[BenchCase], Field(min_length=1)])
    cases = manifest.validate_json(raw.decode("utf-8-sig"))
    if len(cases) != len({case.name for case in cases}):
        raise ValueError("Имена сценариев должны быть уникальны.")
    root = manifest_path.parent
    inputs = []
    meshes: dict[str, tuple[str, bytes]] = {}
    for case in cases:
        calculation_raw = (root / case.calculation).read_bytes()
        snapshot = json.loads(calculation_raw)
        request = CalculateRequestDTO.model_validate(snapshot["request"])
        recognition = PartRecognitionResult.model_validate(
            snapshot["result"]["report"]["recognition"]
        )
        source = recognition.source
        if source.format != "step" or source.mesh_sha256 is None:
            raise ValueError(f"{case.name}: нужен снимок расчёта STEP.")
        stock = recognition.stock
        if stock is None or stock.type != "plate":
            raise ValueError(f"{case.name}: в снимке нужна заготовка из плиты.")
        step_data = (root / case.step).read_bytes()
        if hashlib.sha256(step_data).hexdigest() != source.revision_sha256:
            raise ValueError(f"{case.name}: ревизия STEP отличается от снимка.")
        access_path = root / case.access
        access_raw = access_path.read_bytes()
        access = AccessManifest.model_validate_json(access_raw.decode("utf-8-sig"))
        if set(case.expected_checks) != {entry.name for entry in access.cases}:
            raise ValueError(
                f"{case.name}: задайте исход для каждого сценария доступа."
            )
        operations = {
            (setup.setup_id, operation.op_id)
            for setup in recognition.setups
            for operation in setup.operations
        }
        for entry in access.cases:
            if entry.finished_part.revision_sha256 != source.mesh_sha256:
                raise ValueError(
                    f"{case.name}: сетка готовой детали отличается от снимка."
                )
            if (entry.setup_id, entry.operation_id) not in operations:
                raise ValueError(f"{case.name}: переход отсутствует в снимке.")
            references = [entry.workpiece, *entry.fixtures.values()]
            if entry.allowed_removal is not None:
                references.append(entry.allowed_removal)
            for reference in references:
                path = access_path.parent / reference.stl
                data = path.read_bytes()
                if hashlib.sha256(data).hexdigest() != reference.revision_sha256:
                    raise ValueError(f"{path.name}: ревизия STL изменилась.")
                if reference.revision_sha256 != source.mesh_sha256:
                    meshes.setdefault(reference.revision_sha256, (path.name, data))
        inputs.append(
            PreparedCase(
                case,
                step_data,
                request,
                recognition,
                tuple(access.cases),
                hashlib.sha256(calculation_raw).hexdigest(),
                hashlib.sha256(access_raw).hexdigest(),
            )
        )
    return hashlib.sha256(raw).hexdigest(), inputs, meshes


def _access_plan(
    item: PreparedCase, model_id: UUID, assets: dict[str, AccessMeshReference]
) -> StepToolAccessPlan:
    source = item.recognition.source
    mesh_sha = source.mesh_sha256
    stock = item.recognition.stock
    assert mesh_sha is not None and stock is not None
    operations = {
        (setup.setup_id, operation.op_id): operation
        for setup in item.recognition.setups
        for operation in setup.operations
    }

    def mesh(reference: MeshFile) -> AccessMeshReference:
        if reference.revision_sha256 == mesh_sha:
            return AccessMeshReference(stl_id=model_id, revision_sha256=mesh_sha)
        return assets[reference.revision_sha256]

    cases = []
    for entry in item.access_cases:
        operation = operations[entry.setup_id, entry.operation_id]
        cases.append(
            StepToolAccessCase(
                name=entry.name,
                setup_id=entry.setup_id,
                operation_id=entry.operation_id,
                operation_type=operation.type,
                target_feature_ids=operation.target_feature_ids,
                source_reference=entry.source_reference,
                workpiece=mesh(entry.workpiece),
                fixtures={name: mesh(ref) for name, ref in entry.fixtures.items()},
                allowed_removal=mesh(entry.allowed_removal)
                if entry.allowed_removal
                else None,
                motion=entry.motion,
                tool=entry.tool,
            )
        )
    dimensions = stock.profile_dimensions_mm
    return StepToolAccessPlan(
        step_sha256=source.revision_sha256,
        mesh_sha256=mesh_sha,
        occurrence_id=source.assembly_position.occurrence_id
        if source.assembly_position
        else None,
        plate_dimensions_mm=(
            dimensions["length"],
            dimensions["width"],
            dimensions["height"],
        ),
        cases=cases,
    )


def measure(
    item: PreparedCase, *, client: httpx.Client, assets: dict[str, AccessMeshReference]
) -> tuple[Sample, UUID | None]:
    source = item.recognition.source
    data = {}
    if source.assembly_position is not None:
        data = {
            "occurrence_id": source.assembly_position.occurrence_id,
            "revision_sha256": source.revision_sha256,
        }
    phase = "step_upload"
    started = perf_counter()
    model_id = None
    upload_seconds = calculation_seconds = None
    balance_status = access_status = detail = None
    draft_required = None
    try:
        uploaded = _object(
            client.post(
                "scad/upload-step",
                data=data,
                files={"file": (item.config.step.name, item.step_data)},
            )
        )
        upload_seconds = perf_counter() - started
        model_id = UUID(str(uploaded["stl_id"]))
        if uploaded["mesh_sha256"] != source.mesh_sha256:
            raise ValueError("Расчётная сетка отличается от снимка.")
        phase = "calculation"
        request = item.request.model_dump(mode="json")
        request.update(
            project_id=str(uuid4()),
            model_stl_id=str(model_id),
            step_residual_approval=None,
            step_tool_access=_access_plan(item, model_id, assets).model_dump(
                mode="json"
            ),
        )
        result = _object(client.post("calculate/25d-feature", json=request))
        calculation_seconds = perf_counter() - started - upload_seconds
        phase = "verification"
        report = result["report"]
        if not isinstance(report, dict):
            raise ValueError("Отсутствует отчёт расчёта.")
        access = ToolAccessReport.model_validate(report["step_tool_access"])
        access_status = access.status
        recognition = PartRecognitionResult.model_validate(report["recognition"])
        balance: RecognitionBalance | None = recognition.volume_balance
        balance_status = balance.status if balance else None
        missing = result.get("missing_normatives")
        if not isinstance(missing, list):
            raise ValueError("Отсутствует список причин проверки расчёта.")
        draft_required = bool(missing)
        actual = {check.name: check.status for check in access.cases}
        expected = item.config.expected_checks
        expected_access = "blocked" if "blocked" in expected.values() else "clear"
        if access_status == "incomplete":
            status = "access_incomplete"
            detail = access.detail or "Проверка доступа выполнена частично."
        elif actual != expected or access_status != expected_access:
            status = "unexpected_access"
            detail = json.dumps(actual, ensure_ascii=False)
        elif access_status == "blocked" and not set(
            tool_access_review_reasons(access)
        ).issubset(missing):
            status = "missing_draft_guard"
        elif balance_status is None or balance_status == "unmeasured":
            status = "balance_unmeasured"
        else:
            status = "ok"
    except ApiFailure as exc:
        status, detail = exc.status, str(exc)
    except httpx.TimeoutException:
        status = "timeout"
    except httpx.HTTPError:
        status = "transport_error"
    except (ValueError, KeyError) as exc:
        status, detail = "invalid_response", str(exc)
    total = (
        upload_seconds + calculation_seconds
        if upload_seconds is not None and calculation_seconds is not None
        else perf_counter() - started
    )
    return Sample(
        item.config.name,
        total,
        status,
        phase,
        upload_seconds,
        calculation_seconds,
        balance_status,
        access_status,
        draft_required,
        detail,
    ), model_id


def run(
    client: httpx.Client,
    inputs: list[PreparedCase],
    meshes: dict[str, tuple[str, bytes]],
    *,
    concurrency: int,
    warmups: int,
    repeats: int,
) -> dict[str, object]:
    cleanup_errors: list[str] = []
    uploaded_assets: list[UUID] = []
    assets: dict[str, AccessMeshReference] = {}

    def cleanup(ids: list[UUID]) -> None:
        for model_id in ids:
            try:
                response = client.delete(f"scad/upload/{model_id}")
                if not response.is_success and response.status_code != 404:
                    cleanup_errors.append(f"{model_id}: HTTP {response.status_code}")
            except httpx.HTTPError:
                cleanup_errors.append(f"{model_id}: ошибка соединения")

    warmup_samples: list[Sample] = []
    samples: list[Sample] = []
    try:
        for sha, (name, data) in meshes.items():
            mesh = _object(client.post("scad/upload", files={"file": (name, data)}))
            stl_id = UUID(str(mesh["stl_id"]))
            uploaded_assets.append(stl_id)
            if mesh["mesh_sha256"] != sha:
                raise ValueError(f"{name}: сервер вернул другую ревизию STL.")
            assets[sha] = AccessMeshReference(stl_id=stl_id, revision_sha256=sha)

        worker = partial(measure, client=client, assets=assets)
        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            for index in range(warmups + repeats):
                result = list(executor.map(worker, inputs))
                completed = warmup_samples if index < warmups else samples
                completed.extend(sample for sample, _ in result)
                cleanup([model_id for _, model_id in result if model_id is not None])
    finally:
        cleanup(uploaded_assets)

    complete = not cleanup_errors and all(
        sample.status == "ok" for sample in [*warmup_samples, *samples]
    )
    successful = [sample for sample in samples if sample.status == "ok"]
    p95 = p95_seconds(sample.seconds for sample in successful)
    target_status = (
        ("met" if p95 <= FULL_TARGET_SECONDS else "exceeded")
        if complete and p95 is not None
        else "not_evaluable"
    )
    return {
        "status": "complete" if complete else "incomplete",
        "scope": "step_upload_and_calculation_with_axial_access",
        "inputs": [
            {
                **item.config.model_dump(mode="json"),
                "step_sha256": item.recognition.source.revision_sha256,
                "mesh_sha256": item.recognition.source.mesh_sha256,
                "calculation_sha256": item.calculation_sha256,
                "access_manifest_sha256": item.access_manifest_sha256,
            }
            for item in inputs
        ],
        "load": {
            "concurrency": concurrency,
            "warmup_passes": warmups,
            "measured_passes": repeats,
        },
        "summary": {
            **summarize(samples),
            "upload_p95_seconds": p95_seconds(
                row.upload_seconds
                for row in successful
                if row.upload_seconds is not None
            ),
            "calculation_p95_seconds": p95_seconds(
                row.calculation_seconds
                for row in successful
                if row.calculation_seconds is not None
            ),
        },
        "target": {"seconds": FULL_TARGET_SECONDS, "observation": target_status},
        "by_case": {
            item.config.name: summarize(
                row for row in samples if row.case == item.config.name
            )
            for item in inputs
        },
        "cleanup_errors": cleanup_errors,
        "warmups": [asdict(sample) for sample in warmup_samples],
        "samples": [asdict(sample) for sample in samples],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--api-root", default="http://127.0.0.1:8000/api/v1/")
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--warmups", type=int, default=1)
    parser.add_argument("--repeats", type=int, default=10)
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    token = os.environ.get("QCS_BENCHMARK_TOKEN")
    if not token:
        parser.error("Set QCS_BENCHMARK_TOKEN to the test API access token.")
    if (
        args.concurrency < 1
        or args.warmups < 0
        or args.repeats < 1
        or not math.isfinite(args.timeout)
        or args.timeout <= 0
    ):
        parser.error("Provide valid concurrency, pass counts, and request timeout.")
    try:
        sha, cases, meshes = load_inputs(args.manifest)
        with httpx.Client(
            base_url=args.api_root.rstrip("/") + "/",
            headers={"Authorization": f"Bearer {token}"},
            timeout=args.timeout,
            trust_env=False,
        ) as client:
            result = run(
                client,
                cases,
                meshes,
                concurrency=args.concurrency,
                warmups=args.warmups,
                repeats=args.repeats,
            )
        result["manifest_sha256"] = sha
        result["request_timeout_seconds"] = args.timeout
        report = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False)
        if args.output is None:
            print(report)
        else:
            args.output.write_text(f"{report}\n", encoding="utf-8")
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.exit(2, f"{exc}\n")
    except httpx.HTTPError:
        parser.exit(2, "Could not prepare fixtures on the benchmark API.\n")
    target = result["target"]
    if result["status"] != "complete" or (
        isinstance(target, dict) and target["observation"] == "exceeded"
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()

"""OCCT runs in a short-lived process. The API exchanges files with this module."""

import ctypes
import json
import math
import os
import struct
import sys
from collections import Counter
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from time import perf_counter
from typing import Any


class StepRejected(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


MESH_DEVIATION_MM = 0.005
MESH_ANGLE_RAD = 0.08
COMPACT_MESH_ANGLE_RAD = 0.12
# Режим --loose: ускоренная тесселяция для винтовой геометрии, на которой
# Delabella строит сетку дольше бюджета импорта (многовитковая резьба).
LOOSE_MESH_DEVIATION_MM = 0.01
MAX_ASSEMBLY_NODES = 2_000
MAX_ASSEMBLY_DEPTH = 32


@dataclass
class _Occurrence:
    occurrence_id: str
    definition_id: str
    name: str
    assembly_path: str
    transform_mm: list[list[float]]
    solid: Any
    review_reason: str | None

    def metadata(self, multiplicity: int) -> dict[str, Any]:
        return {
            "occurrence_id": self.occurrence_id,
            "definition_id": self.definition_id,
            "name": self.name,
            "assembly_path": self.assembly_path,
            "transform_mm": self.transform_mm,
            "multiplicity": multiplicity,
        }


def _limit_memory(limit: int) -> None:
    if sys.platform != "win32":
        import resource

        _, hard_limit = resource.getrlimit(resource.RLIMIT_AS)
        if hard_limit != resource.RLIM_INFINITY:
            limit = min(limit, hard_limit)
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        return

    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("process_time", ctypes.c_longlong),
            ("job_time", ctypes.c_longlong),
            ("flags", wintypes.DWORD),
            ("min_working_set", ctypes.c_size_t),
            ("max_working_set", ctypes.c_size_t),
            ("active_processes", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority", wintypes.DWORD),
            ("scheduling", wintypes.DWORD),
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("basic", BasicLimits),
            ("io_counters", ctypes.c_ulonglong * 6),
            ("process_memory", ctypes.c_size_t),
            ("job_memory", ctypes.c_size_t),
            ("peak_process_memory", ctypes.c_size_t),
            ("peak_job_memory", ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    limits = ExtendedLimits()
    limits.basic.flags = 0x100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
    limits.process_memory = limit
    job = kernel.CreateJobObjectW(None, None)
    if (
        not job
        or not kernel.SetInformationJobObject(
            job, 9, ctypes.byref(limits), ctypes.sizeof(limits)
        )
        or not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess())
    ):
        raise OSError("Unable to set STEP worker memory limit")


def _read_units(reader: Any) -> dict[str, Any]:
    from OCP.TColStd import TColStd_SequenceOfAsciiString

    length, angle, solid_angle = (TColStd_SequenceOfAsciiString() for _ in range(3))
    reader.FileUnits(length, angle, solid_angle)
    units = sorted(
        {
            length.Value(index).ToCString().upper()
            for index in range(1, length.Length() + 1)
        }
    )
    scales = {
        "MILLIMETRE": 1.0,
        "MILLIMETER": 1.0,
        "MM": 1.0,
        "CENTIMETRE": 10.0,
        "CENTIMETER": 10.0,
        "CM": 10.0,
        "METRE": 1000.0,
        "METER": 1000.0,
        "M": 1000.0,
        "INCH": 25.4,
        "IN": 25.4,
        "FOOT": 304.8,
    }
    reader.SetSystemLengthUnit(1.0)
    return {
        "units_original": units[0]
        if len(units) == 1
        else "MIXED"
        if units
        else "UNKNOWN",
        "scale_to_mm": scales.get(units[0]) if len(units) == 1 else None,
    }


def _single_solid(shape: Any) -> Any:
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    if shape.IsNull():
        raise StepRejected("no_solid", "В позиции отсутствует геометрия STEP.")
    solids = TopExp_Explorer(shape, TopAbs_SOLID)
    if not solids.More():
        raise StepRejected("no_solid", "Для расчёта требуется замкнутое тело STEP.")
    solid = TopoDS.Solid_s(solids.Current())
    solids.Next()
    if solids.More() or TopExp_Explorer(shape, TopAbs_FACE, TopAbs_SOLID).More():
        raise StepRejected(
            "multiple_bodies",
            "Требуется проверка. Экспортируйте одну деталь из сборки.",
        )
    return solid


def _validated_solid(solid: Any, source: dict[str, Any]) -> Any:
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.ShapeFix import ShapeFix_Shape
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopoDS import TopoDS

    healing = []
    if not BRepCheck_Analyzer(solid).IsValid():
        fixer = ShapeFix_Shape(solid)
        fixer.Perform()
        fixed = fixer.Shape()
        if fixed.ShapeType() != TopAbs_SOLID or not BRepCheck_Analyzer(fixed).IsValid():
            raise StepRejected("invalid_solid", "Топология STEP требует проверки.")
        solid = TopoDS.Solid_s(fixed)
        healing.append("ShapeFix_Shape")
    source["healing_applied"] = healing
    return solid


def _transfer_solid(reader: Any, source: dict[str, Any]) -> Any:
    if reader.TransferRoots() == 0:
        raise StepRejected("unreadable_step", "STEP не содержит переносимой геометрии.")
    return _validated_solid(_single_solid(reader.OneShape()), source)


def _assembly_occurrences(caf: Any, expected_references: int) -> list[_Occurrence]:
    from OCP.TCollection import TCollection_AsciiString, TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDF import TDF_Label, TDF_LabelSequence, TDF_Tool
    from OCP.TDocStd import TDocStd_Document
    from OCP.TopLoc import TopLoc_Location
    from OCP.XCAFDoc import XCAFDoc_DocumentTool, XCAFDoc_ShapeTool

    def entry(label: Any) -> str:
        value = TCollection_AsciiString()
        TDF_Tool.Entry_s(label, value)
        return str(value.ToCString())

    def name(label: Any) -> str:
        attr = TDataStd_Name()
        if label.FindAttribute(TDataStd_Name.GetID_s(), attr):
            return str(attr.Get().ToExtString()).strip()[:200]
        return ""

    doc = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
    if not caf.Transfer(doc):
        raise StepRejected(
            "assembly_review_required", "Не удалось прочитать дерево сборки STEP."
        )
    roots = TDF_LabelSequence()
    XCAFDoc_DocumentTool.ShapeTool_s(doc.Main()).GetFreeShapes(roots)
    occurrences: list[_Occurrence] = []
    references: set[str] = set()
    nodes_seen = 0

    def walk(
        labels: Any, parent_id: str, parent_path: str, parent_location: Any
    ) -> None:
        nonlocal nodes_seen
        for index, label in enumerate(labels, start=1):
            nodes_seen += 1
            occurrence_id = f"{parent_id}.{index}" if parent_id else str(index)
            if (
                nodes_seen > MAX_ASSEMBLY_NODES
                or occurrence_id.count(".") >= MAX_ASSEMBLY_DEPTH
            ):
                raise StepRejected(
                    "assembly_too_complex",
                    "Дерево STEP превышает предел размера или вложенности.",
                )
            definition = TDF_Label()
            if XCAFDoc_ShapeTool.GetReferredShape_s(label, definition):
                references.add(entry(label))
            else:
                definition = label
            part_name = name(label) or name(definition) or f"Позиция {occurrence_id}"
            shape = XCAFDoc_ShapeTool.GetShape_s(label)
            location = (
                XCAFDoc_ShapeTool.GetLocation_s(label)
                if shape.IsNull()
                else shape.Location()
            )
            location = parent_location.Multiplied(location)
            children = TDF_LabelSequence()
            if (
                XCAFDoc_ShapeTool.GetComponents_s(definition, children, False)
                and children.Length()
            ):
                path = f"{parent_path} / {part_name}" if parent_path else part_name
                walk(children, occurrence_id, path[-400:], location)
                continue
            reason = None
            solid = None
            try:
                if not shape.IsNull():
                    shape = shape.Located(TopLoc_Location())
                solid = _single_solid(shape)
            except StepRejected as exc:
                reason = str(exc)
            transform = location.Transformation()
            occurrences.append(
                _Occurrence(
                    occurrence_id,
                    entry(definition),
                    part_name,
                    parent_path,
                    [[transform.Value(i, j) for j in range(1, 5)] for i in range(1, 4)],
                    solid,
                    reason,
                )
            )

    walk(roots, "", "", TopLoc_Location())
    # XCAF can drop unresolved links or merge overlapping instances during transfer.
    if len(references) != expected_references or not any(
        item.solid is not None for item in occurrences
    ):
        raise StepRejected(
            "assembly_review_required",
            "Позиции сборки STEP требуют проверки. Экспортируйте отдельную деталь.",
        )
    return occurrences


def _read_worker_input(
    path: Path, occurrence_id: str | None
) -> tuple[Any, dict[str, Any], list[dict[str, Any]] | None]:
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.StepAP214 import StepAP214_AppliedDocumentReference
    from OCP.StepBasic import StepBasic_ProductDefinitionWithAssociatedDocuments
    from OCP.STEPControl import STEPControl_Reader
    from OCP.StepRepr import StepRepr_NextAssemblyUsageOccurrence

    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise StepRejected("unreadable_step", "OCCT не смог прочитать STEP.")
    source = _read_units(reader)
    model = reader.StepModel()
    references = 0
    external_documents = False
    for index in range(1, model.NbEntities() + 1):
        entity = model.Value(index)
        references += isinstance(entity, StepRepr_NextAssemblyUsageOccurrence)
        external_documents |= isinstance(
            entity,
            (
                StepAP214_AppliedDocumentReference,
                StepBasic_ProductDefinitionWithAssociatedDocuments,
            ),
        )
    if not references:
        if occurrence_id is not None:
            raise StepRejected(
                "unknown_occurrence", "Позиция сборки отсутствует в этом STEP."
            )
        return _transfer_solid(reader, source), source, None
    # These entity types can make XCAF try to open files referenced by the upload.
    if external_documents:
        raise StepRejected(
            "external_references",
            "Для импорта сборки требуется единый самодостаточный STEP.",
        )
    from OCP.STEPCAFControl import STEPCAFControl_Reader

    caf = STEPCAFControl_Reader(reader.WS(), False)
    caf.ChangeReader().SetSystemLengthUnit(1.0)
    caf.SetColorMode(False)
    caf.SetLayerMode(False)
    caf.SetPropsMode(False)
    occurrences = _assembly_occurrences(caf, references)
    counts = Counter(item.definition_id for item in occurrences)
    if occurrence_id is None:
        return (
            None,
            source,
            [
                {
                    **item.metadata(counts[item.definition_id]),
                    "review_reason": item.review_reason,
                }
                for item in occurrences
            ],
        )
    for item in occurrences:
        if item.occurrence_id != occurrence_id:
            continue
        if item.solid is None:
            raise StepRejected(
                "occurrence_review_required",
                item.review_reason or "Позиция STEP требует проверки.",
            )
        source["assembly_position"] = item.metadata(counts[item.definition_id])
        return _validated_solid(item.solid, source), source, None
    raise StepRejected("unknown_occurrence", "Позиция сборки отсутствует в этом STEP.")


def read_step_report(path: Path, allowance: float) -> dict[str, Any]:
    from app.domain.engine.step_brep import recognize_solid

    solid, source, positions = _read_worker_input(path, None)
    if positions is not None:
        raise StepRejected(
            "assembly_selection_required", "Выберите позицию STEP-сборки."
        )
    return {**recognize_solid(solid, allowance), **source}


def _export_step(solid: Any, path: Path) -> None:
    """Записывает выбранное тело в миллиметрах в системе координат расчёта.

    Редактор открывает только это тело: исходник сборки содержит все позиции,
    а расчёт выполняется по одной из них без размещения в сборке.
    """
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    failed = "Не удалось подготовить STEP для редактора."
    if not Interface_Static.SetCVal_s("write.step.unit", "MM"):
        raise StepRejected("export_failed", failed)
    writer = STEPControl_Writer()
    if (
        writer.Transfer(solid, STEPControl_AsIs) != IFSelect_RetDone
        or writer.Write(str(path)) != IFSelect_RetDone
    ):
        raise StepRejected("export_failed", failed)


def _tessellate(
    solid: Any,
    path: Path,
    *,
    angle_rad: float = MESH_ANGLE_RAD,
    deviation_mm: float = MESH_DEVIATION_MM,
    delabella: bool = True,
) -> list[tuple[int, int, int]]:
    from OCP.BRep import BRep_Tool
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.IMeshTools import IMeshTools_MeshAlgoType_Delabella, IMeshTools_Parameters
    from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS

    parameters = IMeshTools_Parameters()
    # Delabella точен на обычных деталях, но на винтовых гранях мелких шагов
    # строит сетку дольше бюджета импорта (M30x0.5 на 60 витков — минуты).
    # Классический месер (Watson) на таких гранях в разы быстрее при том же
    # допуске; параллельная тесселяция граней не меняет саму сетку.
    if delabella:
        parameters.MeshAlgo = IMeshTools_MeshAlgoType_Delabella
    parameters.Deflection = deviation_mm
    parameters.Angle = angle_rad
    parameters.Relative = False
    parameters.InParallel = True
    mesher = BRepMesh_IncrementalMesh(solid, parameters)
    if not mesher.IsDone():
        raise StepRejected("mesh_failed", "Не удалось построить сетку STEP.")
    mapping: list[tuple[int, int, int]] = []
    faces = TopExp_Explorer(solid, TopAbs_FACE)
    triangle = struct.Struct("<12fH")
    vertex32 = struct.Struct("<3f")
    triangle_count = 0
    with path.open("wb") as output:
        output.write(b"QCS STEP".ljust(84, b"\0"))
        while faces.More():
            face = TopoDS.Face_s(faces.Current())
            faces.Next()
            location = TopLoc_Location()
            mesh = BRep_Tool.Triangulation_s(face, location)
            if mesh is None or not mesh.NbTriangles():
                raise StepRejected(
                    "mesh_failed", "У грани STEP отсутствует тесселяция."
                )
            transform = location.Transformation()
            vertices: list[tuple[float, float, float]] = [
                mesh.Node(index).Transformed(transform).Coord()
                for index in range(1, mesh.NbNodes() + 1)
            ]
            flip = face.Orientation() == TopAbs_REVERSED
            start = triangle_count
            for index in range(1, mesh.NbTriangles() + 1):
                a, b, c = mesh.Triangle(index).Get()
                if flip:
                    b, c = c, b
                p, q, r = vertices[a - 1], vertices[b - 1], vertices[c - 1]
                # The OCCT mesher leaves degenerate triangles on sphere poles
                # (two vertices coincide). In binary STL such a triangle adds
                # an unpaired loop edge, so the merged mesh is not watertight;
                # dropping it keeps the mesh closed without moving geometry.
                corners = (vertex32.pack(*p), vertex32.pack(*q), vertex32.pack(*r))
                if len(set(corners)) < 3:
                    continue
                ux, uy, uz = (q[k] - p[k] for k in range(3))
                vx, vy, vz = (r[k] - p[k] for k in range(3))
                nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
                normal_length = math.hypot(nx, ny, nz)
                normal = (
                    (nx / normal_length, ny / normal_length, nz / normal_length)
                    if normal_length
                    else (0, 0, 0)
                )
                output.write(triangle.pack(*normal, *p, *q, *r, 0))
                triangle_count += 1
            mapping.append((len(mapping) + 1, start, triangle_count))
        output.seek(80)
        output.write(struct.pack("<I", triangle_count))
    return mapping


def main() -> None:
    job = Path(sys.argv[1])
    phase = job / "phase"
    phase_seconds: dict[str, float] = {}
    current_phase = "startup"
    phase_started = perf_counter()

    def mark_phase(label: str) -> None:
        nonlocal current_phase, phase_started
        now = perf_counter()
        phase_seconds[current_phase] = now - phase_started
        phase_started = now
        current_phase = label
        phase.write_text(label, encoding="ascii")

    def publish(name: str, payload: dict[str, Any]) -> None:
        target = job / name
        temporary = target.with_suffix(".tmp")
        temporary.write_text(
            json.dumps({**payload, "phase_seconds": phase_seconds}, allow_nan=False),
            encoding="utf-8",
        )
        temporary.replace(target)

    arguments = sys.argv[3:]
    option = arguments[-1] if arguments else ""
    export = option == "--export-step"
    compact = option == "--compact"
    loose = option == "--loose"
    face_limit = (
        int(option.removeprefix("--compact-if-over="))
        if option.startswith("--compact-if-over=")
        else None
    )
    if compact or face_limit is not None or export or loose:
        arguments.pop()
    angle = COMPACT_MESH_ANGLE_RAD if (compact or loose) else MESH_ANGLE_RAD
    deviation = LOOSE_MESH_DEVIATION_MM if loose else MESH_DEVIATION_MM
    occurrence_id = arguments[0] if arguments else None
    result: dict[str, Any]
    try:
        _limit_memory(int(sys.argv[2]) * 1024 * 1024)
        mark_phase("loading_occt")
        import_module("OCP.STEPControl")
        mark_phase("reading")
        solid, source, positions = _read_worker_input(
            job / "source.step", occurrence_id
        )
        if export:
            if positions is not None:
                raise StepRejected(
                    "assembly_selection_required", "Выберите позицию STEP-сборки."
                )
            mark_phase("step_export")
            _export_step(solid, job / "local.step")
            result = {"source": source}
        elif positions is not None:
            result = {"positions": positions}
        else:
            result = {"source": {**source, "mesh_angle_rad": angle}}
            if not compact:
                mark_phase("recognition")
                from app.domain.engine.step_brep import recognize_solid

                result["report"] = recognize_solid(solid, 0)
            mark_phase("tessellation")
            result["face_triangle_ranges"] = _tessellate(
                solid,
                job / "model.stl",
                angle_rad=angle,
                deviation_mm=deviation,
                delabella=not loose,
            )
            result["mesh_deviation_mm"] = deviation
    except StepRejected as exc:
        result = {"error_code": exc.code, "message": str(exc)}
    mark_phase("result")
    publish("result.json", result)

    if (
        face_limit is not None
        and (ranges := result.get("face_triangle_ranges"))
        and ranges[-1][2] > face_limit
        and result["report"]["part_family"] != "turning_candidate"
    ):
        mark_phase("compact_tessellation")
        from OCP.BRepTools import BRepTools

        # Clear the dense triangulation so the mesher applies the new angle.
        BRepTools.Clean_s(solid)
        compact_ranges = _tessellate(
            solid, job / "compact.stl", angle_rad=COMPACT_MESH_ANGLE_RAD
        )
        mark_phase("compact_result")
        publish(
            "compact.json",
            {
                "source": {**source, "mesh_angle_rad": COMPACT_MESH_ANGLE_RAD},
                "face_triangle_ranges": compact_ranges,
                "mesh_deviation_mm": MESH_DEVIATION_MM,
            },
        )


if __name__ == "__main__":
    main()
    if sys.platform == "win32":
        # The one-shot worker has closed the exchange files. Let Windows reclaim
        # OCCT directly instead of running Python/native finalizers on every import.
        os._exit(0)

"""Clearance for one straight, fixed-axis milling approach in model coordinates."""

import io
import math
import struct
from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np
from manifold3d import Error, Manifold, Mesh64, OpType

from app.domain.dto.tool_access import AxialMotion, Component, Obstacle, ToolAssembly

VOLUME_TOLERANCE_MM3 = 1e-6
_CIRCLE_SEGMENTS = 96
_STL_HEADER_BYTES = 84
_STL_FACET = np.dtype(
    {
        "names": ["vertices"],
        "formats": [("<f4", (3, 3))],
        "offsets": [12],
        "itemsize": 50,
    }
)
_STL_WELD_SCALE = 1e8  # Trimesh groups STL vertices at 8 decimal places.


@dataclass(frozen=True)
class Collision:
    component: Component
    obstacle: Obstacle
    intersection_mm3: float
    fixture_id: str | None = None


def _volume(body: Manifold) -> float:
    if body.status() != Error.NoError:
        raise ValueError(f"Ошибка геометрического ядра: {body.status().name}.")
    volume = float(body.volume())
    if not math.isfinite(volume) or volume < 0:
        raise ValueError("Булев объём некорректен.")
    return volume


def _read_binary_stl(data: bytes) -> Manifold | None:
    if len(data) < _STL_HEADER_BYTES:
        return None
    count = struct.unpack_from("<I", data, _STL_HEADER_BYTES - 4)[0]
    if not count or len(data) != _STL_HEADER_BYTES + count * _STL_FACET.itemsize:
        return None
    facets = np.frombuffer(data, dtype=_STL_FACET, offset=_STL_HEADER_BYTES)
    vertices = facets["vertices"].astype(np.float64).reshape(-1, 3)
    if not np.isfinite(vertices).all():
        raise ValueError("STL содержит некорректные координаты.")
    grid = np.rint(vertices * _STL_WELD_SCALE)
    if np.max(np.abs(grid)) >= 2.0**63:
        return None
    _, first_vertices, face_indices = np.unique(
        grid.astype(np.int64), axis=0, return_index=True, return_inverse=True
    )
    order = np.argsort(first_vertices)
    remap = np.empty_like(order)
    remap[order] = np.arange(len(order))
    body = Manifold(
        Mesh64(
            np.ascontiguousarray(vertices[first_vertices[order]]),
            np.ascontiguousarray(remap[face_indices].reshape(-1, 3), dtype=np.uint64),
        )
    )
    # Manifold checks orientation and closure. Give meshes with collapsed facets
    # the original validation path and diagnostics.
    if body.status() == Error.NoError and body.num_tri() == count:
        volume = body.volume()
        if math.isfinite(volume) and volume > 0:
            return body
    return None


def read_closed_stl(data: bytes) -> Manifold:
    if (body := _read_binary_stl(data)) is not None:
        return body

    import trimesh

    try:
        mesh = trimesh.load_mesh(io.BytesIO(data), file_type="stl", process=False)
    except Exception as exc:  # noqa: BLE001 — отказ чтения не подтверждает геометрию
        raise ValueError("Не удалось прочитать STL.") from exc
    if not isinstance(mesh, trimesh.Trimesh) or not np.isfinite(mesh.vertices).all():
        raise ValueError("STL содержит некорректные координаты.")
    mesh.merge_vertices()
    if not mesh.is_volume:
        raise ValueError("Требуется замкнутая STL с согласованным обходом граней.")
    body = Manifold(
        Mesh64(
            np.ascontiguousarray(mesh.vertices, dtype=np.float64),
            np.ascontiguousarray(mesh.faces, dtype=np.uint64),
        )
    )
    if _volume(body) <= 0:
        raise ValueError("Требуется STL с положительным объёмом.")
    return body


def _intersection(left: Manifold, right: Manifold) -> float:
    return _volume(Manifold.batch_boolean([left, right], OpType.Intersect))


def check_tool_access(
    motion: AxialMotion,
    tool: ToolAssembly,
    *,
    finished_part: Manifold,
    workpiece: Manifold,
    fixtures: Mapping[str, Manifold],
    allowed_removal: Manifold | None = None,
) -> list[Collision]:
    if not fixtures:
        raise ValueError("Нужна геометрия оснастки для этого установа.")
    if (motion.phase == "cutting") != (allowed_removal is not None):
        raise ValueError(
            "Разрешённый объём съёма требуется для резания и исключается для подвода."
        )
    if finished_part is not workpiece:
        outside = Manifold.batch_boolean([finished_part, workpiece], OpType.Subtract)
        if _volume(outside) > VOLUME_TOLERANCE_MM3:
            raise ValueError("Промежуточная заготовка не вмещает готовую деталь.")
    protected_stock = workpiece
    if allowed_removal is not None:
        protected_stock = Manifold.batch_boolean(
            [workpiece, allowed_removal], OpType.Subtract
        )
        _volume(protected_stock)

    axis = np.asarray(motion.axis_toward_holder, dtype=np.float64)
    axis /= math.hypot(*motion.axis_toward_holder)
    start = np.eye(3)[np.argmin(np.abs(axis))]
    side = np.cross(start, axis)
    side /= np.linalg.norm(side)
    frame = np.column_stack((side, np.cross(axis, side), axis, motion.tip_end_mm))

    def envelope(
        lower: float, upper: float, diameter: float, margin: float
    ) -> Manifold:
        # A polygon circumscribed around the tool keeps the sweep conservative.
        radius = (diameter / 2 + margin) / math.cos(math.pi / _CIRCLE_SEGMENTS)
        length = upper - lower + motion.travel_mm + 2 * margin
        body = Manifold.cylinder(length, radius, circular_segments=_CIRCLE_SEGMENTS)
        result: Manifold = body.translate((0, 0, lower - margin)).transform(frame)
        return result

    segments: list[tuple[Component, float, float, float]] = [
        ("cutter", 0, tool.cutting_length_mm, tool.cutter_diameter_mm),
        ("shank", tool.cutting_length_mm, tool.stickout_mm, tool.shank_diameter_mm),
        (
            "holder",
            tool.stickout_mm,
            tool.stickout_mm + tool.holder_length_mm,
            tool.holder_diameter_mm,
        ),
    ]
    hits: list[Collision] = []
    for fixture_id, fixture in fixtures.items():
        if (volume := _intersection(workpiece, fixture)) > VOLUME_TOLERANCE_MM3:
            hits.append(Collision("setup", "fixture", volume, fixture_id))
    for component, lower, upper, diameter in segments:
        if lower == upper:
            continue
        margin = motion.clearance_mm
        fixture_sweep = envelope(lower, upper, diameter, margin)
        for fixture_id, fixture in fixtures.items():
            volume = _intersection(fixture_sweep, fixture)
            if volume > VOLUME_TOLERANCE_MM3:
                hits.append(Collision(component, "fixture", volume, fixture_id))
        if component == "cutter" and allowed_removal is not None:
            sweep = envelope(lower, upper, diameter, 0)
            if (volume := _intersection(sweep, finished_part)) > VOLUME_TOLERANCE_MM3:
                hits.append(Collision(component, "finished_part", volume))
            stock = protected_stock
        else:
            sweep, stock = fixture_sweep, workpiece
        if (volume := _intersection(sweep, stock)) > VOLUME_TOLERANCE_MM3:
            hits.append(Collision(component, "workpiece", volume))
    return hits

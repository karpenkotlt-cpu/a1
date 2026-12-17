"""Exterior faces and stock-removal regions for non-rotational parts."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from numpy.typing import NDArray
from shapely import distance, points, polygons, union_all  # type: ignore[import-untyped]
from shapely.geometry import Polygon  # type: ignore[import-untyped]
from shapely.geometry.base import BaseGeometry  # type: ignore[import-untyped]

from app.domain.engine.process_planner import (
    CutFrame,
    ProfileCut,
    RecognizedFeature,
)
from app.domain.engine.route_geometry import _Mesh, _ranges, _vec3

FACE_MILLING = "face_milling"
PROFILE_MILLING = "profile_milling"
OPEN_MILLING = "open_milling"
SURFACE_MILLING = "surface_milling"
WALL_MILLING = "wall_milling"
EXTERIOR_OPERATIONS = frozenset(
    (FACE_MILLING, PROFILE_MILLING, OPEN_MILLING, SURFACE_MILLING, WALL_MILLING)
)
REVIEW_STEP = "prismatic-residual"
MIN_SURFACE_MM2 = 12.0
MIN_VISIBLE_COS = 0.30
_PROFILE_GRID_MM = 1e-5

Axis = tuple[float, float, float]
FloatArray = NDArray[np.float64]
FaceIds = NDArray[np.int_]


@dataclass(frozen=True)
class ExteriorPass:
    feature: RecognizedFeature
    direction: Axis


def _frame(normal: FloatArray) -> FloatArray:
    u = np.eye(3)[np.argmin(np.abs(normal))]
    u -= (u @ normal) * normal
    u /= np.linalg.norm(u)
    return np.column_stack((u, np.cross(normal, u), normal))


def _polygon_parts(geometry: object) -> Iterable[Polygon]:
    if isinstance(geometry, Polygon):
        if not geometry.is_empty:
            yield geometry
        return
    for member in getattr(geometry, "geoms", ()):
        if isinstance(member, Polygon) and not member.is_empty:
            yield member


def _profile(poly: Polygon, basis: FloatArray, start: float, end: float) -> ProfileCut:
    x, y = poly.centroid.coords[0]
    rect = poly.minimum_rotated_rectangle
    corners = np.asarray(rect.exterior.coords[:4])
    sizes = np.linalg.norm(np.roll(corners, -1, axis=0) - corners, axis=1)
    return ProfileCut(
        x,
        y,
        start,
        end,
        float(np.min(sizes)),
        float(np.max(sizes)),
        0.0,
        tuple((float(a), float(b)) for a, b in poly.exterior.coords[:-1]),
        CutFrame(
            (0.0, 0.0, 0.0), _vec3(basis[:, 0]), _vec3(basis[:, 1]), _vec3(basis[:, 2])
        ),
        tuple(
            tuple((float(x), float(y)) for x, y in ring.coords[:-1])
            for ring in poly.interiors
        ),
    )


def _step(
    mesh: _Mesh,
    faces: FaceIds,
    operation: str,
    title: str,
    direction: FloatArray,
    *,
    profiles: tuple[ProfileCut, ...] = (),
    outside: bool = False,
    clearance: float | None = None,
) -> ExteriorPass:
    mask = np.zeros(len(mesh.vertices), dtype=bool)
    mask[faces] = True
    z = mesh.vertices[faces, :, 2] if len(faces) else mesh.vertices[:, :, 2]
    low, high = float(np.min(z)), float(np.max(z))
    direction_tuple = _vec3(direction)
    return ExteriorPass(
        RecognizedFeature(
            0,
            0,
            operation,
            title,
            low,
            high,
            0.0,
            high - low,
            0.0,
            face_ranges=_ranges(mask),
            cut_zones=profiles,
            milling_direction=(
                direction_tuple
                if operation in (FACE_MILLING, SURFACE_MILLING)
                else None
            ),
            outside_profile=outside,
            tool_clearance_mm=clearance,
            method_review=operation == SURFACE_MILLING,
        ),
        direction_tuple,
    )


@lru_cache(maxsize=6)
def _projected_outline(projected: bytes) -> BaseGeometry:
    """Reuse the outline when the stock changes but the projection stays identical."""
    triangles = np.frombuffer(projected, dtype=np.float64).reshape(-1, 3, 2)
    silhouette = union_all(polygons(triangles), grid_size=_PROFILE_GRID_MM)
    # Fill closed holes. Drilling and pocket operations own their material.
    shells = [
        Polygon(part.exterior)
        for part in _polygon_parts(silhouette)
        if part.area >= 1.0
    ]
    return union_all(shells)


def _outline_passes(
    mesh: _Mesh,
    base: FloatArray,
    available: NDArray[np.bool_],
    stock: Axis,
) -> list[ExteriorPass]:
    basis = _frame(base)
    local = mesh.vertices @ basis
    alignment = mesh.normals @ base
    outline = _projected_outline(local[alignment > 0.005, :, :2].tobytes())
    hull = outline.convex_hull
    if not isinstance(hull, Polygon):
        return []
    center = float(mesh.mesh.bounds.mean(axis=0) @ base)
    reach = float(np.abs(base) @ np.asarray(stock)) / 2 + 0.02
    low, high = center - reach, center + reach
    side_faces = np.flatnonzero(available & (np.abs(alignment) < 0.35))
    xy = mesh.centers[side_faces] @ basis[:, :2]
    local_points = points(xy)
    on_outline = distance(outline.boundary, local_points) <= 0.14
    on_hull = distance(hull.boundary, local_points) <= 0.14
    contour_faces = side_faces[on_outline & on_hull]

    def claim(faces: FaceIds) -> None:
        available[faces] = False

    # The outer pass runs clear of the projected part. Concave areas are
    # assigned only where a cutter can enter the opening from that plane.
    claim(contour_faces)
    passes = [
        _step(
            mesh,
            contour_faces,
            PROFILE_MILLING,
            "Фрезерование наружного контура",
            base,
            profiles=(_profile(hull, basis, low, high),),
            outside=True,
            clearance=17.0,
        )
    ]
    gaps = hull.difference(outline)
    for gap in sorted(_polygon_parts(gaps), key=lambda p: p.area, reverse=True)[:6]:
        if gap.area < max(35.0, 0.006 * hull.area) or gap.interiors:
            continue
        mouth = gap.boundary.intersection(hull.boundary.buffer(0.04)).length
        profile = _profile(gap, basis, low, high)
        clearance = min(profile.width_mm, float(mouth))
        if clearance < 3.2 or gap.buffer(-1.5).is_empty:
            continue
        is_gap_wall = (distance(gap.boundary, local_points) <= 0.14) & ~on_hull
        faces = side_faces[on_outline & is_gap_wall]
        faces = faces[available[faces]]
        if not faces.size:
            continue
        claim(faces)
        size = f"{profile.length_mm:.1f} × {profile.width_mm:.1f} мм"
        passes.append(
            _step(
                mesh,
                faces,
                OPEN_MILLING,
                f"Фрезерование открытой выборки · {size}",
                base,
                profiles=(profile,),
                clearance=clearance,
            )
        )
    return passes


def _visible(
    mesh: _Mesh,
    faces: FaceIds,
    directions: FloatArray,
) -> NDArray[np.bool_]:
    origins = mesh.centers[faces] + directions * 0.02
    return np.asarray(
        mesh.mesh.ray.intersects_first(origins, directions) < 0, dtype=bool
    )


def _sample_faces(mesh: _Mesh, group: FaceIds) -> FaceIds:
    # Sample the area distribution and the largest elements of the patch.
    # This avoids testing every small triangle in a dense planar face.
    areas = np.asarray(mesh.mesh.area_faces[group])
    levels = areas.cumsum()
    samples = np.linspace(0, levels[-1], 13, endpoint=False)
    return np.unique(
        np.r_[group[np.searchsorted(levels, samples)], group[np.argmax(areas)]]
    )


def _connected_face_groups(edges: FaceIds, faces: FaceIds) -> list[list[int]]:
    neighbors: dict[int, list[int]] = defaultdict(list)
    for first, second in edges.tolist():
        neighbors[first].append(second)
        neighbors[second].append(first)
    for face in faces.tolist():
        neighbors.setdefault(face, [])

    # Keep the traversal used by the area sampler, including isolated faces.
    groups: list[list[int]] = []
    visited: set[int] = set()
    for start in neighbors:
        if start in visited:
            continue
        pending = [start]
        component = {start}
        for face in pending:
            for neighbor in neighbors[face]:
                if neighbor not in component:
                    component.add(neighbor)
                    pending.append(neighbor)
        visited.update(component)
        groups.append(list(component))
    return groups


def _plane_clearance(mesh: _Mesh, sample: FaceIds, normal: FloatArray) -> float:
    """Test a facing cutter's circular envelope against higher surfaces."""
    basis = _frame(normal)
    angles = np.arange(8) * (np.pi / 4)
    offsets = np.column_stack((np.cos(angles), np.sin(angles))) @ basis[:, :2].T
    centers = mesh.centers[sample] + normal * 0.03
    for diameter in (50.0, 17.0, 9.0, 5.0, 3.0):
        footprint = centers[:, None, :] + offsets[None, :, :] * diameter / 2
        origins = footprint.reshape(-1, 3)
        hits = mesh.mesh.ray.intersects_first(
            origins, np.repeat([normal], len(origins), axis=0)
        )
        # Cutter centers near the boundary are offset within the plane.
        # At a shelf, a few probes touch the shoulder even with a small tool.
        if np.mean(np.all(hits.reshape(-1, 8) < 0, axis=1)) >= 0.65:
            return diameter
    return 0.0


def _plane_profiles(
    mesh: _Mesh, faces: FaceIds, direction: FloatArray, stock: Axis
) -> tuple[ProfileCut, ...]:
    basis = _frame(direction)
    local = mesh.vertices @ basis
    level = float(np.mean(local[faces, :, 2]))
    high = float(mesh.mesh.bounds.mean(axis=0) @ direction)
    high += float(np.abs(direction) @ np.asarray(stock)) / 2 + 0.02
    patches = union_all(polygons(local[faces, :, :2]), grid_size=_PROFILE_GRID_MM)
    holes = [
        Polygon(ring) for patch in _polygon_parts(patches) for ring in patch.interiors
    ]
    if holes:
        # A facing pass clears the stock across open entrances. Keep the
        # shadows of bosses/overhangs above this plane out of its zone.
        open_areas = union_all(holes)
        above = (mesh.normals @ direction > 0.005) & (
            local[:, :, 2].max(axis=1) > level + 0.01
        )
        projected = local[above, :, :2]
        shadow_min = projected.min(axis=1)
        shadow_max = projected.max(axis=1)
        for hole in holes:
            x0, y0, x1, y1 = hole.bounds
            # Keep the complete union when a shadow can reach an opening,
            # allowing for snapping to the polygon precision grid.
            if np.any(
                np.all(
                    shadow_max >= (x0 - _PROFILE_GRID_MM, y0 - _PROFILE_GRID_MM), axis=1
                )
                & np.all(
                    shadow_min <= (x1 + _PROFILE_GRID_MM, y1 + _PROFILE_GRID_MM), axis=1
                )
            ):
                shadow = union_all(polygons(projected), grid_size=_PROFILE_GRID_MM)
                open_areas = open_areas.difference(shadow)
                break
        patches = patches.union(open_areas)
    return tuple(
        _profile(patch, basis, level, high)
        for patch in _polygon_parts(patches)
        if patch.area > 0.1
    )


def _flat_passes(
    mesh: _Mesh,
    base: FloatArray,
    axes: list[FloatArray],
    available: NDArray[np.bool_],
    stock: Axis,
) -> list[ExteriorPass]:
    area = np.asarray(mesh.mesh.area_faces)
    patches = sorted(
        mesh.mesh.facets, key=lambda group: float(area[group].sum()), reverse=True
    )
    result: list[tuple[float, ExteriorPass]] = []
    bounds = mesh.vertices @ base
    for patch in patches[:40]:
        faces = patch[available[patch]]
        normal = mesh.normals[patch[0]]
        along_base = float(normal @ base)
        floor = (
            MIN_SURFACE_MM2
            if abs(along_base) > 0.998
            else max(70.0, area.sum() * 0.009)
        )
        if area[faces].sum() < floor or all(normal @ axis < 0.998 for axis in axes):
            continue
        sample = _sample_faces(mesh, faces)
        if not np.all(_visible(mesh, sample, np.repeat([normal], len(sample), axis=0))):
            continue
        clearance = _plane_clearance(mesh, sample, normal)
        if clearance == 0:
            continue
        if abs(along_base) > 0.998:
            level = float(mesh.centers[patch[0]] @ base)
            cap = np.max(bounds) if along_base > 0 else np.min(bounds)
            title = (
                "Фрезерование базовой плоскости"
                if along_base > 0 and abs(level - cap) < 0.05
                else "Фрезерование противоположной плоскости"
                if abs(level - cap) < 0.05
                else "Фрезерование плоскости уступа или площадки"
            )
        else:
            title = "Фрезерование боковой плоскости"
        height = float(mesh.centers[patch[0]] @ normal)
        result.append(
            (
                height,
                _step(
                    mesh,
                    faces,
                    FACE_MILLING,
                    title,
                    normal,
                    profiles=_plane_profiles(mesh, faces, normal, stock),
                    clearance=clearance,
                ),
            )
        )
        available[faces] = False
    return [step for _, step in sorted(result, key=lambda row: -row[0])]


def _shaped_passes(
    mesh: _Mesh,
    axes: list[FloatArray],
    available: NDArray[np.bool_],
) -> list[ExteriorPass]:
    # Use the established setup directions. Reserve intentional holes,
    # clearances and plane faces before looking for outside slopes and arcs.
    if not np.any(available):
        return []
    faces = np.flatnonzero(available)
    directions = np.asarray(axes)
    dot = mesh.normals[faces] @ directions.T
    best = dot.argmax(axis=1)
    selected = dot[np.arange(len(faces)), best] >= MIN_VISIBLE_COS
    result = []
    areas = np.asarray(mesh.mesh.area_faces)
    pairs = mesh.mesh.face_adjacency
    for i, direction in enumerate(directions):
        eligible = faces[(best == i) & selected]
        if not len(eligible):
            continue
        mask = np.zeros(len(mesh.vertices), dtype=bool)
        mask[eligible] = True
        a, b = pairs[:, 0], pairs[:, 1]
        edges = pairs[mask[a] & mask[b]]
        patches = _connected_face_groups(edges, eligible)
        accepted = []
        for component in sorted(patches, key=lambda p: -float(areas[p].sum()))[:20]:
            patch = np.asarray(component, dtype=int)
            if areas[patch].sum() < MIN_SURFACE_MM2:
                continue
            sample = _sample_faces(mesh, patch)
            if not np.all(
                _visible(mesh, sample, np.repeat([direction], len(sample), axis=0))
            ):
                continue
            accepted.append(patch)
            available[patch] = False
        if accepted:
            result.append(
                _step(
                    mesh,
                    np.concatenate(accepted),
                    SURFACE_MILLING,
                    "Фрезерование наклонной или криволинейной поверхности",
                    direction,
                    clearance=8.5,
                )
            )
    return result


def _flank_clearance(mesh: _Mesh, faces: FaceIds, approach: FloatArray) -> float:
    sample = _sample_faces(mesh, faces)
    normals = mesh.normals[sample]
    outward = normals - (normals @ approach)[:, None] * approach
    outward /= np.linalg.norm(outward, axis=1)[:, None]
    tangent = np.cross(approach, outward)
    angles = np.arange(8) * (np.pi / 4)
    radial = (
        outward[:, None, :] * (1 + np.cos(angles))[None, :, None]
        + tangent[:, None, :] * np.sin(angles)[None, :, None]
    )
    center = mesh.centers[sample] + outward * 0.06 + approach * 0.03
    for diameter in (9.0, 5.0, 3.0):
        origins = (center[:, None, :] + radial * (diameter / 2)).reshape(-1, 3)
        hits = mesh.mesh.ray.intersects_first(
            origins, np.repeat([approach], len(origins), axis=0)
        )
        if np.all(hits < 0):
            return diameter
    return 0.0


def _wall_passes(
    mesh: _Mesh, base: FloatArray, available: NDArray[np.bool_]
) -> list[ExteriorPass]:
    """Find vertical walls reached by the flank of a tool in a base setup."""
    mask = available & (np.abs(mesh.normals @ base) < 0.20)
    edges = mesh.mesh.face_adjacency
    a, b = edges[:, 0], edges[:, 1]
    smooth = np.sum(mesh.normals[a] * mesh.normals[b], axis=1) > 0.86
    groups = _connected_face_groups(
        edges[mask[a] & mask[b] & smooth], np.flatnonzero(mask)
    )
    area = np.asarray(mesh.mesh.area_faces)
    accepted: dict[tuple[int, float], list[FaceIds]] = {}
    for component in sorted(groups, key=lambda group: -float(area[group].sum()))[:20]:
        faces = np.asarray(component, dtype=int)
        if area[faces].sum() < MIN_SURFACE_MM2:
            break
        for side in (-1, 1):
            clearance = _flank_clearance(mesh, faces, side * base)
            if clearance > 0:
                accepted.setdefault((side, clearance), []).append(faces)
                available[faces] = False
                break
    return [
        _step(
            mesh,
            np.concatenate(patches),
            WALL_MILLING,
            "Фрезерование стенок уступов и выступов",
            side * base,
            clearance=diameter,
        )
        for (side, diameter), patches in accepted.items()
    ]


def exterior_passes(
    mesh: _Mesh,
    base: Axis,
    contour_axis: Axis,
    reserved: set[int],
    stock: Axis,
    detail_directions: list[Axis],
) -> tuple[list[ExteriorPass], tuple[tuple[int, int], ...]]:
    available = np.ones(len(mesh.vertices), dtype=bool)
    available[list(reserved)] = False
    axis = np.asarray(base)
    contour = np.asarray(contour_axis)
    primary = _flat_passes(mesh, axis, [axis, -axis], available, stock)
    result = [*primary, *_outline_passes(mesh, contour, available, stock)]
    directions = [axis, -axis]
    for candidate in detail_directions:
        direction = np.asarray(candidate)
        if all(abs(direction @ previous) < 0.998 for previous in directions):
            directions.extend((direction, -direction))
        if len(directions) >= 6:
            break
    # Find a lateral basis even on a solid stock model without side holes.
    area = mesh.mesh.area_faces
    for patch in sorted(mesh.mesh.facets, key=lambda g: -float(area[g].sum()))[:16]:
        if len(directions) >= 6:
            break
        direction = mesh.normals[patch[0]]
        if abs(axis @ direction) > 0.02:
            continue
        if all(abs(direction @ previous) < 0.998 for previous in directions):
            directions.extend((direction, -direction))
    flats = _flat_passes(mesh, axis, directions[2:], available, stock)
    result.extend(flats)
    result.extend(_wall_passes(mesh, axis, available))
    established = [axis, -axis]
    for candidate in (*detail_directions, *(item.direction for item in flats)):
        direction = np.asarray(candidate)
        if all(direction @ previous < 0.998 for previous in established):
            established.append(direction)
    result.extend(_shaped_passes(mesh, established, available))
    return result, _ranges(available)

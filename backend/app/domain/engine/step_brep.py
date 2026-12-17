"""Deterministic geometry measurements for the supported STEP pilot."""

import math
from dataclasses import dataclass
from typing import Any

import numpy as np


@dataclass
class Cylinder:
    face_id: int
    origin: np.ndarray
    axis: np.ndarray
    ends: tuple[float, float]
    radius: float
    internal: bool

    @property
    def length(self) -> float:
        return self.ends[1] - self.ends[0]


def removal_volume(stock_volume: float, part_volume: float) -> float:
    if stock_volume - part_volume < -1e-8 * stock_volume:
        raise ValueError("stock volume is smaller than part volume")
    return max(0.0, stock_volume - part_volume)


def box_stock(bounds: np.ndarray, allowance: float) -> dict[str, Any]:
    dimensions = bounds[1] - bounds[0] + 2 * allowance
    return {
        "type": "axis_aligned_box",
        "origin_mm": (bounds[0] - allowance).tolist(),
        "dimensions_mm": dimensions.tolist(),
        "volume_mm3": float(np.prod(dimensions)),
    }


def _coaxial_mask(
    cylinder: Cylinder,
    axes: np.ndarray,
    origins: np.ndarray,
    lengths: np.ndarray,
    tolerance: float,
) -> np.ndarray:
    angle_sines = np.linalg.norm(np.cross(cylinder.axis, axes), axis=1)
    offsets = np.linalg.norm(np.cross(origins - cylinder.origin, cylinder.axis), axis=1)
    deviation = offsets + angle_sines * np.maximum(cylinder.length, lengths)
    mask: np.ndarray = (angle_sines <= 1e-6) & (deviation <= tolerance)
    return mask


def _rectangular_recesses(
    solid: Any, model_bounds: np.ndarray, tolerance: float
) -> list[dict[str, Any]]:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepGProp import BRepGProp
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import (
        TopTools_IndexedDataMapOfShapeListOfShape,
        TopTools_IndexedMapOfShape,
    )

    def bounds_for(shape: Any) -> np.ndarray:
        box = Bnd_Box()
        BRepBndLib.AddOptimal_s(shape, box, False, False)
        return np.array([box.CornerMin().Coord(), box.CornerMax().Coord()])

    faces = TopExp_Explorer(solid, TopAbs_FACE)
    face_index = TopTools_IndexedMapOfShape()
    planes = {}
    face_id = 0
    while faces.More():
        face_id += 1
        face = TopoDS.Face_s(faces.Current())
        faces.Next()
        face_index.Add(face)
        surface = BRepAdaptor_Surface(face)
        if surface.GetType() != GeomAbs_Plane:
            continue
        normal = np.array(surface.Plane().Axis().Direction().Coord())
        if face.Orientation() == TopAbs_REVERSED:
            normal = -normal
        axis = int(np.argmax(np.abs(normal)))
        if abs(normal[axis]) >= 1 - 1e-8:
            planes[face_id] = (normal, axis, bounds_for(face))

    ancestors = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(solid, TopAbs_EDGE, TopAbs_FACE, ancestors)
    features: dict[tuple[int, ...], dict[str, Any]] = {}
    for floor_id, (normal, axis, box) in planes.items():
        floor = TopoDS.Face_s(face_index.FindKey(floor_id))
        center = box.mean(axis=0)
        exterior = model_bounds[int(normal[axis] > 0), axis]
        depth = abs(exterior - center[axis])
        other_axes = tuple(index for index in range(3) if index != axis)
        spans = [box[1, index] - box[0, index] for index in other_axes]
        if depth <= tolerance or min(spans) <= tolerance:
            continue
        area = GProp_GProps()
        BRepGProp.SurfaceProperties_s(floor, area)
        if not math.isclose(area.Mass(), spans[0] * spans[1], rel_tol=1e-7):
            continue
        edges = TopExp_Explorer(floor, TopAbs_EDGE)
        edge_count = 0
        walls: set[int] = set()
        open_edge_count = 0
        while edges.More():
            edge = edges.Current()
            edges.Next()
            edge_count += 1
            edge_wall = False
            for neighbor in ancestors.FindFromKey(edge):
                wall_id = face_index.FindIndex(neighbor)
                if wall_id == floor_id or wall_id not in planes:
                    continue
                wall_normal, wall_axis, wall_box = planes[wall_id]
                if (
                    wall_axis != axis
                    and np.dot(wall_normal, center - wall_box.mean(axis=0)) > tolerance
                    and wall_box[0, axis] - tolerance
                    <= exterior
                    <= wall_box[1, axis] + tolerance
                ):
                    walls.add(wall_id)
                    edge_wall = True
            if not edge_wall:
                edge_box = bounds_for(edge)
                if any(
                    abs(edge_box[0, index] - edge_box[1, index]) <= tolerance
                    and any(
                        abs(edge_box[0, index] - boundary) <= tolerance
                        for boundary in model_bounds[:, index]
                    )
                    for index in other_axes
                ):
                    open_edge_count += 1
        if edge_count != 4 or (len(walls), open_edge_count) not in {(4, 0), (3, 1)}:
            continue
        width, length = sorted(spans)
        face_ids = [floor_id, *sorted(walls)]
        key = tuple(sorted(face_ids))
        existing = features.get(key)
        if existing and existing["depth_mm"] <= depth:
            existing["entry_side_vectors"].append(normal.tolist())
        else:
            features[key] = {
                "type": "slot" if open_edge_count else "pocket",
                "face_id": floor_id,
                "face_ids": face_ids,
                "width_mm": float(width),
                "length_mm": float(length),
                "depth_mm": float(depth),
                "entry_side_vectors": [
                    normal.tolist(),
                    *(existing["entry_side_vectors"] if existing else []),
                ],
            }
    return list(features.values())


def recognize_solid(solid: Any, allowance: float) -> dict[str, Any]:
    from OCP.Bnd import Bnd_Box, Bnd_OBB
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.BRepGProp import BRepGProp
    from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt
    from OCP.GProp import GProp_GProps
    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
    from OCP.TopAbs import TopAbs_FACE, TopAbs_IN, TopAbs_OUT
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(solid, box, False, False)
    bounds = np.array([box.CornerMin().Coord(), box.CornerMax().Coord()])
    obb = Bnd_OBB()
    BRepBndLib.AddOBB_s(solid, obb, False, True, False)
    diagonal = float(np.linalg.norm(bounds[1] - bounds[0]))
    center = bounds.mean(axis=0)
    tolerance = max(1e-6, diagonal * 1e-8)

    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(solid, props, True, False, False)
    part_volume = props.Mass()
    if not math.isfinite(part_volume) or part_volume <= 0:
        raise ValueError("expected a positive, finite solid volume")

    surface_props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(solid, surface_props, False, False)

    classifier = BRepClass3d_SolidClassifier(solid)

    def classify(point: np.ndarray) -> Any:
        classifier.Perform(gp_Pnt(*point), tolerance)
        return classifier.State()

    cylinders = []
    planes = []
    unresolved_faces = []
    faces = TopExp_Explorer(solid, TopAbs_FACE)
    face_id = 0
    while faces.More():
        face_id += 1
        face = TopoDS.Face_s(faces.Current())
        faces.Next()
        surface = BRepAdaptor_Surface(face)
        if surface.GetType() == GeomAbs_Plane:
            plane = surface.Plane()
            planes.append(
                (
                    np.array(plane.Axis().Direction().Coord()),
                    np.array(plane.Location().Coord()),
                )
            )
            continue
        if surface.GetType() != GeomAbs_Cylinder:
            unresolved_faces.append(face_id)
            continue

        cylinder = surface.Cylinder()
        u0, u1 = surface.FirstUParameter(), surface.LastUParameter()
        v0, v1 = surface.FirstVParameter(), surface.LastVParameter()
        radius = cylinder.Radius()
        area = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, area, False, False)
        if (
            radius <= 16 * tolerance
            or v1 - v0 <= 16 * tolerance
            or abs(u1 - u0 - math.tau) > 1e-6
            or not math.isclose(
                area.Mass(), math.tau * radius * (v1 - v0), rel_tol=1e-6
            )
        ):
            unresolved_faces.append(face_id)
            continue

        axis = np.array(cylinder.Axis().Direction().Coord())
        if axis[np.argmax(np.abs(axis))] < 0:
            axis = -axis
        location = np.array(cylinder.Location().Coord())
        origin = location + float((center - location) @ axis) * axis
        mid = np.array(surface.Value((u0 + u1) / 2, (v0 + v1) / 2).Coord())
        radial = mid - origin - float((mid - origin) @ axis) * axis
        offset = (8 * tolerance / radius) * radial
        states = classify(mid - offset), classify(mid + offset)
        if states not in ((TopAbs_OUT, TopAbs_IN), (TopAbs_IN, TopAbs_OUT)):
            unresolved_faces.append(face_id)
            continue
        end0 = np.array(surface.Value(u0, v0).Coord())
        end1 = np.array(surface.Value(u0, v1).Coord())
        low, high = sorted(float((p - origin) @ axis) for p in (end0, end1))
        cylinders.append(
            Cylinder(
                face_id,
                origin,
                axis,
                (low, high),
                radius,
                states == (TopAbs_OUT, TopAbs_IN),
            )
        )

    outer = [cylinder for cylinder in cylinders if not cylinder.internal]
    inner = [cylinder for cylinder in cylinders if cylinder.internal]
    axes = np.array([cylinder.axis for cylinder in cylinders]).reshape(-1, 3)
    origins = np.array([cylinder.origin for cylinder in cylinders]).reshape(-1, 3)
    lengths = np.array([cylinder.length for cylinder in cylinders])
    is_inner = np.array([cylinder.internal for cylinder in cylinders], dtype=bool)
    stock = box_stock(bounds, allowance)
    family = "undetermined"
    features = []
    operations = []
    review = ["fixture_and_tool_access_unverified", "nominal_stock_assumed"]
    if unresolved_faces:
        review.append("unsupported_surfaces_present")
    if not outer and not unresolved_faces and planes:
        family = "prismatic_candidate"
    if (
        outer
        and not unresolved_faces
        and _coaxial_mask(outer[0], axes, origins, lengths, tolerance).all()
        and all(
            np.linalg.norm(np.cross(normal, outer[0].axis)) <= 1e-6
            for normal, _ in planes
        )
    ):
        family = "turning_candidate"
        axis, origin = outer[0].axis, outer[0].origin
        stations = [value for cylinder in cylinders for value in cylinder.ends]
        stations.extend(float((location - origin) @ axis) for _, location in planes)
        radius = max(cylinder.radius for cylinder in outer) + allowance
        length = max(stations) - min(stations) + 2 * allowance
        stock = {
            "type": "round_bar",
            "axis": axis.tolist(),
            "start_center_mm": (origin + (min(stations) - allowance) * axis).tolist(),
            "diameter_mm": 2 * radius,
            "length_mm": length,
            "volume_mm3": math.pi * radius**2 * length,
        }
        if allowance > tolerance:
            operations.append(
                {"type": "facing", "axial_allowance_per_end_mm": allowance}
            )
        for cylinder in sorted(outer, key=lambda cylinder: cylinder.ends):
            feature = {
                "type": "external_cylindrical_step",
                "face_id": cylinder.face_id,
                "diameter_mm": 2 * cylinder.radius,
                "length_mm": cylinder.length,
                "axial_interval_mm": list(cylinder.ends),
                "axis_reference_mm": cylinder.origin.tolist(),
                "axis": cylinder.axis.tolist(),
            }
            features.append(feature)
            if radius - cylinder.radius > tolerance:
                operations.append(
                    {
                        "type": "external_turning",
                        "face_id": cylinder.face_id,
                        "radial_stock_mm": radius - cylinder.radius,
                    }
                )

    intersector = IntCurvesFace_ShapeIntersector()
    intersector.Load(solid, tolerance)
    inner_axes = axes[is_inner]
    inner_origins = origins[is_inner]
    inner_lengths = lengths[is_inner]
    for index, cylinder in enumerate(inner):
        mid = cylinder.origin + (sum(cylinder.ends) / 2) * cylinder.axis
        if classify(mid) != TopAbs_OUT:
            review.append(f"face_{cylinder.face_id}_axis_blocked_in_bore")
            continue
        approaches = []
        for side in (-1, 1):
            outward = side * cylinder.axis
            ray = gp_Lin(gp_Pnt(*mid), gp_Dir(*outward))
            intersector.Perform(ray, 0.0, 2 * diagonal)
            if intersector.IsDone() and intersector.NbPnt() == 0:
                approaches.append(outward.tolist())
        feature = {
            "type": "cylindrical_bore_wall",
            "face_id": cylinder.face_id,
            "axis_point_mm": mid.tolist(),
            "axis": cylinder.axis.tolist(),
            "diameter_mm": 2 * cylinder.radius,
            "wall_length_mm": cylinder.length,
            "entry_side_vectors": approaches,
        }
        features.append(feature)
        if not approaches:
            review.append(f"face_{cylinder.face_id}_no_axial_access")
        else:
            coaxial = _coaxial_mask(
                cylinder, inner_axes, inner_origins, inner_lengths, tolerance
            )
            coaxial[index] = False
            if coaxial.any():
                review.append(
                    f"face_{cylinder.face_id}_coaxial_hole_group_requires_review"
                )
            else:
                operations.append(
                    {
                        "type": "drilling_candidate",
                        "face_id": cylinder.face_id,
                        "entry_side_vectors": approaches,
                    }
                )

    if family == "prismatic_candidate":
        features.extend(_rectangular_recesses(solid, bounds, tolerance))
    return {
        "surface_area_mm2": surface_props.Mass(),
        "obb_dimensions_mm": [2 * obb.XHSize(), 2 * obb.YHSize(), 2 * obb.ZHSize()],
        "part_family": family,
        "bounds_mm": bounds.tolist(),
        "part_volume_mm3": part_volume,
        "stock": stock,
        "nominal_removal_mm3": removal_volume(stock["volume_mm3"], part_volume),
        "features": features,
        "operation_candidates": operations,
        "unresolved_face_ids": unresolved_faces,
        "review": review,
    }

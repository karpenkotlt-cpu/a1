"""Planar contours emitted as native SolidCraft sketch curves."""

import math
from dataclasses import dataclass
from typing import TypeAlias

from app.services.scad_evaluate import Scalar

Point: TypeAlias = tuple[Scalar, Scalar]
Coordinates: TypeAlias = tuple[float, float]
_CORNER_TOLERANCE = 1e-8


@dataclass(frozen=True, slots=True)
class Circle:
    center: Point
    radius: Scalar

    def at(self, direction: Point) -> Point:
        return (
            self.center[0] + self.radius * direction[0],
            self.center[1] + self.radius * direction[1],
        )


@dataclass(frozen=True, slots=True)
class Ellipse:
    center: Point
    radius: Scalar
    x_axis: Point
    y_axis: Point

    def control_points(self) -> tuple[Point, ...]:
        # A rational quadratic with four quadrants preserves an affine image
        # of a circle exactly. Its weights stay fixed when the axes change.
        outline = (
            (1, 0),
            (1, 1),
            (0, 1),
            (-1, 1),
            (-1, 0),
            (-1, -1),
            (0, -1),
            (1, -1),
            (1, 0),
        )
        x, y = self.center
        return tuple(
            (
                x
                + self.radius
                * (self.x_axis[0] * Scalar(u) + self.y_axis[0] * Scalar(v)),
                y
                + self.radius
                * (self.x_axis[1] * Scalar(u) + self.y_axis[1] * Scalar(v)),
            )
            for u, v in outline
        )


@dataclass(frozen=True, slots=True)
class Polygon:
    points: tuple[Point, ...]


@dataclass(frozen=True, slots=True)
class Line:
    start: Point
    end: Point


@dataclass(frozen=True, slots=True)
class Arc:
    center: Point
    start: Point
    end: Point


Profile: TypeAlias = Circle | Ellipse | Polygon | tuple[Line | Arc, ...]


def coordinates(point: Point) -> Coordinates:
    return point[0].value, point[1].value


def _convex_inset(vertices: list[Coordinates], radius: float) -> list[Coordinates]:
    # Each new corner is the intersection of its two inward-shifted sides.
    following = vertices[1:] + vertices[:1]
    normals: list[Coordinates] = []
    for (x, y), (next_x, next_y) in zip(vertices, following, strict=True):
        dx, dy = next_x - x, next_y - y
        length = math.hypot(dx, dy)
        if length <= _CORNER_TOLERANCE:
            raise ValueError("сторона контура слишком короткая")
        normals.append((-dy / length, dx / length))

    total_turn = 0.0
    inset: list[Coordinates] = []
    for index, (x, y) in enumerate(vertices):
        ax, ay = normals[index - 1]
        bx, by = normals[index]
        dot = ax * bx + ay * by
        turn = math.atan2(ax * by - ay * bx, dot)
        if turn <= 1e-10:
            raise ValueError("скругляемый многоугольник должен быть строго выпуклым")
        total_turn += turn
        distance = radius / (1 + dot)
        inset.append((x + distance * (ax + bx), y + distance * (ay + by)))
    # A strictly convex boundary turns left through exactly one revolution.
    if not math.isclose(total_turn, math.tau, rel_tol=0, abs_tol=1e-7):
        raise ValueError("скругляемый многоугольник должен быть строго выпуклым")
    if any(
        (next_x - x) * ny - (next_y - y) * nx <= _CORNER_TOLERANCE
        for (x, y), (next_x, next_y), (nx, ny) in zip(
            inset, inset[1:] + inset[:1], normals, strict=True
        )
    ):
        raise ValueError("внутренний offset убирает стороны контура")
    return inset


def _circle_cut_corners(
    vertices: list[Coordinates], center: Coordinates, radius: float
) -> tuple[list[Coordinates], tuple[bool, ...], tuple[int, ...]]:
    cx, cy = center
    clearances = [math.hypot(x - cx, y - cy) - radius for x, y in vertices]
    if any(abs(clearance) <= _CORNER_TOLERANCE for clearance in clearances):
        raise ValueError("окружность проходит через вершину контура")
    outside = tuple(clearance > 0 for clearance in clearances)
    corners = [point for point, keep in zip(vertices, outside, strict=True) if keep]
    crossings: list[int] = []
    for (x, y), (next_x, next_y) in zip(
        vertices, vertices[1:] + vertices[:1], strict=True
    ):
        dx, dy = next_x - x, next_y - y
        length = math.hypot(dx, dy)
        ux, uy = dx / length, dy / length
        along = (cx - x) * ux + (cy - y) * uy
        normal = abs((cx - x) * uy - (cy - y) * ux)
        if 0 < along < length and abs(normal - radius) <= _CORNER_TOLERANCE:
            raise ValueError("окружность касается стороны контура")
        hits = 0
        if normal < radius:
            half_chord = math.sqrt((radius - normal) * (radius + normal))
            for distance in (along - half_chord, along + half_chord):
                if 0 < distance < length:
                    hits += 1
                    corners.append((x + distance * ux, y + distance * uy))
        crossings.append(hits)
    if sum(crossings) != 2:
        raise ValueError("круглый вырез должен пересекать границу в двух точках")
    return corners, outside, tuple(crossings)


def radial_opening_corners(
    polygon: Polygon, radius: float, cut: Circle | None
) -> list[Coordinates]:
    vertices = [coordinates(point) for point in polygon.points]
    (x, y), (next_x, next_y), (last_x, last_y) = vertices[:3]
    if (next_x - x) * (last_y - y) < (next_y - y) * (last_x - x):
        vertices.reverse()
    inset = _convex_inset(vertices, radius)
    if cut is None:
        return vertices

    # Erosion of a difference insets the exterior and grows the cutter.
    # The reverse radial offset equals corner fillets while those sides survive.
    center = coordinates(cut.center)
    corners, outside, crossings = _circle_cut_corners(
        vertices, center, cut.radius.value
    )
    _, inset_outside, inset_crossings = _circle_cut_corners(
        inset, center, cut.radius.value + radius
    )
    if (outside, crossings) != (inset_outside, inset_crossings):
        raise ValueError("внутренний offset меняет структуру круглого выреза")
    return corners


def _tangent_angles(first: Circle, second: Circle) -> tuple[float, ...]:
    dx = second.center[0].value - first.center[0].value
    dy = second.center[1].value - first.center[1].value
    distance = math.hypot(dx, dy)
    delta = first.radius.value - second.radius.value
    if distance <= abs(delta):
        return ()
    axis = math.atan2(dy, dx)
    turn = math.acos(delta / distance)
    return (axis - turn) % math.tau, (axis + turn) % math.tau


def _tangent_direction(first: Circle, second: Circle, angle: float) -> Point:
    dx = second.center[0] - first.center[0]
    dy = second.center[1] - first.center[1]
    distance2 = dx * dx + dy * dy
    delta = first.radius - second.radius
    parallel = delta / distance2
    normal = (distance2 - delta * delta).function("sqrt") / distance2
    if dx.value * math.sin(angle) - dy.value * math.cos(angle) < 0:
        normal = -normal
    return dx * parallel - dy * normal, dy * parallel + dx * normal


def convex_hull(profiles: list[Circle | Polygon]) -> Profile:
    # A vertex is a disk of radius zero. A disk becomes the outer support
    # wherever dot(center, normal) + radius exceeds all the other supports.
    sites: dict[tuple[float, float, float], Circle] = {}
    for profile in profiles:
        profile_disks = (
            (profile,)
            if isinstance(profile, Circle)
            else (Circle(point, Scalar(0.0)) for point in profile.points)
        )
        for disk in profile_disks:
            sites.setdefault((*coordinates(disk.center), disk.radius.value), disk)
    disks = tuple(sites.values())
    if not disks or len(disks) > 160:
        raise ValueError("для hull требуется от 1 до 160 опорных точек и окружностей.")
    angles = {0.0, math.tau}
    for index, disk in enumerate(disks):
        for other in disks[:index]:
            angles.update(_tangent_angles(disk, other))

    supports: list[tuple[float, Circle]] = []
    ordered = sorted(angles)
    for left, right in zip(ordered, ordered[1:], strict=False):
        if right - left < 1e-10:
            continue
        middle = (left + right) / 2
        x, y = math.cos(middle), math.sin(middle)
        _, selected = max(
            sites.items(),
            key=lambda entry: entry[0][0] * x + entry[0][1] * y + entry[0][2],
        )
        if not supports or supports[-1][1] is not selected:
            supports.append((left, selected))
    if len(supports) == 1 and supports[0][1].radius.value > 0:
        return supports[0][1]
    if len(supports) > 1 and supports[0][1] is supports[-1][1]:
        supports.pop(0)
    if len(supports) < 2 or (
        len(supports) < 3 and all(disk.radius.value == 0 for _, disk in supports)
    ):
        raise ValueError("опоры hull не образуют замкнутый профиль.")

    directions = [
        _tangent_direction(supports[i - 1][1], disk, angle)
        for i, (angle, disk) in enumerate(supports)
    ]
    starts = [
        disk.at(direction)
        for (_, disk), direction in zip(supports, directions, strict=True)
    ]
    contour: list[Line | Arc] = []
    for i, (_, disk) in enumerate(supports):
        next_index = (i + 1) % len(supports)
        end = disk.at(directions[next_index])
        if disk.radius.value > 0:
            contour.append(Arc(disk.center, starts[i], end))
        contour.append(Line(end, starts[next_index]))
    return tuple(contour)

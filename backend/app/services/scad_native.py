"""Translate OpenSCAD CSG directly into a SolidCraft feature timeline."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import TypeAlias

from app.services.scad_commands import MAX_POLYGON_SIDES, CadStep, UnsupportedScad, step
from app.services.scad_evaluate import (
    Parameters,
    Scalar,
    Shape,
    Value,
    bind,
    evaluate,
    scalar,
    vector,
)
from app.services.scad_profiles import (
    Arc,
    Circle,
    Coordinates,
    Ellipse,
    Point,
    Polygon,
    Profile,
    convex_hull,
    coordinates,
    radial_opening_corners,
)
from app.services.scad_syntax import parse

_ZERO = Scalar(0.0)
_ONE = Scalar(1.0)
_HALF = Scalar(0.5)
_ORIGIN = (_ZERO, _ZERO)
_BOOLEAN = {"union": "join", "difference": "cut", "intersection": "intersect"}
_TRANSFORMS = {"translate", "rotate", "scale", "mirror"}
_PROFILE_AXES = ((1, 2), (2, 0), (0, 1))
_AXIS_DIRECTIONS = ((1, 0, 0), (0, 1, 0), (0, 0, 1))

PointMap: TypeAlias = Callable[[Point], Point]
Vec3: TypeAlias = tuple[Scalar, Scalar, Scalar]


def _identity(point: Point) -> Point:
    return point


def _number(shape: Shape, args: dict[str, Value], name: str, default: Scalar) -> Scalar:
    return scalar(args.get(name, default), shape.token)


def _positive(shape: Shape, size: Scalar) -> Scalar:
    if size.value <= 0:
        raise shape.token.error(f"размер «{shape.kind}» должен быть положительным.")
    return size


def _centered(shape: Shape, args: dict[str, Value]) -> bool:
    center = args.get("center", False)
    if not isinstance(center, bool):
        raise shape.token.error("center должен быть true или false.")
    return center


def _sizes(shape: Shape, value: Value, count: int) -> tuple[Scalar, ...]:
    if isinstance(value, Scalar):
        return (_positive(shape, value),) * count
    items = vector(value, shape.token)
    if len(items) != count:
        raise shape.token.error(
            f"для размера «{shape.kind}» требуется {count} координат."
        )
    return tuple(_positive(shape, scalar(item, shape.token)) for item in items)


def _radii(
    args: dict[str, Value], shape: Shape, suffix: str = "", default: Scalar = _ONE
) -> Scalar:
    if f"d{suffix}" in args:
        return scalar(args[f"d{suffix}"], shape.token) * _HALF
    return _number(shape, args, f"r{suffix}", default)


def _offset_distance(shape: Shape, *, radial: bool = False) -> Scalar:
    args = bind(shape.token, shape.arguments, ("r", "delta", "chamfer"))
    if (
        len(args.keys() & {"r", "delta"}) != 1
        or (radial and "r" not in args)
        or args.get("chamfer", False) is not False
    ):
        raise shape.token.error("для скругления offset требуется явно заданный радиус.")
    return scalar(args.get("r", args.get("delta")), shape.token)


def _offset_operand(shape: Shape) -> Shape:
    if len(shape.children) != 1:
        raise shape.token.error("для скругления offset нужен один дочерний контур.")
    operand = shape.children[0]
    while operand.kind == "union" and len(operand.children) == 1:
        bind(operand.token, operand.arguments, ())
        operand = operand.children[0]
    return operand


def _cube_dimensions(shape: Shape) -> tuple[tuple[Scalar, ...], bool]:
    args = bind(shape.token, shape.arguments, ("size", "center"))
    return _sizes(shape, args.get("size", _ONE), 3), _centered(shape, args)


def _cylinder_dimensions(shape: Shape) -> tuple[Scalar, Scalar, Scalar, bool]:
    args = bind(
        shape.token,
        shape.arguments,
        ("h", "r1", "r2", "center", "r", "d", "d1", "d2"),
    )
    height = _positive(shape, _number(shape, args, "h", _ONE))
    common = _radii(args, shape)
    lower = _radii(args, shape, "1", common)
    upper = _radii(args, shape, "2", common)
    if min(lower.value, upper.value) < 0 or max(lower.value, upper.value) == 0:
        raise shape.token.error("радиусы cylinder заданы вне допустимого диапазона.")
    return height, lower, upper, _centered(shape, args)


def _vec3(shape: Shape, value: Value, *, allow_xy: bool = False) -> Vec3:
    items = vector(value, shape.token)
    if len(items) == 2 and allow_xy:
        items = (*items, _ZERO)
    if len(items) != 3:
        raise shape.token.error(f"ожидалось три координаты для «{shape.kind}».")
    return (
        scalar(items[0], shape.token),
        scalar(items[1], shape.token),
        scalar(items[2], shape.token),
    )


def _translation(shape: Shape) -> Vec3:
    values = bind(shape.token, shape.arguments, ("v",))
    return _vec3(shape, values.get("v"), allow_xy=True)


def _mirror_normal(shape: Shape, parameters: Parameters) -> tuple[float, float, float]:
    args = bind(shape.token, shape.arguments, ("v",))
    normal = _vec3(shape, args.get("v", (_ONE, _ZERO, _ZERO)), allow_xy=True)
    parameters.fix(normal)
    x, y, z = (component.value for component in normal)
    largest = max(abs(x), abs(y), abs(z))
    return (x / largest, y / largest, z / largest) if largest else (0.0, 0.0, 0.0)


def _planar_mirror(shape: Shape, parameters: Parameters) -> tuple[float, float, float]:
    x, y, z = _mirror_normal(shape, parameters)
    length = math.hypot(x, y)
    if length == 0:
        return 1.0, 0.0, 1.0
    # OpenSCAD uses the XY block of the 3D reflection for 2D geometry.
    horizontal = x * x + y * y
    vertical = z * z
    factor = (vertical - horizontal) / (vertical + horizontal)
    if factor == 0:
        raise shape.token.error("mirror вырождает плоский профиль.")
    return x / length, y / length, factor


def _scale_factors(shape: Shape, *, planar: bool = False) -> Vec3:
    values = bind(shape.token, shape.arguments, ("v",))
    scale = values.get("v", _ONE)
    if isinstance(scale, Scalar):
        x, y, z = scale, scale, scale
    else:
        components = vector(scale, shape.token)
        if len(components) == 2:
            components = (*components, _ONE)
        x, y, z = _vec3(shape, components)
    factors = (x, y, _ONE if planar else z)
    if any(factor.value == 0 for factor in factors):
        raise shape.token.error("нулевой коэффициент scale вырождает геометрию.")
    return factors


def _magnitude(value: Scalar) -> Scalar:
    return -value if value.value < 0 else value


@dataclass(frozen=True)
class _PlanarTransform:
    origin: Point = _ORIGIN
    x_axis: Point = (_ONE, _ZERO)
    y_axis: Point = (_ZERO, _ONE)
    circle_scale: Scalar | None = _ONE

    def vector(self, point: Point) -> Point:
        x, y = point
        return (
            self.x_axis[0] * x + self.y_axis[0] * y,
            self.x_axis[1] * x + self.y_axis[1] * y,
        )

    def point(self, point: Point) -> Point:
        x, y = self.vector(point)
        return self.origin[0] + x, self.origin[1] + y

    def compose(self, local: _PlanarTransform) -> _PlanarTransform:
        scale = None
        if self.circle_scale is not None and local.circle_scale is not None:
            scale = self.circle_scale * local.circle_scale
        return _PlanarTransform(
            self.point(local.origin),
            self.vector(local.x_axis),
            self.vector(local.y_axis),
            scale,
        )


_IDENTITY_TRANSFORM = _PlanarTransform()


def _place_hull(
    profiles: list[Circle | Polygon], transform: _PlanarTransform
) -> list[Circle | Polygon]:
    placed: list[Circle | Polygon] = []
    for profile in profiles:
        if isinstance(profile, Circle):
            assert transform.circle_scale is not None
            placed.append(
                Circle(
                    transform.point(profile.center),
                    profile.radius * transform.circle_scale,
                )
            )
        else:
            placed.append(
                Polygon(tuple(transform.point(point) for point in profile.points))
            )
    return placed


def _normalize_hull(
    profiles: list[Circle | Ellipse | Polygon],
) -> tuple[list[Circle | Polygon], Scalar, Scalar]:
    ellipses = [profile for profile in profiles if isinstance(profile, Ellipse)]
    if not ellipses:
        return (
            [profile for profile in profiles if not isinstance(profile, Ellipse)],
            _ONE,
            _ONE,
        )

    # Convex hull commutes with an invertible affine map. Use the existing
    # circle/vertex hull in coordinates shared by the elliptic profiles.
    first = ellipses[0]
    x, y = _magnitude(first.x_axis[0]), _magnitude(first.y_axis[1])
    if any(isinstance(profile, Circle) for profile in profiles) or any(
        ellipse.x_axis[1] != _ZERO
        or ellipse.y_axis[0] != _ZERO
        or _magnitude(ellipse.x_axis[0]) != x
        or _magnitude(ellipse.y_axis[1]) != y
        for ellipse in ellipses
    ):
        raise ValueError("для hull эллипсы должны иметь общий масштаб вдоль X и Y.")

    inverse = _PlanarTransform(x_axis=(_ONE / x, _ZERO), y_axis=(_ZERO, _ONE / y))
    normalized: list[Circle | Polygon] = []
    for profile in profiles:
        if isinstance(profile, Ellipse):
            normalized.append(Circle(inverse.point(profile.center), profile.radius))
        elif isinstance(profile, Polygon):
            normalized.append(
                Polygon(tuple(inverse.point(point) for point in profile.points))
            )
    return normalized, x, y


def _rotation(shape: Shape) -> list[tuple[Vec3, Scalar]]:
    values = bind(shape.token, shape.arguments, ("a", "v"))
    angle = values.get("a", _ZERO)
    if isinstance(angle, tuple):
        rx, ry, rz = _vec3(shape, angle, allow_xy=True)
        return [
            ((_ONE, _ZERO, _ZERO), rx),
            ((_ZERO, _ONE, _ZERO), ry),
            ((_ZERO, _ZERO, _ONE), rz),
        ]
    axis = _vec3(shape, values.get("v", (_ZERO, _ZERO, _ONE)))
    if all(component.value == 0 for component in axis):
        raise shape.token.error("ось rotate не может быть нулевой.")
    return [(axis, scalar(angle, shape.token))]


def _clean_polygon(points: tuple[Point, ...], shape: Shape) -> Polygon:
    result: list[Point] = []
    for point in points:
        if not result or coordinates(point) != coordinates(result[-1]):
            result.append(point)
    if len(result) > 1 and coordinates(result[0]) == coordinates(result[-1]):
        result.pop()
    if len({coordinates(point) for point in result}) < 3:
        raise shape.token.error("контур должен содержать минимум три разные точки.")
    return Polygon(tuple(result))


def _faceted_circle(radius: Scalar, fragments: int, transform: PointMap) -> Polygon:
    circle = Circle(_ORIGIN, radius)
    points = []
    for i in range(fragments):
        angle = math.tau * i / fragments
        points.append(
            transform(circle.at((Scalar(math.cos(angle)), Scalar(math.sin(angle)))))
        )
    return Polygon(tuple(points))


def _faceted(shape: Shape) -> bool:
    return 0 < shape.fragments <= MAX_POLYGON_SIDES


@dataclass(frozen=True)
class _PrismTransform:
    # Each world coordinate takes one local coordinate, with scale and offset.
    axes: tuple[int, int, int] = (0, 1, 2)
    factors: Vec3 = (_ONE, _ONE, _ONE)
    origin: Vec3 = (_ZERO, _ZERO, _ZERO)

    def point(self, coordinates: Vec3) -> Vec3:
        x, y, z = (
            offset + factor * coordinates[axis]
            for axis, factor, offset in zip(
                self.axes, self.factors, self.origin, strict=True
            )
        )
        return x, y, z

    def compose(self, local: _PrismTransform) -> _PrismTransform:
        x, y, z = self.axes
        fx, fy, fz = self.factors
        return _PrismTransform(
            (local.axes[x], local.axes[y], local.axes[z]),
            (fx * local.factors[x], fy * local.factors[y], fz * local.factors[z]),
            self.point(local.origin),
        )

    def interval(
        self, axis: int, size: Scalar, centered: bool
    ) -> tuple[Scalar, Scalar]:
        factor = self.factors[axis]
        start = self.origin[axis]
        height = size * _magnitude(factor)
        if centered:
            start -= height * _HALF
        elif factor.value < 0:
            start -= height
        return start, height


_QUARTER_TURNS = (
    _PrismTransform((0, 2, 1), (_ONE, -_ONE, _ONE)),
    _PrismTransform((2, 1, 0), (_ONE, _ONE, -_ONE)),
    _PrismTransform((1, 0, 2), (-_ONE, _ONE, _ONE)),
)


def _prism_transform(shape: Shape, parameters: Parameters) -> _PrismTransform:
    if shape.kind == "translate":
        return _PrismTransform(origin=_translation(shape))
    if shape.kind == "scale":
        return _PrismTransform(factors=_scale_factors(shape))
    if shape.kind == "mirror":
        normal = _mirror_normal(shape, parameters)
        directions = [i for i, component in enumerate(normal) if component]
        axes = [0, 1, 2]
        factors = [_ONE, _ONE, _ONE]
        if len(directions) == 1:
            factors[directions[0]] = -_ONE
        elif len(directions) == 2 and all(abs(normal[i]) == 1 for i in directions):
            i, j = directions
            axes[i], axes[j] = j, i
            factors[i] = factors[j] = Scalar(-normal[i] * normal[j])
        elif directions:
            raise shape.token.error(
                "внутри объёмного hull зеркало должно сохранять направления осей."
            )
        return _PrismTransform(
            (axes[0], axes[1], axes[2]), (factors[0], factors[1], factors[2])
        )
    transform = _PrismTransform()
    for axis, angle in _rotation(shape):
        if angle == _ZERO:
            continue
        directions = [i for i, component in enumerate(axis) if component.value != 0]
        if (
            len(directions) != 1
            or angle.value % 90 != 0
            or angle.references
            or any(component.references for component in axis)
        ):
            raise shape.token.error(
                "внутри объёмного hull поддерживается поворот вокруг X, Y или Z "
                "на фиксированный угол, кратный 90°."
            )
        direction = directions[0]
        turns = int(angle.value / 90)
        if axis[direction].value < 0:
            turns = -turns
        turn = _QUARTER_TURNS[direction]
        for _ in range(turns % 4):
            transform = turn.compose(transform)
    return transform


@dataclass(frozen=True)
class _PrismSection:
    start: Scalar
    height: Scalar
    profile: Circle | Ellipse | Polygon


def _prism_sections(
    shape: Shape, transform: _PrismTransform
) -> dict[int, _PrismSection]:
    if shape.kind not in {"cube", "cylinder"} or shape.children:
        raise shape.token.error("в объёмном hull ожидается примитив cube или cylinder.")
    if shape.kind == "cube":
        sizes, centered = _cube_dimensions(shape)
        intervals = [
            transform.interval(world_axis, sizes[local_axis], centered)
            for world_axis, local_axis in enumerate(transform.axes)
        ]
        sections = {}
        for axis in (2, 0, 1):
            u, v = _PROFILE_AXES[axis]
            x, width = intervals[u]
            y, depth = intervals[v]
            start, height = intervals[axis]
            profile = Polygon(
                ((x, y), (x + width, y), (x + width, y + depth), (x, y + depth))
            )
            sections[axis] = _PrismSection(start, height, profile)
        return sections

    height, lower, upper, centered = _cylinder_dimensions(shape)
    if lower != upper:
        raise shape.token.error("в объёмном hull нужен цилиндр одинакового радиуса.")
    axis = transform.axes.index(2)
    u, v = _PROFILE_AXES[axis]
    start, height = transform.interval(axis, height, centered)
    center = transform.origin[u], transform.origin[v]
    sx, sy = _magnitude(transform.factors[u]), _magnitude(transform.factors[v])

    def project(point: Point) -> Point:
        world = transform.point((*point, _ZERO))
        return world[u], world[v]

    outline: Circle | Ellipse | Polygon
    if _faceted(shape):
        outline = _faceted_circle(lower, shape.fragments, project)
    elif sx == sy:
        outline = Circle(center, lower * sx)
    else:
        outline = Ellipse(center, lower, (sx, _ZERO), (_ZERO, sy))
    return {axis: _PrismSection(start, height, outline)}


def _prism_sources(
    shape: Shape, transform: _PrismTransform, parameters: Parameters
) -> Iterator[dict[int, _PrismSection]]:
    if shape.kind in {"hull", "union"}:
        bind(shape.token, shape.arguments, ())
    elif shape.kind in _TRANSFORMS:
        transform = transform.compose(_prism_transform(shape, parameters))
    else:
        yield _prism_sections(shape, transform)
        return
    for child in shape.children:
        yield from _prism_sources(child, transform, parameters)


@dataclass(frozen=True)
class _Extrusion:
    distance: Scalar | None = None  # None denotes a full revolution around Z.
    start: Scalar = _ZERO
    axis: int = 2


@dataclass(frozen=True)
class _Quantity:
    value: Scalar
    unit: str


def _render_argument(value: object, parameters: Parameters) -> object:
    if isinstance(value, _Quantity):
        return parameters.field(value.value, value.unit)
    if isinstance(value, list):
        return [_render_argument(item, parameters) for item in value]
    if isinstance(value, dict):
        return {key: _render_argument(item, parameters) for key, item in value.items()}
    return value


class _Translator:
    def __init__(self, parameters: Parameters) -> None:
        self.parameters = parameters
        self.steps: list[CadStep] = []
        self.sequence = 0

    def emit(self, command: str, **params: object) -> None:
        if len(self.steps) >= 4_000:
            raise UnsupportedScad("Превышен лимит операций при переносе SCAD.")
        self.steps.append(step(command, **params))

    def body(self) -> str:
        self.sequence += 1
        return f"SCAD body {self.sequence}"

    def length(self, value: Scalar) -> _Quantity:
        return _Quantity(value, "mm")

    def point(self, coordinates: tuple[Scalar, ...]) -> list[_Quantity]:
        return [self.length(value) for value in coordinates]

    def mirror_body(
        self, body: str, plane: str | dict[str, list[float]], *, name: str = "Mirror"
    ) -> str:
        reflected = self.body()
        self.emit(
            "solid.mirror", name=name, bodies=[body], plane=plane, body_name=reflected
        )
        self.emit("solid.remove", bodies=[body])
        return reflected

    def rotate_body(self, body: str, axis: list[float], angle: Scalar) -> None:
        if angle != _ZERO:
            self.emit(
                "solid.move",
                name="Rotate",
                bodies=[body],
                axis=axis,
                angle=_Quantity(angle, "deg"),
            )

    def scale_body(self, body: str, factors: Vec3) -> str:
        magnitudes = tuple(_magnitude(factor) for factor in factors)
        if any(factor != _ONE for factor in magnitudes):
            self.emit(
                "solid.scale",
                name="Scale",
                bodies=[body],
                origin=[0, 0, 0],
                factors=[_Quantity(factor, "") for factor in magnitudes],
            )
        for plane, factor in zip(("YZ", "XZ", "XY"), factors, strict=True):
            if factor.value < 0:
                body = self.mirror_body(body, plane, name="Mirror scale")
        return body

    def commands(self) -> list[CadStep]:
        geometry = [
            {
                "command": command["command"],
                "params": _render_argument(command["params"], self.parameters),
            }
            for command in self.steps
        ]
        return self.parameters.commands() + geometry

    def combine(
        self, bodies: list[str], operation: str, shape: Shape | None = None
    ) -> str:
        if not bodies:
            if shape is None:
                raise UnsupportedScad("В SCAD нет тел для построения.")
            raise shape.token.error(f"для «{shape.kind}» требуется дочерняя геометрия.")
        target, *tools = bodies
        if not tools:
            return target
        name = {"join": "Union", "cut": "Difference", "intersect": "Intersection"}[
            operation
        ]
        # SolidCraft intersects the target with the union of tools. OpenSCAD
        # intersection requires a common region across every operand.
        if operation == "intersect":
            for tool in tools:
                self.emit(
                    "solid.combine",
                    target=target,
                    tools=[tool],
                    operation=operation,
                    name=name,
                )
        else:
            self.emit(
                "solid.combine",
                target=target,
                tools=tools,
                operation=operation,
                name=name,
                touching="one_body",
            )
        return target

    def primitive(self, shape: Shape) -> str:
        if shape.children:
            raise shape.token.error(
                f"«{shape.kind}» должен быть примитивом без дочерних операций."
            )
        body = self.body()
        match shape.kind:
            case "cube":
                (x, y, z), centered = _cube_dimensions(shape)
                position = {"center": [0, 0, 0]} if centered else {}
                self.emit(
                    "solid.box",
                    name="Box",
                    body_name=body,
                    length=self.length(x),
                    width=self.length(y),
                    height=self.length(z),
                    **position,
                )
            case "sphere":
                args = bind(shape.token, shape.arguments, ("r", "d"))
                radius = _positive(shape, _radii(args, shape))
                if _faceted(shape):
                    raise shape.token.error(
                        "сфера с малым $fn требует гранной геометрии."
                    )
                self.emit(
                    "solid.sphere",
                    name="Sphere",
                    body_name=body,
                    radius=self.length(radius),
                )
            case "cylinder":
                return self.cylinder(shape, body)
        return body

    def cylinder(self, shape: Shape, body: str) -> str:
        height, lower, upper, centered = _cylinder_dimensions(shape)
        base = -height * _HALF if centered else _ZERO
        if _faceted(shape):
            if lower != upper:
                raise shape.token.error(
                    "конический цилиндр с малым $fn пока не поддерживается."
                )
            return self.sketch_solid(
                _faceted_circle(lower, shape.fragments, _identity),
                _Extrusion(height, base),
                body,
            )
        if lower == upper:
            self.emit(
                "solid.cylinder",
                name="Cylinder",
                body_name=body,
                base=self.point((_ZERO, _ZERO, base)),
                height=self.length(height),
                radius=self.length(lower),
            )
        else:
            axis: str | list[int] = "Z"
            if lower.value == 0:
                base += height
                lower, upper = upper, lower
                axis = [0, 0, -1]
            self.emit(
                "solid.cone",
                name="Cone",
                body_name=body,
                base=self.point((_ZERO, _ZERO, base)),
                axis=axis,
                height=self.length(height),
                radius=self.length(lower),
                top_radius=self.length(upper),
            )
        return body

    def planar_angle(self, shape: Shape) -> Scalar:
        angle = _ZERO
        for axis, rotation in _rotation(shape):
            if rotation.value == 0 and not rotation.references:
                continue
            if axis[0].value != 0 or axis[1].value != 0 or axis[2].value == 0:
                raise shape.token.error(
                    "вращение плоского профиля поддерживается вокруг Z."
                )
            self.parameters.fix(axis)
            angle += rotation if axis[2].value > 0 else -rotation
        return angle

    def planar_transform(self, shape: Shape) -> _PlanarTransform:
        if shape.kind == "translate":
            x, y, _ = _translation(shape)
            return _PlanarTransform(origin=(x, y))
        if shape.kind == "scale":
            x, y, _ = _scale_factors(shape, planar=True)
            radius = _magnitude(x) if _magnitude(x) == _magnitude(y) else None
            return _PlanarTransform(
                x_axis=(x, _ZERO),
                y_axis=(_ZERO, y),
                circle_scale=radius,
            )
        if shape.kind == "mirror":
            nx, ny, factor = _planar_mirror(shape, self.parameters)
            delta = factor - 1
            cross = Scalar(delta * nx * ny)
            return _PlanarTransform(
                x_axis=(Scalar(1 + delta * nx * nx), cross),
                y_axis=(cross, Scalar(1 + delta * ny * ny)),
                circle_scale=_ONE if abs(factor) == 1 else None,
            )
        angle = self.planar_angle(shape)
        sine, cosine = angle.function("sin"), angle.function("cos")
        return _PlanarTransform(x_axis=(cosine, sine), y_axis=(-sine, cosine))

    def outline(
        self, shape: Shape, transform: _PlanarTransform
    ) -> Circle | Ellipse | Polygon:
        point_map = transform.point

        if shape.children:
            raise shape.token.error(f"контур «{shape.kind}» имеет дочерние операции.")
        if shape.kind == "circle":
            args = bind(shape.token, shape.arguments, ("r", "d"))
            radius = _positive(shape, _radii(args, shape))
            if _faceted(shape):
                return _faceted_circle(radius, shape.fragments, point_map)
            if transform.circle_scale is not None:
                return Circle(transform.origin, radius * transform.circle_scale)
            return Ellipse(transform.origin, radius, transform.x_axis, transform.y_axis)
        if shape.kind == "square":
            args = bind(shape.token, shape.arguments, ("size", "center"))
            w, h = _sizes(shape, args.get("size", _ONE), 2)
            x, y = (-w * _HALF, -h * _HALF) if _centered(shape, args) else _ORIGIN
            return Polygon(
                tuple(
                    point_map(point)
                    for point in ((x, y), (x + w, y), (x + w, y + h), (x, y + h))
                )
            )
        if shape.kind == "polygon":
            args = bind(shape.token, shape.arguments, ("points", "paths", "convexity"))
            points: list[Point] = []
            for raw in vector(args.get("points"), shape.token):
                xy = vector(raw, shape.token)
                if len(xy) != 2:
                    raise shape.token.error(
                        "точка polygon должна содержать две координаты."
                    )
                points.append(
                    point_map((scalar(xy[0], shape.token), scalar(xy[1], shape.token)))
                )
            if (paths := args.get("paths")) is not None:
                groups = vector(paths, shape.token)
                if len(groups) != 1:
                    raise shape.token.error(
                        "polygon с несколькими контурами пока не поддерживается."
                    )
                indices = []
                for value in vector(groups[0], shape.token):
                    index = scalar(value, shape.token).value
                    if not float(index).is_integer() or not 0 <= index < len(points):
                        raise shape.token.error("индекс polygon вне списка точек.")
                    self.parameters.fix(value)
                    indices.append(int(index))
                points = [points[index] for index in indices]
            return _clean_polygon(tuple(points), shape)
        raise shape.token.error(f"контур «{shape.kind}» пока не поддерживается.")

    def hull_sources(
        self, shape: Shape, transform: _PlanarTransform
    ) -> list[Circle | Ellipse | Polygon]:
        if shape.kind in {"hull", "union"}:
            bind(shape.token, shape.arguments, ())
        elif shape.kind in _TRANSFORMS:
            transform = transform.compose(self.planar_transform(shape))
        else:
            return [self.outline(shape, transform)]
        return [
            profile
            for child in shape.children
            for profile in self.hull_sources(child, transform)
        ]

    def sketch_solid(self, profile: Profile, extrusion: _Extrusion, body: str) -> str:
        sketch = f"Profile {self.sequence}"
        if extrusion.distance is None:
            self.emit(
                "sketch.create",
                name=sketch,
                plane={"x_dir": [1, 0, 0], "y_dir": [0, 0, 1]},
            )
        else:
            u, v = _PROFILE_AXES[extrusion.axis]
            plane = (
                "XY"
                if extrusion.axis == 2
                else {
                    "x_dir": list(_AXIS_DIRECTIONS[u]),
                    "y_dir": list(_AXIS_DIRECTIONS[v]),
                }
            )
            self.emit(
                "sketch.create",
                name=sketch,
                plane=plane,
                offset=self.length(extrusion.start),
            )
        if isinstance(profile, Circle):
            self.emit(
                "sketch.circle.center",
                center=self.point(profile.center),
                radius=self.length(profile.radius),
            )
        elif isinstance(profile, Ellipse):
            w = math.sqrt(0.5)
            self.emit(
                "sketch.spline.control_knots",
                points=[self.point(point) for point in profile.control_points()],
                degree=2,
                knots=[0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 4],
                weights=[1, w, 1, w, 1, w, 1, w, 1],
            )
        elif isinstance(profile, Polygon):
            self.emit(
                "sketch.line",
                points=[self.point(point) for point in profile.points],
                closed=True,
                infer=False,
            )
        else:
            for curve in profile:
                if isinstance(curve, Arc):
                    self.emit(
                        "sketch.arc.center_point",
                        center=self.point(curve.center),
                        start=self.point(curve.start),
                        end=self.point(curve.end),
                        clockwise=False,
                    )
                else:
                    self.emit(
                        "sketch.line",
                        points=[self.point(curve.start), self.point(curve.end)],
                        infer=False,
                    )
        self.emit("sketch.finish")
        if extrusion.distance is None:
            self.emit(
                "solid.revolve",
                sketch=sketch,
                axis="Z",
                operation="new",
                body_name=body,
                name="Revolve",
            )
        else:
            self.emit(
                "solid.extrude",
                sketch=sketch,
                distance=self.length(extrusion.distance),
                operation="new",
                body_name=body,
                name="Extrude",
            )
        self.emit("browser.visibility", items=[sketch], visible=False)
        return body

    def planar_body(self, body: str, transforms: tuple[Shape, ...]) -> str:
        # A transform in the sketch plane commutes with straight extrusion.
        for transform in reversed(transforms):
            if transform.kind == "scale":
                body = self.scale_body(body, _scale_factors(transform, planar=True))
            elif transform.kind == "mirror":
                nx, ny, factor = _planar_mirror(transform, self.parameters)
                if factor == -1:
                    body = self.mirror_body(body, {"normal": [nx, ny, 0]})
                elif factor != 1:
                    angle = Scalar(math.degrees(math.atan2(ny, nx)))
                    self.rotate_body(body, [0, 0, 1], -angle)
                    body = self.scale_body(body, (Scalar(factor), _ONE, _ONE))
                    self.rotate_body(body, [0, 0, 1], angle)
            elif transform.kind == "translate":
                x, y, _ = _translation(transform)
                self.emit(
                    "solid.move",
                    name="Translate",
                    bodies=[body],
                    translate=self.point((x, y, _ZERO)),
                )
            else:
                self.rotate_body(body, [0, 0, 1], self.planar_angle(transform))
        return body

    def hull_solid(
        self,
        shape: Shape,
        extrusion: _Extrusion,
        transform: _PlanarTransform,
        transforms: tuple[Shape, ...],
    ) -> str:
        profiles = self.hull_sources(shape, _IDENTITY_TRANSFORM)
        outlines, x, y = _normalize_hull(profiles)
        if (
            x == _ONE
            and y == _ONE
            and (
                transform.circle_scale is not None
                or all(isinstance(profile, Polygon) for profile in outlines)
            )
        ):
            placed = _place_hull(outlines, transform)
            return self.sketch_solid(convex_hull(placed), extrusion, self.body())

        if extrusion.distance is not None:
            body = self.sketch_solid(convex_hull(outlines), extrusion, self.body())
            body = self.scale_body(body, (x, y, _ONE))
            return self.planar_body(body, transforms)

        # For a full revolution an axial stretch remains a Z scale, while a
        # radial stretch scales both horizontal axes.
        radial = transform.x_axis[0] * x
        axial = transform.y_axis[1] * y
        if transform.x_axis[1] != _ZERO or transform.y_axis[0] != _ZERO:
            raise shape.token.error(
                "scale в hull для вращения должен идти вдоль осей профиля."
            )
        translation = _PlanarTransform(
            origin=(transform.origin[0] / radial, transform.origin[1] / axial)
        )
        placed = _place_hull(outlines, translation)
        body = self.sketch_solid(convex_hull(placed), extrusion, self.body())
        return self.scale_body(body, (_magnitude(radial), _magnitude(radial), axial))

    def offset_corners(self, shape: Shape, radius: Scalar) -> list[Coordinates]:
        transform = _IDENTITY_TRANSFORM
        while shape.kind in _TRANSFORMS:
            transform = transform.compose(self.planar_transform(shape))
            shape = _offset_operand(shape)

        cut = None
        if shape.kind == "difference":
            bind(shape.token, shape.arguments, ())
            if len(shape.children) != 2:
                raise shape.token.error("offset поддерживает один круглый вырез.")
            exterior, cutter = shape.children
            cuts = self.hull_sources(cutter, transform)
            if len(cuts) != 1 or not isinstance(cuts[0], Circle):
                raise shape.token.error("для скругления offset нужен круглый вырез.")
            cut = cuts[0]
        else:
            exterior = shape
        profiles = self.hull_sources(exterior, transform)
        if len(profiles) != 1 or isinstance(profiles[0], Ellipse):
            raise shape.token.error("для скругления offset нужен один плоский профиль.")
        profile = profiles[0]
        if isinstance(profile, Circle):
            if cut is not None or profile.radius.value <= radius.value:
                raise shape.token.error("внутренний offset вырождает круговой профиль.")
            return []
        try:
            return radial_opening_corners(profile, radius.value, cut)
        except (ArithmeticError, ValueError) as exc:
            raise shape.token.error(
                f"не удалось скруглить контур offset ({exc})."
            ) from exc

    def offset_solid(
        self, shape: Shape, extrusion: _Extrusion, transforms: tuple[Shape, ...]
    ) -> str:
        radial = _offset_distance(shape, radial=True)
        inset = _offset_operand(shape)
        if (
            extrusion.distance is None
            or inset.kind != "offset"
            or radial.value <= 0
            or _offset_distance(inset) != -radial
            or _faceted(shape)
        ):
            raise shape.token.error(
                "для выдавливания поддерживается пара offset с равными "
                "по модулю внутренним смещением и наружным радиусом."
            )
        contour = _offset_operand(inset)
        corners = self.offset_corners(contour, radial)
        body = self.extrude(contour, extrusion)
        if corners:
            mid = (extrusion.start + extrusion.distance * _HALF).value
            self.emit(
                "solid.fillet",
                body=body,
                edges=[[x, y, mid] for x, y in corners],
                radius=self.length(radial),
                tangent_chain=False,
            )
        return self.planar_body(body, transforms)

    def extrude(
        self,
        shape: Shape,
        extrusion: _Extrusion,
        transform: _PlanarTransform = _IDENTITY_TRANSFORM,
        transforms: tuple[Shape, ...] = (),
    ) -> str:
        if shape.kind in _BOOLEAN or shape.kind in _TRANSFORMS:
            if shape.kind in _TRANSFORMS:
                transform = transform.compose(self.planar_transform(shape))
                transforms = (*transforms, shape)
            else:
                bind(shape.token, shape.arguments, ())
            return self.combine(
                [
                    self.extrude(child, extrusion, transform, transforms)
                    for child in shape.children
                ],
                _BOOLEAN.get(shape.kind, "join"),
                shape,
            )
        if shape.kind == "hull":
            try:
                return self.hull_solid(shape, extrusion, transform, transforms)
            except UnsupportedScad:
                raise
            except (ArithmeticError, ValueError) as exc:
                raise shape.token.error(
                    f"не удалось построить контур hull ({exc})."
                ) from exc
        if shape.kind == "offset":
            return self.offset_solid(shape, extrusion, transforms)
        profile = self.outline(shape, transform)
        return self.sketch_solid(profile, extrusion, self.body())

    def extrusion(self, shape: Shape) -> str:
        if shape.kind == "rotate_extrude":
            args = bind(shape.token, shape.arguments, ("angle", "convexity"))
            angle = _number(shape, args, "angle", Scalar(360.0))
            self.parameters.fix(angle)
            if angle.value != 360 or _faceted(shape):
                raise shape.token.error(
                    "поддерживается полный оборот rotate_extrude без малой огранки."
                )
            extrusion = _Extrusion()
        else:
            args = bind(
                shape.token,
                shape.arguments,
                ("height", "center", "convexity", "twist", "slices", "scale"),
            )
            height = _positive(shape, _number(shape, args, "height", _ONE))
            twist = _number(shape, args, "twist", _ZERO)
            scale = args.get("scale", _ONE)
            if not isinstance(scale, Scalar) or scale.value != 1 or twist.value != 0:
                raise shape.token.error(
                    "linear_extrude с twist или scale пока не поддерживается."
                )
            self.parameters.fix(twist)
            self.parameters.fix(scale)
            extrusion = _Extrusion(
                height, -height * _HALF if _centered(shape, args) else _ZERO
            )
        return self.combine(
            [self.extrude(child, extrusion) for child in shape.children], "join", shape
        )

    def prismatic_hull(self, shape: Shape) -> str:
        sources = list(_prism_sources(shape, _PrismTransform(), self.parameters))
        if not sources:
            raise shape.token.error("для hull требуется дочерняя геометрия.")
        for axis, first in sources[0].items():
            sections = [source[axis] for source in sources if axis in source]
            if len(sections) != len(sources) or any(
                section.start != first.start or section.height != first.height
                for section in sections
            ):
                continue
            # The hull of prisms over a shared interval is an extrusion of
            # the hull of their planar sections.
            try:
                profiles, x, y = _normalize_hull(
                    [section.profile for section in sections]
                )
                profile = convex_hull(profiles)
            except (ArithmeticError, ValueError) as exc:
                raise shape.token.error(
                    f"не удалось построить контур hull ({exc})."
                ) from exc
            body = self.sketch_solid(
                profile, _Extrusion(first.height, first.start, axis), self.body()
            )
            factors = [_ONE, _ONE, _ONE]
            u, v = _PROFILE_AXES[axis]
            factors[u], factors[v] = x, y
            return self.scale_body(body, (factors[0], factors[1], factors[2]))
        raise shape.token.error(
            "для объёмного hull требуется общий интервал по одной оси."
        )

    def shape(self, shape: Shape) -> str:
        kind = shape.kind
        if kind in {"cube", "sphere", "cylinder"}:
            return self.primitive(shape)
        if kind in {"linear_extrude", "rotate_extrude"}:
            return self.extrusion(shape)
        if kind == "hull":
            return self.prismatic_hull(shape)
        if kind not in _BOOLEAN and kind not in _TRANSFORMS:
            raise shape.token.error(
                f"операция «{kind}» пока не поддерживается в SolidCraft."
            )
        if kind in _BOOLEAN:
            bind(shape.token, shape.arguments, ())
        body = self.combine(
            [self.shape(child) for child in shape.children],
            _BOOLEAN.get(kind, "join"),
            shape,
        )
        if kind == "translate":
            self.emit(
                "solid.move",
                name="Translate",
                bodies=[body],
                translate=self.point(_translation(shape)),
            )
        elif kind == "rotate":
            for axis, angle in _rotation(shape):
                if angle == _ZERO:
                    continue
                self.parameters.fix(axis)
                self.rotate_body(body, [component.value for component in axis], angle)
        elif kind == "scale":
            body = self.scale_body(body, _scale_factors(shape))
        elif kind == "mirror":
            normal = _mirror_normal(shape, self.parameters)
            if any(normal):
                body = self.mirror_body(body, {"normal": list(normal)})
        return body


def translate_scad(source: str) -> list[CadStep]:
    try:
        shapes, parameters = evaluate(parse(source))
        translator = _Translator(parameters)
        translator.combine([translator.shape(shape) for shape in shapes], "join")
        return translator.commands()
    except RecursionError as exc:
        raise UnsupportedScad("Превышена глубина вложенности SCAD.") from exc
    except UnsupportedScad:
        raise
    except (ArithmeticError, ValueError) as exc:
        raise UnsupportedScad(f"Ошибка вычисления геометрии SCAD ({exc}).") from exc

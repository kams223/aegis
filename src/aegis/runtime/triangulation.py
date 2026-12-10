"""Two bearings make a position — when the geometry supports it.

A single camera cannot localise. Two can, by intersecting their rays, but
the quality of that intersection is entirely geometric: parallel rays
never meet, and a short baseline gives a long, thin error ellipse that
looks like a position and is not one.

So this module returns a position *with* the covariance the geometry
actually supports, and refuses rather than reporting a wild intersection.

The covariance is first-order: each bearing is perturbed by its own
angular uncertainty and the resulting displacement in the intersection is
accumulated. That is linearisation, and it is labelled as such — the
returned restrictions say so.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from aegis.core.types import Detection3D
from aegis.runtime.bearing import Vector, cross, dot, unit
from aegis.spatial.transforms import RotatedDirection

Matrix3 = tuple[
    tuple[float, float, float],
    tuple[float, float, float],
    tuple[float, float, float],
]

DEFAULT_MIN_ANGLE_DEG = 5.0
DEFAULT_MAX_RANGE_M = 5000.0


@dataclass(frozen=True)
class CameraBearing:
    """One camera's line of sight, in the shared ENU frame."""

    sensor_id: str
    origin: Vector
    direction: Vector
    sigma_rad: float
    timestamp_utc: float

    def __post_init__(self) -> None:
        if len(self.origin) != 3 or len(self.direction) != 3:
            raise ValueError("origin and direction need three components")

        if self.sigma_rad < 0.0:
            raise ValueError("sigma_rad must be nonnegative")


def bearing_from_direction(
    sensor_id: str,
    origin: Vector,
    direction: RotatedDirection,
    *,
    sigma_rad: float,
    timestamp_utc: float,
) -> CameraBearing:
    """Build a bearing from the direction `transform_measurement` produced."""

    return CameraBearing(
        sensor_id=sensor_id,
        origin=origin,
        direction=unit(
            (
                direction.direction_x,
                direction.direction_y,
                direction.direction_z,
            )
        ),
        sigma_rad=sigma_rad,
        timestamp_utc=timestamp_utc,
    )


@dataclass(frozen=True)
class TriangulationResult:
    status: str
    position: Vector | None = None
    range_a_m: float | None = None
    range_b_m: float | None = None
    angle_deg: float | None = None
    residual_m: float | None = None
    covariance: Matrix3 | None = None
    restrictions: tuple[str, ...] = ()
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "triangulated"


def triangulate(
    a: CameraBearing,
    b: CameraBearing,
    *,
    min_angle_deg: float = DEFAULT_MIN_ANGLE_DEG,
    max_range_m: float = DEFAULT_MAX_RANGE_M,
) -> TriangulationResult:
    """Intersect two lines of sight, or say why that is a bad idea."""

    if a.sensor_id == b.sensor_id:
        return _refused("both bearings came from the same sensor")

    u = unit(a.direction)
    v = unit(b.direction)

    cosine = max(-1.0, min(1.0, dot(u, v)))
    angle_deg = math.degrees(math.acos(cosine))

    if angle_deg < min_angle_deg:
        return _refused(
            f"rays are {angle_deg:.1f}° apart, below the "
            f"{min_angle_deg:.1f}° minimum: the intersection is "
            "along a very long baseline of error"
        )

    w = (
        a.origin[0] - b.origin[0],
        a.origin[1] - b.origin[1],
        a.origin[2] - b.origin[2],
    )

    denominator = 1.0 - cosine * cosine

    if denominator <= 1e-12:
        return _refused("degenerate ray geometry")

    d = dot(u, w)
    e = dot(v, w)

    s = (cosine * e - d) / denominator
    t = (e - cosine * d) / denominator

    if s <= 0.0 or t <= 0.0:
        return _refused("intersection is behind a camera")

    point_a = (
        a.origin[0] + s * u[0],
        a.origin[1] + s * u[1],
        a.origin[2] + s * u[2],
    )
    point_b = (
        b.origin[0] + t * v[0],
        b.origin[1] + t * v[1],
        b.origin[2] + t * v[2],
    )

    position = (
        0.5 * (point_a[0] + point_b[0]),
        0.5 * (point_a[1] + point_b[1]),
        0.5 * (point_a[2] + point_b[2]),
    )

    residual = math.dist(point_a, point_b)

    if s > max_range_m or t > max_range_m:
        return _refused(
            f"intersection is beyond {max_range_m:.0f} m"
        )

    covariance = _linearised_covariance(
        a, b, position, min_angle_deg=min_angle_deg
    )

    return TriangulationResult(
        status="triangulated",
        position=position,
        range_a_m=s,
        range_b_m=t,
        angle_deg=angle_deg,
        residual_m=residual,
        covariance=covariance,
        restrictions=(
            "TRIANGULATED_FROM_BEARINGS",
            "COVARIANCE_LINEARISED",
            "JOINT_COMPATIBILITY_NOT_ASSESSED",
        ),
    )


def _perturb(
    direction: Vector, axis: Vector, angle_rad: float
) -> Vector:
    """Rotate a unit vector about an axis by a small angle."""

    k = unit(axis)
    cos_angle = math.cos(angle_rad)
    sin_angle = math.sin(angle_rad)
    k_cross_d = cross(k, direction)
    k_dot_d = dot(k, direction)

    return unit(
        (
            direction[0] * cos_angle
            + k_cross_d[0] * sin_angle
            + k[0] * k_dot_d * (1.0 - cos_angle),
            direction[1] * cos_angle
            + k_cross_d[1] * sin_angle
            + k[1] * k_dot_d * (1.0 - cos_angle),
            direction[2] * cos_angle
            + k_cross_d[2] * sin_angle
            + k[2] * k_dot_d * (1.0 - cos_angle),
        )
    )


def _perpendicular_axes(direction: Vector) -> tuple[Vector, Vector]:
    seed: Vector = (
        (0.0, 0.0, 1.0)
        if abs(direction[2]) < 0.9
        else (1.0, 0.0, 0.0)
    )
    first = unit(cross(direction, seed))
    second = unit(cross(direction, first))

    return first, second


def _intersection(
    a: CameraBearing, b: CameraBearing
) -> Vector | None:
    """Midpoint of the two rays, or None when the geometry fails."""

    u = unit(a.direction)
    v = unit(b.direction)
    cosine = max(-1.0, min(1.0, dot(u, v)))
    denominator = 1.0 - cosine * cosine

    if denominator <= 1e-12:
        return None

    w = (
        a.origin[0] - b.origin[0],
        a.origin[1] - b.origin[1],
        a.origin[2] - b.origin[2],
    )
    d = dot(u, w)
    e = dot(v, w)

    s = (cosine * e - d) / denominator
    t = (e - cosine * d) / denominator

    if s <= 0.0 or t <= 0.0:
        return None

    return (
        0.5
        * (
            a.origin[0] + s * u[0]
            + b.origin[0] + t * v[0]
        ),
        0.5
        * (
            a.origin[1] + s * u[1]
            + b.origin[1] + t * v[1]
        ),
        0.5
        * (
            a.origin[2] + s * u[2]
            + b.origin[2] + t * v[2]
        ),
    )


def _linearised_covariance(
    a: CameraBearing,
    b: CameraBearing,
    position: Vector,
    *,
    min_angle_deg: float,
) -> Matrix3 | None:
    """Accumulate the displacement caused by each bearing's error."""

    displacements: list[Vector] = []

    for bearing in (a, b):
        first, second = _perpendicular_axes(
            unit(bearing.direction)
        )

        for axis in (first, second):
            moved = CameraBearing(
                sensor_id=bearing.sensor_id,
                origin=bearing.origin,
                direction=_perturb(
                    unit(bearing.direction),
                    axis,
                    bearing.sigma_rad,
                ),
                sigma_rad=bearing.sigma_rad,
                timestamp_utc=bearing.timestamp_utc,
            )

            other = b if bearing is a else a
            shifted = _intersection(moved, other)

            if shifted is None:
                return None

            displacements.append(
                (
                    shifted[0] - position[0],
                    shifted[1] - position[1],
                    shifted[2] - position[2],
                )
            )

    return tuple(
        tuple(
            sum(
                d[i] * d[j] for d in displacements
            )
            for j in range(3)
        )
        for i in range(3)
    )


def to_detection(
    result: TriangulationResult,
    *,
    sensor_id: str,
    timestamp_utc: float,
    label: str = "unknown",
    confidence: float = 0.5,
) -> Detection3D | None:
    """Convert a successful triangulation into a trackable detection."""

    if not result.ok or result.position is None:
        return None

    return Detection3D(
        sensor_id=sensor_id,
        timestamp_utc=timestamp_utc,
        label=label,
        confidence=confidence,
        x=result.position[0],
        y=result.position[1],
        z=result.position[2],
        covariance_3x3=result.covariance,
        metadata={
            "source": "triangulation",
            "range_a_m": result.range_a_m,
            "range_b_m": result.range_b_m,
            "angle_deg": result.angle_deg,
            "residual_m": result.residual_m,
            "restrictions": result.restrictions,
        },
    )


def _refused(reason: str) -> TriangulationResult:
    return TriangulationResult(status="refused", reason=reason)

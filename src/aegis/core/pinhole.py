"""Explicit, zero-skew pinhole projection into camera optical coordinates.

Pixels use +u right and +v down; camera axes are +X right, +Y down,
+Z forward. Points must already be undistorted and expressed in the same
pixel coordinate system as the supplied intrinsics. No depth, extrinsics,
image resizing, or choice of a detection's representative point is inferred.
"""

from dataclasses import dataclass
import math


@dataclass(frozen=True)
class PinholeIntrinsics:
    """Focal lengths and principal point in pixels; focal lengths are positive."""

    fx: float
    fy: float
    cx: float
    cy: float

    def __post_init__(self) -> None:
        for name in ("fx", "fy", "cx", "cy"):
            if not math.isfinite(getattr(self, name)):
                raise ValueError(f"{name} must be finite")
        if self.fx <= 0 or self.fy <= 0:
            raise ValueError("focal lengths must be positive")


# Default onboard gimbal intrinsics used by the simulator and demo when a
# vehicle has no explicit camera calibration. 1280x720, ~63 degree HFOV.
DEFAULT_ONBOARD_INTRINSICS = PinholeIntrinsics(
    fx=800.0, fy=800.0, cx=640.0, cy=360.0
)


def image_point_to_camera_ray(
    u: float,
    v: float,
    intrinsics: PinholeIntrinsics,
) -> tuple[float, float, float]:
    """Return a unit direction from the camera origin through pixel (u, v).

    Normalize ((u - cx) / fx, (v - cy) / fy, 1). Subpixel and out-of-image
    coordinates are allowed: this operation has no image bounds. The returned
    direction carries no range or world position. Nonfinite inputs or
    unrepresentable normalized coordinates raise ValueError.
    """
    if not math.isfinite(u) or not math.isfinite(v):
        raise ValueError("image point coordinates must be finite")

    x = (u - intrinsics.cx) / intrinsics.fx
    y = (v - intrinsics.cy) / intrinsics.fy
    if not math.isfinite(x) or not math.isfinite(y):
        raise ValueError("normalized image coordinates must be finite")

    # Scale first to avoid overflow when computing the length of a finite ray.
    scale = max(abs(x), abs(y), 1.0)
    x, y, z = x / scale, y / scale, 1.0 / scale
    length = math.hypot(x, y, z)
    return x / length, y / length, z / length


# ---------------------------------------------------------------------------
# optical <-> ENU attitude transforms (shared by Sentinel and interceptor)
# ---------------------------------------------------------------------------

Vector = tuple[float, float, float]


def _unit(vector: Vector) -> Vector:
    length = math.sqrt(
        vector[0] * vector[0]
        + vector[1] * vector[1]
        + vector[2] * vector[2]
    )

    if length <= 1e-12:
        raise ValueError("cannot normalise a zero-length vector")

    return (
        vector[0] / length,
        vector[1] / length,
        vector[2] / length,
    )


def _dot(a: Vector, b: Vector) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vector, b: Vector) -> Vector:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _body_basis(
    *,
    roll_deg: float,
    pitch_deg: float,
    heading_deg: float,
) -> tuple[Vector, Vector, Vector]:
    """Return (optical-right, optical-down, optical-forward) in ENU.

    Optical axes are +x right, +y down, +z forward. Conventions match
    ``DroneTelemetry`` and the native flight model: heading is degrees
    counter-clockwise from +x (east), positive pitch is nose-down/forward
    tilt and positive roll is right-side-down.
    """

    heading = math.radians(heading_deg)
    pitch = math.radians(pitch_deg)
    roll = math.radians(roll_deg)

    forward0: Vector = (
        math.cos(heading),
        math.sin(heading),
        0.0,
    )
    right0: Vector = (
        math.sin(heading),
        -math.cos(heading),
        0.0,
    )
    down0: Vector = (0.0, 0.0, -1.0)

    # pitch about the right axis (positive = nose down)
    forward1 = tuple(
        math.cos(pitch) * forward0[i]
        + math.sin(pitch) * down0[i]
        for i in range(3)
    )
    down1 = tuple(
        -math.sin(pitch) * forward0[i]
        + math.cos(pitch) * down0[i]
        for i in range(3)
    )

    # roll about the forward axis (positive = right side down)
    right2 = tuple(
        math.cos(roll) * right0[i]
        + math.sin(roll) * down1[i]
        for i in range(3)
    )
    down2 = tuple(
        -math.sin(roll) * right0[i]
        + math.cos(roll) * down1[i]
        for i in range(3)
    )

    return right2, down2, forward1


def optical_to_enu(
    ray: Vector,
    *,
    roll_deg: float,
    pitch_deg: float,
    heading_deg: float,
) -> Vector:
    """Rotate an optical-frame ray (+X right, +Y down, +Z forward) to ENU."""

    right, down, forward = _body_basis(
        roll_deg=roll_deg,
        pitch_deg=pitch_deg,
        heading_deg=heading_deg,
    )
    x, y, z = ray
    return _unit(
        (
            x * right[0] + y * down[0] + z * forward[0],
            x * right[1] + y * down[1] + z * forward[1],
            x * right[2] + y * down[2] + z * forward[2],
        )
    )


def enu_to_optical(
    ray: Vector,
    *,
    roll_deg: float,
    pitch_deg: float,
    heading_deg: float,
) -> Vector:
    """Project an ENU direction into optical (+X right, +Y down, +Z forward)."""

    right, down, forward = _body_basis(
        roll_deg=roll_deg,
        pitch_deg=pitch_deg,
        heading_deg=heading_deg,
    )
    direction = _unit(ray)
    return (
        _dot(direction, right),
        _dot(direction, down),
        _dot(direction, forward),
    )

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

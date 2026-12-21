"""Simulated sentinel onboard camera bearings.

The simulator has ground truth for every scripted target. A sentinel's
gimbal is assumed to be pointed at the target, so the pixel observation
is generated around the image centre with angular noise set by
``sigma_rad`` and the pinhole intrinsics. A real gimbal binding should
replace this with the gimbal's own bearing rather than use truth.
"""

from __future__ import annotations

import math
import random
import time

from aegis.core.pinhole import (
    DEFAULT_ONBOARD_INTRINSICS,
    PinholeIntrinsics,
    image_point_to_camera_ray,
)
from aegis.runtime.triangulation import CameraBearing

Vector = tuple[float, float, float]


def _dot(a: Vector, b: Vector) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vector, b: Vector) -> Vector:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _unit(v: Vector) -> Vector:
    length = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])

    if length <= 1e-12:
        raise ValueError("cannot normalise a zero-length vector")

    return (v[0] / length, v[1] / length, v[2] / length)


def simulated_camera_bearing(
    origin: Vector,
    target: Vector,
    *,
    intrinsics: PinholeIntrinsics = DEFAULT_ONBOARD_INTRINSICS,
    sigma_rad: float = 0.005,
    rng: random.Random | None = None,
    sensor_id: str = "gimbal",
    timestamp_utc: float | None = None,
) -> CameraBearing | None:
    """Generate a noisy bearing from a gimbal aimed at ``target``."""
    dx = target[0] - origin[0]
    dy = target[1] - origin[1]
    dz = target[2] - origin[2]
    length = math.sqrt(dx * dx + dy * dy + dz * dz)

    if length <= 1e-9:
        return None

    forward = (dx / length, dy / length, dz / length)

    # any world-up reference gives an orthonormal basis around the LOS
    up = (
        (0.0, 0.0, 1.0)
        if abs(forward[2]) < 0.98
        else (1.0, 0.0, 0.0)
    )
    right = _unit(_cross(forward, up))
    down = _cross(forward, right)

    du = 0.0
    dv = 0.0

    if rng is not None and sigma_rad > 0.0:
        du = rng.gauss(0.0, sigma_rad * intrinsics.fx)
        dv = rng.gauss(0.0, sigma_rad * intrinsics.fy)

    ray = image_point_to_camera_ray(
        intrinsics.cx + du,
        intrinsics.cy + dv,
        intrinsics,
    )
    direction = _unit(
        (
            ray[0] * right[0]
            + ray[1] * down[0]
            + ray[2] * forward[0],
            ray[0] * right[1]
            + ray[1] * down[1]
            + ray[2] * forward[1],
            ray[0] * right[2]
            + ray[1] * down[2]
            + ray[2] * forward[2],
        )
    )

    return CameraBearing(
        sensor_id=sensor_id,
        origin=tuple(origin),
        direction=direction,
        sigma_rad=float(sigma_rad),
        timestamp_utc=time.time()
        if timestamp_utc is None
        else float(timestamp_utc),
    )

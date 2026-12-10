"""Bearing-only observations: what a camera can and cannot contribute.

A camera measures a direction, not a position. Treating a ray as a
measurement would mean inventing a range, and feeding a position taken
from the radar back into the filter would count the same evidence twice.

So a camera does two honest things instead:

* it **confirms** a track — the object the radar sees is also the object
  the camera sees — which is identification, not localisation;
* once a range exists, it **tightens the cross-range** error, because its
  angle is better than the radar's.

This module holds the trigonometry for both. It deliberately does not
estimate a position from rays alone; two bearings do intersect, but the
resulting covariance is not linear and pretending otherwise would be a
worse error than saying so.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Iterable

from aegis.core.types import UnifiedTrack

Vector = tuple[float, float, float]

EPSILON = 1e-9


@dataclass(frozen=True)
class BearingMatch:
    """A track that lies within the gate of one bearing."""

    track_id: str
    angle_deg: float
    range_m: float


# ----------------------------------------------------------------------
# vector helpers
# ----------------------------------------------------------------------


def unit(vector: Vector) -> Vector:
    """Normalise a vector, rejecting one with no direction."""

    length = math.sqrt(
        vector[0] * vector[0]
        + vector[1] * vector[1]
        + vector[2] * vector[2]
    )

    if length <= EPSILON:
        raise ValueError("cannot normalise a zero-length vector")

    return (
        vector[0] / length,
        vector[1] / length,
        vector[2] / length,
    )


def dot(a: Vector, b: Vector) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Vector, b: Vector) -> Vector:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def angular_separation_deg(a: Vector, b: Vector) -> float:
    """Angle between two directions, in degrees."""

    cosine = dot(unit(a), unit(b))

    return math.degrees(
        math.acos(max(-1.0, min(1.0, cosine)))
    )


# ----------------------------------------------------------------------
# association
# ----------------------------------------------------------------------


def best_bearing_match(
    origin: Vector,
    direction: Vector,
    tracks: Iterable[UnifiedTrack],
    max_angle_deg: float,
) -> BearingMatch | None:
    """Find the track closest to a ray, within an angular gate.

    A ray is a half-line: a track *behind* the camera is never a match,
    however well its direction lines up.
    """

    ray = unit(direction)

    best: BearingMatch | None = None

    for track in tracks:
        offset = (
            track.x - origin[0],
            track.y - origin[1],
            track.z - origin[2],
        )

        range_m = math.sqrt(dot(offset, offset))

        if range_m <= EPSILON:
            continue

        toward = unit(offset)

        if dot(toward, ray) <= 0.0:
            continue

        angle = angular_separation_deg(ray, toward)

        if angle > max_angle_deg:
            continue

        if best is None or angle < best.angle_deg:
            best = BearingMatch(
                track_id=track.track_id,
                angle_deg=angle,
                range_m=range_m,
            )

    return best


def confirm_matching_track(
    manager,
    origin: Vector,
    direction: Vector,
    sensor_id: str,
    *,
    max_angle_deg: float = 2.0,
    now_utc: float | None = None,
) -> BearingMatch | None:
    """Confirm whichever track the ray points at, if any.

    Returns the match so a caller can log or count it. Nothing about the
    track's state estimate changes: a bearing has no range to give.
    """

    match = best_bearing_match(
        origin, direction, manager.tracks.values(), max_angle_deg
    )

    if match is None:
        return None

    manager.confirm_observation(
        match.track_id,
        sensor_id,
        time.time() if now_utc is None else now_utc,
    )

    return match


# ----------------------------------------------------------------------
# covariance a camera can honestly claim
# ----------------------------------------------------------------------


def ray_aligned_covariance(
    range_m: float,
    direction: Vector,
    *,
    along_sigma_m: float,
    angular_sigma_rad: float,
) -> tuple[
    tuple[float, float, float],
    tuple[float, float, float],
    tuple[float, float, float],
]:
    """Position covariance once a camera bearing is combined with a range.

    Along the ray the error is whatever the ranging sensor gave us;
    across it the error is the camera's angle, scaled by range. The
    result is expressed in ENU by rotating the ray frame into place.
    """

    if range_m < 0.0:
        raise ValueError("range_m must be nonnegative")

    along = max(0.0, along_sigma_m) ** 2

    cross_variance = (
        max(0.0, range_m) * max(0.0, angular_sigma_rad)
    ) ** 2

    axis = unit(direction)

    # any vector not parallel to the ray gives a usable second basis row
    seed: Vector = (
        (0.0, 0.0, 1.0)
        if abs(axis[2]) < 0.9
        else (1.0, 0.0, 0.0)
    )

    side = unit(cross(axis, seed))
    up = cross(axis, side)

    basis = (axis, side, up)

    variances = (along, cross_variance, cross_variance)

    return tuple(
        tuple(
            sum(
                basis[i][k]
                * variances[k]
                * basis[j][k]
                for k in range(3)
            )
            for j in range(3)
        )
        for i in range(3)
    )


def angular_gate_for_sigma(
    angular_sigma_rad: float, sigmas: float = 3.0
) -> float:
    """Convert an angular standard deviation into a gate in degrees."""

    return math.degrees(angular_sigma_rad * sigmas)

"""Trajectory prediction and intercept calculation.

Predicts future positions of airborne targets using the current
Kalman state estimate. Computes intercept points and time-to-
impact for counter-drone engagement planning.
"""

import math
from dataclasses import dataclass

from aegis.core.types import UnifiedTrack


@dataclass
class TrajectoryPrediction:
    """Predicted trajectory for one track."""

    track_id: str
    # current state
    position: tuple[float, float, float]  # (x, y, z) ENU
    velocity: tuple[float, float, float]  # (vx, vy, vz) m/s
    speed: float  # m/s

    # predicted future positions at fixed horizons
    horizon_1s: tuple[float, float, float]
    horizon_5s: tuple[float, float, float]
    horizon_10s: tuple[float, float, float]
    horizon_30s: tuple[float, float, float]

    # intercept analysis
    closest_approach_m: float | None = None  # to origin
    time_to_origin_s: float | None = None
    is_approaching: bool = False
    is_loitering: bool = False
    is_high_speed: bool = False  # > 30 m/s

    # uncertainty
    position_uncertainty_m: float = 0.0

    # behavior flags
    trajectory_type: str = "unknown"  # direct, loitering, evasive, ballistic


class TrajectoryPredictor:
    """Predict future positions and assess trajectory threat."""

    def __init__(
        self,
        loiter_speed_threshold: float = 3.0,
        high_speed_threshold: float = 30.0,
        origin: tuple[float, float, float] = (0.0, 0.0, 0.0),
    ) -> None:
        self._loiter_threshold = loiter_speed_threshold
        self._high_speed_threshold = high_speed_threshold
        self._origin = origin

    # ------------------------------------------------------------------
    # prediction
    # ------------------------------------------------------------------

    def predict(self, track: UnifiedTrack) -> TrajectoryPrediction:
        """Generate trajectory prediction for one track."""
        px, py, pz = track.x, track.y, track.z
        vx, vy, vz = track.vx, track.vy, track.vz
        speed = math.sqrt(vx**2 + vy**2 + vz**2)

        # future positions at key horizons
        h1 = (px + vx * 1.0, py + vy * 1.0, pz + vz * 1.0)
        h5 = (px + vx * 5.0, py + vy * 5.0, pz + vz * 5.0)
        h10 = (px + vx * 10.0, py + vy * 10.0, pz + vz * 10.0)
        h30 = (px + vx * 30.0, py + vy * 30.0, pz + vz * 30.0)

        # uncertainty from covariance
        unc = math.sqrt(
            max(track.var_x, 0)
            + max(track.var_y, 0)
            + max(track.var_z, 0)
        ) / 3.0

        # closest approach to origin
        ox, oy, oz = self._origin
        dx, dy, dz = px - ox, py - oy, pz - oz

        closest = None
        t_to_origin = None
        is_approaching = False

        if speed > 0.01:
            # time to closest approach
            tca = -(dx * vx + dy * vy + dz * vz) / (speed * speed)
            tca = max(0.0, tca)
            t_to_origin = tca

            # closest distance
            cpx = px + vx * tca
            cpy = py + vy * tca
            cpz = pz + vz * tca
            closest = math.sqrt(
                (cpx - ox) ** 2 + (cpy - oy) ** 2 + (cpz - oz) ** 2
            )

            # approach vector
            current_dist = math.sqrt(dx**2 + dy**2 + dz**2)
            is_approaching = closest < current_dist * 0.95

        # behavior classification
        traj_type = self._classify_trajectory(speed, vx, vy, vz)

        return TrajectoryPrediction(
            track_id=track.track_id,
            position=(px, py, pz),
            velocity=(vx, vy, vz),
            speed=speed,
            horizon_1s=h1,
            horizon_5s=h5,
            horizon_10s=h10,
            horizon_30s=h30,
            closest_approach_m=closest,
            time_to_origin_s=t_to_origin,
            is_approaching=is_approaching,
            is_loitering=speed < self._loiter_threshold,
            is_high_speed=speed > self._high_speed_threshold,
            position_uncertainty_m=unc,
            trajectory_type=traj_type,
        )

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _classify_trajectory(
        self,
        speed: float,
        vx: float,
        vy: float,
        vz: float,
    ) -> str:
        """Classify trajectory behavior."""
        if speed < self._loiter_threshold:
            return "loitering"

        if speed > self._high_speed_threshold:
            return "high_speed"

        # check for primarily vertical motion
        horizontal = math.sqrt(vx**2 + vy**2)
        if horizontal < 0.5 and abs(vz) > 1.0:
            return "vertical"

        return "direct"


def compute_intercept_point(
    interceptor_pos: tuple[float, float, float],
    interceptor_speed: float,
    target_track: UnifiedTrack,
    prediction: TrajectoryPrediction,
) -> tuple[float, float, float] | None:
    """Compute the optimal intercept point for an interceptor.

    Uses the simplest lead-pursuit: target position at time = range / interceptor_speed.
    Returns None if intercept not feasible.
    """
    ix, iy, iz = interceptor_pos
    tx, ty, tz = prediction.position
    tvx, tvy, tvz = prediction.velocity

    # range to target
    dx, dy, dz = tx - ix, ty - iy, tz - iz
    rng = math.sqrt(dx**2 + dy**2 + dz**2)

    if rng < 0.1 or interceptor_speed <= 0:
        return None

    # time to reach target (assuming straight line)
    time_to_target = rng / interceptor_speed

    # predict where target will be
    ipx = tx + tvx * time_to_target
    ipy = ty + tvy * time_to_target
    ipz = tz + tvz * time_to_target

    return (ipx, ipy, ipz)
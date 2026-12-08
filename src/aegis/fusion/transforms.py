"""Coordinate transforms: sensor-local → unified ENU world frame.

Handles projection and transformation for each sensor modality:
- Camera: pixel → bearing ray via pinhole model, then extrinsics to ENU
- Radar: range/azimuth/elevation → Cartesian ENU
- Acoustic: TDoA multilateration → ENU position
- ADS-B: WGS84 → ENU
"""

import math
from typing import Any

import numpy as np

from aegis.core.coordinates import (
    EnuOrigin,
    EnuPosition,
    GeoPosition,
    geo_to_enu,
)
from aegis.core.pinhole import (
    PinholeIntrinsics,
    image_point_to_camera_ray,
)


# ---------------------------------------------------------------------------
# sensor extrinsics
# ---------------------------------------------------------------------------


class SensorExtrinsics:
    """Position and orientation of a sensor in the world ENU frame.

    Parameters
    ----------
    position : tuple[float, float, float]
        (x, y, z) in ENU metres — sensor origin.
    yaw_deg, pitch_deg, roll_deg : float
        Euler angles in degrees (intrinsic ZYX / yaw-pitch-roll).
        yaw=0 → sensor +X faces East; yaw=90 → +X faces North.
    """

    def __init__(
        self,
        position: tuple[float, float, float],
        yaw_deg: float = 0.0,
        pitch_deg: float = 0.0,
        roll_deg: float = 0.0,
        rotation: np.ndarray | None = None,
    ) -> None:
        self.position = np.array(position, dtype=np.float64)
        self.yaw_deg = yaw_deg
        self.pitch_deg = pitch_deg
        self.roll_deg = roll_deg

        if rotation is None:
            # precompute rotation matrix (sensor → ENU)
            self.R = self._build_rotation(yaw_deg, pitch_deg, roll_deg)
        else:
            self.R = np.asarray(rotation, dtype=np.float64)

            if self.R.shape != (3, 3):
                raise ValueError("rotation must be a 3x3 matrix")

    @classmethod
    def from_look_at(
        cls,
        position: tuple[float, float, float],
        target: tuple[float, float, float],
    ) -> "SensorExtrinsics":
        """Build extrinsics for a camera aimed at *target*.

        The Euler constructor cannot express a level ground camera: with
        camera axes +X right / +Y down / +Z forward, a horizontal optical
        axis forces ``pitch`` to ±90°, at which point the image plane is
        rolled. This constructor builds the rotation directly instead:

        +Z forward along the line of sight, +X to the right of it, +Y down.
        """
        sensor_position = np.array(position, dtype=np.float64)
        forward = np.array(target, dtype=np.float64) - sensor_position

        norm = float(np.linalg.norm(forward))

        if norm < 1e-9:
            raise ValueError(
                "camera target coincides with its position"
            )

        forward = forward / norm

        world_up = np.array([0.0, 0.0, 1.0])

        if abs(float(forward @ world_up)) > 0.999:
            # looking straight up or down: pick any horizontal reference
            world_up = np.array([0.0, 1.0, 0.0])

        right = np.cross(forward, world_up)
        right = right / float(np.linalg.norm(right))

        down = np.cross(forward, right)

        return cls(
            position=position,
            rotation=np.column_stack([right, down, forward]),
        )

    def sensor_to_enu(self, point_sensor: np.ndarray) -> np.ndarray:
        """Transform a point from sensor-local to ENU frame.

        point_sensor shape (3,) in sensor coordinates:
          +X right, +Y down (camera convention).
        """
        return self.R @ np.asarray(point_sensor) + self.position

    def enu_to_sensor(self, point_enu: np.ndarray) -> np.ndarray:
        """Transform a point from ENU to sensor-local frame."""
        return self.R.T @ (np.asarray(point_enu) - self.position)

    @staticmethod
    def _build_rotation(
        yaw_deg: float,
        pitch_deg: float,
        roll_deg: float,
    ) -> np.ndarray:
        """Intrinsic ZYX (yaw-pitch-roll) rotation matrix."""
        yaw = math.radians(yaw_deg)
        pitch = math.radians(pitch_deg)
        roll = math.radians(roll_deg)

        Rz = np.array(
            [
                [math.cos(yaw), -math.sin(yaw), 0],
                [math.sin(yaw), math.cos(yaw), 0],
                [0, 0, 1],
            ]
        )
        Ry = np.array(
            [
                [math.cos(pitch), 0, math.sin(pitch)],
                [0, 1, 0],
                [-math.sin(pitch), 0, math.cos(pitch)],
            ]
        )
        Rx = np.array(
            [
                [1, 0, 0],
                [0, math.cos(roll), -math.sin(roll)],
                [0, math.sin(roll), math.cos(roll)],
            ]
        )

        return Rz @ Ry @ Rx  # intrinsic ZYX
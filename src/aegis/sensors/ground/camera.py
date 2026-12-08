"""Ground camera sensor adapter.

Models a fixed PTZ (pan-tilt-zoom) camera cluster. Converts 2D
pixel detections to 3D bearing rays using pinhole projection and
extrinsics. For 3D position, depth must come from stereo pairs
or cross-sensor fusion.

Provides a production stub and simulation backend.
"""

import math
import random
import time

import numpy as np

from aegis.core.pinhole import PinholeIntrinsics, image_point_to_camera_ray
from aegis.core.types import Detection3D, SensorInfo
from aegis.fusion.transforms import SensorExtrinsics
from aegis.sensors.base import SensorAdapter


class GroundCameraAdapter(SensorAdapter):
    """Fixed ground camera — production stub."""

    def __init__(
        self,
        sensor_id: str,
        extrinsics: SensorExtrinsics,
        intrinsics: PinholeIntrinsics,
        image_width: int = 1920,
        image_height: int = 1080,
        update_rate_hz: float = 30.0,
    ) -> None:
        super().__init__(sensor_id, "camera", "ground")
        self._extrinsics = extrinsics
        self._intrinsics = intrinsics
        self._image_width = image_width
        self._image_height = image_height
        self._update_rate = update_rate_hz
        self._healthy = False

    async def open(self) -> None:
        self._healthy = True

    async def close(self) -> None:
        self._healthy = False

    async def poll(self) -> list[Detection3D]:
        return []

    def get_info(self) -> SensorInfo:
        return SensorInfo(
            sensor_id=self._sensor_id,
            sensor_type="camera",
            mount="ground",
            position=tuple(self._extrinsics.position.tolist()),
            orientation=(
                self._extrinsics.yaw_deg,
                self._extrinsics.pitch_deg,
                self._extrinsics.roll_deg,
            ),
            update_rate_hz=self._update_rate,
            is_healthy=self._healthy,
        )

    async def health_check(self) -> bool:
        return self._healthy

    def pixel_to_bearing(self, u: float, v: float) -> tuple[
        float, float, float
    ]:
        """Convert pixel (u, v) to a unit bearing vector in ENU."""
        ray_camera = image_point_to_camera_ray(u, v, self._intrinsics)
        ray_enu = self._extrinsics.R @ ray_camera
        norm = math.sqrt(sum(c * c for c in ray_enu))
        if norm < 1e-9:
            return (0.0, 0.0, 1.0)
        return (
            ray_enu[0] / norm,
            ray_enu[1] / norm,
            ray_enu[2] / norm,
        )

    def enu_to_pixel(
        self, position: tuple[float, float, float]
    ) -> tuple[float, float] | None:
        """Project an ENU point into image pixels.

        Returns ``None`` when the point is behind the camera plane, which
        is the case a synthetic image must not silently place in frame.
        """
        in_camera = self._extrinsics.enu_to_sensor(
            np.array(position, dtype=np.float64)
        )

        x = float(in_camera[0])
        y = float(in_camera[1])
        depth = float(in_camera[2])

        if depth <= 1e-6:
            return None

        return (
            self._intrinsics.fx * (x / depth) + self._intrinsics.cx,
            self._intrinsics.fy * (y / depth) + self._intrinsics.cy,
        )


class SimulatedGroundCamera(GroundCameraAdapter):
    """Simulated ground camera for testing.

    Injects 2D image-space detections and projects them to 3D
    bearing rays. If a target's ENU position is provided, also
    computes the range along the ray for full 3D.
    """

    def __init__(
        self,
        sensor_id: str,
        extrinsics: SensorExtrinsics,
        intrinsics: PinholeIntrinsics,
        image_width: int = 1920,
        image_height: int = 1080,
        pixel_noise: float = 3.0,
        update_rate_hz: float = 30.0,
    ) -> None:
        super().__init__(
            sensor_id=sensor_id,
            extrinsics=extrinsics,
            intrinsics=intrinsics,
            image_width=image_width,
            image_height=image_height,
            update_rate_hz=update_rate_hz,
        )
        self._pixel_noise = pixel_noise
        self._observations: list[dict] = []

    def inject_observation(
        self,
        u: float,
        v: float,
        label: str = "drone",
        confidence: float = 0.8,
        range_m: float | None = None,
    ) -> None:
        """Queue a 2D detection for the next poll.

        ``range_m`` models a depth estimate from a stereo pair or from
        fused sensor data. When it is omitted the simulator falls back to
        a fixed 200 m stand-in, which is adequate for bearing-only tests
        but wrong for anything that consumes the resulting position.
        """
        self._observations.append(
            {
                "u": u,
                "v": v,
                "label": label,
                "confidence": confidence,
                "range_m": range_m,
            }
        )

    async def poll(self) -> list[Detection3D]:
        if not self._healthy:
            return []

        detections: list[Detection3D] = []
        now = time.time()
        sensor_pos = self._extrinsics.position

        for obs in self._observations:
            # add pixel noise
            u = obs["u"] + random.gauss(0, self._pixel_noise)
            v = obs["v"] + random.gauss(0, self._pixel_noise)

            bearing = self.pixel_to_bearing(u, v)

            observed_range = obs.get("range_m")

            if observed_range is None:
                # bearing-only stand-in, kept for compatibility
                est_range = 200.0 + random.gauss(0, 30.0)
            else:
                est_range = max(
                    1.0, observed_range + random.gauss(0, 3.0)
                )

            detections.append(
                Detection3D(
                    sensor_id=self._sensor_id,
                    timestamp_utc=now,
                    label=obs["label"],
                    confidence=obs["confidence"],
                    x=float(
                        sensor_pos[0] + bearing[0] * est_range
                    ),
                    y=float(
                        sensor_pos[1] + bearing[1] * est_range
                    ),
                    z=float(
                        sensor_pos[2] + bearing[2] * est_range
                    ),
                    metadata={
                        "pixel_u": u,
                        "pixel_v": v,
                        "bearing": bearing,
                        "sensor_type": "camera",
                    },
                )
            )

        self._observations.clear()
        return detections
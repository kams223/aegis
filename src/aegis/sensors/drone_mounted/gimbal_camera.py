"""Drone-mounted gimbal camera sensor adapter.

Models an EO/IR gimbal camera mounted on an Aegis native drone.
Provides high-resolution bearing observations and, when combined
with LIDAR or stereo, range estimates.

Production stub + simulation backend.
"""

import math
import random
import time

from aegis.core.pinhole import PinholeIntrinsics, image_point_to_camera_ray
from aegis.core.types import Detection3D, SensorInfo
from aegis.fusion.transforms import SensorExtrinsics
from aegis.sensors.base import SensorAdapter


class GimbalCamera(SensorAdapter):
    """Drone-mounted gimbal camera — production stub."""

    def __init__(
        self,
        sensor_id: str,
        mount_drone_id: str,
        intrinsics: PinholeIntrinsics,
        image_width: int = 1920,
        image_height: int = 1080,
        update_rate_hz: float = 30.0,
    ) -> None:
        super().__init__(sensor_id, "camera", mount_drone_id)
        self._intrinsics = intrinsics
        self._image_width = image_width
        self._image_height = image_height
        self._update_rate = update_rate_hz
        self._healthy = False
        # extrinsics update dynamically from drone telemetry
        self._extrinsics: SensorExtrinsics | None = None

    def update_extrinsics(self, extrinsics: SensorExtrinsics) -> None:
        self._extrinsics = extrinsics

    async def open(self) -> None:
        self._healthy = True

    async def close(self) -> None:
        self._healthy = False

    async def poll(self) -> list[Detection3D]:
        return []

    def get_info(self) -> SensorInfo:
        pos = (
            self._extrinsics.position.tolist()
            if self._extrinsics
            else (0.0, 0.0, 0.0)
        )
        return SensorInfo(
            sensor_id=self._sensor_id,
            sensor_type="camera",
            mount=self._mount,
            position=tuple(pos),
            update_rate_hz=self._update_rate,
            is_healthy=self._healthy,
        )

    async def health_check(self) -> bool:
        return self._healthy

    def pixel_to_bearing(self, u: float, v: float) -> tuple[
        float, float, float
    ]:
        """Convert pixel to unit bearing in ENU."""
        if self._extrinsics is None:
            return (0.0, 0.0, 1.0)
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


class SimulatedGimbalCamera(GimbalCamera):
    """Simulated drone-mounted gimbal for testing."""

    def __init__(
        self,
        sensor_id: str,
        mount_drone_id: str,
        intrinsics: PinholeIntrinsics,
        pixel_noise: float = 2.0,
        image_width: int = 1920,
        image_height: int = 1080,
        update_rate_hz: float = 30.0,
    ) -> None:
        super().__init__(
            sensor_id=sensor_id,
            mount_drone_id=mount_drone_id,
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
        confidence: float = 0.9,
    ) -> None:
        self._observations.append(
            {"u": u, "v": v, "label": label, "confidence": confidence}
        )

    async def poll(self) -> list[Detection3D]:
        if not self._healthy or self._extrinsics is None:
            return []

        detections: list[Detection3D] = []
        sensor_pos = self._extrinsics.position
        now = time.time()

        for obs in self._observations:
            u = obs["u"] + random.gauss(0, self._pixel_noise)
            v = obs["v"] + random.gauss(0, self._pixel_noise)
            bearing = self.pixel_to_bearing(u, v)

            # drone-mounted cameras get better range from closer proximity
            est_range = 100.0 + random.gauss(0, 10.0)

            detections.append(
                Detection3D(
                    sensor_id=self._sensor_id,
                    timestamp_utc=now,
                    label=obs["label"],
                    confidence=obs["confidence"],
                    x=float(sensor_pos[0] + bearing[0] * est_range),
                    y=float(sensor_pos[1] + bearing[1] * est_range),
                    z=float(sensor_pos[2] + bearing[2] * est_range),
                    metadata={
                        "pixel_u": u,
                        "pixel_v": v,
                        "bearing": bearing,
                        "mount": self._mount,
                        "sensor_type": "camera_drone",
                    },
                )
            )

        self._observations.clear()
        return detections
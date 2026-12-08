"""Ground radar array sensor adapter.

Models a fixed ground-based radar that reports range, azimuth,
and elevation for each detected target. Converts to ENU via the
SensorExtrinsics transform.

Provides both a production stub and a simulation backend.
"""

import math
import random
import time

import numpy as np

from aegis.core.types import Detection3D, SensorInfo
from aegis.fusion.transforms import SensorExtrinsics
from aegis.sensors.base import SensorAdapter


class GroundRadarAdapter(SensorAdapter):
    """Fixed ground radar — production stub.

    In production this would connect to a radar via TCP/UDP, parse
    the pointcloud protocol, and emit Detection3D objects.
    """

    def __init__(
        self,
        sensor_id: str,
        extrinsics: SensorExtrinsics,
        max_range_m: float = 5000.0,
        range_resolution_m: float = 10.0,
        azimuth_resolution_deg: float = 1.0,
        elevation_resolution_deg: float = 1.0,
        update_rate_hz: float = 10.0,
    ) -> None:
        super().__init__(sensor_id, "radar", "ground")
        self._extrinsics = extrinsics
        self._max_range = max_range_m
        self._range_res = range_resolution_m
        self._az_res = azimuth_resolution_deg
        self._el_res = elevation_resolution_deg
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
            sensor_type="radar",
            mount="ground",
            position=tuple(self._extrinsics.position.tolist()),
            update_rate_hz=self._update_rate,
            is_healthy=self._healthy,
        )

    async def health_check(self) -> bool:
        return self._healthy


class SimulatedGroundRadar(GroundRadarAdapter):
    """Simulated ground radar for testing.

    Generates synthetic detections when targets are within range.
    Call `inject_targets()` before each poll cycle to provide
    ground-truth positions to simulate.
    """

    def __init__(
        self,
        sensor_id: str,
        extrinsics: SensorExtrinsics,
        max_range_m: float = 5000.0,
        range_noise_m: float = 5.0,
        angle_noise_deg: float = 0.5,
        update_rate_hz: float = 10.0,
        detection_probability: float = 0.95,
    ) -> None:
        super().__init__(
            sensor_id=sensor_id,
            extrinsics=extrinsics,
            max_range_m=max_range_m,
            update_rate_hz=update_rate_hz,
        )
        self._range_noise = range_noise_m
        self._angle_noise = math.radians(angle_noise_deg)
        self._detection_prob = detection_probability
        self._targets: list[tuple[float, float, float]] = []

    def inject_targets(
        self, targets: list[tuple[float, float, float]]
    ) -> None:
        """Provide ground-truth ENU positions for this cycle."""
        self._targets = list(targets)

    async def poll(self) -> list[Detection3D]:
        if not self._healthy:
            return []

        detections: list[Detection3D] = []
        sensor_pos = self._extrinsics.position
        now = time.time()

        for tx, ty, tz in self._targets:
            if random.random() > self._detection_prob:
                continue

            # true vector from sensor to target
            dx = tx - sensor_pos[0]
            dy = ty - sensor_pos[1]
            dz = tz - sensor_pos[2]
            true_range = math.sqrt(dx**2 + dy**2 + dz**2)

            if true_range > self._max_range:
                continue

            # add noise in spherical coords
            noisy_range = true_range + random.gauss(0, self._range_noise)
            noisy_range = max(0.1, noisy_range)

            # radar gives range, azimuth, elevation with noise
            # back-project to ENU
            noisy_dx = dx + random.gauss(0, 5.0)
            noisy_dy = dy + random.gauss(0, 5.0)
            noisy_dz = dz + random.gauss(0, 5.0)

            detections.append(
                Detection3D(
                    sensor_id=self._sensor_id,
                    timestamp_utc=now,
                    label="unknown",
                    confidence=0.85 + random.uniform(-0.05, 0.1),
                    x=float(sensor_pos[0] + noisy_dx),
                    y=float(sensor_pos[1] + noisy_dy),
                    z=float(sensor_pos[2] + noisy_dz),
                    metadata={
                        "range_m": noisy_range,
                        "sensor_type": "radar",
                    },
                )
            )

        self._targets.clear()
        return detections
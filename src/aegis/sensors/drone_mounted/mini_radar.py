"""Drone-mounted mini radar sensor adapter.

Compact radar pod mounted on Aegis native drones (Sentinels and
Interceptors). Provides range, azimuth, elevation for close-range
targets. Position updates dynamically from drone telemetry.

Production stub + simulation backend.
"""

import math
import random
import time

from aegis.core.types import Detection3D, SensorInfo
from aegis.fusion.transforms import SensorExtrinsics
from aegis.sensors.base import SensorAdapter


class MiniRadar(SensorAdapter):
    """Drone-mounted mini radar — production stub."""

    def __init__(
        self,
        sensor_id: str,
        mount_drone_id: str,
        max_range_m: float = 2000.0,
        update_rate_hz: float = 10.0,
    ) -> None:
        super().__init__(sensor_id, "radar", mount_drone_id)
        self._max_range = max_range_m
        self._update_rate = update_rate_hz
        self._healthy = False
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
            sensor_type="radar",
            mount=self._mount,
            position=tuple(pos),
            update_rate_hz=self._update_rate,
            is_healthy=self._healthy,
        )

    async def health_check(self) -> bool:
        return self._healthy


class SimulatedMiniRadar(MiniRadar):
    """Simulated drone-mounted mini radar for testing."""

    def __init__(
        self,
        sensor_id: str,
        mount_drone_id: str,
        max_range_m: float = 2000.0,
        range_noise_m: float = 2.0,
        angle_noise_deg: float = 1.0,
        update_rate_hz: float = 10.0,
        detection_probability: float = 0.95,
    ) -> None:
        super().__init__(
            sensor_id=sensor_id,
            mount_drone_id=mount_drone_id,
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
        self._targets = list(targets)

    async def poll(self) -> list[Detection3D]:
        if not self._healthy or self._extrinsics is None:
            return []

        detections: list[Detection3D] = []
        sensor_pos = self._extrinsics.position
        now = time.time()

        for tx, ty, tz in self._targets:
            if random.random() > self._detection_prob:
                continue

            dx = tx - sensor_pos[0]
            dy = ty - sensor_pos[1]
            dz = tz - sensor_pos[2]
            true_range = math.sqrt(dx**2 + dy**2 + dz**2)

            if true_range > self._max_range:
                continue

            # mini radar has better precision at close range
            noisy_dx = dx + random.gauss(0, self._range_noise)
            noisy_dy = dy + random.gauss(0, self._range_noise)
            noisy_dz = dz + random.gauss(0, self._range_noise)

            detections.append(
                Detection3D(
                    sensor_id=self._sensor_id,
                    timestamp_utc=now,
                    label="unknown",
                    confidence=0.9 + random.uniform(-0.05, 0.05),
                    x=float(sensor_pos[0] + noisy_dx),
                    y=float(sensor_pos[1] + noisy_dy),
                    z=float(sensor_pos[2] + noisy_dz),
                    metadata={
                        "range_m": true_range,
                        "mount": self._mount,
                        "sensor_type": "radar_drone",
                    },
                )
            )

        self._targets.clear()
        return detections
"""Ground acoustic sensor array adapter.

Models a microphone array that localises drones via time-difference-
of-arrival (TDoA) multilateration. Provides bearing estimates and
approximate range from signal strength.

Production stub + simulation backend.
"""

import math
import random
import time

from aegis.core.types import Detection3D, SensorInfo
from aegis.fusion.transforms import SensorExtrinsics
from aegis.sensors.base import SensorAdapter


class GroundAcousticArray(SensorAdapter):
    """Fixed ground microphone array — production stub."""

    def __init__(
        self,
        sensor_id: str,
        extrinsics: SensorExtrinsics,
        array_radius_m: float = 1.0,
        microphone_count: int = 4,
        update_rate_hz: float = 20.0,
    ) -> None:
        super().__init__(sensor_id, "acoustic", "ground")
        self._extrinsics = extrinsics
        self._array_radius = array_radius_m
        self._mic_count = microphone_count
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
            sensor_type="acoustic",
            mount="ground",
            position=tuple(self._extrinsics.position.tolist()),
            update_rate_hz=self._update_rate,
            is_healthy=self._healthy,
        )

    async def health_check(self) -> bool:
        return self._healthy


class SimulatedAcousticArray(GroundAcousticArray):
    """Simulated acoustic array for testing.

    Produces bearing + range estimates from injected target positions
    with realistic TDoA noise characteristics.
    """

    def __init__(
        self,
        sensor_id: str,
        extrinsics: SensorExtrinsics,
        bearing_noise_deg: float = 5.0,
        range_noise_pct: float = 0.3,
        max_range_m: float = 500.0,
        update_rate_hz: float = 20.0,
    ) -> None:
        super().__init__(
            sensor_id=sensor_id,
            extrinsics=extrinsics,
            update_rate_hz=update_rate_hz,
        )
        self._bearing_noise = math.radians(bearing_noise_deg)
        self._range_noise_pct = range_noise_pct
        self._max_range = max_range_m
        self._targets: list[tuple[float, float, float]] = []

    def inject_targets(
        self, targets: list[tuple[float, float, float]]
    ) -> None:
        self._targets = list(targets)

    async def poll(self) -> list[Detection3D]:
        if not self._healthy:
            return []

        detections: list[Detection3D] = []
        sensor_pos = self._extrinsics.position
        now = time.time()

        # acoustic props: speed of sound ~343 m/s
        sound_speed = 343.0

        for tx, ty, tz in self._targets:
            dx = tx - sensor_pos[0]
            dy = ty - sensor_pos[1]
            dz = tz - sensor_pos[2]
            true_range = math.sqrt(dx**2 + dy**2 + dz**2)

            if true_range > self._max_range:
                continue

            bearing = math.atan2(dy, dx) + random.gauss(
                0, self._bearing_noise
            )
            elevation = math.atan2(
                dz, math.sqrt(dx**2 + dy**2)
            ) + random.gauss(0, self._bearing_noise)

            est_range = true_range * (
                1.0 + random.gauss(0, self._range_noise_pct)
            )
            est_range = max(1.0, est_range)

            est_x = sensor_pos[0] + math.cos(bearing) * math.cos(
                elevation
            ) * est_range
            est_y = sensor_pos[1] + math.sin(bearing) * math.cos(
                elevation
            ) * est_range
            est_z = sensor_pos[2] + math.sin(elevation) * est_range

            detections.append(
                Detection3D(
                    sensor_id=self._sensor_id,
                    timestamp_utc=now,
                    label="drone",
                    confidence=max(
                        0.0,
                        0.8
                        - (true_range / self._max_range) * 0.5
                        + random.uniform(-0.1, 0.1),
                    ),
                    x=float(est_x),
                    y=float(est_y),
                    z=float(est_z),
                    metadata={
                        "bearing_deg": math.degrees(bearing),
                        "elevation_deg": math.degrees(elevation),
                        "estimated_range_m": est_range,
                        "sound_speed_ms": sound_speed,
                        "sensor_type": "acoustic",
                    },
                )
            )

        self._targets.clear()
        return detections
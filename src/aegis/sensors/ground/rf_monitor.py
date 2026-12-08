"""Ground RF spectrum monitor sensor adapter.

Models an SDR-based RF spectrum analyzer that detects drone control
and video transmission signals. Reports bearing (via directional
antenna array) and signal characteristics.

Provides a production stub and simulation backend.
"""

import math
import random
import time

from aegis.core.types import Detection3D, SensorInfo
from aegis.fusion.transforms import SensorExtrinsics
from aegis.sensors.base import SensorAdapter


class GroundRFMonitor(SensorAdapter):
    """Fixed ground RF spectrum monitor — production stub."""

    def __init__(
        self,
        sensor_id: str,
        extrinsics: SensorExtrinsics,
        frequency_ranges: list[tuple[float, float]] | None = None,
        update_rate_hz: float = 5.0,
    ) -> None:
        super().__init__(sensor_id, "rf", "ground")
        self._extrinsics = extrinsics
        self._frequency_ranges = frequency_ranges or [
            (2400e6, 2500e6),
            (5725e6, 5875e6),
        ]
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
            sensor_type="rf",
            mount="ground",
            position=tuple(self._extrinsics.position.tolist()),
            update_rate_hz=self._update_rate,
            is_healthy=self._healthy,
        )

    async def health_check(self) -> bool:
        return self._healthy


class SimulatedGroundRFMonitor(GroundRFMonitor):
    """Simulated RF monitor for testing.

    Receives injected target positions and produces bearing-angle
    detections with frequency and protocol metadata.
    """

    def __init__(
        self,
        sensor_id: str,
        extrinsics: SensorExtrinsics,
        bearing_noise_deg: float = 2.0,
        frequency_ranges: list[tuple[float, float]] | None = None,
        update_rate_hz: float = 5.0,
    ) -> None:
        super().__init__(
            sensor_id=sensor_id,
            extrinsics=extrinsics,
            frequency_ranges=frequency_ranges,
            update_rate_hz=update_rate_hz,
        )
        self._bearing_noise = math.radians(bearing_noise_deg)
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
            dx = tx - sensor_pos[0]
            dy = ty - sensor_pos[1]
            dz = tz - sensor_pos[2]
            true_range = math.sqrt(dx**2 + dy**2 + dz**2)

            if true_range > 3000.0:
                continue

            # RF gives bearing but limited range accuracy
            bearing = math.atan2(dy, dx) + random.gauss(
                0, self._bearing_noise
            )
            est_range = true_range * random.uniform(0.5, 2.0)

            est_x = sensor_pos[0] + math.cos(bearing) * est_range
            est_y = sensor_pos[1] + math.sin(bearing) * est_range

            freq = random.choice(
                [
                    2440e6,
                    2450e6,
                    5800e6,
                ]
            )

            detections.append(
                Detection3D(
                    sensor_id=self._sensor_id,
                    timestamp_utc=now,
                    label="drone",
                    confidence=0.7 + random.uniform(0, 0.2),
                    x=float(est_x),
                    y=float(est_y),
                    z=tz,
                    metadata={
                        "frequency_hz": freq,
                        "bandwidth_hz": random.choice(
                            [10e6, 20e6]
                        ),
                        "protocol": random.choice(
                            ["occusync", "lightbridge", "analog"]
                        ),
                        "signal_strength_dbm": -50
                        + random.uniform(-10, 0),
                        "sensor_type": "rf",
                    },
                )
            )

        self._targets.clear()
        return detections
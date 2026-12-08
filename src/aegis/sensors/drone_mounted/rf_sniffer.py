"""Drone-mounted RF sniffer sensor adapter.

Compact RF detector mounted on Aegis native drones. Detects drone
control/video signals at close range for confirmation and protocol
fingerprinting. Higher sensitivity than ground stations due to
proximity.

Production stub + simulation backend.
"""

import math
import random
import time

from aegis.core.types import Detection3D, SensorInfo
from aegis.fusion.transforms import SensorExtrinsics
from aegis.sensors.base import SensorAdapter


class RFSniffer(SensorAdapter):
    """Drone-mounted RF detector — production stub."""

    def __init__(
        self,
        sensor_id: str,
        mount_drone_id: str,
        max_range_m: float = 1000.0,
        update_rate_hz: float = 5.0,
    ) -> None:
        super().__init__(sensor_id, "rf", mount_drone_id)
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
            sensor_type="rf",
            mount=self._mount,
            position=tuple(pos),
            update_rate_hz=self._update_rate,
            is_healthy=self._healthy,
        )

    async def health_check(self) -> bool:
        return self._healthy


class SimulatedRFSniffer(RFSniffer):
    """Simulated drone-mounted RF sniffer for testing."""

    def __init__(
        self,
        sensor_id: str,
        mount_drone_id: str,
        max_range_m: float = 1000.0,
        bearing_noise_deg: float = 2.0,
        update_rate_hz: float = 5.0,
    ) -> None:
        super().__init__(
            sensor_id=sensor_id,
            mount_drone_id=mount_drone_id,
            max_range_m=max_range_m,
            update_rate_hz=update_rate_hz,
        )
        self._bearing_noise = math.radians(bearing_noise_deg)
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
            dx = tx - sensor_pos[0]
            dy = ty - sensor_pos[1]
            dz = tz - sensor_pos[2]
            true_range = math.sqrt(dx**2 + dy**2 + dz**2)

            if true_range > self._max_range:
                continue

            # close range = high confidence RF fingerprinting
            bearing = math.atan2(dy, dx) + random.gauss(
                0, self._bearing_noise
            )
            est_range = true_range * random.uniform(0.9, 1.1)

            est_x = sensor_pos[0] + math.cos(bearing) * est_range
            est_y = sensor_pos[1] + math.sin(bearing) * est_range

            signal_strength = -30 - 20 * math.log10(
                max(1.0, true_range)
            )

            detections.append(
                Detection3D(
                    sensor_id=self._sensor_id,
                    timestamp_utc=now,
                    label="drone",
                    confidence=0.85 + random.uniform(0, 0.1),
                    x=float(est_x),
                    y=float(est_y),
                    z=tz,
                    metadata={
                        "frequency_hz": random.choice(
                            [2440e6, 5800e6]
                        ),
                        "protocol": random.choice(
                            ["occusync", "lightbridge"]
                        ),
                        "signal_strength_dbm": round(
                            signal_strength, 1
                        ),
                        "mount": self._mount,
                        "sensor_type": "rf_drone",
                    },
                )
            )

        self._targets.clear()
        return detections
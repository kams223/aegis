"""Sensor registry — tracks all active sensors in the Aegis mesh.

Provides a unified view of every sensor, whether ground-mounted or
drone-mounted, for the fusion engine and C2 interface.
"""

import time
from collections.abc import Iterator
from typing import Any

from aegis.core.types import SensorInfo
from aegis.sensors.base import SensorAdapter


class SensorRegistry:
    """Maintain the set of all active sensors in the Aegis mesh."""

    def __init__(self) -> None:
        self._sensors: dict[str, SensorAdapter] = {}
        self._infos: dict[str, SensorInfo] = {}

    # ------------------------------------------------------------------
    # registration
    # ------------------------------------------------------------------

    def register(self, sensor: SensorAdapter) -> None:
        sensor_id = sensor.sensor_id
        self._sensors[sensor_id] = sensor
        self._infos[sensor_id] = sensor.get_info()

    def unregister(self, sensor_id: str) -> None:
        self._sensors.pop(sensor_id, None)
        self._infos.pop(sensor_id, None)

    def get(self, sensor_id: str) -> SensorAdapter | None:
        return self._sensors.get(sensor_id)

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------

    def count(self) -> int:
        return len(self._sensors)

    def count_by_type(self, sensor_type: str) -> int:
        return sum(
            1
            for info in self._infos.values()
            if info.sensor_type == sensor_type
        )

    def count_by_mount(self, mount: str) -> int:
        return sum(
            1
            for info in self._infos.values()
            if info.mount == mount
        )

    def get_by_type(self, sensor_type: str) -> list[SensorAdapter]:
        return [
            s
            for sid, s in self._sensors.items()
            if self._infos[sid].sensor_type == sensor_type
        ]

    def get_by_mount(self, mount: str) -> list[SensorAdapter]:
        return [
            s
            for sid, s in self._sensors.items()
            if self._infos[sid].mount == mount
        ]

    # ------------------------------------------------------------------
    # health
    # ------------------------------------------------------------------

    def healthy_count(self) -> int:
        return sum(1 for info in self._infos.values() if info.is_healthy)

    def unhealthy_sensors(self) -> list[str]:
        return [
            sid
            for sid, info in self._infos.items()
            if not info.is_healthy
        ]

    # ------------------------------------------------------------------
    # iteration
    # ------------------------------------------------------------------

    def all_sensors(self) -> Iterator[SensorAdapter]:
        yield from self._sensors.values()

    def all_infos(self) -> list[SensorInfo]:
        return list(self._infos.values())

    def refresh_infos(self) -> None:
        """Update cached SensorInfo for all registered sensors."""
        for sensor_id, sensor in self._sensors.items():
            self._infos[sensor_id] = sensor.get_info()

    # ------------------------------------------------------------------
    # summary
    # ------------------------------------------------------------------

    def summary(self) -> dict[str, Any]:
        """Return a dict summary for API/health endpoints."""
        return {
            "total_sensors": self.count(),
            "healthy": self.healthy_count(),
            "unhealthy": self.unhealthy_sensors(),
            "by_type": {
                t: self.count_by_type(t)
                for t in {"radar", "camera", "rf", "acoustic", "adsb"}
            },
            "by_mount": {
                "ground": self.count_by_mount("ground"),
                "drone": self.count()
                - self.count_by_mount("ground"),
            },
            "sensors": [
                {
                    "sensor_id": info.sensor_id,
                    "sensor_type": info.sensor_type,
                    "mount": info.mount,
                    "is_healthy": info.is_healthy,
                    "update_rate_hz": info.update_rate_hz,
                }
                for info in self._infos.values()
            ],
        }
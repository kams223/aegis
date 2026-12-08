"""Sensor adapter base for the Aegis sensor mesh.

Every sensor (ground radar, camera, RF monitor, drone-mounted sensor) must
implement SensorAdapter. This provides a uniform interface for the fusion
engine to consume detections from heterogeneous sensors.
"""

from abc import ABC, abstractmethod
from collections.abc import Iterator

from aegis.core.types import Detection3D, SensorInfo


class SensorAdapter(ABC):
    """Abstract interface for all sensors in the Aegis sensor mesh."""

    def __init__(self, sensor_id: str, sensor_type: str, mount: str) -> None:
        self._sensor_id = sensor_id
        self._sensor_type = sensor_type
        self._mount = mount

    # ------------------------------------------------------------------
    # properties
    # ------------------------------------------------------------------

    @property
    def sensor_id(self) -> str:
        return self._sensor_id

    @property
    def sensor_type(self) -> str:
        return self._sensor_type

    @property
    def mount(self) -> str:
        """Returns 'ground' or a drone_id."""
        return self._mount

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    @abstractmethod
    async def open(self) -> None:
        """Initialise and connect to the sensor hardware / stream."""
        ...

    @abstractmethod
    async def close(self) -> None:
        """Release sensor resources and disconnect."""
        ...

    # ------------------------------------------------------------------
    # detection stream
    # ------------------------------------------------------------------

    @abstractmethod
    async def poll(self) -> list[Detection3D]:
        """Return latest detections from this sensor.

        Called once per fusion cycle. Returns an empty list when
        no new data is available.
        """
        ...

    # ------------------------------------------------------------------
    # metadata
    # ------------------------------------------------------------------

    @abstractmethod
    def get_info(self) -> SensorInfo:
        """Return this sensor's current metadata for the registry."""
        ...

    @abstractmethod
    async def health_check(self) -> bool:
        """Return True when the sensor is operating correctly."""
        ...


class SimulatedSensorAdapter(SensorAdapter):
    """Base for simulated sensors used in testing and development.

    Subclasses override _generate() to produce synthetic detections.
    """

    def __init__(
        self,
        sensor_id: str,
        sensor_type: str,
        mount: str,
        position: tuple[float, float, float],
        update_rate_hz: float = 10.0,
    ) -> None:
        super().__init__(sensor_id, sensor_type, mount)
        self._position = position
        self._update_rate_hz = update_rate_hz
        self._healthy = True

    async def open(self) -> None:
        self._healthy = True

    async def close(self) -> None:
        self._healthy = False

    async def poll(self) -> list[Detection3D]:
        if not self._healthy:
            return []
        return await self._generate()

    async def _generate(self) -> list[Detection3D]:
        """Override to produce synthetic detections."""
        return []

    def get_info(self) -> SensorInfo:
        return SensorInfo(
            sensor_id=self._sensor_id,
            sensor_type=self._sensor_type,
            mount=self._mount,
            position=self._position,
            update_rate_hz=self._update_rate_hz,
            is_healthy=self._healthy,
        )

    async def health_check(self) -> bool:
        return self._healthy